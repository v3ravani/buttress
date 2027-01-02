"""Suppression management for inline comments, configuration ignore rules, and baselines."""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass
from datetime import date
from enum import Enum
from typing import Any, Optional

from buttress.domain.finding import Finding
from buttress.domain.module import SourceLocation


class SuppressionKind(str, Enum):
    """Origin of the suppression directive."""

    INLINE_COMMENT = "inline_comment"  # # buttress: ignore
    CONFIG_RULE = "config_rule"        # ignore_imports in contract
    BASELINE = "baseline"              # buttress.baseline.json


@dataclass
class Suppression:
    """A single registered architectural violation suppression."""

    kind: SuppressionKind
    source_module: str
    target_module: Optional[str] = None
    rule_name: Optional[str] = None
    location: Optional[SourceLocation] = None
    reason: Optional[str] = None
    expires: Optional[str] = None
    is_used: bool = False
    line_span: Optional[tuple[int, int]] = None

    def is_expired(self, current_date: Optional[date] = None) -> bool:
        """Check if suppression has passed its expiration date."""
        if not self.expires:
            return False
        today = current_date or date.today()
        try:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", self.expires):
                raise ValueError("date must match YYYY-MM-DD")
            exp_date = date.fromisoformat(self.expires)
            return today > exp_date
        except ValueError as exc:
            raise ValueError(
                f"Invalid suppression expiration date {self.expires!r}: "
                "expected ISO date YYYY-MM-DD"
            ) from exc

    def matches(self, finding: Finding) -> bool:
        """Check if this suppression applies to the given finding."""
        if self.is_expired():
            return False

        # If rule_name is specified on suppression, it must match
        if self.rule_name and self.rule_name != finding.rule_name:
            return False

        # Check inline location match
        if self.kind == SuppressionKind.INLINE_COMMENT:
            if not (self.location and finding.location):
                return False
            if self.location.file_path != finding.location.file_path:
                return False
            finding_line = finding.location.line
            if self.location.line == finding_line:
                return True
            if self.line_span is not None:
                start_line, end_line = self.line_span
                if start_line <= finding_line <= end_line:
                    return True
            if finding.location.end_line is not None:
                if finding_line <= self.location.line <= finding.location.end_line:
                    return True
            return False

        # Check source module match (exact or glob pattern)
        source = finding.import_chain[0] if finding.import_chain else finding.id
        if not (self.source_module == source or fnmatch.fnmatchcase(source, self.source_module)):
            return False

        # Check target module match if target is constrained
        if self.target_module:
            target = finding.import_chain[-1] if len(finding.import_chain) > 1 else None
            if not target:
                return False
            if not (self.target_module == target or fnmatch.fnmatchcase(target, self.target_module)):
                return False

        return True


class SuppressionManager:
    """Tracks and evaluates all active suppressions across analysis execution."""

    def __init__(self, suppressions: Optional[list[Suppression]] = None) -> None:
        self.suppressions: list[Suppression] = suppressions or []

    def add(self, suppression: Suppression) -> None:
        """Register a new suppression."""
        self.suppressions.append(suppression)

    def filter_findings(self, findings: list[Finding]) -> tuple[list[Finding], list[Finding]]:
        """Separate findings into active (unsuppressed) and suppressed collections.

        Marks matching suppressions as is_used=True.
        """
        for supp in self.suppressions:
            supp.is_used = False

        active: list[Finding] = []
        suppressed: list[Finding] = []

        for finding in findings:
            matched = False
            for supp in self.suppressions:
                if supp.matches(finding):
                    supp.is_used = True
                    matched = True
                    break
            if matched:
                suppressed.append(finding)
            else:
                active.append(finding)

        return active, suppressed

    def get_unmatched_suppressions(self) -> list[Suppression]:
        """Return all suppressions that were never triggered during analysis."""
        return [s for s in self.suppressions if not s.is_used]

    def audit_summary(self) -> dict[str, Any]:
        """Return audit summary of suppression usage."""
        total = len(self.suppressions)
        used = sum(1 for s in self.suppressions if s.is_used)
        unmatched = total - used
        expired = sum(1 for s in self.suppressions if s.is_expired())

        return {
            "total_suppressions": total,
            "used_suppressions": used,
            "unmatched_suppressions": unmatched,
            "expired_suppressions": expired,
        }
