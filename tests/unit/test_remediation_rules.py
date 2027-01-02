"""Unit tests for built-in architectural remediation rules."""

import ast
import sys
from pathlib import Path

import pytest

from buttress.domain.finding import Finding, Severity
from buttress.domain.module import SourceLocation
from buttress.remediation.models import FixabilityStatus
from buttress.remediation.rules.ast_utils import analyze_symbol_usage
from buttress.remediation.rules.builtin import (
    LazyImportWrapperRule,
    ModulePolicyDeprecationRule,
    RemoveStaleIgnoreCommentRule,
    RemoveUnusedForbiddenImportRule,
    ReplaceWithPublicFacadeRule,
    WrapTypeCheckingGuardRule,
)


@pytest.fixture
def mock_context(tmp_path: Path):
    class Ctx:
        project_root = tmp_path
    return Ctx()


def test_remove_unused_forbidden_import_rule_positive(tmp_path: Path, mock_context):
    file_p = tmp_path / "pkg" / "mod.py"
    file_p.parent.mkdir()
    file_p.write_text("import forbidden_dep\n\ndef run():\n    return 42\n", encoding="utf-8")

    loc = SourceLocation(file_path=Path("pkg/mod.py"), line=1, column=0)
    finding = Finding(
        id="f1",
        rule_name="forbidden_boundary",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Forbidden direct import: 'pkg.mod' imports 'forbidden_dep'.",
        location=loc,
        import_chain=("pkg.mod", "forbidden_dep"),
    )

    rule = RemoveUnusedForbiddenImportRule()
    assert rule.can_remediate(finding, mock_context)

    proposal = rule.evaluate(finding, mock_context)
    assert proposal.fixability == FixabilityStatus.AUTOMATIC
    assert proposal.diff is not None
    assert "-import forbidden_dep" in proposal.diff.unified_diff


@pytest.mark.parametrize("statement", ["import acme.shipping", "import acme.shipping as ship"])
def test_unused_import_explanation_names_full_module(tmp_path: Path, mock_context, statement: str):
    (tmp_path / "mod.py").write_text(f"{statement}\nx = 1\n", encoding="utf-8")
    finding = Finding(
        id="unused_shipping",
        rule_name="forbidden_boundary",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Forbidden direct import",
        location=SourceLocation(file_path=Path("mod.py"), line=1, column=0),
        import_chain=("mod", "acme.shipping"),
    )

    proposal = RemoveUnusedForbiddenImportRule().evaluate(finding, mock_context)

    assert proposal.fixability == FixabilityStatus.AUTOMATIC
    assert "Prohibited import 'acme.shipping'" in proposal.explanation


def test_remove_unused_forbidden_import_rule_negative_when_used(tmp_path: Path, mock_context):
    file_p = tmp_path / "pkg" / "mod.py"
    file_p.parent.mkdir()
    # Symbol is referenced at runtime in `forbidden_dep.do_something()`
    file_p.write_text("import forbidden_dep\n\ndef run():\n    return forbidden_dep.do_something()\n", encoding="utf-8")

    loc = SourceLocation(file_path=Path("pkg/mod.py"), line=1, column=0)
    finding = Finding(
        id="f1",
        rule_name="forbidden_boundary",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Forbidden direct import",
        location=loc,
        import_chain=("pkg.mod", "forbidden_dep"),
    )

    rule = RemoveUnusedForbiddenImportRule()
    assert not rule.can_remediate(finding, mock_context)

    proposal = rule.evaluate(finding, mock_context)
    assert proposal.fixability == FixabilityStatus.MANUAL
    assert "Cannot be automatically removed without breaking code references" in proposal.explanation


def test_wrap_type_checking_guard_rule_positive(tmp_path: Path, mock_context):
    file_p = tmp_path / "pkg" / "mod.py"
    file_p.parent.mkdir()
    # Used ONLY in type annotation
    file_p.write_text("from domain.models import HeavyUser\n\ndef get_name(user: HeavyUser) -> str:\n    return 'ok'\n", encoding="utf-8")

    loc = SourceLocation(file_path=Path("pkg/mod.py"), line=1, column=0)
    finding = Finding(
        id="f2",
        rule_name="layers_rule",
        contract_type="layers",
        severity=Severity.ERROR,
        message="Layer violation",
        location=loc,
        import_chain=("pkg.mod", "domain.models"),
    )

    rule = WrapTypeCheckingGuardRule()
    assert rule.can_remediate(finding, mock_context)

    proposal = rule.evaluate(finding, mock_context)
    assert proposal.fixability == FixabilityStatus.AUTOMATIC
    assert "if TYPE_CHECKING:" in proposal.diff.unified_diff


def test_replace_with_public_facade_rule(tmp_path: Path, mock_context):
    file_p = tmp_path / "pkg" / "mod.py"
    file_p.parent.mkdir()
    file_p.write_text("from mypkg._internal.crypto import encrypt\n\ndef run(x):\n    return encrypt(x)\n", encoding="utf-8")

    loc = SourceLocation(file_path=Path("pkg/mod.py"), line=1, column=0)
    finding = Finding(
        id="f3",
        rule_name="public_api",
        contract_type="public_interface",
        severity=Severity.ERROR,
        message="Private import: use 'mypkg.crypto' instead",
        guidance="Use 'mypkg.crypto' instead of private module.",
        location=loc,
        import_chain=("pkg.mod", "mypkg._internal.crypto"),
    )

    rule = ReplaceWithPublicFacadeRule()
    assert rule.can_remediate(finding, mock_context)

    proposal = rule.evaluate(finding, mock_context)
    assert proposal.fixability == FixabilityStatus.AUTOMATIC
    assert "from mypkg.crypto import encrypt" in proposal.diff.unified_diff


def test_module_policy_deprecation_rule(tmp_path: Path, mock_context):
    file_p = tmp_path / "pkg" / "mod.py"
    file_p.parent.mkdir()
    file_p.write_text("import legacy_api\n\ndef call():\n    return legacy_api.run()\n", encoding="utf-8")

    loc = SourceLocation(file_path=Path("pkg/mod.py"), line=1, column=0)
    finding = Finding(
        id="f4",
        rule_name="TachModulePolicies",
        contract_type="module_policy",
        severity=Severity.WARNING,
        message="Module 'legacy_api' is deprecated. Replace with 'modern_api'.",
        guidance="Migrate to 'modern_api'.",
        location=loc,
        import_chain=("pkg.mod", "legacy_api"),
    )

    rule = ModulePolicyDeprecationRule()
    assert rule.can_remediate(finding, mock_context)

    proposal = rule.evaluate(finding, mock_context)
    assert proposal.fixability == FixabilityStatus.AUTOMATIC
    assert "import modern_api" in proposal.diff.unified_diff


def test_remove_stale_ignore_comment_rule(tmp_path: Path, mock_context):
    file_p = tmp_path / "pkg" / "mod.py"
    file_p.parent.mkdir()
    file_p.write_text("import os  # buttress: ignore[forbidden]\n", encoding="utf-8")

    loc = SourceLocation(file_path=Path("pkg/mod.py"), line=1, column=0)
    finding = Finding(
        id="f5",
        rule_name="unmatched_ignore_warning",
        contract_type="forbidden",
        severity=Severity.WARNING,
        message="Unmatched ignore directive on line 1",
        location=loc,
    )

    rule = RemoveStaleIgnoreCommentRule()
    assert rule.can_remediate(finding, mock_context)

    proposal = rule.evaluate(finding, mock_context)
    assert proposal.fixability == FixabilityStatus.AUTOMATIC
    assert "# buttress: ignore" not in proposal.diff.modified_content


def test_lazy_import_wrapper_rule(tmp_path: Path, mock_context):
    file_p = tmp_path / "pkg" / "mod.py"
    file_p.parent.mkdir()
    file_p.write_text(
        "import sibling_mod\n\n"
        "def compute_result():\n"
        "    return sibling_mod.calculate()\n",
        encoding="utf-8",
    )

    loc = SourceLocation(file_path=Path("pkg/mod.py"), line=1, column=0)
    finding = Finding(
        id="f6",
        rule_name="acyclic_siblings",
        contract_type="acyclic_siblings",
        severity=Severity.ERROR,
        message="Circular sibling cycle detected",
        location=loc,
        import_chain=("pkg.mod", "sibling_mod"),
    )

    rule = LazyImportWrapperRule()
    assert rule.can_remediate(finding, mock_context)

    proposal = rule.evaluate(finding, mock_context)
    assert proposal.fixability == FixabilityStatus.AUTOMATIC
    assert "    import sibling_mod" in proposal.diff.modified_content


def test_remove_unused_forbidden_import_preserves_string_forward_references(tmp_path: Path, mock_context):
    file_p = tmp_path / "pkg" / "mod.py"
    file_p.parent.mkdir()
    file_p.write_text(
        "from models import User\n\n"
        "def get_user() -> 'User':\n"
        "    return None\n",
        encoding="utf-8",
    )

    loc = SourceLocation(file_path=Path("pkg/mod.py"), line=1, column=0)
    finding = Finding(
        id="f_user",
        rule_name="forbidden_boundary",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Forbidden direct import: 'pkg.mod' imports 'models.User'.",
        location=loc,
        import_chain=("pkg.mod", "models.User"),
    )

    rule = RemoveUnusedForbiddenImportRule()
    # Should NOT be classified as unused because 'User' is referenced in string forward annotation
    assert not rule.can_remediate(finding, mock_context)

    proposal = rule.evaluate(finding, mock_context)
    assert proposal.fixability == FixabilityStatus.MANUAL
    assert "in annotations" in proposal.explanation


