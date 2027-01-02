"""Remediation rule to wrap imports used only in type annotations inside `if TYPE_CHECKING:`."""

from __future__ import annotations

import ast
import hashlib
from typing import Any

from buttress.domain.finding import Finding
from buttress.remediation.diff import DiffGenerator
from buttress.remediation.models import (
    FixabilityStatus,
    RemediationProposal,
    SafetyClassification,
)
from buttress.remediation.rules.ast_utils import analyze_symbol_usage, is_top_level_import
from buttress.remediation.rules.base import BaseRemediationRule
from buttress.remediation.transformer import SourceCodeTransformer


class WrapTypeCheckingGuardRule(BaseRemediationRule):
    """Wraps imports used only for type annotations in an `if TYPE_CHECKING:` guard block."""

    rule_id = "wrap_type_checking_guard"
    name = "Wrap Import in TYPE_CHECKING Guard"
    description = "Moves imports referenced only in type annotations into an 'if TYPE_CHECKING:' block, eliminating runtime architectural dependencies."
    supported_contract_types = ("forbidden", "layers", "independence", "protected", "custom")
    supported_capabilities = ("forbidden_dependencies", "allowed_dependencies", "restricted_imports", "module_ownership")
    safety = SafetyClassification.SAFE

    @staticmethod
    def _is_inside_type_checking(tree: ast.AST, node: ast.AST) -> bool:
        for n in ast.walk(tree):
            if isinstance(n, ast.If) and (
                (isinstance(n.test, ast.Name) and n.test.id == "TYPE_CHECKING")
                or (isinstance(n.test, ast.Attribute) and n.test.attr == "TYPE_CHECKING")
            ):
                if any(child is node for child in ast.walk(n)):
                    return True
        return False

    def can_remediate(self, finding: Finding, context: Any = None) -> bool:
        full_path, source = self._get_file_and_source(finding, context)
        if not full_path or not source or not finding.location:
            return False

        try:
            tree = ast.parse(source)
        except SyntaxError:
            return False

        node, target_sym = SourceCodeTransformer.resolve_import_target(
            tree,
            finding.location.line,
            target_module=finding.target_module,
            message=finding.message,
        )
        if not node or not target_sym or not is_top_level_import(tree, node):
            return False

        usage = analyze_symbol_usage(tree, target_sym)
        # Must be used exclusively in type annotations, zero runtime references
        return usage.runtime_references == 0 and usage.annotation_references > 0

    def evaluate(self, finding: Finding, context: Any = None) -> RemediationProposal:
        full_path, source = self._get_file_and_source(finding, context)
        if not full_path or not source or not finding.location:
            return RemediationProposal(
                proposal_id=f"prop_{finding.id}",
                finding_id=finding.id,
                rule_id=self.rule_id,
                rule_name=self.name,
                fixability=FixabilityStatus.BLOCKED,
                explanation="Source location for finding is missing or inaccessible.",
                blocked_reason="Source file not found on disk.",
            )

        try:
            tree = ast.parse(source)
        except SyntaxError as exc:
            return RemediationProposal(
                proposal_id=f"prop_{finding.id}",
                finding_id=finding.id,
                rule_id=self.rule_id,
                rule_name=self.name,
                fixability=FixabilityStatus.BLOCKED,
                explanation=f"Source file contains syntax errors: {exc.msg}",
                blocked_reason=f"Python syntax error on line {exc.lineno}",
            )

        if not SourceCodeTransformer.find_import_candidates_at_line(tree, finding.location.line):
            return RemediationProposal(
                proposal_id=f"prop_{finding.id}",
                finding_id=finding.id,
                rule_id=self.rule_id,
                rule_name=self.name,
                fixability=FixabilityStatus.BLOCKED,
                explanation=f"No import statement found at line {finding.location.line}.",
                blocked_reason="AST node missing at coordinates.",
            )

        node, target_sym = SourceCodeTransformer.resolve_import_target(
            tree,
            finding.location.line,
            target_module=finding.target_module,
            message=finding.message,
        )
        if not node or not target_sym:
            return RemediationProposal(
                proposal_id=f"prop_{finding.id}",
                finding_id=finding.id,
                rule_id=self.rule_id,
                rule_name=self.name,
                fixability=FixabilityStatus.MANUAL,
                explanation="Cannot safely determine imported symbol to guard.",
            )

        if not is_top_level_import(tree, node):
            explanation = (
                "Import statement is already inside an 'if TYPE_CHECKING:' guard block."
                if self._is_inside_type_checking(tree, node)
                else (
                    "Import is nested inside a conditional block or local scope. "
                    "Moving it could change runtime behaviour, so review it manually."
                )
            )
            return RemediationProposal(
                proposal_id=f"prop_{finding.id}",
                finding_id=finding.id,
                rule_id=self.rule_id,
                rule_name=self.name,
                fixability=FixabilityStatus.MANUAL,
                explanation=explanation,
            )

        usage = analyze_symbol_usage(tree, target_sym)
        if usage.runtime_references > 0:
            return RemediationProposal(
                proposal_id=f"prop_{finding.id}",
                finding_id=finding.id,
                rule_id=self.rule_id,
                rule_name=self.name,
                fixability=FixabilityStatus.MANUAL,
                explanation=(
                    f"Symbol '{target_sym}' has {usage.runtime_references} runtime reference(s). "
                    "Cannot be guarded by 'if TYPE_CHECKING:' as it is required at runtime."
                ),
            )

        if usage.annotation_references == 0:
            return RemediationProposal(
                proposal_id=f"prop_{finding.id}",
                finding_id=finding.id,
                rule_id=self.rule_id,
                rule_name=self.name,
                fixability=FixabilityStatus.MANUAL,
                explanation=f"Symbol '{target_sym}' is not referenced in annotations; consider removing it.",
            )

        rel_path = finding.location.file_path
        try:
            mod_content, edits = SourceCodeTransformer.wrap_in_type_checking(
                file_path=rel_path,
                source=source,
                target_line=finding.location.line,
                symbol=target_sym,
                target_module=finding.target_module,
                message=finding.message,
            )
        except Exception as exc:
            return RemediationProposal(
                proposal_id=f"prop_{finding.id}",
                finding_id=finding.id,
                rule_id=self.rule_id,
                rule_name=self.name,
                fixability=FixabilityStatus.BLOCKED,
                explanation=f"Could not wrap import in TYPE_CHECKING guard: {exc}",
                blocked_reason=str(exc),
            )

        diff = DiffGenerator.compute_diff(
            file_path=rel_path.as_posix(),
            original_content=source,
            modified_content=mod_content,
        )
        source_hash = hashlib.sha256(source.encode("utf-8")).hexdigest()

        return RemediationProposal(
            proposal_id=f"prop_{finding.id}_{self.rule_id}",
            finding_id=finding.id,
            rule_id=self.rule_id,
            rule_name=self.name,
            fixability=FixabilityStatus.AUTOMATIC,
            explanation=(
                f"Import of '{target_sym}' is only used in type annotations ({usage.annotation_references} reference(s)). "
                "Moving it inside an 'if TYPE_CHECKING:' guard block removes the runtime boundary breach."
            ),
            safety=self.safety,
            file_path=rel_path.as_posix(),
            source_hash_before=source_hash,
            edits=tuple(edits),
            diff=diff,
        )
