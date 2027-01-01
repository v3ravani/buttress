"""Base contract evaluation infrastructure and helper utilities."""

from __future__ import annotations

import fnmatch
import re
from collections import deque
from collections.abc import Callable
from typing import Any, Optional, Sequence

from buttress.domain.contract import BaseContract as BaseContract
from buttress.domain.contract import ContractResult as ContractResult
from buttress.domain.finding import Finding, Severity, compute_finding_fingerprint
from buttress.domain.graph import DependencyEdge, DependencyGraph
from buttress.domain.module import SourceLocation

__all__ = [
    "BaseContract",
    "ContractBase",
    "ContractResult",
    "IgnoreRule",
    "create_unmatched_ignore_findings",
    "expand_module_patterns",
    "filter_ignored_edges",
    "matches_any_ignore_rule",
    "reachable_nodes",
]


class IgnoreRule:
    """Represents an import ignore pattern, e.g. 'pkg.a -> pkg.b' or 'pkg.* -> pkg.db'."""

    def __init__(self, raw_rule: str) -> None:
        self.raw_rule = raw_rule.strip()
        self.matched = False

        if "->" in self.raw_rule:
            parts = self.raw_rule.split("->", 1)
            self.source_pattern = parts[0].strip()
            self.target_pattern = parts[1].strip()
        else:
            self.source_pattern = self.raw_rule
            self.target_pattern = "*"

    def matches_edge(self, source: str, target: str) -> bool:
        """Check if (source, target) dependency matches this ignore rule."""
        if not self._match_pattern(source, self.source_pattern):
            return False
        if not self._match_pattern(target, self.target_pattern):
            return False
        self.matched = True
        return True

    def _match_pattern(self, text: str, pattern: str) -> bool:
        if pattern == "*" or pattern == "**":
            return True
        if pattern == text:
            return True
        if "**" in pattern:
            regex = "^" + re.escape(pattern).replace(r"\*\*", ".*").replace(r"\*", r"[^.]+") + "$"
            return bool(re.match(regex, text))
        return fnmatch.fnmatchcase(text, pattern)


def expand_module_patterns(
    patterns: Sequence[str],
    available_nodes: set[str],
    as_packages: bool = True,
) -> set[str]:
    """Expand a list of module names or glob patterns against known graph nodes.

    When as_packages is True, package descendants are automatically included.
    When as_packages is False, only exact module matches or explicit wildcards are matched.
    """
    matched: set[str] = set()

    for pattern in patterns:
        pat = pattern.strip()
        if not pat:
            continue

        if pat == "*" or pat == "**":
            matched.update(available_nodes)
            continue

        has_wildcard = "*" in pat
        for node in available_nodes:
            if node == pat:
                matched.add(node)
            elif as_packages and node.startswith(f"{pat}."):
                matched.add(node)
            elif has_wildcard:
                if "**" in pat:
                    regex = "^" + re.escape(pat).replace(r"\*\*", ".*").replace(r"\*", r"[^.]+") + "$"
                    if re.match(regex, node):
                        matched.add(node)
                elif fnmatch.fnmatchcase(node, pat):
                    matched.add(node)

    return matched


def matches_any_ignore_rule(
    source: str,
    target: str,
    ignore_rules: Sequence[IgnoreRule],
) -> bool:
    """Return True if any ignore rule matches (source, target), evaluating every rule."""
    matched = False
    for rule in ignore_rules:
        if rule.matches_edge(source, target):
            matched = True
    return matched


def reachable_nodes(
    graph: DependencyGraph,
    starts: set[str],
    *,
    reverse: bool = False,
) -> set[str]:
    """Return all nodes in graph reachable from starts (or able to reach starts when reverse=True)."""
    visited: set[str] = {node for node in starts if node in graph.nodes}
    queue = deque(visited)
    neighbors = graph.direct_dependents if reverse else graph.direct_dependencies
    while queue:
        current = queue.popleft()
        for nxt in neighbors(current):
            if nxt not in visited:
                visited.add(nxt)
                queue.append(nxt)
    return visited


def filter_ignored_edges(
    graph: DependencyGraph,
    ignore_rules: Sequence[IgnoreRule],
    edge_in_scope: Callable[[str, str], bool] | None = None,
) -> DependencyGraph:
    """Return a graph copy omitting in-scope edges matched by ignore_rules."""
    if not ignore_rules:
        return graph

    kept_edges: dict[str, dict[str, DependencyEdge]] = {}
    for src in sorted(graph.nodes):
        targets_kept: dict[str, DependencyEdge] = {}
        for tgt in sorted(graph.direct_dependencies(src)):
            if (edge_in_scope is None or edge_in_scope(src, tgt)) and matches_any_ignore_rule(
                src, tgt, ignore_rules
            ):
                continue
            edge = graph.get_edge(src, tgt)
            if edge is not None:
                targets_kept[tgt] = edge
        if targets_kept:
            kept_edges[src] = targets_kept

    module_paths = {}
    for node in graph.nodes:
        loc = graph.get_module_location(node)
        if loc is not None:
            module_paths[node] = loc.file_path

    return DependencyGraph(nodes=set(graph.nodes), edges=kept_edges, module_paths=module_paths)