def test_remove_unused_forbidden_import_preserves_dunder_all_exports(tmp_path: Path, mock_context):
    file_p = tmp_path / "pkg" / "mod.py"
    file_p.parent.mkdir()
    file_p.write_text(
        "from models import ExportedClass\n\n"
        "__all__ = ['ExportedClass']\n",
        encoding="utf-8",
    )

    loc = SourceLocation(file_path=Path("pkg/mod.py"), line=1, column=0)
    finding = Finding(
        id="f_export",
        rule_name="forbidden_boundary",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Forbidden direct import: 'pkg.mod' imports 'models.ExportedClass'.",
        location=loc,
        import_chain=("pkg.mod", "models.ExportedClass"),
    )

    rule = RemoveUnusedForbiddenImportRule()
    assert not rule.can_remediate(finding, mock_context)

    proposal = rule.evaluate(finding, mock_context)
    assert proposal.fixability == FixabilityStatus.MANUAL
    assert "at runtime" in proposal.explanation


def test_extract_imported_symbol_multi_symbol_matching():
    import ast

    from buttress.remediation.rules.ast_utils import extract_imported_symbol

    source = "from pkg.utils import good_sym, bad_sym\n"
    tree = ast.parse(source)
    node = tree.body[0]

    # Target module matching bad_sym
    sym = extract_imported_symbol(node, target_line=1, target_module="pkg.utils.bad_sym")
    assert sym == "bad_sym"

    # Message mentioning bad_sym
    sym_msg = extract_imported_symbol(
        node,
        target_line=1,
        message="Forbidden import: 'caller' imports 'bad_sym' from 'pkg.utils'",
    )
    assert sym_msg == "bad_sym"


def test_lazy_import_wrapper_rule_rejects_decorator_usage(tmp_path: Path, mock_context):
    file_p = tmp_path / "pkg" / "mod.py"
    file_p.parent.mkdir()
    file_p.write_text(
        "import sibling_mod\n\n"
        "@sibling_mod.logged\n"
        "def compute_result():\n"
        "    return 42\n",
        encoding="utf-8",
    )

    loc = SourceLocation(file_path=Path("pkg/mod.py"), line=1, column=0)
    finding = Finding(
        id="f_dec",
        rule_name="acyclic_siblings",
        contract_type="acyclic_siblings",
        severity=Severity.ERROR,
        message="Circular sibling cycle detected",
        location=loc,
        import_chain=("pkg.mod", "sibling_mod"),
    )

    rule = LazyImportWrapperRule()
    # Should NOT be remediated lazily because decorator executes at module import time
    assert not rule.can_remediate(finding, mock_context)

    proposal = rule.evaluate(finding, mock_context)
    assert proposal.fixability == FixabilityStatus.MANUAL
    assert "module-level" in proposal.explanation


def test_lazy_import_wrapper_rule_rejects_default_arg_usage(tmp_path: Path, mock_context):
    file_p = tmp_path / "pkg" / "mod.py"
    file_p.parent.mkdir()
    file_p.write_text(
        "import sibling_mod\n\n"
        "def compute_result(limit=sibling_mod.MAX_ITEMS):\n"
        "    return limit * 2\n",
        encoding="utf-8",
    )

    loc = SourceLocation(file_path=Path("pkg/mod.py"), line=1, column=0)
    finding = Finding(
        id="f_def",
        rule_name="acyclic_siblings",
        contract_type="acyclic_siblings",
        severity=Severity.ERROR,
        message="Circular sibling cycle detected",
        location=loc,
        import_chain=("pkg.mod", "sibling_mod"),
    )

    rule = LazyImportWrapperRule()
    assert not rule.can_remediate(finding, mock_context)

    proposal = rule.evaluate(finding, mock_context)
    assert proposal.fixability == FixabilityStatus.MANUAL


def test_ast_utils_detects_default_argument_references():
    tree = ast.parse("def create_item(default_cfg=ConfigService.DEFAULT):\n    pass\n")
    usage = analyze_symbol_usage(tree, "ConfigService")
    assert usage.total_references == 1
    assert usage.runtime_references == 1
    assert usage.annotation_references == 0


def test_ast_utils_detects_complex_all_exports():
    # Test BinOp concatenation in __all__
    t1 = ast.parse('__all__ = ["BaseClass"] + ["PublicFacade"]\n')
    u1 = analyze_symbol_usage(t1, "PublicFacade")
    assert u1.total_references == 1
    assert u1.runtime_references == 1

    # Test append method call on __all__
    t2 = ast.parse('__all__.append("ExportedItem")\n')
    u2 = analyze_symbol_usage(t2, "ExportedItem")
    assert u2.total_references == 1
    assert u2.runtime_references == 1

    # Test extend method call on __all__
    t3 = ast.parse('__all__.extend(["ServiceA", "ServiceB"])\n')
    u3 = analyze_symbol_usage(t3, "ServiceB")
    assert u3.total_references == 1
    assert u3.runtime_references == 1


def test_type_checking_guard_splits_multi_symbol_import(tmp_path: Path, mock_context):
    file_p = tmp_path / "pkg" / "mod.py"
    file_p.parent.mkdir()
    file_p.write_text(
        "from mypkg.models import HeavyModel, calculate_tax\n\n"
        "def process(item: HeavyModel) -> int:\n"
        "    return calculate_tax(item)\n",
        encoding="utf-8",
    )

    loc = SourceLocation(file_path=Path("pkg/mod.py"), line=1, column=0)
    finding = Finding(
        id="f_tc_multi",
        rule_name="forbidden_boundary",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Forbidden direct import of 'mypkg.models.HeavyModel'.",
        location=loc,
        import_chain=("pkg.mod", "mypkg.models"),
    )

    rule = WrapTypeCheckingGuardRule()
    assert rule.can_remediate(finding, mock_context)

    proposal = rule.evaluate(finding, mock_context)
    assert proposal.fixability == FixabilityStatus.AUTOMATIC
    assert proposal.diff is not None
    # calculate_tax must remain at the top level
    assert "from mypkg.models import calculate_tax" in proposal.diff.modified_content
    # HeavyModel must be wrapped inside if TYPE_CHECKING: and future annotations must be injected
    assert "from __future__ import annotations" in proposal.diff.modified_content
    assert "if TYPE_CHECKING:\n    from mypkg.models import HeavyModel" in proposal.diff.modified_content


def test_type_checking_guard_splits_multi_module_import(tmp_path: Path, mock_context):
    file_p = tmp_path / "pkg" / "mod.py"
    file_p.parent.mkdir()
    file_p.write_text(
        "import bad_models, os\n\n"
        "def process(item: bad_models.HeavyModel) -> str:\n"
        "    return os.getcwd()\n",
        encoding="utf-8",
    )

    loc = SourceLocation(file_path=Path("pkg/mod.py"), line=1, column=0)
    finding = Finding(
        id="f_tc_import_multi",
        rule_name="forbidden_boundary",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Forbidden import 'bad_models'",
        location=loc,
        import_chain=("pkg.mod", "bad_models"),
    )

    rule = WrapTypeCheckingGuardRule()
    assert rule.can_remediate(finding, mock_context)
    proposal = rule.evaluate(finding, mock_context)
    assert proposal.fixability == FixabilityStatus.AUTOMATIC
    assert proposal.diff is not None
    assert "from __future__ import annotations" in proposal.diff.modified_content
    assert "\nimport os\n" in proposal.diff.modified_content
    assert "if TYPE_CHECKING:\n    import bad_models" in proposal.diff.modified_content


def test_remove_unused_forbidden_import_splits_multi_module_import(tmp_path: Path, mock_context):
    file_p = tmp_path / "pkg" / "mod.py"
    file_p.parent.mkdir()
    file_p.write_text(
        "import bad_mod, os\n\n"
        "def cwd() -> str:\n"
        "    return os.getcwd()\n",
        encoding="utf-8",
    )

    loc = SourceLocation(file_path=Path("pkg/mod.py"), line=1, column=0)
    finding = Finding(
        id="f_rm_import_multi",
        rule_name="forbidden_boundary",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Forbidden import 'bad_mod'",
        location=loc,
        import_chain=("pkg.mod", "bad_mod"),
    )

    rule = RemoveUnusedForbiddenImportRule()
    assert rule.can_remediate(finding, mock_context)
    proposal = rule.evaluate(finding, mock_context)
    assert proposal.fixability == FixabilityStatus.AUTOMATIC
    assert proposal.diff is not None
    assert "import os" in proposal.diff.modified_content
    assert "bad_mod" not in proposal.diff.modified_content


