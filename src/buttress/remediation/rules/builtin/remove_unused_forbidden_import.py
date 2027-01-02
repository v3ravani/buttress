"""Remediation rule to safely remove completely unused prohibited imports."""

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


class RemoveUnusedForbiddenImportRule(BaseRemediationRule):
    """Removes a prohibited import statement when the imported symbols are completely unused in code."""

    rule_id = "remove_unused_forbidden_import"
    name = "Remove Unused Prohibited Import"
    description = "Safely removes an import that violates architectural boundaries when the imported symbols are not referenced."
    supported_contract_types = ("forbidden", "layers", "independence", "protected", "module_policy", "custom")
    supported_capabilities = ("forbidden_dependencies", "allowed_dependencies", "restricted_imports", "module_ownership")
    safety = SafetyClassification.SAFE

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
        if not node or not target_sym or target_sym == "*" or not is_top_level_import(tree, node):
            return False

        usage = analyze_symbol_usage(tree, target_sym)
        return usage.total_references == 0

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
                explanation="Cannot safely determine specific imported symbol to remove.",
            )

        if target_sym == "*":
            return RemediationProposal(
                proposal_id=f"prop_{finding.id}",
                finding_id=finding.id,
                rule_id=self.rule_id,
                rule_name=self.name,
                fixability=FixabilityStatus.MANUAL,
                explanation="Wildcard import ('*') cannot be proven unused statically and cannot be automatically removed.",
            )

        if not is_top_level_import(tree, node):
            return RemediationProposal(
                proposal_id=f"prop_{finding.id}",
                finding_id=finding.id,
                rule_id=self.rule_id,
                rule_name=self.name,
                fixability=FixabilityStatus.MANUAL,
                explanation=(
                    "Import is nested inside a conditional block or local scope. "
                    "Removing it could change runtime behaviour, so review it manually."
                ),
            )

        usage = analyze_symbol_usage(tree, target_sym)
        if usage.total_references > 0:
            return RemediationProposal(
                proposal_id=f"prop_{finding.id}",
                finding_id=finding.id,
                rule_id=self.rule_id,
                rule_name=self.name,
                fixability=FixabilityStatus.MANUAL,
                explanation=(
                    f"Symbol '{target_sym}' is referenced {usage.total_references} time(s) "
                    f"({usage.runtime_references} at runtime, {usage.annotation_references} in annotations). "
                    "Cannot be automatically removed without breaking code references."
                ),
            )

        # It is completely unused -> Safe to remove
        rel_path = finding.location.file_path
        try:
            mod_content, edits = SourceCodeTransformer.remove_import(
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
                explanation=f"Could not remove unused import: {exc}",
                blocked_reason=str(exc),
            )

        diff = DiffGenerator.compute_diff(
            file_path=rel_path.as_posix(),
            original_content=source,
            modified_content=mod_content,
        )
        source_hash = hashlib.sha256(source.encode("utf-8")).hexdigest()

        # Usage checks need the local binding, but the explanation should name the import.
        display_name = target_sym
        if isinstance(node, ast.Import):
            alias = SourceCodeTransformer._find_matching_alias(
                node, target_sym, target_module=finding.target_module, message=finding.message
            )
            if alias is not None:
                display_name = alias.name

        return RemediationProposal(
            proposal_id=f"prop_{finding.id}_{self.rule_id}",
            finding_id=finding.id,
            rule_id=self.rule_id,
            rule_name=self.name,
            fixability=FixabilityStatus.AUTOMATIC,
            explanation=f"Prohibited import '{display_name}' is completely unused in '{rel_path.as_posix()}' and can be safely removed.",
            safety=self.safety,
            file_path=rel_path.as_posix(),
            source_hash_before=source_hash,
            edits=tuple(edits),
            diff=diff,
        )
