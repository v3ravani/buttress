"""Comprehensive regression tests for Semantic Import Transformation and Safety Engine.

Verifies:
- Import binding semantics (unaliased, aliased, from-import, multi-symbol, relative).
- Exact location targeting using finding line coordinates.
- Safety classifications: SAFE vs POTENTIAL_BEHAVIORAL_CHANGE vs REQUIRES_ATTENTION vs BLOCKED.
- Dynamic reflection and wildcard import detection.
- Static verification of replacement modules and symbols.
- Proposal deduplication and non-conflicting multi-finding applications.
- Preview immutability, atomic writes, and byte-for-byte rollbacks.
"""

from __future__ import annotations

import ast
import hashlib
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from buttress.domain.finding import Finding, Severity, SourceLocation
from buttress.remediation.models import (
    FixabilityStatus,
    SafetyClassification,
)
from buttress.remediation.rules.custom import CustomRemediationRule
from buttress.remediation.rules.registry import RemediationRuleRegistry
from buttress.remediation.service import RemediationService
from buttress.remediation.transformer import (
    SemanticImportTransformer,
)


class TestSemanticImportTransformer:
    """Tests covering AST and binding preservation in SemanticImportTransformer."""

    @pytest.mark.parametrize("source, old_module", [
        ("from app.legacy.crypto import encrypt", "legacy"),
        ("import app.legacy.crypto", "legacy"),
        ("from other import legacy", "app.legacy"),
        ("from app import good as legacy", "app.legacy"),
    ])
    def test_unrelated_import_is_not_redirected(self, source: str, old_module: str) -> None:
        result = SemanticImportTransformer.transform("a.py", source, 1, old_module, "modern")
        assert result.fixability == FixabilityStatus.BLOCKED
        assert result.modified_source == source
        assert result.edits == []

    @pytest.mark.parametrize("source, expected", [
        ("from app import legacy", "import app.public as legacy"),
        ("from app import legacy as old", "import app.public as old"),
        ("from app import legacy, good", "from app import good\nimport app.public as legacy"),
        ("from app.legacy.crypto import encrypt", "from app.public.crypto import encrypt"),
    ])
    def test_module_redirect_preserves_path_and_aliases(self, source: str, expected: str) -> None:
        result = SemanticImportTransformer.transform("a.py", source, 1, "app.legacy", "app.public")
        assert result.modified_source == expected
        assert result.bound_name_changed is False

    @pytest.mark.parametrize("extra", ["", ", sys"])
    def test_dotted_import_to_symbol_uses_actual_binding(self, extra: str) -> None:
        source = f"import pkg.bad{extra}\npkg.bad.run()\n"
        result = SemanticImportTransformer.transform(
            "a.py", source, 1, "pkg.bad", "pkg.public", symbol="Helper"
        )
        retained = "import sys\n" if extra else ""
        assert result.modified_source == retained + "from pkg.public import Helper as bad\nbad.run()\n"
        assert result.bound_name_changed is True
        assert result.references_rewritten == 1
        assert result.safety == SafetyClassification.POTENTIAL_BEHAVIORAL_CHANGE

    def test_aliased_symbol_redirect_keeps_local_binding(self) -> None:
        result = SemanticImportTransformer.transform(
            "a.py", "import pkg.bad as client", 1, "pkg.bad", "pkg.public", symbol="Helper"
        )
        assert result.modified_source == "from pkg.public import Helper as client"
        assert result.bound_name_changed is False

    @pytest.mark.parametrize("alias, changed", [("", True), (" as local", False)])
    def test_renamed_symbol_compares_local_names(self, alias: str, changed: bool) -> None:
        result = SemanticImportTransformer.transform(
            "a.py", f"from pkg.bad import Old{alias}, other", 1,
            "pkg.bad", "pkg.public", symbol="Old", new_symbol="New",
        )
        assert result.modified_source == f"from pkg.bad import other\nfrom pkg.public import New{alias}"
        assert result.bound_name_changed is changed

    @pytest.mark.parametrize(
        "usage",
        [
            "x = foo()\n",
            "x = foo.run()\n",
        ],
    )
    def test_import_from_rename_blocks_dangling_references(self, usage: str) -> None:
        source = f"from old.pkg import foo\n{usage}"
        result = SemanticImportTransformer.transform(
            "mod.py", source, 1, "old.pkg", "new.pkg", symbol="foo", new_symbol="bar",
        )
        assert result.fixability == FixabilityStatus.BLOCKED
        assert result.safety == SafetyClassification.REQUIRES_ATTENTION
        assert result.bound_name_changed is False
        assert result.references_rewritten == 0
        assert result.modified_source == source
        assert result.edits == []
        assert result.blocked_reason is not None and "foo" in result.blocked_reason

    def test_import_from_rename_allows_unreferenced_or_aliased_or_rebound(self) -> None:
        unreferenced = SemanticImportTransformer.transform(
            "mod.py", "from old.pkg import foo\n", 1,
            "old.pkg", "new.pkg", symbol="foo", new_symbol="bar",
        )
        assert unreferenced.fixability == FixabilityStatus.AUTOMATIC
        assert unreferenced.bound_name_changed is True
        assert unreferenced.modified_source == "from new.pkg import bar\n"

        aliased = SemanticImportTransformer.transform(
            "mod.py", "from old.pkg import foo as local\nx = local()\n", 1,
            "old.pkg", "new.pkg", symbol="foo", new_symbol="bar",
        )
        assert aliased.fixability == FixabilityStatus.AUTOMATIC
        assert aliased.bound_name_changed is False
        assert aliased.modified_source == "from new.pkg import bar as local\nx = local()\n"

        shadowed = SemanticImportTransformer.transform(
            "mod.py", "from old.pkg import foo\ndef f(foo):\n    return foo()\n", 1,
            "old.pkg", "new.pkg", symbol="foo", new_symbol="bar",
        )
        assert shadowed.fixability == FixabilityStatus.AUTOMATIC
        assert shadowed.bound_name_changed is True
        assert shadowed.modified_source == "from new.pkg import bar\ndef f(foo):\n    return foo()\n"

        rebound = SemanticImportTransformer.transform(
            "mod.py", "from old.pkg import foo, helper as foo\nx = foo()\n", 1,
            "old.pkg", "new.pkg", symbol="foo", new_symbol="bar",
        )
        assert rebound.fixability == FixabilityStatus.AUTOMATIC
        assert rebound.bound_name_changed is True
        assert rebound.modified_source == (
            "from old.pkg import helper as foo\nfrom new.pkg import bar\nx = foo()\n"
        )

    def test_changed_import_root_changes_binding(self) -> None:
        result = SemanticImportTransformer.transform(
            "a.py", "import pkg.bad", 1, "pkg.bad", "other.good"
        )
        assert result.bound_name_changed is True

    def test_unaliased_import_module_rewrites_references_and_marks_potential_behavioral_change(self):
        """Unaliased import 'import app.legacy.crypto' keeps the root binding but needs new references."""
        source = (
            "import app.legacy.crypto\n\n"
            "def run():\n"
            "    key = app.legacy.crypto.generate_key()\n"
            "    return app.legacy.crypto.encrypt('secret', key)\n"
        )
        result = SemanticImportTransformer.transform(
            file_path="test.py",
            source=source,
            target_line=1,
            old_module="app.legacy.crypto",
            new_module="app.security.vault",
            rewrite_references=True,
        )
        assert result.fixability == FixabilityStatus.AUTOMATIC
        assert result.safety == SafetyClassification.POTENTIAL_BEHAVIORAL_CHANGE
        assert result.bound_name_changed is False  # Both imports bind app.
        assert result.references_rewritten == 2
        assert "import app.security.vault" in result.modified_source
        assert "app.legacy.crypto" not in result.modified_source
        assert "app.security.vault.generate_key()" in result.modified_source
        assert "app.security.vault.encrypt('secret', key)" in result.modified_source

    def test_aliased_import_module_preserves_binding_and_marks_safe(self):
        """Aliased import 'import app.legacy.crypto as crypto' preserves bound name 'crypto'; 100% SAFE."""
        source = (
            "import app.legacy.crypto as crypto\n\n"
            "def run():\n"
            "    return crypto.encrypt('secret')\n"
        )
        result = SemanticImportTransformer.transform(
            file_path="test.py",
            source=source,
            target_line=1,
            old_module="app.legacy.crypto",
            new_module="app.security.vault",
        )
        assert result.fixability == FixabilityStatus.AUTOMATIC
        assert result.safety == SafetyClassification.SAFE
        assert result.bound_name_changed is False
        assert result.references_rewritten == 0
        assert "import app.security.vault as crypto" in result.modified_source
        assert "crypto.encrypt('secret')" in result.modified_source

    def test_from_import_symbol_preserves_binding_and_marks_safe(self):
        """'from app.legacy.crypto import encrypt' preserves bound name 'encrypt'; 100% SAFE."""
        source = (
            "from app.legacy.crypto import encrypt\n\n"
            "def run():\n"
            "    return encrypt('secret')\n"
        )
        result = SemanticImportTransformer.transform(
            file_path="test.py",
            source=source,
            target_line=1,
            old_module="app.legacy.crypto",
            new_module="app.security.vault",
            symbol="encrypt",
        )
        assert result.fixability == FixabilityStatus.AUTOMATIC
        assert result.safety == SafetyClassification.SAFE
        assert result.bound_name_changed is False
        assert result.references_rewritten == 0
        assert "from app.security.vault import encrypt" in result.modified_source
        assert "encrypt('secret')" in result.modified_source

    def test_from_import_symbol_aliased_preserves_binding_and_marks_safe(self):
        """'from app.legacy.crypto import encrypt as sec_enc' preserves bound name 'sec_enc'; 100% SAFE."""
        source = (
            "from app.legacy.crypto import encrypt as sec_enc\n\n"
            "def run():\n"
            "    return sec_enc('secret')\n"
        )
        result = SemanticImportTransformer.transform(
            file_path="test.py",
            source=source,
            target_line=1,
            old_module="app.legacy.crypto",
            new_module="app.security.vault",
            symbol="encrypt",
        )
        assert result.fixability == FixabilityStatus.AUTOMATIC
        assert result.safety == SafetyClassification.SAFE
        assert result.bound_name_changed is False
        assert "from app.security.vault import encrypt as sec_enc" in result.modified_source
        assert "sec_enc('secret')" in result.modified_source

    def test_multi_symbol_import_splitting(self):
        """'from app.legacy import crypto, other_util' splits: other_util stays, crypto redirected."""
        source = (
            "from app.legacy import crypto, other_util\n\n"
            "def run():\n"
            "    return other_util.help(crypto.encrypt())\n"
        )
        result = SemanticImportTransformer.transform(
            file_path="test.py",
            source=source,
            target_line=1,
            old_module="app.legacy.crypto",
            new_module="app.security.vault",
            symbol="crypto",
        )
        assert result.fixability == FixabilityStatus.AUTOMATIC
        assert result.safety == SafetyClassification.SAFE
        assert "from app.legacy import other_util" in result.modified_source
        assert "import app.security.vault as crypto" in result.modified_source
        assert "other_util.help" in result.modified_source

    def test_multi_module_import_splitting(self):
        """'import app.legacy.crypto, sys' splits: sys remains, crypto redirected."""
        source = (
            "import app.legacy.crypto, sys\n\n"
            "def run():\n"
            "    return sys.version\n"
        )
        result = SemanticImportTransformer.transform(
            file_path="test.py",
            source=source,
            target_line=1,
            old_module="app.legacy.crypto",
            new_module="app.security.vault",
        )
        assert result.fixability == FixabilityStatus.AUTOMATIC
        assert "import sys" in result.modified_source
        assert "import app.security.vault" in result.modified_source

    def test_exact_line_targeting_only_modifies_targeted_line(self):
        """When multiple imports of same module exist on lines 1 & 5, targeting line 5 leaves line 1 untouched."""
        source = (
            "import app.legacy.crypto as crypto1\n"
            "x = 10\n"
            "y = 20\n"
            "z = 30\n"
            "import app.legacy.crypto as crypto2\n"
        )
        result = SemanticImportTransformer.transform(
            file_path="test.py",
            source=source,
            target_line=5,
            old_module="app.legacy.crypto",
            new_module="app.security.vault",
        )
        lines = result.modified_source.splitlines()
        # Line 1 unchanged
        assert lines[0] == "import app.legacy.crypto as crypto1"
        # Line 5 transformed
        assert lines[4] == "import app.security.vault as crypto2"
        # Surgical edit only covers line 5
        assert len(result.edits) == 1
        assert result.edits[0].start_line == 5
        assert result.edits[0].end_line == 5

    def test_relative_import_transformation(self):
        """Relative import 'from .legacy import crypto' redirected to relative 'from .security import vault as crypto'."""
        source = "from .legacy import crypto\n"
        result = SemanticImportTransformer.transform(
            file_path="test.py",
            source=source,
            target_line=1,
            old_module=".legacy.crypto",
            new_module=".security.vault",
            symbol="crypto",
        )
        assert result.fixability == FixabilityStatus.AUTOMATIC
        assert "from .security import vault as crypto" in result.modified_source

    def test_wildcard_import_detection_marks_requires_attention(self):
        """Presence of 'from foo import *' makes symbol resolution ambiguous; classified REQUIRES_ATTENTION."""
        source = (
            "from app.legacy.crypto import encrypt\n"
            "from math import *\n\n"
            "def run():\n"
            "    return encrypt('secret')\n"
        )
        result = SemanticImportTransformer.transform(
            file_path="test.py",
            source=source,
            target_line=1,
            old_module="app.legacy.crypto",
            new_module="app.security.vault",
            symbol="encrypt",
        )
        assert result.fixability == FixabilityStatus.AUTOMATIC
        assert result.safety == SafetyClassification.REQUIRES_ATTENTION
        assert any("wildcard" in w.lower() for w in result.warnings)

    def test_dynamic_reflection_marks_requires_attention(self):
        """Presence of getattr/eval makes static binding incomplete; classified REQUIRES_ATTENTION."""
        source = (
            "import app.legacy.crypto as crypto\n\n"
            "def run():\n"
            "    fn = getattr(crypto, 'dynamic_call')\n"
            "    return fn()\n"
        )
        result = SemanticImportTransformer.transform(
            file_path="test.py",
            source=source,
            target_line=1,
            old_module="app.legacy.crypto",
            new_module="app.security.vault",
        )
        assert result.fixability == FixabilityStatus.AUTOMATIC
        assert result.safety == SafetyClassification.REQUIRES_ATTENTION
        assert any("dynamic reflection" in w.lower() for w in result.warnings)

    def test_comment_and_indentation_preservation(self):
        """Preserves leading indentation and inline trailing comments."""
        source = (
            "def setup():\n"
            "    import app.legacy.crypto as crypto  # security audit: replace in v2\n"
            "    def f(): pass\n"
        )
        result = SemanticImportTransformer.transform(
            file_path="test.py",
            source=source,
            target_line=2,
            old_module="app.legacy.crypto",
            new_module="app.security.vault",
        )
        assert "    import app.security.vault as crypto  # security audit: replace in v2" in result.modified_source

    def test_semicolon_line_preserves_leading_and_trailing_statements(self):
        source = "x = 1; from app.legacy import foo, bar; y = 2\n"
        result = SemanticImportTransformer.transform(
            "a.py", source, 1, "app.legacy", "app.public", symbol="foo"
        )
        assert result.fixability == FixabilityStatus.AUTOMATIC
        assert result.modified_source == (
            "x = 1; from app.legacy import bar; from app.public import foo; y = 2\n"
        )
        assert result.modified_source.count("x = 1") == 1
        assert result.modified_source.count("y = 2") == 1
        ast.parse(result.modified_source)

    def test_semicolon_line_single_alias_redirect_preserves_neighbors(self):
        source = "x = 1; from app.legacy import foo; y = 2\n"
        result = SemanticImportTransformer.transform(
            "a.py", source, 1, "app.legacy", "app.public", symbol="foo"
        )
        assert result.modified_source == (
            "x = 1; from app.public import foo; y = 2\n"
        )
        ast.parse(result.modified_source)

    def test_indented_semicolon_line_preserves_prefix_and_suffix(self):
        source = "def f():\n    x = 1; import app.legacy as old; y = 2\n"
        result = SemanticImportTransformer.transform(
            "a.py", source, 2, "app.legacy", "app.public"
        )
        assert result.modified_source == (
            "def f():\n    x = 1; import app.public as old; y = 2\n"
        )
        ast.parse(result.modified_source)

    def test_inline_suite_split_stays_in_same_suite(self):
        source = "if True: from app.legacy import foo, bar\n"
        result = SemanticImportTransformer.transform(
            "a.py", source, 1, "app.legacy", "app.public", symbol="foo"
        )
        assert result.modified_source == (
            "if True: from app.legacy import bar; from app.public import foo\n"
        )
        ast.parse(result.modified_source)

    def test_semicolon_line_preserves_trailing_comment(self):
        source = "x = 1; from app.legacy import foo, bar  # note\n"
        result = SemanticImportTransformer.transform(
            "a.py", source, 1, "app.legacy", "app.public", symbol="foo"
        )
        assert result.modified_source == (
            "x = 1; from app.legacy import bar; from app.public import foo  # note\n"
        )

    def test_comment_insertion_on_shared_line_is_blocked(self):
        source = "x = 1; from app.legacy import foo; y = 2\n"
        result = SemanticImportTransformer.transform(
            "a.py", source, 1, "app.legacy", "app.public", symbol="foo", comment="# note"
        )
        assert result.fixability == FixabilityStatus.BLOCKED
        assert result.modified_source == source

    def test_missing_replacement_module_blocks_fix(self, tmp_path: Path):
        """When replacement module does not exist on disk with strict_verify, returns BLOCKED."""
        source = "import app.legacy.crypto as crypto\n"
        result = SemanticImportTransformer.transform(
            file_path=tmp_path / "app.py",
            source=source,
            target_line=1,
            old_module="app.legacy.crypto",
            new_module="app.nonexistent.fake_module",
            project_root=tmp_path,
            strict_verify=True,
        )
        assert result.fixability == FixabilityStatus.BLOCKED
        assert "does not exist on disk" in result.explanation

    def test_missing_replacement_symbol_in_existing_module_blocks_fix(self, tmp_path: Path):
        """When replacement module exists on disk but requested symbol is absent, returns BLOCKED."""
        # Create destination module without 'missing_encrypt'
        vault_file = tmp_path / "vault.py"
        vault_file.write_text("def other_function(): pass\n", encoding="utf-8")

        source = "from app.legacy.crypto import missing_encrypt\n"
        result = SemanticImportTransformer.transform(
            file_path=tmp_path / "app.py",
            source=source,
            target_line=1,
            old_module="app.legacy.crypto",
            new_module="vault",
            symbol="missing_encrypt",
            project_root=tmp_path,
            strict_verify=True,
        )
        assert result.fixability == FixabilityStatus.BLOCKED
        assert "Symbol 'missing_encrypt' not found" in result.explanation

    def test_unaliased_import_zero_references_marks_potential_behavioral_change(self):
        """Unaliased import with 0 downstream references may have module side effects; POTENTIAL_BEHAVIORAL_CHANGE."""
        source = (
            "import app.legacy.crypto\n\n"
            "def run():\n"
            "    return 42\n"
        )
        result = SemanticImportTransformer.transform(
            file_path="test.py",
            source=source,
            target_line=1,
            old_module="app.legacy.crypto",
            new_module="app.security.vault",
        )
        assert result.fixability == FixabilityStatus.AUTOMATIC
        assert result.safety == SafetyClassification.POTENTIAL_BEHAVIORAL_CHANGE
        assert result.references_rewritten == 0
        assert "0 downstream references found" in result.explanation

    def test_invalid_or_missing_line_coordinates_blocks_fix(self):
        """Invalid line number (None or 0) refuses automatic fix with clear reason."""
        source = "import app.legacy.crypto\n"
        result = SemanticImportTransformer.transform(
            file_path="test.py",
            source=source,
            target_line=None,
            old_module="app.legacy.crypto",
            new_module="app.security.vault",
        )
        assert result.fixability == FixabilityStatus.BLOCKED
        assert "missing or invalid" in result.explanation

    def test_mismatched_target_module_at_line_blocks_fix(self):
        """When line contains an import but not the target module, refuses automatic fix."""
        source = (
            "import os\n"
            "import sys\n"
        )
        result = SemanticImportTransformer.transform(
            file_path="test.py",
            source=source,
            target_line=1,
            old_module="app.legacy.crypto",
            new_module="app.security.vault",
        )
        assert result.fixability == FixabilityStatus.BLOCKED
        assert "does not match target module" in result.explanation