def test_lazy_import_wrapper_multiline_def_and_custom_indentation(tmp_path: Path, mock_context):
    file_p = tmp_path / "pkg" / "mod.py"
    file_p.parent.mkdir()
    file_p.write_text(
        "import sibling_mod\n\n"
        "def compute(\n"
        "    first_arg: int,\n"
        "    second_arg: int,\n"
        ") -> int:\n"
        "  return first_arg + second_arg + sibling_mod.offset()\n",
        encoding="utf-8",
    )

    loc = SourceLocation(file_path=Path("pkg/mod.py"), line=1, column=0)
    finding = Finding(
        id="f_lazy_multiline",
        rule_name="acyclic_siblings",
        contract_type="acyclic_siblings",
        severity=Severity.ERROR,
        message="Circular sibling cycle on 'sibling_mod'",
        location=loc,
        import_chain=("pkg.mod", "sibling_mod"),
    )

    rule = LazyImportWrapperRule()
    assert rule.can_remediate(finding, mock_context)
    proposal = rule.evaluate(finding, mock_context)
    assert proposal.fixability == FixabilityStatus.AUTOMATIC
    assert proposal.diff is not None
    assert ") -> int:\n  import sibling_mod\n  return first_arg + second_arg" in proposal.diff.modified_content

    # Multi-line signature with an inline single-line body must stay MANUAL
    inline_p = tmp_path / "pkg" / "inline_mod.py"
    inline_p.write_text(
        "import sibling_mod\n\n"
        "def compute(\n"
        "    x: int,\n"
        "): return x + sibling_mod.offset()\n",
        encoding="utf-8",
    )
    inline_finding = Finding(
        id="f_lazy_inline",
        rule_name="acyclic_siblings",
        contract_type="acyclic_siblings",
        severity=Severity.ERROR,
        message="Circular sibling cycle on 'sibling_mod'",
        location=SourceLocation(file_path=Path("pkg/inline_mod.py"), line=1, column=0),
        import_chain=("pkg.inline_mod", "sibling_mod"),
    )
    inline_prop = rule.evaluate(inline_finding, mock_context)
    assert inline_prop.fixability == FixabilityStatus.MANUAL


def test_lazy_import_wrapper_splits_multi_symbol_import(tmp_path: Path, mock_context):
    file_p = tmp_path / "pkg" / "mod.py"
    file_p.parent.mkdir()
    file_p.write_text(
        "from sibling_mod import util_a, util_b\n\n"
        "def run_a():\n"
        "    return util_a()\n\n"
        "def run_b():\n"
        "    return util_b()\n",
        encoding="utf-8",
    )

    loc = SourceLocation(file_path=Path("pkg/mod.py"), line=1, column=0)
    finding = Finding(
        id="f_lazy_multi",
        rule_name="acyclic_siblings",
        contract_type="acyclic_siblings",
        severity=Severity.ERROR,
        message="Circular sibling cycle on 'util_a'",
        location=loc,
        import_chain=("pkg.mod", "sibling_mod"),
    )

    rule = LazyImportWrapperRule()
    assert rule.can_remediate(finding, mock_context)

    proposal = rule.evaluate(finding, mock_context)
    assert proposal.fixability == FixabilityStatus.AUTOMATIC
    assert proposal.diff is not None
    # util_b must remain at the top level
    assert "from sibling_mod import util_b" in proposal.diff.modified_content
    # util_a must be deferred into run_a
    assert "def run_a():\n    from sibling_mod import util_a\n    return util_a()" in proposal.diff.modified_content


def test_lazy_import_wrapper_targets_correct_dotted_alias_with_shared_root(
    tmp_path: Path, mock_context
):
    file_p = tmp_path / "pkg" / "mod.py"
    file_p.parent.mkdir()

    file_p.write_text(
        "import pkg.good, pkg.bad\n"
        "\n"
        "def run():\n"
        "    return pkg.bad.call()\n",
        encoding="utf-8",
    )

    finding = Finding(
        id="f_lazy_shared_root",
        rule_name="acyclic_siblings",
        contract_type="acyclic_siblings",
        severity=Severity.ERROR,
        message="Circular sibling cycle on 'pkg.bad'",
        location=SourceLocation(
            file_path=Path("pkg/mod.py"),
            line=1,
            column=0,
        ),
        import_chain=("pkg.mod", "pkg.bad"),
    )

    rule = LazyImportWrapperRule()

    assert rule.can_remediate(finding, mock_context)

    proposal = rule.evaluate(finding, mock_context)

    assert proposal.fixability == FixabilityStatus.AUTOMATIC
    assert proposal.diff is not None

    modified = proposal.diff.modified_content

    # pkg.good must remain at module level.
    assert "import pkg.good" in modified

    # pkg.bad must be deferred into run().
    assert (
        "def run():\n"
        "    import pkg.bad\n"
        "    return pkg.bad.call()"
    ) in modified

    # The original combined import must no longer exist.
    assert "import pkg.good, pkg.bad" not in modified


def test_shared_root_dotted_alias_rules_with_as_aliases_and_message_targeting(
    tmp_path: Path, mock_context
):
    # RemoveUnusedForbiddenImportRule on unused shared-root dotted imports
    rem_file = tmp_path / "pkg" / "rem_mod.py"
    rem_file.parent.mkdir(exist_ok=True)
    rem_file.write_text("import pkg.good, pkg.bad\nx = 1\n", encoding="utf-8")
    rem_finding = Finding(
        id="f_rem_shared_root",
        rule_name="forbidden",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Forbidden import 'pkg.bad'",
        location=SourceLocation(file_path=Path("pkg/rem_mod.py"), line=1, column=0),
        import_chain=("pkg.rem_mod", "pkg.bad"),
    )
    rem_rule = RemoveUnusedForbiddenImportRule()
    assert rem_rule.can_remediate(rem_finding, mock_context)
    rem_prop = rem_rule.evaluate(rem_finding, mock_context)
    assert rem_prop.fixability == FixabilityStatus.AUTOMATIC
    assert rem_prop.diff is not None
    assert rem_prop.diff.modified_content == "import pkg.good\nx = 1\n"
    assert "Prohibited import 'pkg.bad'" in rem_prop.explanation

    # WrapTypeCheckingGuardRule on annotation-only shared-root dotted import
    tc_file = tmp_path / "pkg" / "tc_mod.py"
    tc_file.write_text(
        "import pkg.good, pkg.bad\n\ndef f(x: 'pkg.bad.T') -> None:\n    pass\n",
        encoding="utf-8",
    )
    tc_finding = Finding(
        id="f_tc_shared_root",
        rule_name="forbidden",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Forbidden import 'pkg.bad'",
        location=SourceLocation(file_path=Path("pkg/tc_mod.py"), line=1, column=0),
        import_chain=("pkg.tc_mod", "pkg.bad"),
    )
    tc_rule = WrapTypeCheckingGuardRule()
    assert tc_rule.can_remediate(tc_finding, mock_context)
    tc_prop = tc_rule.evaluate(tc_finding, mock_context)
    assert tc_prop.fixability == FixabilityStatus.AUTOMATIC
    assert tc_prop.diff is not None
    assert "import pkg.good" in tc_prop.diff.modified_content
    assert "if TYPE_CHECKING:\n    import pkg.bad" in tc_prop.diff.modified_content
    assert "import pkg.bad" not in tc_prop.diff.modified_content.split("if TYPE_CHECKING:", 1)[0]

    # LazyImportWrapperRule with `as` aliases and with message-only targeting (no import_chain)
    lazy_file = tmp_path / "pkg" / "lazy_alias.py"
    lazy_file.write_text(
        "import pkg.good as g, pkg.bad as b\n\ndef run():\n    return b.call()\n",
        encoding="utf-8",
    )
    lazy_finding = Finding(
        id="f_lazy_as_shared_root",
        rule_name="acyclic_siblings",
        contract_type="acyclic_siblings",
        severity=Severity.ERROR,
        message="Circular sibling cycle on 'pkg.bad'",
        location=SourceLocation(file_path=Path("pkg/lazy_alias.py"), line=1, column=0),
        import_chain=("pkg.lazy_alias", "pkg.bad"),
    )
    lazy_rule = LazyImportWrapperRule()
    assert lazy_rule.can_remediate(lazy_finding, mock_context)
    lazy_prop = lazy_rule.evaluate(lazy_finding, mock_context)
    assert lazy_prop.fixability == FixabilityStatus.AUTOMATIC
    assert lazy_prop.diff is not None
    assert "import pkg.good as g" in lazy_prop.diff.modified_content
    assert "def run():\n    import pkg.bad as b\n    return b.call()" in lazy_prop.diff.modified_content

    lazy_msg_file = tmp_path / "pkg" / "lazy_msg.py"
    lazy_msg_file.write_text(
        "import pkg.good, pkg.bad\n\ndef run():\n    return pkg.bad.call()\n",
        encoding="utf-8",
    )
    lazy_msg_finding = Finding(
        id="f_lazy_msg_only",
        rule_name="acyclic_siblings",
        contract_type="acyclic_siblings",
        severity=Severity.ERROR,
        message="Circular sibling cycle on 'pkg.bad'",
        location=SourceLocation(file_path=Path("pkg/lazy_msg.py"), line=1, column=0),
    )
    assert lazy_rule.can_remediate(lazy_msg_finding, mock_context)
    lazy_msg_prop = lazy_rule.evaluate(lazy_msg_finding, mock_context)
    assert lazy_msg_prop.fixability == FixabilityStatus.AUTOMATIC
    assert lazy_msg_prop.diff is not None
    assert "import pkg.good" in lazy_msg_prop.diff.modified_content
    assert "def run():\n    import pkg.bad\n    return pkg.bad.call()" in lazy_msg_prop.diff.modified_content


