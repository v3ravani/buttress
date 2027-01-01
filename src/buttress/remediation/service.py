"""Remediation application service coordinating rule evaluation, diff planning, atomic execution, and verification."""

from __future__ import annotations

import dataclasses
import logging
import time
import uuid
from pathlib import Path
from typing import Any, Optional, Sequence

from buttress.domain.finding import Finding
from buttress.remediation.conflicts import ConflictDetector
from buttress.remediation.models import (
    FixabilityStatus,
    RemediationPlan,
    RemediationProposal,
    RemediationScope,
    SafetyClassification,
    TransactionRecord,
    VerificationResult,
    VerificationStatus,
)
from buttress.remediation.rules.builtin import (
    LazyImportWrapperRule,
    ModulePolicyDeprecationRule,
    RemoveStaleIgnoreCommentRule,
    RemoveUnusedForbiddenImportRule,
    ReplaceWithPublicFacadeRule,
    WrapTypeCheckingGuardRule,
)
from buttress.remediation.rules.registry import RemediationRuleRegistry
from buttress.remediation.transaction import TransactionManager
from buttress.remediation.verifier import PostFixVerifier

logger = logging.getLogger(__name__)


class RemediationService:
    """High-level application service for evaluating, planning, applying, and verifying architectural remediations."""

    def __init__(
        self,
        registry: Optional[RemediationRuleRegistry] = None,
        transaction_manager: Optional[TransactionManager] = None,
        project_root: Optional[Path] = None,
    ) -> None:
        self.registry = registry or RemediationRuleRegistry(discover_entrypoints=True)
        self.register_builtin_rules()

        root = project_root or Path(".")
        self.transaction_manager = transaction_manager or TransactionManager(project_root=root)

    def register_builtin_rules(self) -> None:
        """Register the default standard suite of built-in remediation rules."""
        builtins = [
            RemoveUnusedForbiddenImportRule(),
            WrapTypeCheckingGuardRule(),
            ReplaceWithPublicFacadeRule(),
            ModulePolicyDeprecationRule(),
            RemoveStaleIgnoreCommentRule(),
            LazyImportWrapperRule(),
        ]
        for rule in builtins:
            if not self.registry.get_rule(rule.rule_id):
                self.registry.register(rule)

    def evaluate_finding(self, finding: Finding, project: Any) -> RemediationProposal:
        """Evaluate fixability and compute a remediation proposal for an individual finding."""
        candidates = self.registry.find_candidates(finding, project)
        if candidates:
            # Evaluate candidates, select the first automatically fixable or safe one
            proposals: list[RemediationProposal] = []
            for c in candidates:
                try:
                    proposals.append(c.evaluate(finding, project))
                except Exception as exc:
                    logger.warning("Rule %s failed during evaluate for %s: %s", c.rule_id, finding.id, exc)
                    proposals.append(
                        RemediationProposal(
                            proposal_id=f"prop_{finding.id}_{c.rule_id}",
                            finding_id=finding.id,
                            rule_id=c.rule_id,
                            rule_name=c.name,
                            fixability=FixabilityStatus.BLOCKED,
                            explanation=f"Rule evaluation failed: {exc}",
                            blocked_reason=str(exc),
                        )
                    )
            # Prioritize AUTOMATIC: custom/plugin rules before built-in fallback rules
            builtin_ids = {
                "remove_unused_forbidden_import",
                "wrap_type_checking_guard",
                "replace_with_public_facade",
                "module_policy_deprecation",
                "remove_stale_ignore_comment",
                "lazy_import_wrapper",
            }
            custom_auto = next(
                (p for p in proposals if p.fixability == FixabilityStatus.AUTOMATIC and p.rule_id not in builtin_ids),
                None,
            )
            if custom_auto:
                return custom_auto
            auto = next((p for p in proposals if p.fixability == FixabilityStatus.AUTOMATIC), None)
            if auto:
                return auto
            # Otherwise return the first proposal (which explains manual or input requirement)
            if proposals:
                return proposals[0]

        # No candidate rule matched this finding
        return RemediationProposal(
            proposal_id=f"prop_{finding.id}",
            finding_id=finding.id,
            rule_id="manual_architectural_redesign",
            rule_name="Manual Architectural Redesign Required",
            fixability=FixabilityStatus.MANUAL,
            explanation=(
                f"Violation of contract '{finding.rule_name}' ({finding.contract_type}) requires "
                "manual restructuring, dependency inversion, or creation of an independent shared abstraction."
            ),
            safety=SafetyClassification.REQUIRES_ATTENTION,
            file_path=finding.location.file_path.as_posix() if finding.location else None,
        )

    def create_plan(
        self,
        findings: Sequence[Finding],
        project: Any,
        scope: RemediationScope = RemediationScope.PROJECT,
        file_filter: Optional[str] = None,
        contract_filter: Optional[str] = None,
        rule_filter: Optional[str] = None,
    ) -> RemediationPlan:
        """Generate a complete remediation plan across a collection of active findings."""
        project_root = getattr(project, "root", getattr(project, "project_root", None)) if project else None
        normalized_file_filter: Optional[str] = None
        if file_filter and file_filter.strip():
            normalized_file_filter = ConflictDetector.normalize_path(
                file_filter.strip(), project_root=project_root
            )

        filtered_findings = []
        for f in findings:
            if normalized_file_filter is not None and (
                not f.location
                or ConflictDetector.normalize_path(f.location.file_path, project_root=project_root)
                != normalized_file_filter
            ):
                continue
            if contract_filter and f.rule_name != contract_filter and f.contract_type != contract_filter:
                continue
            filtered_findings.append(f)

        proposals: list[RemediationProposal] = []
        for f in filtered_findings:
            prop = self.evaluate_finding(f, project)
            if rule_filter and prop.rule_id != rule_filter:
                continue
            proposals.append(prop)

        # Deduplicate proposals targeting the same finding, plus convergent identical-edit AUTOMATIC fixes
        deduped_proposals: list[RemediationProposal] = []
        seen_finding_ids: set[str] = set()
        seen_edit_signatures: set[tuple[str, tuple[tuple[int, int, int, int, str], ...]]] = set()

        for prop in proposals:
            if prop.finding_id in seen_finding_ids:
                continue
            if prop.fixability == FixabilityStatus.AUTOMATIC and prop.file_path and prop.edits:
                norm_file = ConflictDetector.normalize_path(prop.file_path, project_root=project_root)
                edit_sig = tuple(
                    (e.start_line, e.start_col, e.end_line, e.end_col, e.replacement)
                    for e in prop.edits
                )
                sig_key = (norm_file, edit_sig)
                if sig_key in seen_edit_signatures:
                    seen_finding_ids.add(prop.finding_id)
                    continue
                seen_edit_signatures.add(sig_key)
            seen_finding_ids.add(prop.finding_id)
            deduped_proposals.append(prop)

        # Detect conflicts among all proposals
        conflicts = ConflictDetector.detect_conflicts(deduped_proposals, project_root=project_root)
        conflicts_by_id = ConflictDetector.find_conflicting_proposals(deduped_proposals, project_root=project_root)

        resolved_proposals = []
        for prop in deduped_proposals:
            if prop.proposal_id in conflicts_by_id:
                reason = "; ".join(conflicts_by_id[prop.proposal_id])
                resolved_proposals.append(
                    dataclasses.replace(
                        prop,
                        fixability=FixabilityStatus.BLOCKED,
                        blocked_reason=f"Conflicting edits with another proposal: {reason}",
                    )
                )
            else:
                resolved_proposals.append(prop)

        plan = RemediationPlan(
            plan_id=f"plan_{int(time.time())}_{uuid.uuid4().hex[:6]}",
            created_at=time.time(),
            scope=scope,
            proposals=tuple(resolved_proposals),
            conflicts=tuple(conflicts),
        )
        return plan

    def apply_plan(
        self,
        plan: RemediationPlan,
        project: Any,
        selected_proposal_ids: Optional[Sequence[str]] = None,
    ) -> tuple[TransactionRecord, VerificationResult]:
        """Apply an approved remediation plan atomically and execute post-fix verification."""
        # Record prior findings before mutation (including audit stale suppressions if targeted)
        prior_findings, _, _ = project.check()

        # Execute file modifications under transaction
        record = self.transaction_manager.apply_plan(plan, selected_proposal_ids=selected_proposal_ids)

        # Identify target findings that were intended to be remediated
        applied_finding_ids = {
            p["finding_id"] for p in record.applied_proposals if "finding_id" in p
        }
        prior_by_id = {f.id: f for f in prior_findings}
        if any(fid not in prior_by_id for fid in applied_finding_ids) and hasattr(
            project, "get_stale_suppression_findings"
        ):
            for sf in project.get_stale_suppression_findings():
                prior_by_id.setdefault(sf.id, sf)
                prior_findings = [*prior_findings, sf]
        target_findings = [prior_by_id[fid] for fid in applied_finding_ids if fid in prior_by_id]

        # Execute post-fix verification
        verification = PostFixVerifier.verify(
            project=project,
            target_findings=target_findings,
            modified_files=record.modified_files,
            prior_findings=prior_findings,
        )

        record.verification = verification.to_dict()
        self.transaction_manager._update_history_record(record)

        return record, verification

    def rollback(self, tx_id: str, project: Any) -> tuple[TransactionRecord, VerificationResult]:
        """Rollback an applied transaction and rescan the project."""
        record = self.transaction_manager.rollback_transaction(tx_id)
        # Rescan project post-rollback
        project.scan(force=True)
        active_violations, _, _ = project.check()

        verification = VerificationResult(
            status=VerificationStatus.SUCCESS if record.rolled_back else VerificationStatus.FAILED,
            message=f"Rollback of transaction '{tx_id}' completed. Active violations: {len(active_violations)}.",
        )
        return record, verification

    def get_history(self) -> list[TransactionRecord]:
        """Retrieve remediation transaction history."""
        return self.transaction_manager.list_history()

    def get_transaction(self, tx_id: str) -> Optional[TransactionRecord]:
        """Retrieve specific transaction by ID."""
        return self.transaction_manager.get_transaction(tx_id)