class TestCustomRemediationMultiFindingAndTransactions:
    """Tests covering multi-finding coordination, deduplication, conflict detection, and rollbacks."""

    def test_multiple_findings_in_same_file_produce_non_conflicting_edits(self, tmp_path: Path):
        """Two separate findings on lines 1 & 4 in the same file generate surgical non-overlapping FileEdits."""
        src_file = tmp_path / "app.py"
        src_file.write_text(
            "import app.legacy.crypto as crypto\n"
            "def helper():\n"
            "    pass\n"
            "from app.legacy.crypto import decrypt\n",
            encoding="utf-8",
        )

        class MultiTargetRule(CustomRemediationRule):
            rule_id = "multi_target_rule"
            name = "Multi-Target Rule"

            def can_remediate(self, finding, context=None):
                return True

            def evaluate(self, finding, context=None):
                return self.rewrite_import_at_finding(
                    finding=finding,
                    old_module="app.legacy.crypto",
                    new_module="app.security.vault",
                    context=context,
                )

        f1 = Finding(
            id="f1",
            rule_name="NoLegacyCrypto",
            contract_type="custom",
            severity=Severity.ERROR,
            message="Violation 1",
            location=SourceLocation(file_path=Path("app.py"), line=1, column=1),
            import_chain=("app", "app.legacy.crypto"),
        )
        f2 = Finding(
            id="f2",
            rule_name="NoLegacyCrypto",
            contract_type="custom",
            severity=Severity.ERROR,
            message="Violation 2",
            location=SourceLocation(file_path=Path("app.py"), line=4, column=1),
            import_chain=("app", "app.legacy.crypto"),
        )

        registry = RemediationRuleRegistry()
        rule = MultiTargetRule()
        registry.register(rule)

        service = RemediationService(registry=registry, project_root=tmp_path)
        mock_project = MagicMock()
        mock_project.root = tmp_path
        mock_project.project_root = tmp_path
        mock_project.check.return_value = ([], [], MagicMock(passed=True))

        plan = service.create_plan(findings=[f1, f2], project=mock_project)

        # Neither proposal should be blocked due to conflict
        assert len(plan.proposals) == 2
        assert plan.proposals[0].fixability == FixabilityStatus.AUTOMATIC
        assert plan.proposals[1].fixability == FixabilityStatus.AUTOMATIC
        assert not plan.has_conflicts

        # Apply plan
        record, verif = service.apply_plan(plan, mock_project)
        assert len(record.applied_proposals) == 2

        updated = src_file.read_text(encoding="utf-8")
        assert "import app.security.vault as crypto" in updated
        assert "from app.security.vault import decrypt" in updated
        assert "app.legacy.crypto" not in updated

        # Rollback
        service.rollback(record.tx_id, mock_project)
        assert src_file.read_text(encoding="utf-8") == (
            "import app.legacy.crypto as crypto\n"
            "def helper():\n"
            "    pass\n"
            "from app.legacy.crypto import decrypt\n"
        )

    def test_service_deduplicates_identical_proposals(self, tmp_path: Path):
        """Two identical findings targeting the same import are deduplicated to prevent false conflicts."""
        src_file = tmp_path / "app.py"
        src_file.write_text("import app.legacy.crypto as crypto\n", encoding="utf-8")

        class SimpleRule(CustomRemediationRule):
            rule_id = "simple_rule"
            name = "Simple Rule"

            def can_remediate(self, finding, context=None):
                return True

            def evaluate(self, finding, context=None):
                return self.rewrite_import_at_finding(
                    finding=finding,
                    old_module="app.legacy.crypto",
                    new_module="app.security.vault",
                    context=context,
                )

        f1 = Finding(
            id="f1",
            rule_name="ContractA",
            contract_type="custom",
            severity=Severity.ERROR,
            message="Violation A",
            location=SourceLocation(file_path=Path("app.py"), line=1, column=1),
            import_chain=("app", "app.legacy.crypto"),
        )
        f2 = Finding(
            id="f1",
            rule_name="ContractA",
            contract_type="custom",
            severity=Severity.ERROR,
            message="Violation A",
            location=SourceLocation(file_path=Path("app.py"), line=1, column=1),
            import_chain=("app", "app.legacy.crypto"),
        )

        registry = RemediationRuleRegistry()
        registry.register(SimpleRule())
        service = RemediationService(registry=registry, project_root=tmp_path)
        mock_project = MagicMock()
        mock_project.root = tmp_path
        mock_project.project_root = tmp_path

        plan = service.create_plan(findings=[f1, f2], project=mock_project)

        # Plan deduplicates to 1 proposal instead of generating line overlap conflict
        assert len(plan.proposals) == 1
        assert not plan.has_conflicts

    def test_preview_never_mutates_source_files(self, tmp_path: Path):
        """Evaluating and generating preview diffs never modifies source files on disk."""
        src_file = tmp_path / "app.py"
        original_text = "import app.legacy.crypto as crypto\n\ndef run(): pass\n"
        src_file.write_text(original_text, encoding="utf-8")
        hash_before = hashlib.sha256(src_file.read_bytes()).hexdigest()

        class SimpleRule(CustomRemediationRule):
            rule_id = "preview_rule"
            name = "Preview Rule"

            def can_remediate(self, finding, context=None):
                return True

            def evaluate(self, finding, context=None):
                return self.rewrite_import_at_finding(
                    finding=finding,
                    old_module="app.legacy.crypto",
                    new_module="app.security.vault",
                    context=context,
                )

        f1 = Finding(
            id="f1",
            rule_name="ContractA",
            contract_type="custom",
            severity=Severity.ERROR,
            message="Violation A",
            location=SourceLocation(file_path=Path("app.py"), line=1, column=1),
            import_chain=("app", "app.legacy.crypto"),
        )

        registry = RemediationRuleRegistry()
        registry.register(SimpleRule())
        service = RemediationService(registry=registry, project_root=tmp_path)
        mock_project = MagicMock()
        mock_project.root = tmp_path
        mock_project.project_root = tmp_path
        mock_project.check.return_value = ([], [], MagicMock(passed=True))

        plan = service.create_plan(findings=[f1], project=mock_project)
        assert len(plan.eligible_proposals) == 1
        assert plan.eligible_proposals[0].diff is not None

        # Verify source file is 100% byte-for-byte identical
        hash_after = hashlib.sha256(src_file.read_bytes()).hexdigest()
        assert hash_after == hash_before
        assert src_file.read_text(encoding="utf-8") == original_text

    def test_fix_all_safety_gate_separates_safe_and_behavioral_change_proposals(self, tmp_path: Path):
        """Fix All safety properties accurately partition proposals by risk classification."""
        src_file = tmp_path / "app.py"
        src_file.write_text(
            "import app.legacy.crypto as crypto\n"
            "import app.legacy.raw\n",
            encoding="utf-8",
        )

        class MixedSafetyRule(CustomRemediationRule):
            rule_id = "mixed_safety_rule"
            name = "Mixed Safety Rule"

            def can_remediate(self, finding, context=None):
                return True

            def evaluate(self, finding, context=None):
                target = finding.import_chain[-1]
                return self.rewrite_import_at_finding(
                    finding=finding,
                    old_module=target,
                    new_module="app.security.vault",
                    context=context,
                )

        f_safe = Finding(
            id="f_safe",
            rule_name="ContractSafe",
            contract_type="custom",
            severity=Severity.ERROR,
            message="Aliased",
            location=SourceLocation(file_path=Path("app.py"), line=1, column=1),
            import_chain=("app", "app.legacy.crypto"),
        )
        f_behavior = Finding(
            id="f_behavior",
            rule_name="ContractBehavior",
            contract_type="custom",
            severity=Severity.ERROR,
            message="Unaliased",
            location=SourceLocation(file_path=Path("app.py"), line=2, column=1),
            import_chain=("app", "app.legacy.raw"),
        )

        registry = RemediationRuleRegistry()
        registry.register(MixedSafetyRule())
        service = RemediationService(registry=registry, project_root=tmp_path)
        mock_project = MagicMock()
        mock_project.root = tmp_path
        mock_project.project_root = tmp_path

        plan = service.create_plan(findings=[f_safe, f_behavior], project=mock_project)
        assert len(plan.eligible_proposals) == 2
        assert len(plan.safe_eligible_proposals) == 1
        assert plan.safe_eligible_proposals[0].safety == SafetyClassification.SAFE
        assert plan.safe_eligible_proposals[0].finding_id == "f_safe"

        assert len(plan.review_required_proposals) == 1
        assert plan.review_required_proposals[0].safety == SafetyClassification.POTENTIAL_BEHAVIORAL_CHANGE
        assert plan.review_required_proposals[0].finding_id == "f_behavior"

    def test_stale_source_hash_rejection_blocks_execution(self, tmp_path: Path):
        """Modifying file on disk between plan evaluation and application triggers stale preview rejection."""
        from buttress.remediation.transaction import RemediationTransactionError

        src_file = tmp_path / "app.py"
        src_file.write_text("import app.legacy.crypto as crypto\n", encoding="utf-8")

        class SimpleRule(CustomRemediationRule):
            rule_id = "simple_rule"
            name = "Simple Rule"

            def can_remediate(self, finding, context=None):
                return True

            def evaluate(self, finding, context=None):
                return self.rewrite_import_at_finding(
                    finding=finding,
                    old_module="app.legacy.crypto",
                    new_module="app.security.vault",
                    context=context,
                )

        f1 = Finding(
            id="f1",
            rule_name="ContractA",
            contract_type="custom",
            severity=Severity.ERROR,
            message="Violation A",
            location=SourceLocation(file_path=Path("app.py"), line=1, column=1),
            import_chain=("app", "app.legacy.crypto"),
        )

        registry = RemediationRuleRegistry()
        registry.register(SimpleRule())
        service = RemediationService(registry=registry, project_root=tmp_path)
        mock_project = MagicMock()
        mock_project.root = tmp_path
        mock_project.project_root = tmp_path
        mock_project.check.return_value = ([], [], MagicMock(passed=True))

        plan = service.create_plan(findings=[f1], project=mock_project)

        # Mutate file concurrently on disk
        src_file.write_text("# CONCURRENT MODIFICATION\nimport app.legacy.crypto as crypto\n", encoding="utf-8")

        with pytest.raises(RemediationTransactionError, match="modified after preview generation"):
            service.apply_plan(plan, mock_project)