def test_lazy_import_wrapper_supports_class_methods(tmp_path: Path, mock_context):
    file_p = tmp_path / "pkg" / "mod.py"
    file_p.parent.mkdir()
    file_p.write_text(
        "from sibling_mod import compute\n\n"
        "class Processor:\n"
        "    def execute(self):\n"
        "        return compute()\n",
        encoding="utf-8",
    )

    loc = SourceLocation(file_path=Path("pkg/mod.py"), line=1, column=0)
    finding = Finding(
        id="f_lazy_method",
        rule_name="acyclic_siblings",
        contract_type="acyclic_siblings",
        severity=Severity.ERROR,
        message="Circular sibling cycle on 'compute'",
        location=loc,
        import_chain=("pkg.mod", "sibling_mod"),
    )

    rule = LazyImportWrapperRule()
    assert rule.can_remediate(finding, mock_context)

    proposal = rule.evaluate(finding, mock_context)
    assert proposal.fixability == FixabilityStatus.AUTOMATIC
    assert proposal.diff is not None
    assert "        from sibling_mod import compute" in proposal.diff.modified_content


def test_resolve_import_target_semicolon_and_ambiguity_helpers() -> None:
    import ast

    from buttress.remediation.transformer import SourceCodeTransformer

    # Second on line
    tree1 = ast.parse("import os; import forbidden_mod\n")
    node1, sym1 = SourceCodeTransformer.resolve_import_target(
        tree1, 1, target_module="forbidden_mod"
    )
    assert isinstance(node1, ast.Import)
    assert sym1 == "forbidden_mod"

    # First on line among 3 imports
    tree2 = ast.parse("import forbidden_mod; import os; import sys\n")
    node2, sym2 = SourceCodeTransformer.resolve_import_target(
        tree2, 1, target_module="forbidden_mod"
    )
    assert isinstance(node2, ast.Import)
    assert node2.col_offset == 0
    assert sym2 == "forbidden_mod"

    # Aliased import
    tree3 = ast.parse("import os; import target_mod as tm\n")
    node3, sym3 = SourceCodeTransformer.resolve_import_target(
        tree3, 1, target_module="target_mod"
    )
    assert isinstance(node3, ast.Import)
    assert sym3 == "tm"

    # ImportFrom with alias
    tree4 = ast.parse("import os; from pkg import bad_sym as bs\n")
    node4, sym4 = SourceCodeTransformer.resolve_import_target(
        tree4, 1, target_module="pkg.bad_sym"
    )
    assert isinstance(node4, ast.ImportFrom)
    assert sym4 == "bs"

    # Submodule disambiguation on same line
    tree5 = ast.parse("import a.x; import a.y\n")
    node5, sym5 = SourceCodeTransformer.resolve_import_target(tree5, 1, target_module="a.y")
    assert isinstance(node5, ast.Import)
    assert node5.names[0].name == "a.y"
    assert sym5 == "a"

    # Ambiguous target fails closed
    tree6 = ast.parse("from pkg import a; from pkg import b\n")
    node6, sym6 = SourceCodeTransformer.resolve_import_target(
        tree6, 1, target_module="pkg", message="Forbidden import from pkg"
    )
    assert node6 is None
    assert sym6 is None

    # Unmatched target fails closed
    tree7 = ast.parse("import os; import sys\n")
    node7, sym7 = SourceCodeTransformer.resolve_import_target(
        tree7, 1, target_module="forbidden_mod", message="Forbidden import"
    )
    assert node7 is None
    assert sym7 is None


def test_resolve_import_target_import_from_package_precision(tmp_path: Path) -> None:
    import ast
    from types import SimpleNamespace

    from buttress.remediation.transformer import SourceCodeTransformer

    # Case 1: Wrong package, same symbol -> no matching target
    tree1 = ast.parse("import os; from unrelated_package import forbidden_mod\n")
    node1, sym1 = SourceCodeTransformer.resolve_import_target(
        tree1, 1, target_module="pkg.forbidden_mod"
    )
    assert node1 is None
    assert sym1 is None

    # Also verify affected rule fails closed (MANUAL, no edit) on Case 1
    p1 = tmp_path / "wrong_pkg.py"
    p1.write_text("import os; from unrelated_package import forbidden_mod\n", encoding="utf-8")
    f1 = Finding(
        id="f_wrong_pkg",
        rule_name="forbidden",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Forbidden dependency on pkg.forbidden_mod",
        location=SourceLocation(file_path=Path("wrong_pkg.py"), line=1, column=0),
        import_chain=("wrong_pkg", "pkg.forbidden_mod"),
    )
    ctx = SimpleNamespace(project_root=tmp_path)
    rem_rule = RemoveUnusedForbiddenImportRule()
    assert rem_rule.can_remediate(f1, ctx) is False
    prop1 = rem_rule.evaluate(f1, ctx)
    assert prop1.fixability == FixabilityStatus.MANUAL
    assert not prop1.edits

    # Case 2: Correct package, same symbol -> select the correct ImportFrom node
    tree2 = ast.parse("import os; from pkg import forbidden_mod\n")
    node2, sym2 = SourceCodeTransformer.resolve_import_target(
        tree2, 1, target_module="pkg.forbidden_mod"
    )
    assert isinstance(node2, ast.ImportFrom)
    assert node2.module == "pkg"
    assert sym2 == "forbidden_mod"

    # Case 3: Same symbol from two packages -> select only the pkg import
    tree3 = ast.parse("from pkg import forbidden_mod; from unrelated_package import forbidden_mod\n")
    node3, sym3 = SourceCodeTransformer.resolve_import_target(
        tree3, 1, target_module="pkg.forbidden_mod"
    )
    assert isinstance(node3, ast.ImportFrom)
    assert node3.module == "pkg"
    assert sym3 == "forbidden_mod"

    # Case 4: Aliased correct import -> select correct node and return local symbol fm
    tree4 = ast.parse("import os; from pkg import forbidden_mod as fm\n")
    node4, sym4 = SourceCodeTransformer.resolve_import_target(
        tree4, 1, target_module="pkg.forbidden_mod"
    )
    assert isinstance(node4, ast.ImportFrom)
    assert node4.module == "pkg"
    assert sym4 == "fm"

    # Genuinely ambiguous relative imports with same leaf fail closed
    tree5 = ast.parse("from . import forbidden_mod; from .. import forbidden_mod\n")
    node5, sym5 = SourceCodeTransformer.resolve_import_target(
        tree5, 1, target_module="pkg.forbidden_mod"
    )
    assert node5 is None
    assert sym5 is None


def test_resolve_import_target_single_import_from_package_precision(tmp_path: Path) -> None:
    import ast
    from types import SimpleNamespace

    from buttress.remediation.transformer import SourceCodeTransformer

    # 1. Single ImportFrom from wrong package targeting pkg.forbidden_mod -> fails safely
    tree_wrong = ast.parse("from unrelated_package import forbidden_mod\n")
    node_wrong, sym_wrong = SourceCodeTransformer.resolve_import_target(
        tree_wrong, 1, target_module="pkg.forbidden_mod"
    )
    assert node_wrong is None
    assert sym_wrong is None

    # All three affected rules must return MANUAL with no edits and agree in can_remediate()
    p_wrong = tmp_path / "single_wrong_pkg.py"
    p_wrong.write_text(
        "from unrelated_package import forbidden_mod\n\n"
        "def run(x: 'forbidden_mod.T'):\n"
        "    return forbidden_mod.val\n",
        encoding="utf-8",
    )
    f_wrong = Finding(
        id="f_single_wrong",
        rule_name="forbidden",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Forbidden import of pkg.forbidden_mod",
        location=SourceLocation(file_path=Path("single_wrong_pkg.py"), line=1, column=0),
        import_chain=("single_wrong_pkg", "pkg.forbidden_mod"),
    )
    ctx = SimpleNamespace(project_root=tmp_path)
    for rule in (
        RemoveUnusedForbiddenImportRule(),
        WrapTypeCheckingGuardRule(),
        LazyImportWrapperRule(),
    ):
        assert rule.can_remediate(f_wrong, ctx) is False
        proposal = rule.evaluate(f_wrong, ctx)
        assert proposal.fixability == FixabilityStatus.MANUAL
        assert not proposal.edits

    # 2. Single ImportFrom from matching package -> matches
    tree_ok = ast.parse("from pkg import forbidden_mod\n")
    node_ok, sym_ok = SourceCodeTransformer.resolve_import_target(
        tree_ok, 1, target_module="pkg.forbidden_mod"
    )
    assert isinstance(node_ok, ast.ImportFrom)
    assert node_ok.module == "pkg"
    assert sym_ok == "forbidden_mod"

    # 3. Single ImportFrom aliased from matching package -> returns fm
    tree_alias = ast.parse("from pkg import forbidden_mod as fm\n")
    node_alias, sym_alias = SourceCodeTransformer.resolve_import_target(
        tree_alias, 1, target_module="pkg.forbidden_mod"
    )
    assert isinstance(node_alias, ast.ImportFrom)
    assert node_alias.module == "pkg"
    assert sym_alias == "fm"

    # 4. Single ImportFrom without qualified package info & unqualified relative import continue working
    tree_unqualified = ast.parse("from custom_pkg import helper\n")
    node_unq, sym_unq = SourceCodeTransformer.resolve_import_target(tree_unqualified, 1)
    assert isinstance(node_unq, ast.ImportFrom)
    assert sym_unq == "helper"

    tree_rel_unqualified = ast.parse("from . import forbidden_mod as fm\n")
    node_rel_unq, sym_rel_unq = SourceCodeTransformer.resolve_import_target(
        tree_rel_unqualified, 1, target_module="forbidden_mod"
    )
    assert isinstance(node_rel_unq, ast.ImportFrom)
    assert sym_rel_unq == "fm"

    # 5. Relative ImportFrom that does not import the target's name fails safely
    tree_rel_qual = ast.parse("from . import other_mod\n")
    node_rel_qual, sym_rel_qual = SourceCodeTransformer.resolve_import_target(
        tree_rel_qual, 1, target_module="pkg.forbidden_mod"
    )
    assert node_rel_qual is None
    assert sym_rel_qual is None

    tree_rel_multi = ast.parse("import os; from . import other_mod\n")
    node_rel_multi, sym_rel_multi = SourceCodeTransformer.resolve_import_target(
        tree_rel_multi, 1, target_module="pkg.forbidden_mod"
    )
    assert node_rel_multi is None
    assert sym_rel_multi is None

    p_rel = tmp_path / "relative_unresolvable.py"
    p_rel.write_text(
        "from . import other_mod\n\n"
        "def run(x: 'other_mod.T'):\n"
        "    return other_mod.val\n",
        encoding="utf-8",
    )
    f_rel = Finding(
        id="f_rel_unresolvable",
        rule_name="forbidden",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Forbidden import of pkg.forbidden_mod",
        location=SourceLocation(file_path=Path("relative_unresolvable.py"), line=1, column=0),
        import_chain=("relative_unresolvable", "pkg.forbidden_mod"),
    )
    for rule in (
        RemoveUnusedForbiddenImportRule(),
        WrapTypeCheckingGuardRule(),
        LazyImportWrapperRule(),
    ):
        assert rule.can_remediate(f_rel, ctx) is False
        proposal = rule.evaluate(f_rel, ctx)
        assert proposal.fixability == FixabilityStatus.MANUAL
        assert not proposal.edits


