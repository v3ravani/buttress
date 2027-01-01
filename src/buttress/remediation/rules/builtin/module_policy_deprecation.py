"""Remediation rule to migrate deprecated dependencies to configured replacement modules."""

from __future__ import annotations

import ast
import hashlib
import re
from typing import Any, Optional

from buttress.domain.finding import Finding
from buttress.remediation.diff import DiffGenerator
from buttress.remediation.models import (
    FixabilityStatus,
    RemediationProposal,
    SafetyClassification,
)
from buttress.remediation.rules.base import BaseRemediationRule
from buttress.remediation.transformer import SourceCodeTransformer


class ModulePolicyDeprecationRule(BaseRemediationRule):
    """Replaces imports of deprecated modules with their configured successor modules."""

    rule_id = "module_policy_deprecation"
    name = "Migrate Deprecated Module Dependency"
    description = "Rewrites deprecated module imports to use the configured successor module specified in module policies."
    supported_contract_types = ("module_policy",)
    safety = SafetyClassification.SAFE

    def _extract_replacement(self, finding: Finding) -> Optional[str]:
        text = f"{finding.guidance or ''} {finding.message or ''}"
        match = re.search(r"(?:use|migrate to|replace with)\s+['`\"]([a-zA-Z0-9_\.]+)['`\"]", text, re.IGNORECASE)
        if match:
            return match.group(1)
        return None

    def can_remediate(self, finding: Finding, context: Any = None) -> bool:
        if not finding.location or not finding.location.file_path:
            return False
        replacement = self._extract_replacement(finding)
        if replacement is None or replacement == finding.target_module:
            return False
        full_path, source = self._get_file_and_source(finding, context)
        if full_path and source:
            try:
                ast.parse(source)
            except SyntaxError:
                return False
            verify_err = SourceCodeTransformer.verify_module_replacement_symbols(
                source=source,
                target_line=finding.location.line,
                new_module=replacement,
                project_root=getattr(context, "project_root", None),
            )
            if verify_err is not None:
                return False
        return True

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
            ast.parse(source)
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

        replacement = self._extract_replacement(finding)
        if not replacement or not finding.target_module:
            return RemediationProposal(
                proposal_id=f"prop_{finding.id}",
                finding_id=finding.id,
                rule_id=self.rule_id,
                rule_name=self.name,
                fixability=FixabilityStatus.MANUAL,
                explanation="No successor module specified in deprecation policy guidance.",
            )

        project_root = getattr(context, "project_root", None)
        verify_err = SourceCodeTransformer.verify_module_replacement_symbols(
            source=source,
            target_line=finding.location.line,
            new_module=replacement,
            project_root=project_root,
        )
        if verify_err is not None:
            return RemediationProposal(
                proposal_id=f"prop_{finding.id}",
                finding_id=finding.id,
                rule_id=self.rule_id,
                rule_name=self.name,
                fixability=FixabilityStatus.BLOCKED,
                explanation=f"Could not rewrite deprecated module target: {verify_err}",
                blocked_reason=verify_err,
            )

        rel_path = finding.location.file_path
        try:
            mod_content, edits = SourceCodeTransformer.replace_module_target(
                file_path=rel_path,
                source=source,
                target_line=finding.location.line,
                old_module=finding.target_module,
                new_module=replacement,
                project_root=project_root,
            )
        except Exception as exc:
            return RemediationProposal(
                proposal_id=f"prop_{finding.id}",
                finding_id=finding.id,
                rule_id=self.rule_id,
                rule_name=self.name,
                fixability=FixabilityStatus.BLOCKED,
                explanation=f"Could not rewrite deprecated module target: {exc}",
                blocked_reason=str(exc),
            )

        if not edits:
            return RemediationProposal(
                proposal_id=f"prop_{finding.id}",
                finding_id=finding.id,
                rule_id=self.rule_id,
                rule_name=self.name,
                fixability=FixabilityStatus.MANUAL,
                explanation=f"No automatic import replacement could be constructed for '{finding.target_module}' at line {finding.location.line}.",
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
            explanation=f"Migrated deprecated import '{finding.target_module}' to successor module '{replacement}'.",
            safety=self.safety,
            file_path=rel_path.as_posix(),
            source_hash_before=source_hash,
            edits=tuple(edits),
            diff=diff,
        )
