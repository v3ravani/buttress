"""Generic Declarative Custom Contract Evaluator.

Allows architects and developers to author, configure, and enforce architectural
contracts declaratively via buttress.toml or the Web UI without writing Python plugins.
"""

from __future__ import annotations

import fnmatch
import re
import time
from enum import Enum
from typing import Any, Optional, Sequence

from buttress.contracts.base import (
    IgnoreRule,
    create_unmatched_ignore_findings,
    expand_module_patterns,
    filter_ignored_edges,
    matches_any_ignore_rule,
    reachable_nodes,
)
from buttress.domain.contract import BaseContract, ContractResult
from buttress.domain.finding import Finding, Severity, compute_finding_fingerprint
from buttress.domain.graph import DependencyGraph


def _matches_pattern(mod: str, pat: str, as_packages: bool) -> bool:
    """Check if module matches pattern, supporting exact match, fnmatch glob, or package hierarchy."""
    clean_pat = pat.strip()
    if mod == clean_pat or fnmatch.fnmatchcase(mod, clean_pat):
        return True
    if as_packages:
        if mod.startswith(f"{clean_pat}."):
            return True
        if clean_pat.endswith(".*"):
            root = clean_pat[:-2]
            if mod == root or mod.startswith(f"{root}."):
                return True
    return False


class DeclarativeCapability(str, Enum):
    """Supported declarative rule capabilities."""

    FORBIDDEN_DEPENDENCIES = "forbidden_dependencies"
    ALLOWED_DEPENDENCIES = "allowed_dependencies"
    MAX_DEPENDENCY_LIMIT = "max_dependency_limit"
    NAMING_CONVENTION = "naming_convention"
    MODULE_OWNERSHIP = "module_ownership"
    RESTRICTED_IMPORTS = "restricted_imports"


