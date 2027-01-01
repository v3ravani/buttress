"""Remediation rule to replace private or non-exported imports with public interface facades."""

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


class ReplaceWithPublicFacadeRule(BaseRemediationRule):
    """Replaces imports targeting private submodules with designated public package facades."""

    rule_id = "replace_with_public_facade"
    name = "Replace with Public Facade"
    description = "Rewrites private or internal module imports to use the declared public package interface or API facade."
    supported_contract_types = ("public_interface", "forbidden", "protected", "custom")
    supported_capabilities = ("forbidden_dependencies", "restricted_imports")
    safety = SafetyClassification.SAFE

    def _extract_suggested_target(self, finding: Finding) -> Optional[str]:
        """Extract recommended target from finding guidance or rationale."""
        text = f"{finding.guidance or ''} {finding.message or ''}"
        # Matches "Use 'foo.bar' instead", "Use `foo.bar`", "Import from 'foo.bar'"
        match = re.search(r"(?:use|import from)\s+['`\"]([a-zA-Z0-9_\.]+)['`\"]", text, re.IGNORECASE)
        if match:
            return match.group(1)

        # Only deduce parent facade heuristically for protected/public_interface contracts
        if finding.contract_type not in ("public_interface", "protected"):
            return None

        target = finding.target_module
        if target and "._" in target:
            parts = target.split("._")
            return parts[0]
        return None

    def _facade_exports_symbol(self, facade_mod: str, symbol: str, context: Any) -> bool:
        """Check declared public_interface metadata on context when available."""
        config = getattr(context, "config", None)
        if config is None:
            return True
        for mod_cfg in getattr(config, "modules", ()) or ():
            if getattr(mod_cfg, "path", None) == facade_mod and getattr(mod_cfg, "exclusive_interface", False):
                allowed = set(getattr(mod_cfg, "public_interface", ()) or ())
                if allowed and symbol not in allowed:
                    return False
        for c_dict in getattr(config, "contracts", ()) or ():
            if c_dict.get("type") == "public_interface" and c_dict.get("module_path") == facade_mod:
                allowed = set(c_dict.get("public_interface", ()) or ())
                if allowed and symbol not in allowed:
                    return False
        return True

    def _unsafe_symbol_reason(self, finding: Finding, source: str, suggested: str, context: Any) -> Optional[str]:
        """Return why the rewrite would import a private or unexported symbol, or None when it is safe."""
        if not finding.location:
            return None
        try:
            tree = ast.parse(source)
        except SyntaxError:
            return None
        node = SourceCodeTransformer.find_import_node_at_line(tree, finding.location.line)
        if not isinstance(node, ast.ImportFrom):
            return None
        for alias in node.names:
            if alias.name.startswith("_"):
                return (
                    f"'{alias.name}' is private; importing it from '{suggested}' is not a safe automatic rewrite."
                )
            if not self._facade_exports_symbol(suggested, alias.name, context):
                return (
                    f"'{suggested}' does not declare '{alias.name}' as part of its public interface, "
                    "so this rewrite needs a human decision."
                )
        return None

    def can_remediate(self, finding: Finding, context: Any = None) -> bool:
        if not finding.location or not finding.location.file_path:
            return False
        suggested = self._extract_suggested_target(finding)
        if not suggested or suggested == finding.target_module:
            return False

        # Avoid rewriting imports to private, unexported, or missing facade symbols
        full_path, source = self._get_file_and_source(finding, context)
        if full_path and source:
            try:
                ast.parse(source)
            except SyntaxError:
                return False
            if self._unsafe_symbol_reason(finding, source, suggested, context) is not None:
                return False
            verify_err = SourceCodeTransformer.verify_module_replacement_symbols(
                source=source,
                target_line=finding.location.line,
                new_module=suggested,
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

        suggested = self._extract_suggested_target(finding)
        if not suggested or not finding.target_module:
            return RemediationProposal(
                proposal_id=f"prop_{finding.id}",
                finding_id=finding.id,
                rule_id=self.rule_id,
                rule_name=self.name,
                fixability=FixabilityStatus.MANUAL,
                explanation="No public interface alternative could be automatically deduced.",
            )

        unsafe_reason = self._unsafe_symbol_reason(finding, source, suggested, context)
        if unsafe_reason:
            return RemediationProposal(
                proposal_id=f"prop_{finding.id}",
                finding_id=finding.id,
                rule_id=self.rule_id,
                rule_name=self.name,
                fixability=FixabilityStatus.MANUAL,
                explanation=unsafe_reason,
            )

        project_root = getattr(context, "project_root", None)
        verify_err = SourceCodeTransformer.verify_module_replacement_symbols(
            source=source,
            target_line=finding.location.line,
            new_module=suggested,
            project_root=project_root,
        )
        if verify_err is not None:
            return RemediationProposal(
                proposal_id=f"prop_{finding.id}",
                finding_id=finding.id,
                rule_id=self.rule_id,
                rule_name=self.name,
                fixability=FixabilityStatus.BLOCKED,
                explanation=f"Could not rewrite module target: {verify_err}",
                blocked_reason=verify_err,
            )

        rel_path = finding.location.file_path
        try:
            mod_content, edits = SourceCodeTransformer.replace_module_target(
                file_path=rel_path,
                source=source,
                target_line=finding.location.line,
                old_module=finding.target_module,
                new_module=suggested,
                project_root=project_root,
            )
        except Exception as exc:
            return RemediationProposal(
                proposal_id=f"prop_{finding.id}",
                finding_id=finding.id,
                rule_id=self.rule_id,
                rule_name=self.name,
                fixability=FixabilityStatus.BLOCKED,
                explanation=f"Could not rewrite module target: {exc}",
                blocked_reason=str(exc),
            )

        if not edits:
            return RemediationProposal(
                proposal_id=f"prop_{finding.id}",
                finding_id=finding.id,
                rule_id=self.rule_id,
                rule_name=self.name,
                fixability=FixabilityStatus.MANUAL,
                explanation=f"No matching import statement edits could be constructed for '{finding.target_module}' at line {finding.location.line}.",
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
            explanation=f"Rewrote import of internal module '{finding.target_module}' to public interface '{suggested}'.",
            safety=self.safety,
            file_path=rel_path.as_posix(),
            source_hash_before=source_hash,
            edits=tuple(edits),
            diff=diff,
        )
