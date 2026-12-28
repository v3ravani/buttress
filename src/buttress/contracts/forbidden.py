"""Forbidden dependencies contract implementation.

Asserts that defined source modules do not depend on forbidden target modules.
"""

from __future__ import annotations

import time
from typing import Any, Optional, Sequence

from buttress.contracts.base import (
    IgnoreRule,
    create_unmatched_ignore_findings,
    expand_module_patterns,
    filter_ignored_edges,
    matches_any_ignore_rule,
)
from buttress.domain.contract import BaseContract, ContractResult
from buttress.domain.finding import Finding, Severity, compute_finding_fingerprint
from buttress.domain.graph import DependencyGraph


class ForbiddenContract(BaseContract):
    """Enforces that source modules do not import forbidden target modules."""

    def __init__(
        self,
        name: str,
        *,
        source_modules: Sequence[str],
        forbidden_modules: Sequence[str],
        allow_indirect: bool = False,
        as_packages: bool = True,
        ignore_imports: Optional[Sequence[str]] = None,
        unmatched_ignore_severity: Severity = Severity.WARNING,
        severity: Severity = Severity.ERROR,
        guidance: Optional[str] = None,
        rationale: Optional[str] = None,
        team_owner: Optional[str] = None,
    ) -> None:
        super().__init__(
            name,
            contract_type="forbidden",
            severity=severity,
            guidance=guidance,
            rationale=rationale,
            team_owner=team_owner,
        )
        self.source_modules = tuple(source_modules)
        self.forbidden_modules = tuple(forbidden_modules)
        self.allow_indirect = allow_indirect
        self.as_packages = as_packages
        self.ignore_rules = [IgnoreRule(r) for r in (ignore_imports or [])]
        self.unmatched_ignore_severity = unmatched_ignore_severity

    def evaluate(self, graph: DependencyGraph, context: Any = None) -> ContractResult:
        """Evaluate forbidden dependency rules against the dependency graph."""
        start_time = time.time()
        findings: list[Finding] = []
        all_nodes = set(graph.nodes)
        for rule in self.ignore_rules:
            rule.matched = False

        sources = expand_module_patterns(self.source_modules, all_nodes, as_packages=self.as_packages)
        forbidden_targets = expand_module_patterns(self.forbidden_modules, all_nodes, as_packages=self.as_packages)
        search_graph = graph if self.allow_indirect else filter_ignored_edges(graph, self.ignore_rules)

        for src in sorted(sources):
            if self.allow_indirect:
                # Only direct dependencies are prohibited
                for tgt in sorted(forbidden_targets):
                    if src == tgt:
                        continue
                    if graph.has_edge(src, tgt):
                        if matches_any_ignore_rule(src, tgt, self.ignore_rules):
                            continue
                        edge = graph.get_edge(src, tgt)
                        loc = edge.sites[0].location if edge and edge.sites else None
                        fp = compute_finding_fingerprint(
                            rule_name=self.name,
                            contract_type=self.contract_type,
                            source_module=src,
                            target_module=tgt,
                            relative_file_path=loc.file_path.as_posix() if loc else None,
                        )
                        finding = Finding(
                            id=f"forbidden_{src}_{tgt}",
                            rule_name=self.name,
                            contract_type=self.contract_type,
                            severity=self.severity,
                            message=f"Forbidden direct import: '{src}' imports '{tgt}'.",
                            location=loc,
                            import_chain=(src, tgt),
                            guidance=self.guidance or f"Remove direct import of '{tgt}' from '{src}'.",
                            rationale=self.rationale,
                            team_owner=self.team_owner,
                            fingerprint=fp,
                        )
                        findings.append(finding)
            else:
                # Both direct and indirect dependencies are prohibited
                targets_set = set(forbidden_targets) - {src}
                chains_map = search_graph.find_shortest_chains_to_targets(src, targets_set)
                for tgt in sorted(chains_map.keys()):
                    chain = chains_map[tgt]

                    # Extract location of the first import in the chain
                    first_edge = search_graph.get_edge(chain[0], chain[1])
                    loc = first_edge.sites[0].location if first_edge and first_edge.sites else None
                    chain_str = " -> ".join(chain)
                    fp = compute_finding_fingerprint(
                        rule_name=self.name,
                        contract_type=self.contract_type,
                        source_module=src,
                        target_module=tgt,
                        relative_file_path=loc.file_path.as_posix() if loc else None,
                    )
                    finding = Finding(
                        id=f"forbidden_{src}_{tgt}",
                        rule_name=self.name,
                        contract_type=self.contract_type,
                        severity=self.severity,
                        message=f"Forbidden import chain from '{src}' to '{tgt}': {chain_str}",
                        location=loc,
                        import_chain=tuple(chain),
                        guidance=self.guidance or f"Break the dependency chain from '{src}' to '{tgt}'.",
                        rationale=self.rationale,
                        team_owner=self.team_owner,
                        fingerprint=fp,
                    )
                    findings.append(finding)

        # Append unmatched ignore findings
        unmatched_findings = create_unmatched_ignore_findings(
            self.ignore_rules,
            contract_name=self.name,
            contract_type=self.contract_type,
            severity=self.unmatched_ignore_severity,
        )
        findings.extend(unmatched_findings)

        elapsed = time.time() - start_time
        has_error = any(f.severity == Severity.ERROR for f in findings)

        return ContractResult(
            contract_name=self.name,
            contract_type=self.contract_type,
            passed=not has_error,
            findings=tuple(findings),
            execution_time_seconds=elapsed,
        )

