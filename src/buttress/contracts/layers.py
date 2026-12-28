"""Layered architecture contract implementation.

Enforces downward-only dependency relationships between architectural layers,
with support for containers, optional layers, exhaustive layer validation,
closed layers (adjacent-only traversal), and multi-dimensional orthogonal layer planes.
"""

from __future__ import annotations

import fnmatch
import time
from typing import Any, Dict, List, Optional, Sequence, Set, Union

from buttress.contracts.base import (
    IgnoreRule,
    create_unmatched_ignore_findings,
    expand_module_patterns,
    matches_any_ignore_rule,
)
from buttress.domain.contract import BaseContract, ContractResult
from buttress.domain.finding import Finding, Severity, compute_finding_fingerprint
from buttress.domain.graph import DependencyGraph


class LayerDefinition:
    """Represents a single layer entry which may consist of multiple sibling submodules."""

    def __init__(self, index: int, raw_layer: Union[str, Sequence[str]]) -> None:
        self.index = index
        if isinstance(raw_layer, str):
            self.modules: tuple[str, ...] = (raw_layer.strip(),)
        else:
            self.modules = tuple(m.strip() for m in raw_layer)

    @property
    def display_name(self) -> str:
        if len(self.modules) == 1:
            return self.modules[0]
        return f"({', '.join(self.modules)})"

    @property
    def name(self) -> str:
        return self.display_name

    def contains(self, module_name: str) -> bool:
        """Check if module_name matches any module pattern in this layer."""
        for mod in self.modules:
            if module_name == mod or module_name.startswith(f"{mod}."):
                return True
        return False


class DimensionDefinition:
    """Represents an orthogonal architectural layer dimension (e.g. Technical vs Domain)."""

    def __init__(
        self,
        name: str,
        layers: Sequence[Union[str, Sequence[str]]],
        containers: Optional[Sequence[str]] = None,
        optional_layers: Optional[Sequence[str]] = None,
        exhaustive: bool = False,
        exhaustive_ignores: Optional[Sequence[str]] = None,
        closed: bool = False,
    ) -> None:
        self.name = name.strip()
        self.layer_defs = [LayerDefinition(idx, lyr) for idx, lyr in enumerate(layers)]
        self.containers = tuple(containers or ())
        self.optional_layers = set(optional_layers or ())
        self.exhaustive = exhaustive
        self.exhaustive_ignores = set(exhaustive_ignores or ())
        self.closed = closed