def test_remove_unused_forbidden_import_semicolon_line_cases(tmp_path: Path) -> None:
    import ast
    from types import SimpleNamespace

    from buttress.remediation.transformer import SourceCodeTransformer

    ctx = SimpleNamespace(project_root=tmp_path)
    rule = RemoveUnusedForbiddenImportRule()

    # 1. Target second on line with runtime usage -> MANUAL, never deletes os
    p1 = tmp_path / "case_runtime.py"
    p1.write_text("import os; import forbidden_mod\nx = forbidden_mod.val\n", encoding="utf-8")
    f1 = Finding(
        id="f_rem_1",
        rule_name="forbidden",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Forbidden import of forbidden_mod",
        location=SourceLocation(file_path=Path("case_runtime.py"), line=1, column=0),
        import_chain=("case_runtime", "forbidden_mod"),
    )
    assert rule.can_remediate(f1, ctx) is False
    prop1 = rule.evaluate(f1, ctx)
    assert prop1.fixability == FixabilityStatus.MANUAL
    assert not prop1.edits
    assert "forbidden_mod" in prop1.explanation

    # 2. Target second on line and unused -> AUTOMATIC, removes only forbidden_mod
    p2 = tmp_path / "case_unused_second.py"
    src2 = "import os; import forbidden_mod\nprint(os.getcwd())\n"
    p2.write_text(src2, encoding="utf-8")
    f2 = Finding(
        id="f_rem_2",
        rule_name="forbidden",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Forbidden import of forbidden_mod",
        location=SourceLocation(file_path=Path("case_unused_second.py"), line=1, column=0),
        import_chain=("case_unused_second", "forbidden_mod"),
    )
    assert rule.can_remediate(f2, ctx) is True
    prop2 = rule.evaluate(f2, ctx)
    assert prop2.fixability == FixabilityStatus.AUTOMATIC
    res2 = SourceCodeTransformer.apply_edits(src2, prop2.edits)
    ast.parse(res2)
    assert res2 == "import os\nprint(os.getcwd())\n"

    # 3. Target first on line and unused -> AUTOMATIC, removes only forbidden_mod
    p3 = tmp_path / "case_unused_first.py"
    src3 = "import forbidden_mod; import os\nprint(os.getcwd())\n"
    p3.write_text(src3, encoding="utf-8")
    f3 = Finding(
        id="f_rem_3",
        rule_name="forbidden",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Forbidden import of forbidden_mod",
        location=SourceLocation(file_path=Path("case_unused_first.py"), line=1, column=0),
        import_chain=("case_unused_first", "forbidden_mod"),
    )
    assert rule.can_remediate(f3, ctx) is True
    prop3 = rule.evaluate(f3, ctx)
    assert prop3.fixability == FixabilityStatus.AUTOMATIC
    res3 = SourceCodeTransformer.apply_edits(src3, prop3.edits)
    ast.parse(res3)
    assert res3 == "import os\nprint(os.getcwd())\n"

    # 4. Aliased and ImportFrom on semicolon line -> preserves unrelated import
    p4 = tmp_path / "case_from_alias.py"
    src4 = "import os; from pkg import bad_sym as bs\nprint(os.getcwd())\n"
    p4.write_text(src4, encoding="utf-8")
    f4 = Finding(
        id="f_rem_4",
        rule_name="forbidden",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Forbidden import of pkg.bad_sym",
        location=SourceLocation(file_path=Path("case_from_alias.py"), line=1, column=0),
        import_chain=("case_from_alias", "pkg.bad_sym"),
    )
    assert rule.can_remediate(f4, ctx) is True
    prop4 = rule.evaluate(f4, ctx)
    assert prop4.fixability == FixabilityStatus.AUTOMATIC
    res4 = SourceCodeTransformer.apply_edits(src4, prop4.edits)
    ast.parse(res4)
    assert res4 == "import os\nprint(os.getcwd())\n"

    # 5. Ambiguous target on semicolon line -> MANUAL, no automatic edit
    p5 = tmp_path / "case_ambiguous.py"
    p5.write_text("from pkg import a; from pkg import b\n", encoding="utf-8")
    f5 = Finding(
        id="f_rem_5",
        rule_name="forbidden",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Forbidden import from pkg",
        location=SourceLocation(file_path=Path("case_ambiguous.py"), line=1, column=0),
        import_chain=("case_ambiguous", "pkg"),
    )
    assert rule.can_remediate(f5, ctx) is False
    prop5 = rule.evaluate(f5, ctx)
    assert prop5.fixability == FixabilityStatus.MANUAL
    assert not prop5.edits


def test_wrap_type_checking_guard_semicolon_line_cases(tmp_path: Path) -> None:
    import ast
    from types import SimpleNamespace

    from buttress.remediation.transformer import SourceCodeTransformer

    ctx = SimpleNamespace(project_root=tmp_path)
    rule = WrapTypeCheckingGuardRule()

    # 1. Target second on line, os used at runtime, target_mod annotation-only
    p1 = tmp_path / "tc_second.py"
    src1 = (
        "import os; import target_mod\n\n"
        "print(os.getcwd())\n"
        "def example(value: \"target_mod.T\"):\n"
        "    pass\n"
    )
    p1.write_text(src1, encoding="utf-8")
    f1 = Finding(
        id="f_tc_1",
        rule_name="forbidden",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Forbidden import of target_mod",
        location=SourceLocation(file_path=Path("tc_second.py"), line=1, column=0),
        import_chain=("tc_second", "target_mod"),
    )
    assert rule.can_remediate(f1, ctx) is True
    prop1 = rule.evaluate(f1, ctx)
    assert prop1.fixability == FixabilityStatus.AUTOMATIC
    res1 = SourceCodeTransformer.apply_edits(src1, prop1.edits)
    ast.parse(res1)
    assert "import os\n" in res1
    assert "if TYPE_CHECKING:\n    import target_mod\n" in res1

    # 2. Aliased import second on line
    p2 = tmp_path / "tc_alias.py"
    src2 = (
        "import os; import target_mod as tm\n\n"
        "print(os.getcwd())\n"
        "def example(value: \"tm.T\"):\n"
        "    pass\n"
    )
    p2.write_text(src2, encoding="utf-8")
    f2 = Finding(
        id="f_tc_2",
        rule_name="forbidden",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Forbidden import of target_mod",
        location=SourceLocation(file_path=Path("tc_alias.py"), line=1, column=0),
        import_chain=("tc_alias", "target_mod"),
    )
    assert rule.can_remediate(f2, ctx) is True
    prop2 = rule.evaluate(f2, ctx)
    assert prop2.fixability == FixabilityStatus.AUTOMATIC
    res2 = SourceCodeTransformer.apply_edits(src2, prop2.edits)
    ast.parse(res2)
    assert "import os\n" in res2
    assert "if TYPE_CHECKING:\n    import target_mod as tm\n" in res2

    # 3. ImportFrom first on line
    p3 = tmp_path / "tc_from_first.py"
    src3 = (
        "from pkg import TypeSym; import os\n\n"
        "print(os.getcwd())\n"
        "def example(value: \"TypeSym\"):\n"
        "    pass\n"
    )
    p3.write_text(src3, encoding="utf-8")
    f3 = Finding(
        id="f_tc_3",
        rule_name="forbidden",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Forbidden import of pkg.TypeSym",
        location=SourceLocation(file_path=Path("tc_from_first.py"), line=1, column=0),
        import_chain=("tc_from_first", "pkg.TypeSym"),
    )
    assert rule.can_remediate(f3, ctx) is True
    prop3 = rule.evaluate(f3, ctx)
    assert prop3.fixability == FixabilityStatus.AUTOMATIC
    res3 = SourceCodeTransformer.apply_edits(src3, prop3.edits)
    ast.parse(res3)
    assert "import os\n" in res3
    assert "if TYPE_CHECKING:\n    from pkg import TypeSym\n" in res3