def create_unmatched_ignore_findings(
    ignore_rules: Sequence[IgnoreRule],
    contract_name: str,
    contract_type: str,
    severity: Severity = Severity.WARNING,
) -> list[Finding]:
    """Generate findings for configured ignore rules that did not match any active imports."""
    findings: list[Finding] = []
    for rule in ignore_rules:
        if not rule.matched:
            fp = compute_finding_fingerprint(
                rule_name=contract_name,
                contract_type=contract_type,
                source_module=rule.raw_rule,
            )
            finding = Finding(
                id=f"unmatched_ignore_{rule.raw_rule}",
                rule_name=contract_name,
                contract_type=contract_type,
                severity=severity,
                message=f"Configured ignore rule '{rule.raw_rule}' did not match any imported dependencies.",
                guidance="Remove the unused ignore rule from the contract configuration to keep rules clean.",
                fingerprint=fp,
            )
            findings.append(finding)
    return findings


class ContractBase(BaseContract):
    """Stable public base class for custom contract evaluators.

    Plugin authors subclass this class to implement custom architectural rules:

    Example:
        class NamingConventionContract(ContractBase):
            contract_type = "naming_convention"
            description = "Enforces that models only import DTOs or schemas."

            def __init__(self, name: str, *, prefix: str = "", **kwargs: Any) -> None:
                super().__init__(name, **kwargs)
                self.prefix = prefix

            def evaluate(self, graph: DependencyGraph, context: Any = None) -> ContractResult:
                findings = []
                for node in graph.nodes:
                    ...
                return self.create_result(passed=len(findings) == 0, findings=findings)
    """

    contract_type: str = "custom"
    description: str = ""
    required_fields: tuple[str, ...] = ()
    optional_fields: tuple[str, ...] = ()

    def __init__(
        self,
        name: str,
        *,
        contract_type: Optional[str] = None,
        severity: Severity = Severity.ERROR,
        guidance: Optional[str] = None,
        rationale: Optional[str] = None,
        team_owner: Optional[str] = None,
        ignore_imports: Optional[Sequence[str]] = None,
        **extra_kwargs: Any,
    ) -> None:
        effective_type = str(contract_type or getattr(self, "contract_type", "custom"))
        super().__init__(
            name,
            contract_type=effective_type,
            severity=severity,
            guidance=guidance,
            rationale=rationale,
            team_owner=team_owner,
        )
        self.ignore_imports = tuple(ignore_imports or ())
        self.extra_kwargs = extra_kwargs

    def create_finding(
        self,
        message: str,
        *,
        source_module: Optional[str] = None,
        target_module: Optional[str] = None,
        severity: Optional[Severity] = None,
        location: Optional[SourceLocation] = None,
        guidance: Optional[str] = None,
        rationale: Optional[str] = None,
        team_owner: Optional[str] = None,
        dependency_chain: Sequence[str] = (),
    ) -> Finding:
        """Helper to create a standard normalized Finding with stable fingerprint."""
        chain: list[str] = list(dependency_chain)
        if not chain:
            if source_module and target_module:
                chain = [source_module, target_module]
            elif source_module:
                chain = [source_module]

        src = source_module or (chain[0] if chain else "")
        tgt = target_module or (chain[-1] if len(chain) > 1 else "")
        fp = compute_finding_fingerprint(
            rule_name=self.name,
            contract_type=self.contract_type,
            source_module=src,
            target_module=tgt if tgt else None,
            relative_file_path=str(location.file_path) if location and location.file_path else None,
        )
        return Finding(
            id=f"{self.contract_type}_{fp[:12]}",
            rule_name=self.name,
            contract_type=self.contract_type,
            severity=severity or self.severity,
            message=message,
            guidance=guidance or self.guidance or "Review dependency relationship according to policy.",
            rationale=rationale or self.rationale,
            team_owner=team_owner or self.team_owner,
            location=location,
            import_chain=tuple(chain),
            fingerprint=fp,
        )

    def create_result(
        self,
        passed: bool,
        findings: Sequence[Finding] = (),
        warnings: Sequence[str] = (),
        execution_time_seconds: float = 0.0,
        metadata: Optional[dict[str, Any]] = None,
    ) -> ContractResult:
        """Helper to construct an immutable ContractResult."""
        return ContractResult(
            contract_name=self.name,
            contract_type=self.contract_type,
            passed=passed,
            findings=tuple(findings),
            warnings=tuple(warnings),
            execution_time_seconds=execution_time_seconds,
            metadata=metadata or {},
        )