class LayersContract(BaseContract):
    """Enforces downward-only architectural layers across 1D hierarchies or multi-dimensional planes."""

    def __init__(
        self,
        name: str,
        *,
        layers: Optional[Sequence[Union[str, Sequence[str]]]] = None,
        containers: Optional[Sequence[str]] = None,
        optional_layers: Optional[Sequence[str]] = None,
        exhaustive: bool = False,
        exhaustive_ignores: Optional[Sequence[str]] = None,
        closed: bool = False,
        dimensions: Optional[Union[Sequence[Any], Dict[str, Any]]] = None,
        ignore_imports: Optional[Sequence[str]] = None,
        unmatched_ignore_severity: Severity = Severity.WARNING,
        severity: Severity = Severity.ERROR,
        guidance: Optional[str] = None,
        rationale: Optional[str] = None,
        team_owner: Optional[str] = None,
    ) -> None:
        super().__init__(
            name,
            contract_type="layers",
            severity=severity,
            guidance=guidance,
            rationale=rationale,
            team_owner=team_owner,
        )
        self.layer_defs = [LayerDefinition(idx, lyr) for idx, lyr in enumerate(layers or ())]
        self.containers = tuple(containers or ())
        self.optional_layers = set(optional_layers or ())
        self.exhaustive = exhaustive
        self.exhaustive_ignores = set(exhaustive_ignores or ())
        self.closed = closed
        self.ignore_rules = [IgnoreRule(r) for r in (ignore_imports or [])]
        self.unmatched_ignore_severity = unmatched_ignore_severity

        # Parse multi-dimensional layer planes if configured
        self.dimension_defs: list[DimensionDefinition] = []
        if dimensions:
            if isinstance(dimensions, dict):
                for dim_name, dim_layers in dimensions.items():
                    if isinstance(dim_layers, dict):
                        self.dimension_defs.append(
                            DimensionDefinition(
                                name=dim_name,
                                layers=dim_layers.get("layers", []),
                                containers=dim_layers.get("containers", []),
                                optional_layers=dim_layers.get("optional_layers", []),
                                exhaustive=dim_layers.get("exhaustive", False),
                                exhaustive_ignores=dim_layers.get("exhaustive_ignores", []),
                                closed=dim_layers.get("closed", False),
                            )
                        )
                    else:
                        self.dimension_defs.append(
                            DimensionDefinition(
                                name=dim_name,
                                layers=dim_layers,
                            )
                        )
            elif isinstance(dimensions, (list, tuple)):
                for d in dimensions:
                    if hasattr(d, "name") and hasattr(d, "layers"):
                        self.dimension_defs.append(
                            DimensionDefinition(
                                name=d.name,
                                layers=d.layers,
                                containers=getattr(d, "containers", None),
                                optional_layers=getattr(d, "optional_layers", None),
                                exhaustive=getattr(d, "exhaustive", False),
                                exhaustive_ignores=getattr(d, "exhaustive_ignores", None),
                                closed=getattr(d, "closed", False),
                            )
                        )
                    elif isinstance(d, dict):
                        self.dimension_defs.append(
                            DimensionDefinition(
                                name=d.get("name", "unnamed"),
                                layers=d.get("layers", []),
                                containers=d.get("containers", None),
                                optional_layers=d.get("optional_layers", None),
                                exhaustive=d.get("exhaustive", False),
                                exhaustive_ignores=d.get("exhaustive_ignores", None),
                                closed=d.get("closed", False),
                            )
                        )

    @property
    def layers(self) -> list[str]:
        """Return list of declared layer names."""
        return [ld.name for ld in self.layer_defs]

    def evaluate(self, graph: DependencyGraph, context: Any = None) -> ContractResult:
        """Evaluate layered architecture rules against the dependency graph."""
        start_time = time.time()
        findings: list[Finding] = []
        all_nodes = set(graph.nodes)
        for rule in self.ignore_rules:
            rule.matched = False

        # 1. Evaluate multi-dimensional planes if defined
        if self.dimension_defs:
            for dim in self.dimension_defs:
                self._evaluate_dimension(dim, graph, all_nodes, findings)

        # 2. Evaluate standard 1D layer hierarchy if layers are defined
        if self.layer_defs:
            self._evaluate_1d_layers(graph, all_nodes, findings)

        # 3. Append unmatched ignore findings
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

    @staticmethod
    def _is_exhaustive_ignored(full_name: str, rel_name: str, ignores: Set[str]) -> bool:
        """Check whether a module or container-relative path matches any exhaustive_ignores entry."""
        for ig in ignores:
            if rel_name == ig or full_name == ig:
                return True
            if rel_name.startswith(f"{ig}.") or full_name.startswith(f"{ig}."):
                return True
            if "*" in ig and (fnmatch.fnmatch(rel_name, ig) or fnmatch.fnmatch(full_name, ig)):
                return True
        return False

    def _collect_exhaustive_findings(
        self,
        *,
        container: str,
        all_nodes: Set[str],
        assigned_nodes: Dict[str, int],
        exhaustive_ignores: Set[str],
        graph: DependencyGraph,
        findings: List[Finding],
        dimension_name: Optional[str] = None,
    ) -> None:
        """Report unassigned modules within scope without collapsing distinct subtrees onto shared ancestors."""
        scope_nodes = {n for n in all_nodes if n.startswith(f"{container}.")} if container else all_nodes
        unassigned_roots: list[str] = []

        for c_node in sorted(scope_nodes):
            if c_node in assigned_nodes:
                continue
            # Structural parent namespaces of assigned layer modules (e.g. 'myapp' for 'myapp.api') are not unassigned leaves
            if any(assigned.startswith(f"{c_node}.") for assigned in assigned_nodes):
                continue

            rel = c_node[len(container) + 1 :] if container else c_node
            if self._is_exhaustive_ignored(c_node, rel, exhaustive_ignores):
                continue
            if any(c_node.startswith(f"{root}.") for root in unassigned_roots):
                continue
            unassigned_roots.append(c_node)

            loc = graph.get_module_location(c_node)
            fp = compute_finding_fingerprint(
                rule_name=self.name,
                contract_type=self.contract_type,
                source_module=c_node,
                relative_file_path=loc.file_path.as_posix() if loc else None,
            )
            scope_desc = f" in container '{container}'" if container else ""
            if dimension_name:
                finding_id = f"unassigned_layer_{dimension_name}_{c_node}"
                message = f"Exhaustive layer breach in dimension '{dimension_name}': module '{c_node}' does not belong to any configured layer{scope_desc}."
                guidance = f"Assign the module to a layer in dimension '{dimension_name}' or add it to exhaustive_ignores."
            else:
                finding_id = f"unassigned_layer_{c_node}"
                message = f"Exhaustive layer breach: module '{c_node}' does not belong to any configured layer{scope_desc}."
                guidance = "Assign the module to a layer or add it to exhaustive_ignores."

            findings.append(
                Finding(
                    id=finding_id,
                    rule_name=self.name,
                    contract_type=self.contract_type,
                    severity=self.severity,
                    message=message,
                    location=loc,
                    import_chain=(c_node,),
                    guidance=guidance,
                    fingerprint=fp,
                )
            )

    def _evaluate_dimension(
        self,
        dim: DimensionDefinition,
        graph: DependencyGraph,
        all_nodes: Set[str],
        findings: List[Finding],
    ) -> None:
        """Evaluate architectural constraints within a single orthogonal dimension."""
        container_list = list(dim.containers) if dim.containers else [""]
        node_to_idx: dict[str, int] = {}

        for container in container_list:
            prefix = f"{container}." if container else ""

            # Check optional layer existence
            for l_def in dim.layer_defs:
                for mod_stem in l_def.modules:
                    full_name = f"{prefix}{mod_stem}"
                    matched = expand_module_patterns([full_name], all_nodes)
                    if not matched and mod_stem not in dim.optional_layers:
                        fp = compute_finding_fingerprint(
                            rule_name=self.name,
                            contract_type=self.contract_type,
                            source_module=full_name,
                        )
                        findings.append(
                            Finding(
                                id=f"missing_layer_{dim.name}_{full_name}",
                                rule_name=self.name,
                                contract_type=self.contract_type,
                                severity=self.severity,
                                message=f"Required layer module '{full_name}' in dimension '{dim.name}' was not found in the project.",
                                guidance=f"Create the layer module or mark it as an optional layer in dimension '{dim.name}'.",
                                fingerprint=fp,
                            )
                        )
                    for n in matched:
                        node_to_idx[n] = l_def.index

            # Check exhaustive coverage within this container
            if dim.exhaustive:
                self._collect_exhaustive_findings(
                    container=container,
                    all_nodes=all_nodes,
                    assigned_nodes=node_to_idx,
                    exhaustive_ignores=dim.exhaustive_ignores,
                    graph=graph,
                    findings=findings,
                    dimension_name=dim.name,
                )

        # Evaluate dependency directions between layers in this dimension across all mapped modules
        for src_node, src_idx in node_to_idx.items():
            dependencies = graph.direct_dependencies(src_node)
            for tgt_node in sorted(dependencies):
                tgt_idx = node_to_idx.get(tgt_node)
                if tgt_idx is None:
                    continue

                # Check ignore rules
                if matches_any_ignore_rule(src_node, tgt_node, self.ignore_rules):
                    continue

                src_layer_def = dim.layer_defs[src_idx]
                tgt_layer_def = dim.layer_defs[tgt_idx]
                edge = graph.get_edge(src_node, tgt_node)
                loc = edge.sites[0].location if edge and edge.sites else None

                # Upward import: tgt_idx < src_idx
                if tgt_idx < src_idx:
                    fp = compute_finding_fingerprint(
                        rule_name=self.name,
                        contract_type=self.contract_type,
                        source_module=src_node,
                        target_module=tgt_node,
                        relative_file_path=loc.file_path.as_posix() if loc else None,
                    )
                    findings.append(
                        Finding(
                            id=f"layer_upward_{dim.name}_{src_node}_{tgt_node}",
                            rule_name=self.name,
                            contract_type=self.contract_type,
                            severity=self.severity,
                            message=f"Layer breach in dimension '{dim.name}': lower layer module '{src_node}' ({src_layer_def.display_name}) illegally imports from higher layer '{tgt_node}' ({tgt_layer_def.display_name}).",
                            location=loc,
                            import_chain=(src_node, tgt_node),
                            guidance=self.guidance or f"Dependencies in dimension '{dim.name}' must flow downward only: {tgt_layer_def.display_name} -> {src_layer_def.display_name}.",
                            rationale=self.rationale,
                            team_owner=self.team_owner,
                            fingerprint=fp,
                        )
                    )

                # Same-layer imports (tgt_idx == src_idx) are permitted within the same architectural layer
                elif tgt_idx == src_idx:
                    pass

                # Closed layer breach: jumping over intermediate layer
                elif dim.closed and tgt_idx > src_idx + 1:
                    fp = compute_finding_fingerprint(
                        rule_name=self.name,
                        contract_type=self.contract_type,
                        source_module=src_node,
                        target_module=tgt_node,
                        relative_file_path=loc.file_path.as_posix() if loc else None,
                    )
                    findings.append(
                        Finding(
                            id=f"layer_closed_{dim.name}_{src_node}_{tgt_node}",
                            rule_name=self.name,
                            contract_type=self.contract_type,
                            severity=self.severity,
                            message=f"Closed layer breach in dimension '{dim.name}': module '{src_node}' ({src_layer_def.display_name}) jumps over intermediate layers to import '{tgt_node}' ({tgt_layer_def.display_name}). Imports allowed only to adjacent lower layer.",
                            location=loc,
                            import_chain=(src_node, tgt_node),
                            guidance=self.guidance or "In a closed layer architecture, imports may only target the immediately adjacent lower layer.",
                            rationale=self.rationale,
                            team_owner=self.team_owner,
                            fingerprint=fp,
                        )
                    )

    def _evaluate_1d_layers(
        self,
        graph: DependencyGraph,
        all_nodes: Set[str],
        findings: List[Finding],
    ) -> None:
        """Evaluate standard 1D layer hierarchy."""
        container_list = list(self.containers) if self.containers else [""]

        for container in container_list:
            prefix = f"{container}." if container else ""

            # Check optional layers existence if requested
            for l_def in self.layer_defs:
                for mod_stem in l_def.modules:
                    full_name = f"{prefix}{mod_stem}"
                    matched = expand_module_patterns([full_name], all_nodes)
                    if not matched and mod_stem not in self.optional_layers:
                        fp = compute_finding_fingerprint(
                            rule_name=self.name,
                            contract_type=self.contract_type,
                            source_module=full_name,
                        )
                        findings.append(
                            Finding(
                                id=f"missing_layer_{full_name}",
                                rule_name=self.name,
                                contract_type=self.contract_type,
                                severity=self.severity,
                                message=f"Required layer module '{full_name}' was not found in the project.",
                                guidance="Create the layer module or mark it as an optional layer.",
                                fingerprint=fp,
                            )
                        )

            # Map active nodes to their assigned layer index
            node_to_layer_index: dict[str, int] = {}
            for l_def in self.layer_defs:
                for mod_stem in l_def.modules:
                    full_pattern = f"{prefix}{mod_stem}"
                    matched_nodes = expand_module_patterns([full_pattern], all_nodes)
                    for n in matched_nodes:
                        node_to_layer_index[n] = l_def.index

            # Check exhaustive coverage within container
            if self.exhaustive:
                self._collect_exhaustive_findings(
                    container=container,
                    all_nodes=all_nodes,
                    assigned_nodes=node_to_layer_index,
                    exhaustive_ignores=self.exhaustive_ignores,
                    graph=graph,
                    findings=findings,
                )

            # Evaluate dependency directions between layers
            for src_node, src_idx in node_to_layer_index.items():
                dependencies = graph.direct_dependencies(src_node)
                for tgt_node in sorted(dependencies):
                    tgt_idx = node_to_layer_index.get(tgt_node)
                    if tgt_idx is None:
                        continue

                    # Check if ignored
                    if matches_any_ignore_rule(src_node, tgt_node, self.ignore_rules):
                        continue

                    src_layer_def = self.layer_defs[src_idx]
                    tgt_layer_def = self.layer_defs[tgt_idx]
                    edge = graph.get_edge(src_node, tgt_node)
                    loc = edge.sites[0].location if edge and edge.sites else None

                    if tgt_idx == src_idx:
                        # Intra-layer imports within the same layer are permitted
                        pass
                    elif tgt_idx < src_idx:
                        # Upward import: tgt_idx < src_idx
                        fp = compute_finding_fingerprint(
                            rule_name=self.name,
                            contract_type=self.contract_type,
                            source_module=src_node,
                            target_module=tgt_node,
                            relative_file_path=loc.file_path.as_posix() if loc else None,
                        )
                        findings.append(
                            Finding(
                                id=f"layer_upward_{src_node}_{tgt_node}",
                                rule_name=self.name,
                                contract_type=self.contract_type,
                                severity=self.severity,
                                message=f"Layer breach: lower layer module '{src_node}' ({src_layer_def.display_name}) illegally imports from higher layer '{tgt_node}' ({tgt_layer_def.display_name}).",
                                location=loc,
                                import_chain=(src_node, tgt_node),
                                guidance=self.guidance or f"Dependencies must flow downward only: {tgt_layer_def.display_name} -> {src_layer_def.display_name}.",
                                rationale=self.rationale,
                                team_owner=self.team_owner,
                                fingerprint=fp,
                            )
                        )
                    elif self.closed and tgt_idx > src_idx + 1:
                        # Closed layer breach: skipping intermediate layer
                        fp = compute_finding_fingerprint(
                            rule_name=self.name,
                            contract_type=self.contract_type,
                            source_module=src_node,
                            target_module=tgt_node,
                            relative_file_path=loc.file_path.as_posix() if loc else None,
                        )
                        findings.append(
                            Finding(
                                id=f"layer_closed_{src_node}_{tgt_node}",
                                rule_name=self.name,
                                contract_type=self.contract_type,
                                severity=self.severity,
                                message=f"Closed layer breach: module '{src_node}' ({src_layer_def.display_name}) jumps over intermediate layers to import '{tgt_node}' ({tgt_layer_def.display_name}). Imports allowed only to adjacent lower layer.",
                                location=loc,
                                import_chain=(src_node, tgt_node),
                                guidance=self.guidance or "In a closed layer architecture, imports may only target the immediately adjacent lower layer.",
                                rationale=self.rationale,
                                team_owner=self.team_owner,
                                fingerprint=fp,
                            )
                        )