def test_lazy_import_wrapper_semicolon_line_cases(tmp_path: Path) -> None:
    import ast
    from types import SimpleNamespace

    from buttress.remediation.transformer import SourceCodeTransformer

    ctx = SimpleNamespace(project_root=tmp_path)
    rule = LazyImportWrapperRule()

    # 1. Target second on line, used inside one function while os is used at module level
    p1 = tmp_path / "lazy_second.py"
    src1 = (
        "import os; import cycle_mod\n\n"
        "def example():\n"
        "    return cycle_mod.make()\n\n"
        "print(os.getcwd())\n"
    )
    p1.write_text(src1, encoding="utf-8")
    f1 = Finding(
        id="f_lazy_1",
        rule_name="acyclic_siblings",
        contract_type="acyclic_siblings",
        severity=Severity.ERROR,
        message="Circular dependency on cycle_mod",
        location=SourceLocation(file_path=Path("lazy_second.py"), line=1, column=0),
        import_chain=("lazy_second", "cycle_mod"),
    )
    assert rule.can_remediate(f1, ctx) is True
    prop1 = rule.evaluate(f1, ctx)
    assert prop1.fixability == FixabilityStatus.AUTOMATIC
    res1 = SourceCodeTransformer.apply_edits(src1, prop1.edits)
    ast.parse(res1)
    assert res1 == (
        "import os\n\n"
        "def example():\n"
        "    import cycle_mod\n"
        "    return cycle_mod.make()\n\n"
        "print(os.getcwd())\n"
    )

    # 2. Aliased import second on line
    p2 = tmp_path / "lazy_alias.py"
    src2 = (
        "import os; import cycle_mod as cm\n\n"
        "def example():\n"
        "    return cm.make()\n\n"
        "print(os.getcwd())\n"
    )
    p2.write_text(src2, encoding="utf-8")
    f2 = Finding(
        id="f_lazy_2",
        rule_name="acyclic_siblings",
        contract_type="acyclic_siblings",
        severity=Severity.ERROR,
        message="Circular dependency on cycle_mod",
        location=SourceLocation(file_path=Path("lazy_alias.py"), line=1, column=0),
        import_chain=("lazy_alias", "cycle_mod"),
    )
    assert rule.can_remediate(f2, ctx) is True
    prop2 = rule.evaluate(f2, ctx)
    assert prop2.fixability == FixabilityStatus.AUTOMATIC
    res2 = SourceCodeTransformer.apply_edits(src2, prop2.edits)
    ast.parse(res2)
    assert "import os\n" in res2
    assert "    import cycle_mod as cm\n" in res2

    # 3. ImportFrom first on line
    p3 = tmp_path / "lazy_from_first.py"
    src3 = (
        "from pkg import make_item; import os\n\n"
        "def example():\n"
        "    return make_item()\n\n"
        "print(os.getcwd())\n"
    )
    p3.write_text(src3, encoding="utf-8")
    f3 = Finding(
        id="f_lazy_3",
        rule_name="acyclic_siblings",
        contract_type="acyclic_siblings",
        severity=Severity.ERROR,
        message="Circular dependency on pkg.make_item",
        location=SourceLocation(file_path=Path("lazy_from_first.py"), line=1, column=0),
        import_chain=("lazy_from_first", "pkg.make_item"),
    )
    assert rule.can_remediate(f3, ctx) is True
    prop3 = rule.evaluate(f3, ctx)
    assert prop3.fixability == FixabilityStatus.AUTOMATIC
    res3 = SourceCodeTransformer.apply_edits(src3, prop3.edits)
    ast.parse(res3)
    assert "import os\n" in res3
    assert "    from pkg import make_item\n" in res3


def test_analyze_symbol_usage_counts_annassign_targets() -> None:
    attr_with_value = ast.parse("import forbidden_mod\nforbidden_mod.attr: int = 1\n")
    v_attr = analyze_symbol_usage(attr_with_value, "forbidden_mod")
    assert v_attr.total_references == 1
    assert v_attr.runtime_references == 1
    assert v_attr.annotation_references == 0

    attr_without_value = ast.parse("import forbidden_mod\nforbidden_mod.attr: int\n")
    v_attr_no_val = analyze_symbol_usage(attr_without_value, "forbidden_mod")
    assert v_attr_no_val.total_references == 1
    assert v_attr_no_val.runtime_references == 1
    assert v_attr_no_val.annotation_references == 0

    subscript_with_value = ast.parse("import forbidden_mod\nforbidden_mod[0]: int = 1\n")
    v_sub = analyze_symbol_usage(subscript_with_value, "forbidden_mod")
    assert v_sub.total_references == 1
    assert v_sub.runtime_references == 1
    assert v_sub.annotation_references == 0

    unrelated_name = ast.parse("import forbidden_mod\nother_var: int = 1\n")
    v_unrelated = analyze_symbol_usage(unrelated_name, "forbidden_mod")
    assert v_unrelated.total_references == 0
    assert v_unrelated.runtime_references == 0
    assert v_unrelated.annotation_references == 0

    plain_rebind = ast.parse("import forbidden_mod\nforbidden_mod: int = 1\n")
    v_rebind = analyze_symbol_usage(plain_rebind, "forbidden_mod")
    assert v_rebind.total_references == 0
    assert v_rebind.runtime_references == 0
    assert v_rebind.annotation_references == 0

    unrelated_with_string_ann = ast.parse(
        'import forbidden_mod\nother_var: "forbidden_mod.T" = 1\n'
    )
    v_str_ann = analyze_symbol_usage(unrelated_with_string_ann, "forbidden_mod")
    assert v_str_ann.total_references == 1
    assert v_str_ann.runtime_references == 0
    assert v_str_ann.annotation_references == 1

    value_ref = ast.parse("import forbidden_mod\nx: int = forbidden_mod.val\n")
    v_val = analyze_symbol_usage(value_ref, "forbidden_mod")
    assert v_val.total_references == 1
    assert v_val.runtime_references == 1
    assert v_val.annotation_references == 0

    ann_only = ast.parse("import forbidden_mod\nx: forbidden_mod.T\n")
    v_ann_only = analyze_symbol_usage(ann_only, "forbidden_mod")
    assert v_ann_only.total_references == 1
    assert v_ann_only.runtime_references == 0
    assert v_ann_only.annotation_references == 1


@pytest.mark.parametrize(
    "source",
    [
        "import forbidden_mod\nforbidden_mod.attr: int = 1\n",
        "import forbidden_mod\nforbidden_mod[0]: int = 1\n",
    ],
)
def test_remove_unused_forbidden_import_skips_annassign_target_usage(
    mock_context, source: str
) -> None:
    file_path = mock_context.project_root / "ann_target_mod.py"
    file_path.write_text(source, encoding="utf-8")

    finding = Finding(
        id="f_ann_target",
        rule_name="forbidden_import",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Forbidden import of forbidden_mod",
        location=SourceLocation(file_path=Path("ann_target_mod.py"), line=1, column=0),
        import_chain=("ann_target_mod", "forbidden_mod"),
    )

    rule = RemoveUnusedForbiddenImportRule()
    assert not rule.can_remediate(finding, mock_context)
    proposal = rule.evaluate(finding, mock_context)
    assert proposal.fixability == FixabilityStatus.MANUAL
    assert not proposal.edits


def test_remove_unused_forbidden_import_allows_plain_annassign_reassignment(
    mock_context,
) -> None:
    from buttress.remediation.transformer import SourceCodeTransformer

    source = "import forbidden_mod\nforbidden_mod: int = 1\n"
    file_path = mock_context.project_root / "ann_rebind_mod.py"
    file_path.write_text(source, encoding="utf-8")

    finding = Finding(
        id="f_ann_rebind",
        rule_name="forbidden_import",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Forbidden import of forbidden_mod",
        location=SourceLocation(file_path=Path("ann_rebind_mod.py"), line=1, column=0),
        import_chain=("ann_rebind_mod", "forbidden_mod"),
    )

    rule = RemoveUnusedForbiddenImportRule()
    assert rule.can_remediate(finding, mock_context)
    proposal = rule.evaluate(finding, mock_context)
    assert proposal.fixability == FixabilityStatus.AUTOMATIC
    assert proposal.edits

    updated = SourceCodeTransformer.apply_edits(source, proposal.edits)
    ast.parse(updated)
    assert "import forbidden_mod" not in updated
    assert "forbidden_mod: int = 1" in updated
def test_lazy_import_wrapper_rejects_docstring_with_return(
    tmp_path: Path, mock_context
):
    file_p = tmp_path / "mod.py"
    file_p.write_text(
        "import sibling_mod\n\n"
        "def compute_result():\n"
        '    "Compute result."; return sibling_mod.make()\n',
        encoding="utf-8",
    )

    finding = Finding(
        id="f_docstring_return",
        rule_name="acyclic_siblings",
        contract_type="acyclic_siblings",
        severity=Severity.ERROR,
        message="Circular dependency on sibling_mod",
        location=SourceLocation(
            file_path=Path("mod.py"), line=1, column=0
        ),
        import_chain=("mod", "sibling_mod"),
    )

    rule = LazyImportWrapperRule()
    proposal = rule.evaluate(finding, mock_context)

    assert proposal.fixability == FixabilityStatus.MANUAL
    assert not proposal.edits