class TestSemanticImportUnicodeOffsets:
    """Regression tests for UTF-8 byte-to-character offset conversion (Issue #71)."""

    def test_find_attribute_chains_converts_utf8_byte_offsets_to_char_columns(self) -> None:
        source = 'label = "café 🚀"; x = app.legacy.crypto.encrypt(label)\n'
        tree = ast.parse(source)

        with pytest.raises(ValueError, match="requires 'source' or 'source_lines'"):
            SemanticImportTransformer.find_attribute_chains(tree, "app.legacy.crypto")

        spans = SemanticImportTransformer.find_attribute_chains(
            tree,
            "app.legacy.crypto",
            source=source,
        )
        expected_start = source.index("app.legacy.crypto")
        expected_end = expected_start + len("app.legacy.crypto")
        assert spans == [(1, expected_start, 1, expected_end)]

        s_line, s_col, e_line, e_col = spans[0]
        assert s_line == e_line == 1
        assert source.splitlines()[s_line - 1][s_col:e_col] == "app.legacy.crypto"

    def test_unaliased_import_rewrites_references_after_multibyte_utf8_prefix(self) -> None:
        source = (
            "import app.legacy.crypto\n\n"
            'label = "café 🚀"; result = app.legacy.crypto.encrypt(label)\n'
        )
        result = SemanticImportTransformer.transform(
            source=source,
            target_line=1,
            old_module="app.legacy.crypto",
            new_module="app.security.vault",
            file_path="service.py",
            strict_verify=False,
        )

        assert result.fixability == FixabilityStatus.AUTOMATIC
        assert result.bound_name_changed is False  # Both imports bind app.
        assert result.references_rewritten == 1
        assert "import app.security.vault\n" in result.modified_source
        assert 'label = "café 🚀"; result = app.security.vault.encrypt(label)\n' in result.modified_source
        assert "app.legacy.crypto" not in result.modified_source
        ast.parse(result.modified_source)

    def test_find_attribute_chains_multiple_non_ascii_sequences(self) -> None:
        source = 'msg = "naïve résumé 🚀🧪🔒 café"; out = app.legacy.crypto.seal(msg)\n'
        tree = ast.parse(source)
        spans = SemanticImportTransformer.find_attribute_chains(
            tree,
            "app.legacy.crypto",
            source=source,
        )
        expected_start = source.index("app.legacy.crypto")
        expected_end = expected_start + len("app.legacy.crypto")
        assert spans == [(1, expected_start, 1, expected_end)]
        assert source[spans[0][1] : spans[0][3]] == "app.legacy.crypto"

    def test_find_attribute_chains_multiline_span_with_unicode(self) -> None:
        source = (
            "import app.legacy.crypto\n"
            'a = "café"; res = (app\n'
            '    .legacy  # 🚀🧪\n'
            '    .crypto.encrypt(a))\n'
        )
        tree = ast.parse(source)
        lines = source.splitlines()
        spans = SemanticImportTransformer.find_attribute_chains(
            tree,
            "app.legacy.crypto",
            ignore_lines={1},
            source_lines=lines,
        )
        assert len(spans) == 1
        s_line, s_col, e_line, e_col = spans[0]
        assert s_line == 2
        assert e_line == 4
        assert s_col == lines[1].index("app")
        assert e_col == lines[3].index(".crypto") + len(".crypto")

        result = SemanticImportTransformer.transform(
            source=source,
            target_line=1,
            old_module="app.legacy.crypto",
            new_module="app.security.vault",
            file_path="service.py",
            strict_verify=False,
        )
        assert result.fixability == FixabilityStatus.AUTOMATIC
        assert result.references_rewritten == 1
        assert "app.security.vault.encrypt(a)" in result.modified_source
        assert "app.legacy.crypto" not in result.modified_source
        ast.parse(result.modified_source)

    def test_find_attribute_chains_single_identifier_with_unicode(self) -> None:
        source = 'prefix = "über 🚀"; val = crypto.hash_pw(prefix)\n'
        tree = ast.parse(source)
        spans = SemanticImportTransformer.find_attribute_chains(
            tree,
            "crypto",
            source=source,
        )
        expected_start = source.index("crypto")
        expected_end = expected_start + len("crypto")
        assert spans == [(1, expected_start, 1, expected_end)]
        assert source[spans[0][1] : spans[0][3]] == "crypto"


