"""Mermaid diagram exporter.

Generates Markdown-compatible Mermaid flowchart diagrams from DependencyGraph.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter

from buttress.domain.graph import DependencyGraph


def _sanitize_id(name: str) -> str:
    """Convert dotted module name to safe Mermaid identifier."""
    return "m_" + re.sub(r"[^a-zA-Z0-9_]", "_", name)


def _build_node_id_map(nodes: list[str]) -> dict[str, str]:
    """Assign deterministic, collision-free Mermaid node IDs for all module names."""
    base_ids = {node: _sanitize_id(node) for node in nodes}
    base_counts = Counter(base_ids.values())
    used_ids: set[str] = set()
    id_map: dict[str, str] = {}

    for node in nodes:
        base = base_ids[node]
        if base_counts[base] == 1 and base not in used_ids:
            candidate = base
        else:
            digest = hashlib.sha256(node.encode("utf-8")).hexdigest()[:8]
            candidate = f"{base}_{digest}"
            suffix = 1
            while candidate in used_ids:
                candidate = f"{base}_{digest}_{suffix}"
                suffix += 1
        used_ids.add(candidate)
        id_map[node] = candidate

    return id_map


def export_mermaid(
    graph: DependencyGraph,
    *,
    direction: str = "TD",
    include_edge_weights: bool = True,
) -> str:
    """Serialize DependencyGraph into a Mermaid flowchart string."""
    lines: list[str] = [f"flowchart {direction}"]
    sorted_nodes = sorted(graph.nodes)
    node_ids = _build_node_id_map(sorted_nodes)

    # Declare node labels
    for node in sorted_nodes:
        node_id = node_ids[node]
        escaped_label = (
            node.replace("#", "#35;")
            .replace('"', "#quot;")
            .replace("\r\n", "#10;")
            .replace("\r", "#10;")
            .replace("\n", "#10;")
        )
        lines.append(f'    {node_id}["{escaped_label}"]')

    # Declare edges
    for src in sorted_nodes:
        direct_deps = sorted(graph.direct_dependencies(src))
        src_id = node_ids[src]
        for tgt in direct_deps:
            tgt_id = node_ids.get(tgt) or _sanitize_id(tgt)
            edge = graph.get_edge(src, tgt)

            if edge and edge.is_type_checking_only:
                lines.append(f"    {src_id} -.-> {tgt_id}")
            elif edge and include_edge_weights and edge.count > 1:
                lines.append(f'    {src_id} -- "{edge.count}" --> {tgt_id}')
            else:
                lines.append(f"    {src_id} --> {tgt_id}")

    return "\n".join(lines) + "\n"