def test_lazy_import_wrapper_rejects_variadic_annotations(
    tmp_path: Path, mock_context
):
    file_p = tmp_path / "mod.py"

    for prefix in ("def", "async def"):
        for parameter in ("*args", "**kwargs"):
            file_p.write_text(
                "import sibling_mod\n\n"
                f"{prefix} compute_result("
                f"{parameter}: sibling_mod.MyType):\n"
                "    return sibling_mod.make()\n",
                encoding="utf-8",
            )

            finding = Finding(
                id="f_variadic_annotation",
                rule_name="acyclic_siblings",
                contract_type="acyclic_siblings",
                severity=Severity.ERROR,
                message="Circular dependency on sibling_mod",
                location=SourceLocation(
                    file_path=Path("mod.py"), line=1, column=0
                ),
                import_chain=("mod", "sibling_mod"),
            )

            rule = LazyImportWrapperRule()

            assert not rule.can_remediate(finding, mock_context)
            proposal = rule.evaluate(finding, mock_context)
            assert proposal.fixability == FixabilityStatus.MANUAL
            assert not proposal.edits


@pytest.mark.parametrize(
    "source",
    [
        "from pkg import helper\n\ndef f(helper):\n    return helper + 1\n",
        "from pkg import helper\n\ndef f(*helper):\n    return helper[0]\n",
        "from pkg import helper\n\ndef f(**helper):\n    return helper['x']\n",
        "from pkg import helper\n\ndef f():\n    helper = 2\n    return helper\n",
        "from pkg import helper\n\ndef f():\n    from other import helper\n    return helper\n",
        "from pkg import helper\n\ndef f():\n    try:\n        pass\n    except Exception as helper:\n        return helper\n",
    ],
)
def test_lazy_import_wrapper_skips_shadowed_references(tmp_path: Path, mock_context, source: str):
    """A reference bound by a parameter or a local name is not a use of the top-level import."""
    file_p = tmp_path / "pkg" / "mod.py"
    file_p.parent.mkdir()
    file_p.write_text(source, encoding="utf-8")

    finding = Finding(
        id="f_shadow",
        rule_name="forbidden",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Forbidden import of pkg",
        location=SourceLocation(file_path=Path("pkg/mod.py"), line=1, column=0),
        import_chain=("pkg.mod", "pkg"),
    )

    rule = LazyImportWrapperRule()
    assert not rule.can_remediate(finding, mock_context)
    assert rule.evaluate(finding, mock_context).fixability == FixabilityStatus.MANUAL


def test_lazy_import_wrapper_shadowing_does_not_hide_a_real_use(tmp_path: Path, mock_context):
    """An outer parameter shadowing the name also shadows it inside a nested function."""
    file_p = tmp_path / "pkg" / "mod.py"
    file_p.parent.mkdir()
    file_p.write_text(
        "from pkg import helper\n\n"
        "def f(helper):\n"
        "    def inner():\n"
        "        return helper\n"
        "    return inner\n",
        encoding="utf-8",
    )

    finding = Finding(
        id="f_nested_shadow",
        rule_name="forbidden",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Forbidden import of pkg",
        location=SourceLocation(file_path=Path("pkg/mod.py"), line=1, column=0),
        import_chain=("pkg.mod", "pkg"),
    )

    rule = LazyImportWrapperRule()
    assert not rule.can_remediate(finding, mock_context)


def test_lazy_import_wrapper_still_fixes_a_genuine_nested_use(tmp_path: Path, mock_context):
    """Without shadowing, a use inside a nested function is still deferred automatically."""
    file_p = tmp_path / "pkg" / "mod.py"
    file_p.parent.mkdir()
    file_p.write_text(
        "from pkg import helper\n\n"
        "def f():\n"
        "    def inner():\n"
        "        return helper()\n"
        "    return inner\n",
        encoding="utf-8",
    )

    finding = Finding(
        id="f_nested_real",
        rule_name="forbidden",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Forbidden import of pkg",
        location=SourceLocation(file_path=Path("pkg/mod.py"), line=1, column=0),
        import_chain=("pkg.mod", "pkg"),
    )

    rule = LazyImportWrapperRule()
    assert rule.can_remediate(finding, mock_context)
    proposal = rule.evaluate(finding, mock_context)
    assert proposal.fixability == FixabilityStatus.AUTOMATIC


@pytest.mark.parametrize(
    "source",
    [
        "from pkg import helper\n\ndef f(items):\n    return list(map(lambda helper: helper + 1, items))\n",
        "from pkg import helper\n\ndef f(items):\n    return [helper.name for helper in items]\n",
        "from pkg import helper\n\ndef f(val):\n    match val:\n        case helper:\n            return helper\n",
        "from pkg import helper\n\ndef f():\n    global helper\n    helper = helper + 1\n",
        "from pkg import helper\n\ndef f(helper):\n    def inner():\n        global helper\n        return helper\n    return inner\n",
        "from pkg import helper\n\ndef f():\n    helper = 1\n    def inner():\n        nonlocal helper\n        return helper\n    return inner\n",
    ],
)
def test_lazy_import_wrapper_scope_edge_cases_do_not_autofix(
    tmp_path: Path, mock_context, source: str
) -> None:
    """Lambda/comprehension/match bindings shadow locally; global declarations stay manual."""
    file_p = tmp_path / "pkg" / "mod.py"
    file_p.parent.mkdir()
    file_p.write_text(source, encoding="utf-8")

    finding = Finding(
        id="f_scope_edge",
        rule_name="forbidden",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Forbidden import of pkg",
        location=SourceLocation(file_path=Path("pkg/mod.py"), line=1, column=0),
        import_chain=("pkg.mod", "pkg"),
    )

    rule = LazyImportWrapperRule()
    assert not rule.can_remediate(finding, mock_context)
    assert rule.evaluate(finding, mock_context).fixability == FixabilityStatus.MANUAL


def test_lazy_import_wrapper_comprehension_target_does_not_hide_outer_use(
    tmp_path: Path, mock_context
) -> None:
    """A comprehension loop variable must not shadow a genuine top-level import use in the function."""
    file_p = tmp_path / "pkg" / "mod.py"
    file_p.parent.mkdir()
    file_p.write_text(
        "from pkg import helper\n\n"
        "def f(items):\n"
        "    names = [helper.name for helper in items]\n"
        "    return helper(names)\n",
        encoding="utf-8",
    )

    finding = Finding(
        id="f_comp_real",
        rule_name="forbidden",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Forbidden import of pkg",
        location=SourceLocation(file_path=Path("pkg/mod.py"), line=1, column=0),
        import_chain=("pkg.mod", "pkg"),
    )

    rule = LazyImportWrapperRule()
    assert rule.can_remediate(finding, mock_context)
    assert rule.evaluate(finding, mock_context).fixability == FixabilityStatus.AUTOMATIC


def test_module_level_multi_symbol_import_does_not_partially_remediate(
    tmp_path: Path, mock_context
) -> None:
    file_unused_used = tmp_path / "a.py"
    file_unused_used.write_text(
        "from pkg.bad import Unused, Used\nprint(Used())\n",
        encoding="utf-8",
    )
    f_remove = Finding(
        id="ms_remove",
        rule_name="r",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Forbidden import of pkg.bad",
        location=SourceLocation(file_path=Path("a.py"), line=1, column=0),
        import_chain=("a", "pkg.bad"),
    )
    remove_rule = RemoveUnusedForbiddenImportRule()
    assert remove_rule.can_remediate(f_remove, mock_context) is False
    remove_prop = remove_rule.evaluate(f_remove, mock_context)
    assert remove_prop.fixability != FixabilityStatus.AUTOMATIC

    file_tc_runtime = tmp_path / "b.py"
    file_tc_runtime.write_text(
        "from pkg.bad import TypeOnly, RuntimeVal\n"
        "def fn(x: TypeOnly) -> int:\n"
        "    return RuntimeVal()\n",
        encoding="utf-8",
    )
    f_tc = Finding(
        id="ms_tc",
        rule_name="r",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Forbidden import of pkg.bad",
        location=SourceLocation(file_path=Path("b.py"), line=1, column=0),
        import_chain=("b", "pkg.bad"),
    )
    tc_rule = WrapTypeCheckingGuardRule()
    assert tc_rule.can_remediate(f_tc, mock_context) is False
    tc_prop = tc_rule.evaluate(f_tc, mock_context)
    assert tc_prop.fixability != FixabilityStatus.AUTOMATIC

    # Symbol sharing the forbidden module's leaf name must not trigger a partial edit
    # on a module-level violation (neither via target_module leaf nor quoted '.bad').
    file_same_leaf = tmp_path / "c.py"
    file_same_leaf.write_text(
        "from pkg.bad import bad, Used\nprint(Used())\n",
        encoding="utf-8",
    )
    f_same_leaf = Finding(
        id="ms_same_leaf",
        rule_name="r",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Forbidden import of 'pkg.bad'",
        location=SourceLocation(file_path=Path("c.py"), line=1, column=0),
        import_chain=("c", "pkg.bad"),
    )
    assert remove_rule.can_remediate(f_same_leaf, mock_context) is False
    same_leaf_prop = remove_rule.evaluate(f_same_leaf, mock_context)
    assert same_leaf_prop.fixability == FixabilityStatus.MANUAL
    assert not same_leaf_prop.edits


