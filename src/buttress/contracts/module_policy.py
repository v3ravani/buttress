"""Tach-compatible modular boundary policy evaluator.

Enforces explicit dependencies (depends_on, cannot_depend_on), module visibility,
and utility/unchecked module constraints.
"""

from __future__ import annotations

import time
from typing import Any, Optional, Sequence

from buttress.contracts.base import (
    IgnoreRule,
    create_unmatched_ignore_findings,
    filter_ignored_edges,
)
from buttress.domain.contract import BaseContract, ContractResult
from buttress.domain.finding import Finding, Severity, compute_finding_fingerprint
from buttress.domain.graph import DependencyGraph
from buttress.domain.policy import DeprecatedDependency, ModulePolicy


class ModulePolicyContract(BaseContract):
    """Enforces Tach-style modular boundaries across declared project modules."""

    def __init__(
        self,
        name: str = "TachModulePolicies",
        *,
        policies: Sequence[ModulePolicy | dict[str, Any]],
        ignore_imports: Optional[Sequence[str]] = None,
        unmatched_ignore_severity: Severity = Severity.WARNING,
        severity: Severity = Severity.ERROR,
        guidance: Optional[str] = None,
        rationale: Optional[str] = None,
        team_owner: Optional[str] = None,
    ) -> None:
        super().__init__(
            name,
            contract_type="module_policy",
            severity=severity,
            guidance=guidance,
            rationale=rationale,
            team_owner=team_owner,
        )
        self.ignore_imports = tuple(ignore_imports or ())
        self.unmatched_ignore_severity = unmatched_ignore_severity
        parsed_policies: list[ModulePolicy] = []
        for p in policies:
            if isinstance(p, ModulePolicy):
                parsed_policies.append(p)
            elif isinstance(p, dict):
                parsed_policies.append(
                    ModulePolicy(
                        path=p["path"],
                        depends_on=tuple(p.get("depends_on", ())),
                        cannot_depend_on=tuple(p.get("cannot_depend_on", ())),
                        visibility=tuple(p.get("visibility", ("*",))),
                        is_utility=p.get("is_utility", False),
                        is_unchecked=p.get("is_unchecked", False),
                        public_interface=(
                            tuple(p["public_interface"])
                            if p.get("public_interface") is not None
                            else None
                        ),
                        exclusive_interface=p.get("exclusive_interface", False),
                        domain=p.get("domain"),
                        deprecated_dependencies=tuple(
                            d if isinstance(d, DeprecatedDependency) else DeprecatedDependency(
                                source=d.get("source", p["path"]),
                                target=d.get("target", "*"),
                                reason=d.get("reason"),
                                remove_by=d.get("remove_by"),
                                guidance=d.get("guidance"),
                            )
                            for d in (p.get("deprecated_dependencies") or ())
                        ),
                    )
                )
            else:
                parsed_policies.append(p)
        self.policies = tuple(parsed_policies)
        # Index policies by path for quick lookup
        self._policy_map = {p.path: p for p in self.policies}

    def evaluate(self, graph: DependencyGraph, context: Any = None) -> ContractResult:
        """Evaluate modular boundary rules against the dependency graph."""
        start_time = time.time()
        findings: list[Finding] = []
        ignore_rules = [IgnoreRule(rule) for rule in self.ignore_imports]
        graph = filter_ignored_edges(graph, ignore_rules, edge_in_scope=self._is_edge_in_scope)

        self._evaluate_source_policies(graph, findings)
        self._evaluate_target_policies(graph, findings)

        findings.extend(
            create_unmatched_ignore_findings(
                ignore_rules, self.name, self.contract_type, severity=self.unmatched_ignore_severity
            )
        )
        elapsed = time.time() - start_time
        has_error = any(f.severity == Severity.ERROR for f in findings)

        return ContractResult(
            contract_name=self.name,
            contract_type=self.contract_type,
            passed=not has_error,
            findings=tuple(findings),
            execution_time_seconds=elapsed,
        )

    def _is_node_unchecked(self, module_name: str) -> bool:
        """Return True if the most specific explicit policy for module_name marks it unchecked."""
        policy = self._find_matching_policy(module_name)
        return bool(policy and policy.is_unchecked)

    def _is_edge_in_scope(self, src_node: str, tgt_node: str) -> bool:
        """Return True if (src_node, tgt_node) is governed by any non-unchecked source or target policy."""
        if src_node == tgt_node or self._is_node_unchecked(src_node):
            return False
        if any(
            not p.is_unchecked
            and p.matches_source(src_node)
            and (p.path in ("*", "**") or not p.matches_source(tgt_node))
            for p in self.policies
        ):
            return True
        target_policy = self._find_matching_policy(tgt_node)
        return bool(
            target_policy
            and not target_policy.is_unchecked
            and (target_policy.path in ("*", "**") or not target_policy.matches_source(src_node))
        )

    def _evaluate_source_policies(self, graph: DependencyGraph, findings: list[Finding]) -> None:
        """Evaluate source-side cannot_depend_on, deprecated_dependencies, and depends_on rules."""
        # Only the most specific source policy controls dependencies. Deprecation
        # directives still accumulate from every matching, checked source policy.
        effective_policies = {n: self._find_matching_policy(n) for n in graph.nodes}
        seen_deprecations: set[tuple[str, str, DeprecatedDependency]] = set()
        evaluated_sources: set[str] = set()
        for policy in self.policies:
            if policy.is_unchecked:
                continue

            governed_nodes = [
                n for n, effective_policy in effective_policies.items()
                if effective_policy is not None
                and not effective_policy.is_unchecked
                and policy.matches_source(n)
            ]

            for src_node in sorted(governed_nodes):
                governs_dependencies = (
                    effective_policies[src_node] is policy and src_node not in evaluated_sources
                )
                if governs_dependencies:
                    evaluated_sources.add(src_node)
                elif not policy.deprecated_dependencies:
                    continue

                for tgt_node in sorted(graph.direct_dependencies(src_node)):
                    # Internal dependencies within the policy module itself are always allowed
                    if tgt_node == src_node:
                        continue
                    if policy.path not in ("*", "**") and policy.matches_source(tgt_node):
                        continue

                    edge = graph.get_edge(src_node, tgt_node)
                    loc = edge.sites[0].location if edge and edge.sites else None

                    # 1. Check cannot_depend_on (explicitly forbidden)
                    if governs_dependencies and policy.forbids_dependency(tgt_node):
                        fp = compute_finding_fingerprint(
                            rule_name=self.name,
                            contract_type=self.contract_type,
                            source_module=src_node,
                            target_module=tgt_node,
                            relative_file_path=loc.file_path.as_posix() if loc else None,
                            violation_kind="cannot_depend",
                        )
                        findings.append(
                            Finding(
                                id=f"cannot_depend_{src_node}_{tgt_node}",
                                rule_name=self.name,
                                contract_type=self.contract_type,
                                severity=self.severity,
                                message=f"Prohibited dependency: '{src_node}' is explicitly forbidden from depending on '{tgt_node}' via cannot_depend_on.",
                                location=loc,
                                import_chain=(src_node, tgt_node),
                                guidance=self.guidance or f"Remove dependency on '{tgt_node}' from '{src_node}'.",
                                rationale=self.rationale,
                                team_owner=self.team_owner,
                                fingerprint=fp,
                            )
                        )
                        continue

                    # 2. Check deprecated dependencies
                    for dep_dir in policy.deprecated_dependencies:
                        dep_key = (src_node, tgt_node, dep_dir)
                        if dep_key not in seen_deprecations and dep_dir.matches(src_node, tgt_node):
                            seen_deprecations.add(dep_key)
                            is_expired = dep_dir.is_expired()
                            dep_severity = Severity.ERROR if is_expired else Severity.WARNING
                            status_msg = "Expired deprecated dependency" if is_expired else "Deprecated dependency"
                            detail = f" (Deadline: {dep_dir.remove_by})" if dep_dir.remove_by else ""
                            reason_msg = f" Reason: {dep_dir.reason}" if dep_dir.reason else ""

                            fp = compute_finding_fingerprint(
                                rule_name=self.name,
                                contract_type=self.contract_type,
                                source_module=src_node,
                                target_module=tgt_node,
                                relative_file_path=loc.file_path.as_posix() if loc else None,
                                violation_kind="deprecated_dep",
                            )
                            findings.append(
                                Finding(
                                    id=f"deprecated_dep_{src_node}_{tgt_node}",
                                    rule_name=self.name,
                                    contract_type=self.contract_type,
                                    severity=dep_severity,
                                    message=f"{status_msg}: '{src_node}' depends on '{tgt_node}' which is marked deprecated{detail}.{reason_msg}",
                                    location=loc,
                                    import_chain=(src_node, tgt_node),
                                    guidance=dep_dir.guidance or self.guidance or f"Migrate away from '{tgt_node}'.",
                                    rationale=self.rationale,
                                    team_owner=self.team_owner,
                                    fingerprint=fp,
                                )
                            )

                    if not governs_dependencies:
                        continue

                    # 3. Check depends_on (utility targets may be imported without explicit declaration unless forbidden)
                    target_policy = self._find_matching_policy(tgt_node)
                    is_target_utility = bool(target_policy and target_policy.is_utility)
                    if not is_target_utility and not policy.allows_dependency(tgt_node):
                        fp = compute_finding_fingerprint(
                            rule_name=self.name,
                            contract_type=self.contract_type,
                            source_module=src_node,
                            target_module=tgt_node,
                            relative_file_path=loc.file_path.as_posix() if loc else None,
                            violation_kind="undeclared_dep",
                        )
                        findings.append(
                            Finding(
                                id=f"undeclared_dep_{src_node}_{tgt_node}",
                                rule_name=self.name,
                                contract_type=self.contract_type,
                                severity=self.severity,
                                message=f"Undeclared dependency: '{src_node}' imports '{tgt_node}', which is not in its declared depends_on list.",
                                location=loc,
                                import_chain=(src_node, tgt_node),
                                guidance=self.guidance or f"Add '{tgt_node}' to depends_on for module '{policy.path}' or run 'buttress sync'.",
                                rationale=self.rationale,
                                team_owner=self.team_owner,
                                fingerprint=fp,
                            )
                        )

    def _evaluate_target_policies(self, graph: DependencyGraph, findings: list[Finding]) -> None:
        """Evaluate target-side visibility, interface, and private-symbol rules once per cross-boundary edge."""
        for src_node in sorted(graph.nodes):
            if self._is_node_unchecked(src_node):
                continue

            for tgt_node in sorted(graph.direct_dependencies(src_node)):
                if tgt_node == src_node:
                    continue

                target_policy = self._find_matching_policy(tgt_node)
                if not target_policy or target_policy.is_unchecked:
                    continue
                # A wildcard fallback does not define a single internal module boundary.
                if target_policy.path not in ("*", "**") and target_policy.matches_source(src_node):
                    continue

                edge = graph.get_edge(src_node, tgt_node)
                loc = edge.sites[0].location if edge and edge.sites else None

                if not target_policy.allows_dependent(src_node):
                    fp = compute_finding_fingerprint(
                        rule_name=self.name,
                        contract_type=self.contract_type,
                        source_module=src_node,
                        target_module=tgt_node,
                        relative_file_path=loc.file_path.as_posix() if loc else None,
                        violation_kind="visibility_breach",
                    )
                    findings.append(
                        Finding(
                            id=f"visibility_breach_{src_node}_{tgt_node}",
                            rule_name=self.name,
                            contract_type=self.contract_type,
                            severity=self.severity,
                            message=f"Visibility violation: '{src_node}' is not permitted to import '{tgt_node}' due to visibility restrictions on '{target_policy.path}'.",
                            location=loc,
                            import_chain=(src_node, tgt_node),
                            guidance=self.guidance or f"Update visibility rules for '{target_policy.path}' or decouple '{src_node}'.",
                            rationale=self.rationale,
                            team_owner=self.team_owner,
                            fingerprint=fp,
                        )
                    )

                if edge and edge.sites:
                    self._check_target_interfaces(src_node, tgt_node, edge, target_policy, findings)

    def _check_target_interfaces(
        self,
        src_node: str,
        tgt_node: str,
        edge: Any,
        target_policy: ModulePolicy,
        findings: list[Finding],
    ) -> None:
        """Validate public_interface, exclusive_interface, and private-symbol rules for an edge."""
        for site in edge.sites:
            sym = site.symbol
            loc_site = site.location
            # A. Explicit public_interface declared
            if target_policy.public_interface is not None:
                if sym and sym not in target_policy.public_interface:
                    fp = compute_finding_fingerprint(
                        rule_name=self.name,
                        contract_type=self.contract_type,
                        source_module=src_node,
                        target_module=tgt_node,
                        imported_symbol=sym,
                        relative_file_path=loc_site.file_path.as_posix() if loc_site else None,
                        violation_kind="public_interface",
                    )
                    findings.append(
                        Finding(
                            id=f"public_interface_{src_node}_{tgt_node}_{sym}",
                            rule_name=self.name,
                            contract_type=self.contract_type,
                            severity=self.severity,
                            message=f"Public interface violation: '{src_node}' imports unexposed symbol '{sym}' from '{tgt_node}'.",
                            location=loc_site,
                            import_chain=(src_node, tgt_node),
                            guidance=f"Only symbols in public interface ({', '.join(sorted(target_policy.public_interface))}) may be consumed from '{target_policy.path}'.",
                            fingerprint=fp,
                        )
                    )
                elif target_policy.exclusive_interface and tgt_node != target_policy.path:
                    rel_submodule = tgt_node[len(target_policy.path) + 1:] if tgt_node.startswith(f"{target_policy.path}.") else ""
                    if tgt_node in target_policy.public_interface or (rel_submodule and rel_submodule in target_policy.public_interface):
                        continue
                    fp = compute_finding_fingerprint(
                        rule_name=self.name,
                        contract_type=self.contract_type,
                        source_module=src_node,
                        target_module=tgt_node,
                        relative_file_path=loc_site.file_path.as_posix() if loc_site else None,
                        violation_kind="exclusive_interface",
                    )
                    findings.append(
                        Finding(
                            id=f"exclusive_interface_{src_node}_{tgt_node}",
                            rule_name=self.name,
                            contract_type=self.contract_type,
                            severity=self.severity,
                            message=f"Exclusive interface violation: '{src_node}' directly imports internal submodule '{tgt_node}'. External callers must import from '{target_policy.path}'.",
                            location=loc_site,
                            import_chain=(src_node, tgt_node),
                            guidance=f"Import exposed symbols directly from package root '{target_policy.path}'.",
                            fingerprint=fp,
                        )
                    )
            # B. Default Python private symbol convention: starts with underscore
            elif sym and sym.startswith("_") and not (sym.startswith("__") and sym.endswith("__")):
                fp = compute_finding_fingerprint(
                    rule_name=self.name,
                    contract_type=self.contract_type,
                    source_module=src_node,
                    target_module=tgt_node,
                    imported_symbol=sym,
                    relative_file_path=loc_site.file_path.as_posix() if loc_site else None,
                    violation_kind="private_symbol",
                )
                findings.append(
                    Finding(
                        id=f"private_symbol_{src_node}_{tgt_node}_{sym}",
                        rule_name=self.name,
                        contract_type=self.contract_type,
                        severity=Severity.WARNING,
                        message=f"Private symbol access: '{src_node}' imports private symbol '{sym}' starting with underscore from '{tgt_node}'.",
                        location=loc_site,
                        import_chain=(src_node, tgt_node),
                        guidance=f"Consume public API symbols instead of private implementation details from '{tgt_node}'.",
                        fingerprint=fp,
                    )
                )

    def _find_matching_policy(self, module_name: str) -> Optional[ModulePolicy]:
        """Find the most specific policy governing module_name."""
        best_match: Optional[ModulePolicy] = None
        wildcard_match: Optional[ModulePolicy] = None
        best_len = -1
        for policy in self.policies:
            if policy.path in ("*", "**"):
                if wildcard_match is None:
                    wildcard_match = policy
                continue
            if policy.matches_source(module_name):
                if len(policy.path) > best_len:
                    best_match = policy
                    best_len = len(policy.path)
        return best_match or wildcard_match