@pytest.mark.parametrize(
    ("symbol", "found"),
    [("TIMEOUT", True), ("EXPORTED", True), ("DECLARED_ONLY", False)],
)
def test_verify_replacement_annotated_assignments(
    tmp_path: Path, symbol: str, found: bool
) -> None:
    (tmp_path / "pub.py").write_text(
        'TIMEOUT: int = 30\n__all__: list[str] = ["EXPORTED"]\nDECLARED_ONLY: int\n',
        encoding="utf-8",
    )
    valid, error = SemanticImportTransformer.verify_replacement(
        tmp_path, "pub", symbol=symbol, strict_exists=True
    )
    assert valid is found
    assert (error is None) is found


class TestSemanticImportScopeAndSymbolSafety:
    """Regression tests for scope-aware reference discovery and ast.Import + symbol safety (#322)."""

    def test_parameter_shadowing_skips_attribute_chain_rewrite(self) -> None:
        source = (
            "import app.legacy.crypto\n\n"
            "def f(app):\n"
            "    return app.legacy.crypto.encrypt('hi')\n\n"
            "def g():\n"
            "    return app.legacy.crypto.encrypt('ok')\n"
        )
        result = SemanticImportTransformer.transform(
            file_path="a.py",
            source=source,
            target_line=1,
            old_module="app.legacy.crypto",
            new_module="app.public.crypto",
        )
        assert result.fixability == FixabilityStatus.AUTOMATIC
        assert result.references_rewritten == 1
        assert "def f(app):\n    return app.legacy.crypto.encrypt('hi')\n" in result.modified_source
        assert "def g():\n    return app.public.crypto.encrypt('ok')\n" in result.modified_source

    @pytest.mark.parametrize(
        "body",
        [
            "def f():\n    app = object()\n    return app.legacy.crypto.encrypt('hi')\n",
            "def f():\n    for app in [1]:\n        return app.legacy.crypto.encrypt('hi')\n",
            "def f():\n    with cm() as app:\n        return app.legacy.crypto.encrypt('hi')\n",
            "def f():\n    import other as app\n    return app.legacy.crypto.encrypt('hi')\n",
            "def f():\n    from pkg import app\n    return app.legacy.crypto.encrypt('hi')\n",
            "def outer(app):\n    def inner():\n        return app.legacy.crypto.encrypt('hi')\n    return inner\n",
            "fn = lambda app: app.legacy.crypto.encrypt('hi')\n",
            "vals = [app.legacy.crypto.encrypt('hi') for app in items]\n",
        ],
    )
    def test_various_local_shadowing_forms_not_rewritten(self, body: str) -> None:
        source = "import app.legacy.crypto\n" + body
        spans = SemanticImportTransformer.find_attribute_chains(
            ast.parse(source),
            "app.legacy.crypto",
            ignore_lines={1},
            source=source,
        )
        assert spans == []

    def test_default_argument_and_global_and_class_method_scoping(self) -> None:
        source = (
            "import app.legacy.crypto\n\n"
            "def f(x=app.legacy.crypto.default, app=None):\n"
            "    return app.legacy.crypto.encrypt(x)\n\n"
            "def outer(app):\n"
            "    def use_global():\n"
            "        global app\n"
            "        return app.legacy.crypto.encrypt('g')\n"
            "    return use_global\n\n"
            "class Service:\n"
            "    app = object()\n"
            "    cls_attr = app.legacy.crypto\n"
            "    def run(self):\n"
            "        return app.legacy.crypto.encrypt('m')\n"
        )
        result = SemanticImportTransformer.transform(
            file_path="a.py",
            source=source,
            target_line=1,
            old_module="app.legacy.crypto",
            new_module="app.public.crypto",
        )
        assert result.fixability == FixabilityStatus.AUTOMATIC
        # 3 unshadowed hits: default arg, global declaration in nested fn, class method body
        assert result.references_rewritten == 3
        assert "def f(x=app.public.crypto.default, app=None):" in result.modified_source
        assert "return app.legacy.crypto.encrypt(x)" in result.modified_source
        assert "return app.public.crypto.encrypt('g')" in result.modified_source
        assert "cls_attr = app.legacy.crypto" in result.modified_source
        assert "return app.public.crypto.encrypt('m')" in result.modified_source

    def test_ast_import_with_symbol_blocks_attribute_access_of_same_symbol(self) -> None:
        source = (
            "import app.legacy.crypto\n\n"
            "def f():\n"
            "    return app.legacy.crypto.encrypt('hi')\n"
        )
        result = SemanticImportTransformer.transform(
            file_path="a.py",
            source=source,
            target_line=1,
            old_module="app.legacy.crypto",
            new_module="app.public",
            symbol="encrypt",
        )
        assert result.fixability == FixabilityStatus.BLOCKED
        assert result.modified_source == source
        assert result.edits == []

    def test_ast_import_with_symbol_blocks_when_rewrite_references_false(self) -> None:
        source = (
            "import app.legacy.crypto\n\n"
            "def f():\n"
            "    return app.legacy.crypto.run()\n"
        )
        result = SemanticImportTransformer.transform(
            file_path="a.py",
            source=source,
            target_line=1,
            old_module="app.legacy.crypto",
            new_module="app.public",
            symbol="Helper",
            rewrite_references=False,
        )
        assert result.fixability == FixabilityStatus.BLOCKED
        assert result.modified_source == source

    def test_ast_import_with_symbol_blocks_dangling_root_references(self) -> None:
        source = (
            "import app.legacy.crypto\n\n"
            "def f():\n"
            "    a = app.legacy.crypto.run()\n"
            "    b = app.legacy.other()\n"
            "    return a, b\n"
        )
        result = SemanticImportTransformer.transform(
            file_path="a.py",
            source=source,
            target_line=1,
            old_module="app.legacy.crypto",
            new_module="app.public",
            symbol="Helper",
        )
        assert result.fixability == FixabilityStatus.BLOCKED
        assert result.modified_source == source

    def test_ast_import_with_symbol_allows_dangling_root_if_sibling_import_keeps_root(self) -> None:
        source = (
            "import app.legacy.crypto, app.other\n\n"
            "def f():\n"
            "    return app.legacy.crypto.run(), app.other.ok()\n"
        )
        result = SemanticImportTransformer.transform(
            file_path="a.py",
            source=source,
            target_line=1,
            old_module="app.legacy.crypto",
            new_module="app.public",
            symbol="Helper",
        )
        assert result.fixability == FixabilityStatus.AUTOMATIC
        assert "import app.other\nfrom app.public import Helper as crypto" in result.modified_source
        assert "crypto.run(), app.other.ok()" in result.modified_source

    def test_ast_import_with_symbol_blocks_capture_by_shadowed_new_binding(self) -> None:
        source = (
            "import pkg.bad\n\n"
            "def f(bad):\n"
            "    return pkg.bad.run()\n"
        )
        result = SemanticImportTransformer.transform(
            file_path="a.py",
            source=source,
            target_line=1,
            old_module="pkg.bad",
            new_module="pkg.public",
            symbol="Helper",
        )
        assert result.fixability == FixabilityStatus.BLOCKED
        assert result.modified_source == source