def test_replace_with_public_facade_rejects_private_symbol_in_evaluate(tmp_path: Path, mock_context):
    """The issue #249 reproduction: can_remediate says no, evaluate must not say automatic/safe."""
    file_p = tmp_path / "a.py"
    file_p.write_text("from pkg._internal import _secret\n", encoding="utf-8")

    finding = Finding(
        id="rf",
        rule_name="public_api",
        contract_type="public_interface",
        severity=Severity.ERROR,
        message="Unexposed",
        guidance="Import from 'pkg.nonexistent' instead.",
        location=SourceLocation(file_path=Path("a.py"), line=1, column=0),
        import_chain=("a", "pkg._internal"),
    )

    rule = ReplaceWithPublicFacadeRule()
    assert rule.can_remediate(finding, mock_context) is False
    proposal = rule.evaluate(finding, mock_context)
    assert proposal.fixability == FixabilityStatus.MANUAL
    assert proposal.diff is None
    assert "_secret" in proposal.explanation


def test_replace_with_public_facade_verifies_the_symbol_on_disk(tmp_path: Path, mock_context):
    """With a project root the replacement is verified: a facade missing the symbol is not automatic."""
    file_p = tmp_path / "a.py"
    file_p.write_text("from pkg._internal import helper\n", encoding="utf-8")
    facade = tmp_path / "pkg"
    facade.mkdir()
    (facade / "__init__.py").write_text("", encoding="utf-8")
    (facade / "public.py").write_text("other = 1\n", encoding="utf-8")

    finding = Finding(
        id="rf_symbol",
        rule_name="public_api",
        contract_type="public_interface",
        severity=Severity.ERROR,
        message="Unexposed",
        guidance="Import from 'pkg.public' instead.",
        location=SourceLocation(file_path=Path("a.py"), line=1, column=0),
        import_chain=("a", "pkg._internal"),
    )

    rule = ReplaceWithPublicFacadeRule()
    assert rule.can_remediate(finding, mock_context) is False
    proposal = rule.evaluate(finding, mock_context)
    assert proposal.fixability != FixabilityStatus.AUTOMATIC
    assert "helper" in (proposal.explanation or "")


def test_replace_with_public_facade_verifies_all_multi_import_symbols(tmp_path: Path, mock_context):
    """Multi-symbol imports must also block when any symbol is missing from the facade on disk."""
    file_p = tmp_path / "a.py"
    file_p.write_text("from pkg._internal import good, missing\n", encoding="utf-8")
    facade = tmp_path / "pkg"
    facade.mkdir()
    (facade / "__init__.py").write_text("", encoding="utf-8")
    (facade / "public.py").write_text("good = 1\n", encoding="utf-8")

    finding = Finding(
        id="rf_multi_symbol",
        rule_name="public_api",
        contract_type="public_interface",
        severity=Severity.ERROR,
        message="Unexposed",
        guidance="Import from 'pkg.public' instead.",
        location=SourceLocation(file_path=Path("a.py"), line=1, column=0),
        import_chain=("a", "pkg._internal"),
    )

    rule = ReplaceWithPublicFacadeRule()
    assert rule.can_remediate(finding, mock_context) is False
    proposal = rule.evaluate(finding, mock_context)
    assert proposal.fixability == FixabilityStatus.BLOCKED
    assert "missing" in (proposal.explanation or "")


def test_module_policy_deprecation_verifies_the_symbol_on_disk(tmp_path: Path, mock_context):
    file_p = tmp_path / "a.py"
    file_p.write_text("from old_pkg import thing\n", encoding="utf-8")
    successor = tmp_path / "new_pkg"
    successor.mkdir()
    (successor / "__init__.py").write_text("other = 1\n", encoding="utf-8")

    finding = Finding(
        id="dep_symbol",
        rule_name="TachModulePolicies",
        contract_type="module_policy",
        severity=Severity.WARNING,
        message="Module 'old_pkg' is deprecated. Replace with 'new_pkg'.",
        guidance="Migrate to 'new_pkg'.",
        location=SourceLocation(file_path=Path("a.py"), line=1, column=0),
        import_chain=("a", "old_pkg"),
    )

    rule = ModulePolicyDeprecationRule()
    assert rule.can_remediate(finding, mock_context) is False
    proposal = rule.evaluate(finding, mock_context)
    assert proposal.fixability != FixabilityStatus.AUTOMATIC
    assert "thing" in (proposal.explanation or "")


def test_remove_unused_forbidden_import_rejects_wildcard_import(tmp_path: Path, mock_context):
    file_p = tmp_path / "client.py"
    file_p.write_text("from pkg import *\nprint(helper())\n", encoding="utf-8")

    finding = Finding(
        id="wildcard_1",
        rule_name="Forbidden",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Forbidden import 'pkg'",
        guidance="Remove forbidden import.",
        location=SourceLocation(file_path=Path("client.py"), line=1, column=0),
        import_chain=("client", "pkg"),
    )

    rule = RemoveUnusedForbiddenImportRule()
    assert rule.can_remediate(finding, mock_context) is False
    proposal = rule.evaluate(finding, mock_context)
    assert proposal.fixability == FixabilityStatus.MANUAL
    assert "Wildcard" in (proposal.explanation or "")


@pytest.mark.skipif(sys.version_info < (3, 12), reason="PEP 695 type_params requires Python 3.12+")
def test_lazy_import_wrapper_respects_pep695_type_params(
    tmp_path: Path, mock_context
) -> None:
    """PEP 695 type_params bounds/constraints execute at def time and block lazy wrapping."""
    from buttress.remediation.rules.builtin.lazy_import_wrapper import FunctionUsageFinder

    code = (
        "from pkg.bad import Helper\n\n"
        "def foo[T: Helper](x: T) -> T:\n"
        "    return Helper(x)\n"
    )
    finder = FunctionUsageFinder("Helper")
    finder.visit(ast.parse(code))
    assert finder.used_outside_functions is True

    file_p = tmp_path / "pkg" / "mod.py"
    file_p.parent.mkdir()
    file_p.write_text(code, encoding="utf-8")

    finding = Finding(
        id="f_pep695_bound",
        rule_name="forbidden",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Forbidden import of pkg.bad",
        location=SourceLocation(file_path=Path("pkg/mod.py"), line=1, column=0),
        import_chain=("pkg.mod", "pkg.bad"),
    )

    rule = LazyImportWrapperRule()
    assert not rule.can_remediate(finding, mock_context)
    assert rule.evaluate(finding, mock_context).fixability == FixabilityStatus.MANUAL


_NESTED_UNUSED_IMPORTS = {
    "try_body": ("try:\n    import bad\n    HAS_BAD = True\nexcept ImportError:\n    HAS_BAD = False\n", 2),
    "except_handler": ("try:\n    HAS_BAD = False\nexcept ImportError:\n    import bad\n", 4),
    "if_block": ("import sys\nif sys.platform == 'win32':\n    import bad\n", 3),
    "type_checking": ("from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import bad\n", 3),
    "function": ("def f() -> None:\n    import bad\n", 2),
    "class": ("class C:\n    import bad\n", 2),
    "with_block": ("import contextlib\nwith contextlib.suppress(ImportError):\n    import bad\n", 3),
}

_NESTED_ANNOTATION_IMPORTS = {
    "try_body": (
        "try:\n    from pkg.bad import BadType\nexcept ImportError:\n    pass\n"
        "def f(x: BadType) -> None: ...\n",
        2,
    ),
    "if_block": (
        "import sys\nif sys.platform == 'win32':\n    from pkg.bad import BadType\n"
        "def f(x: BadType) -> None: ...\n",
        3,
    ),
    "function": ("def f() -> None:\n    from pkg.bad import BadType\n    x: BadType\n", 2),
    "class": ("class C:\n    from pkg.bad import BadType\n    x: BadType\n", 2),
}


def _nested_import_finding(tmp_path: Path, source: str, line: int, target: str) -> Finding:
    (tmp_path / "mod.py").write_text(source, encoding="utf-8")
    return Finding(
        id="f_nested",
        rule_name="forbidden_boundary",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message=f"Forbidden direct import: 'mod' imports '{target}'.",
        location=SourceLocation(file_path=Path("mod.py"), line=line, column=4),
        import_chain=("mod", target),
    )


@pytest.mark.parametrize(
    ("source", "line"), list(_NESTED_UNUSED_IMPORTS.values()), ids=list(_NESTED_UNUSED_IMPORTS)
)
def test_remove_unused_import_rule_leaves_nested_imports_manual(
    tmp_path: Path, mock_context, source: str, line: int
):
    finding = _nested_import_finding(tmp_path, source, line, "bad")
    rule = RemoveUnusedForbiddenImportRule()

    assert not rule.can_remediate(finding, mock_context)
    proposal = rule.evaluate(finding, mock_context)
    assert proposal.fixability == FixabilityStatus.MANUAL
    assert not proposal.edits


@pytest.mark.parametrize(
    ("source", "line"), list(_NESTED_ANNOTATION_IMPORTS.values()), ids=list(_NESTED_ANNOTATION_IMPORTS)
)
def test_type_checking_guard_rule_leaves_nested_imports_manual(
    tmp_path: Path, mock_context, source: str, line: int
):
    finding = _nested_import_finding(tmp_path, source, line, "pkg.bad")
    rule = WrapTypeCheckingGuardRule()

    assert not rule.can_remediate(finding, mock_context)
    proposal = rule.evaluate(finding, mock_context)
    assert proposal.fixability == FixabilityStatus.MANUAL
    assert not proposal.edits