class DeclarativeContract(BaseContract):
    """Generic declarative architectural contract supporting diverse safe rule capabilities."""

    def __init__(
        self,
        name: str,
        *,
        contract_type: str = "custom",
        capability: str = DeclarativeCapability.FORBIDDEN_DEPENDENCIES.value,
        severity: Severity = Severity.ERROR,
        guidance: Optional[str] = None,
        rationale: Optional[str] = None,
        team_owner: Optional[str] = None,
        ignore_imports: Optional[Sequence[str]] = None,
        unmatched_ignore_severity: Severity = Severity.WARNING,
        # Capability: forbidden_dependencies
        source_pattern: Optional[str | Sequence[str]] = None,
        forbidden_pattern: Optional[str | Sequence[str]] = None,
        source_modules: Optional[Sequence[str]] = None,
        forbidden_modules: Optional[Sequence[str]] = None,
        allow_indirect: bool = False,
        as_packages: bool = True,
        exceptions: Optional[Sequence[str]] = None,
        # Capability: allowed_dependencies
        allowed_targets: Optional[Sequence[str]] = None,
        # Capability: max_dependency_limit
        module_pattern: Optional[str | Sequence[str]] = None,
        metric: Optional[str] = "efferent",  # "efferent", "afferent", "total"
        max_count: Optional[int] = None,
        # Capability: naming_convention
        required_prefix: Optional[str] = None,
        required_suffix: Optional[str] = None,
        regex_pattern: Optional[str] = None,
        match_target: Optional[str] = None,
        match_full_path: bool = False,
        # Capability: module_ownership
        ownership_map: Optional[dict[str, str]] = None,
        disallow_cross_boundary: bool = True,
        allowed_cross_boundary: Optional[Sequence[str | dict[str, str]]] = None,
        # Capability: restricted_imports
        restricted_targets: Optional[Sequence[str]] = None,
        allowed_importers: Optional[Sequence[str]] = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(
            name,
            contract_type=contract_type or "custom",
            severity=severity,
            guidance=guidance,
            rationale=rationale,
            team_owner=team_owner,
        )
        self.capability = (capability or DeclarativeCapability.FORBIDDEN_DEPENDENCIES.value).strip().lower()
        self.ignore_rules = [IgnoreRule(r) for r in (ignore_imports or [])]
        self.unmatched_ignore_severity = unmatched_ignore_severity

        # Normalize sources
        raw_sources = source_modules if source_modules is not None else (source_pattern if source_pattern is not None else kwargs.get("sources"))
        if isinstance(raw_sources, str):
            self.source_modules = tuple(s.strip() for s in re.split(r"[\n,]", raw_sources) if s.strip())
        elif raw_sources:
            self.source_modules = tuple(raw_sources)
        else:
            self.source_modules = ("*",)

        # Normalize forbidden targets
        raw_forbidden = forbidden_modules if forbidden_modules is not None else (forbidden_pattern if forbidden_pattern is not None else kwargs.get("forbidden"))
        if isinstance(raw_forbidden, str):
            self.forbidden_modules = tuple(s.strip() for s in re.split(r"[\n,]", raw_forbidden) if s.strip())
        elif raw_forbidden:
            self.forbidden_modules = tuple(raw_forbidden)
        else:
            self.forbidden_modules = ()

        self.allow_indirect = allow_indirect
        self.as_packages = as_packages
        self.exceptions = tuple(exceptions or ())

        # Capability: allowed_dependencies
        raw_allowed = allowed_targets if allowed_targets is not None else kwargs.get("allowed_modules")
        if isinstance(raw_allowed, str):
            self.allowed_targets = tuple(s.strip() for s in re.split(r"[\n,]", raw_allowed) if s.strip())
        elif raw_allowed:
            self.allowed_targets = tuple(raw_allowed)
        else:
            self.allowed_targets = ()

        # Capability: max_dependency_limit & naming_convention
        raw_modules = module_pattern if module_pattern is not None else kwargs.get("modules")
        if isinstance(raw_modules, str):
            self.module_patterns = tuple(s.strip() for s in re.split(r"[\n,]", raw_modules) if s.strip())
        elif raw_modules:
            self.module_patterns = tuple(raw_modules)
        else:
            self.module_patterns = ("*",)

        self.metric = (metric or "efferent").strip().lower()
        self.max_count = int(max_count) if max_count is not None else None

        # Capability: naming_convention
        prefix_val = required_prefix or kwargs.get("prefix")
        suffix_val = required_suffix or kwargs.get("suffix")
        self.required_prefix = prefix_val.strip() if prefix_val else None
        self.required_suffix = suffix_val.strip() if suffix_val else None
        self.regex_pattern = regex_pattern.strip() if regex_pattern else None
        if match_target is not None:
            self.match_target = str(match_target).strip().lower()
        elif match_full_path:
            self.match_target = "full_path"
        else:
            self.match_target = "leaf"

        # Capability: module_ownership
        self.ownership_map = dict(ownership_map or {})
        self.disallow_cross_boundary = disallow_cross_boundary
        self.allowed_cross_boundary = tuple(allowed_cross_boundary or ())

        # Capability: restricted_imports
        raw_restricted = restricted_targets if restricted_targets is not None else kwargs.get("restricted_modules")
        if isinstance(raw_restricted, str):
            self.restricted_targets = tuple(s.strip() for s in re.split(r"[\n,]", raw_restricted) if s.strip())
        elif raw_restricted:
            self.restricted_targets = tuple(raw_restricted)
        else:
            self.restricted_targets = ()

        raw_importers = allowed_importers if allowed_importers is not None else kwargs.get("allowed_clients")
        if isinstance(raw_importers, str):
            self.allowed_importers = tuple(s.strip() for s in re.split(r"[\n,]", raw_importers) if s.strip())
        elif raw_importers:
            self.allowed_importers = tuple(raw_importers)
        else:
            self.allowed_importers = ()

        self.extra_kwargs = kwargs
        self.validate_definition()

    def validate_definition(self) -> None:
        """Validate declarative parameters to reject invalid definitions upfront."""
        valid_caps = {c.value for c in DeclarativeCapability}
        if self.capability not in valid_caps:
            raise ValueError(
                f"Declarative contract '{self.name}' specifies unsupported capability '{self.capability}'. "
                f"Must be one of: {', '.join(sorted(valid_caps))}."
            )

        if self.capability == DeclarativeCapability.FORBIDDEN_DEPENDENCIES.value:
            if not self.forbidden_modules:
                raise ValueError(
                    f"Declarative contract '{self.name}' (forbidden_dependencies) requires 'forbidden_pattern' or 'forbidden_modules'."
                )
        elif self.capability == DeclarativeCapability.ALLOWED_DEPENDENCIES.value:
            if not self.allowed_targets:
                raise ValueError(
                    f"Declarative contract '{self.name}' (allowed_dependencies) requires non-empty 'allowed_targets'."
                )
        elif self.capability == DeclarativeCapability.MAX_DEPENDENCY_LIMIT.value:
            if self.max_count is None or self.max_count < 0:
                raise ValueError(
                    f"Declarative contract '{self.name}' (max_dependency_limit) requires a non-negative integer 'max_count'."
                )
            if self.metric not in ("efferent", "afferent", "total"):
                raise ValueError(
                    f"Declarative contract '{self.name}' (max_dependency_limit) invalid metric '{self.metric}'. Must be 'efferent', 'afferent', or 'total'."
                )
        elif self.capability == DeclarativeCapability.NAMING_CONVENTION.value:
            if not self.required_prefix and not self.required_suffix and not self.regex_pattern:
                raise ValueError(
                    f"Declarative contract '{self.name}' (naming_convention) requires at least one of 'required_prefix', 'required_suffix', or 'regex_pattern'."
                )
            if self.match_target not in ("leaf", "full_path"):
                raise ValueError(
                    f"Declarative contract '{self.name}' invalid match_target '{self.match_target}'. Must be 'leaf' or 'full_path'."
                )
            if self.regex_pattern:
                try:
                    re.compile(self.regex_pattern)
                except re.error as exc:
                    raise ValueError(f"Declarative contract '{self.name}' invalid regex '{self.regex_pattern}': {exc}") from exc
        elif self.capability == DeclarativeCapability.MODULE_OWNERSHIP.value:
            if not self.ownership_map:
                raise ValueError(
                    f"Declarative contract '{self.name}' (module_ownership) requires non-empty 'ownership_map' mapping module patterns to owner teams."
                )
        elif self.capability == DeclarativeCapability.RESTRICTED_IMPORTS.value:
            if not self.restricted_targets:
                raise ValueError(
                    f"Declarative contract '{self.name}' (restricted_imports) requires non-empty 'restricted_targets'."
                )

    def evaluate(self, graph: DependencyGraph, context: Any = None) -> ContractResult:
        """Execute declarative contract rule against the project dependency graph."""
        start_time = time.time()
        findings: list[Finding] = []
        for rule in self.ignore_rules:
            rule.matched = False

        if self.capability == DeclarativeCapability.FORBIDDEN_DEPENDENCIES.value:
            findings.extend(self._eval_forbidden(graph))
        elif self.capability == DeclarativeCapability.ALLOWED_DEPENDENCIES.value:
            findings.extend(self._eval_allowed(graph))
        elif self.capability == DeclarativeCapability.MAX_DEPENDENCY_LIMIT.value:
            findings.extend(self._eval_max_dependencies(graph))
        elif self.capability == DeclarativeCapability.NAMING_CONVENTION.value:
            findings.extend(self._eval_naming(graph))
        elif self.capability == DeclarativeCapability.MODULE_OWNERSHIP.value:
            findings.extend(self._eval_ownership(graph))
        elif self.capability == DeclarativeCapability.RESTRICTED_IMPORTS.value:
            findings.extend(self._eval_restricted_imports(graph))

        # Check unmatched ignore expressions
        findings.extend(
            create_unmatched_ignore_findings(
                self.ignore_rules,
                self.name,
                self.contract_type,
                severity=self.unmatched_ignore_severity,
            )
        )

        return ContractResult(
            contract_name=self.name,
            contract_type=self.contract_type,
            passed=len([f for f in findings if f.severity == Severity.ERROR]) == 0,
            findings=tuple(findings),
            execution_time_seconds=time.time() - start_time,
        )

    # -------------------------------------------------------------------------
    # Evaluation Engines for Each Capability
    # -------------------------------------------------------------------------

    def _eval_forbidden(self, graph: DependencyGraph) -> list[Finding]:
        findings: list[Finding] = []
        all_nodes = set(graph.nodes)
        sources = expand_module_patterns(self.source_modules, all_nodes, as_packages=self.as_packages)
        targets = expand_module_patterns(self.forbidden_modules, all_nodes, as_packages=self.as_packages)
        if self.allow_indirect:
            search_graph = graph
        else:
            from_sources = reachable_nodes(graph, sources)
            to_targets = reachable_nodes(graph, targets, reverse=True)
            search_graph = filter_ignored_edges(
                graph,
                self.ignore_rules,
                edge_in_scope=lambda src, tgt: src != tgt and src in from_sources and tgt in to_targets,
            )

        for src in sorted(sources):
            if self.allow_indirect:
                # Direct dependencies only
                for tgt in sorted(targets):
                    if src == tgt:
                        continue
                    if graph.has_edge(src, tgt):
                        if matches_any_ignore_rule(src, tgt, self.ignore_rules):
                            continue
                        if self._is_exception(src, tgt):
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
                        findings.append(
                            Finding(
                                id=f"forbidden_{src}_{tgt}",
                                rule_name=self.name,
                                contract_type=self.contract_type,
                                severity=self.severity,
                                message=f"Declarative contract violation: prohibited direct import from '{src}' to '{tgt}'.",
                                import_chain=(src, tgt),
                                location=loc,
                                guidance=self.guidance or f"Remove or invert import from '{src}' to '{tgt}'.",
                                rationale=self.rationale,
                                team_owner=self.team_owner,
                                fingerprint=fp,
                                details={
                                    "capability": self.capability,
                                    "violation_type": "forbidden_dependency",
                                    "source": src,
                                    "target": tgt,
                                },
                            )
                        )
            else:
                # Direct and indirect dependencies prohibited
                targets_set = set(targets) - {src}
                chains_map = search_graph.find_shortest_chains_to_targets(src, targets_set)
                for tgt in sorted(chains_map.keys()):
                    chain = chains_map[tgt]
                    if self._is_exception(src, tgt):
                        continue

                    first_edge = search_graph.get_edge(chain[0], chain[1])
                    loc = first_edge.sites[0].location if first_edge and first_edge.sites else None
                    fp = compute_finding_fingerprint(
                        rule_name=self.name,
                        contract_type=self.contract_type,
                        source_module=src,
                        target_module=tgt,
                        relative_file_path=loc.file_path.as_posix() if loc else None,
                    )
                    findings.append(
                        Finding(
                            id=f"forbidden_{src}_{tgt}",
                            rule_name=self.name,
                            contract_type=self.contract_type,
                            severity=self.severity,
                            message=f"Declarative contract violation: prohibited dependency chain '{' -> '.join(chain)}'.",
                            import_chain=tuple(chain),
                            location=loc,
                            guidance=self.guidance or f"Break the dependency chain from '{src}' to '{tgt}'.",
                            rationale=self.rationale,
                            team_owner=self.team_owner,
                            fingerprint=fp,
                            details={
                                "capability": self.capability,
                                "violation_type": "forbidden_dependency",
                                "source": src,
                                "target": tgt,
                                "chain": chain,
                            },
                        )
                    )
        return findings

    def _eval_allowed(self, graph: DependencyGraph) -> list[Finding]:
        findings: list[Finding] = []
        all_nodes = set(graph.nodes)
        sources = expand_module_patterns(self.source_modules, all_nodes, as_packages=self.as_packages)
        allowed = expand_module_patterns(self.allowed_targets, all_nodes, as_packages=self.as_packages)

        for src in sorted(sources):
            for tgt in sorted(graph.direct_dependencies(src)):
                if src == tgt or tgt in sources:
                    continue
                is_allowed = (
                    tgt in allowed
                    or any(
                        _matches_pattern(tgt, pat, self.as_packages)
                        for pat in self.allowed_targets
                    )
                )
                if is_allowed:
                    continue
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
                findings.append(
                    Finding(
                        id=f"disallowed_{src}_{tgt}",
                        rule_name=self.name,
                        contract_type=self.contract_type,
                        severity=self.severity,
                        message=f"Declarative contract violation: module '{src}' imports '{tgt}' which is not in allowed target set.",
                        import_chain=(src, tgt),
                        location=loc,
                        guidance=self.guidance or f"Module '{src}' is only permitted to depend on: {', '.join(sorted(self.allowed_targets))}.",
                        rationale=self.rationale,
                        team_owner=self.team_owner,
                        fingerprint=fp,
                        details={
                            "capability": self.capability,
                            "violation_type": "disallowed_dependency",
                            "source": src,
                            "target": tgt,
                            "allowed_targets": list(self.allowed_targets),
                        },
                    )
                )
        return findings

    def _eval_max_dependencies(self, graph: DependencyGraph) -> list[Finding]:
        findings: list[Finding] = []
        all_nodes = set(graph.nodes)
        targets = expand_module_patterns(self.module_patterns, all_nodes, as_packages=True)
        assert self.max_count is not None

        for mod in sorted(targets):
            efferent = len(graph.direct_dependencies(mod))
            afferent = len(graph.direct_dependents(mod))
            total = efferent + afferent

            count = efferent if self.metric == "efferent" else (afferent if self.metric == "afferent" else total)
            if count > self.max_count:
                # Attempt to extract location from first edge or module file mapping
                loc = None
                direct_deps = sorted(graph.direct_dependencies(mod))
                if direct_deps:
                    first_edge = graph.get_edge(mod, direct_deps[0])
                    if first_edge and first_edge.sites:
                        loc = first_edge.sites[0].location
                if loc is None:
                    loc = graph.get_module_location(mod)

                fp = compute_finding_fingerprint(
                    rule_name=self.name,
                    contract_type=self.contract_type,
                    source_module=mod,
                    relative_file_path=loc.file_path.as_posix() if loc else None,
                )
                findings.append(
                    Finding(
                        id=f"max_deps_{mod}",
                        rule_name=self.name,
                        contract_type=self.contract_type,
                        severity=self.severity,
                        message=f"Declarative contract violation: module '{mod}' has {count} {self.metric} dependencies, exceeding maximum limit of {self.max_count}.",
                        import_chain=(mod,),
                        location=loc,
                        guidance=self.guidance or f"Refactor '{mod}' to reduce its {self.metric} coupling below {self.max_count}.",
                        rationale=self.rationale,
                        team_owner=self.team_owner,
                        fingerprint=fp,
                        details={
                            "capability": self.capability,
                            "violation_type": "max_dependencies_exceeded",
                            "module": mod,
                            "metric": self.metric,
                            "count": count,
                            "max_count": self.max_count,
                            "targets": direct_deps,
                        },
                    )
                )
        return findings

    def _eval_naming(self, graph: DependencyGraph) -> list[Finding]:
        findings: list[Finding] = []
        all_nodes = set(graph.nodes)
        targets = expand_module_patterns(self.module_patterns, all_nodes, as_packages=True)

        for mod in sorted(targets):
            leaf = mod.split(".")[-1]
            if leaf == "__init__":
                continue
            subject = mod if self.match_target == "full_path" else leaf
            violation_reasons: list[str] = []

            if self.required_prefix and not subject.startswith(self.required_prefix):
                violation_reasons.append(f"missing prefix '{self.required_prefix}'")
            if self.required_suffix and not subject.endswith(self.required_suffix):
                violation_reasons.append(f"missing suffix '{self.required_suffix}'")
            if self.regex_pattern and not re.match(self.regex_pattern, subject):
                violation_reasons.append(f"does not match pattern '{self.regex_pattern}'")

            if violation_reasons:
                loc = None
                direct_deps = sorted(graph.direct_dependencies(mod))
                if direct_deps:
                    first_edge = graph.get_edge(mod, direct_deps[0])
                    if first_edge and first_edge.sites:
                        loc = first_edge.sites[0].location
                if loc is None:
                    loc = graph.get_module_location(mod)

                fp = compute_finding_fingerprint(
                    rule_name=self.name,
                    contract_type=self.contract_type,
                    source_module=mod,
                    relative_file_path=loc.file_path.as_posix() if loc else None,
                )
                findings.append(
                    Finding(
                        id=f"naming_{mod}",
                        rule_name=self.name,
                        contract_type=self.contract_type,
                        severity=self.severity,
                        message=f"Declarative contract violation: module '{mod}' naming violation: {', '.join(violation_reasons)}.",
                        import_chain=(mod,),
                        location=loc,
                        guidance=self.guidance or f"Rename '{mod}' to conform to naming standard.",
                        rationale=self.rationale,
                        team_owner=self.team_owner,
                        fingerprint=fp,
                        details={
                            "capability": self.capability,
                            "violation_type": "naming_violation",
                            "module": mod,
                            "leaf_name": leaf,
                            "match_target": self.match_target,
                            "subject": subject,
                            "reasons": violation_reasons,
                        },
                    )
                )
        return findings

    def _eval_ownership(self, graph: DependencyGraph) -> list[Finding]:
        findings: list[Finding] = []
        all_nodes = set(graph.nodes)

        def get_owner(mod_name: str) -> Optional[str]:
            matches = [
                (pat, owner)
                for pat, owner in self.ownership_map.items()
                if pat == mod_name or fnmatch.fnmatchcase(mod_name, pat) or mod_name.startswith(f"{pat}.")
            ]
            if not matches:
                return None
            return max(matches, key=lambda item: len(item[0]))[1]

        for src in sorted(all_nodes):
            src_owner = get_owner(src)
            if not src_owner:
                continue
            for tgt in sorted(graph.direct_dependencies(src)):
                tgt_owner = get_owner(tgt)
                if not tgt_owner or src_owner == tgt_owner:
                    continue

                is_allowed = False
                for pair in self.allowed_cross_boundary:
                    if isinstance(pair, str):
                        clean_pair = pair.strip()
                        if "->" in clean_pair:
                            p_from, p_to = [p.strip() for p in clean_pair.split("->", 1)]
                            if (p_from == src_owner or fnmatch.fnmatchcase(src_owner, p_from)) and (p_to == tgt_owner or fnmatch.fnmatchcase(tgt_owner, p_to)):
                                is_allowed = True
                                break
                    elif isinstance(pair, dict):
                        p_from = str(pair.get("from", "")).strip()
                        p_to = str(pair.get("to", "")).strip()
                        if (p_from == src_owner or fnmatch.fnmatchcase(src_owner, p_from)) and (p_to == tgt_owner or fnmatch.fnmatchcase(tgt_owner, p_to)):
                            is_allowed = True
                            break

                if not is_allowed and self.disallow_cross_boundary:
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
                    findings.append(
                        Finding(
                            id=f"ownership_{src}_{tgt}",
                            rule_name=self.name,
                            contract_type=self.contract_type,
                            severity=self.severity,
                            message=f"Declarative contract violation: unauthorized cross-boundary call from '{src}' (owner: {src_owner}) to '{tgt}' (owner: {tgt_owner}).",
                            import_chain=(src, tgt),
                            location=loc,
                            guidance=self.guidance or f"Cross-boundary dependency between '{src_owner}' and '{tgt_owner}' requires explicit authorization.",
                            rationale=self.rationale,
                            team_owner=self.team_owner or src_owner,
                            fingerprint=fp,
                            details={
                                "capability": self.capability,
                                "violation_type": "unauthorized_cross_boundary",
                                "source": src,
                                "target": tgt,
                                "source_owner": src_owner,
                                "target_owner": tgt_owner,
                            },
                        )
                    )
        return findings

    def _eval_restricted_imports(self, graph: DependencyGraph) -> list[Finding]:
        findings: list[Finding] = []
        all_nodes = set(graph.nodes)
        importers = expand_module_patterns(self.allowed_importers, all_nodes, as_packages=self.as_packages)
        restricted = expand_module_patterns(self.restricted_targets, all_nodes, as_packages=self.as_packages)
        restricted_groups = [
            expand_module_patterns((pat,), all_nodes, as_packages=self.as_packages)
            for pat in self.restricted_targets
        ]

        for src in sorted(all_nodes):
            is_importer_exempt = src in importers or any(
                _matches_pattern(src, pat, self.as_packages)
                for pat in self.allowed_importers
            )
            if is_importer_exempt:
                continue
            for tgt in sorted(graph.direct_dependencies(src)):
                is_internal = any(src in group and tgt in group for group in restricted_groups)
                if is_internal:
                    continue
                is_restricted = tgt in restricted or any(
                    _matches_pattern(tgt, pat, self.as_packages)
                    for pat in self.restricted_targets
                )
                if is_restricted:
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
                    findings.append(
                        Finding(
                            id=f"restricted_{src}_{tgt}",
                            rule_name=self.name,
                            contract_type=self.contract_type,
                            severity=self.severity,
                            message=f"Declarative contract violation: module '{src}' imports restricted target '{tgt}'.",
                            import_chain=(src, tgt),
                            location=loc,
                            guidance=self.guidance or f"Target '{tgt}' is restricted. Only allowed importers: {', '.join(sorted(self.allowed_importers))}.",
                            rationale=self.rationale,
                            team_owner=self.team_owner,
                            fingerprint=fp,
                            details={
                                "capability": self.capability,
                                "violation_type": "restricted_import",
                                "source": src,
                                "target": tgt,
                                "restricted_targets": list(self.restricted_targets),
                                "allowed_importers": list(self.allowed_importers),
                            },
                        )
                    )
        return findings

    def _is_exception(self, src: str, tgt: str) -> bool:
        normalized_pairs = {
            f"{src} -> {tgt}",
            f"{src}->{tgt}",
            f"{src} -> {tgt}".replace(" ", ""),
        }
        for exc in self.exceptions:
            clean_exc = exc.strip()
            if clean_exc in normalized_pairs or clean_exc == src:
                return True
            if "->" in clean_exc:
                e_src, e_tgt = [p.strip() for p in clean_exc.split("->", 1)]
                if (e_src == src or fnmatch.fnmatchcase(src, e_src)) and (e_tgt == tgt or fnmatch.fnmatchcase(tgt, e_tgt)):
                    return True
        return False
