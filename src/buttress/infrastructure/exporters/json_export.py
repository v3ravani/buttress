"""JSON graph and finding report exporter.

Produces machine-readable JSON payloads for graph structure and check findings.
"""

from __future__ import annotations

import json
from typing import Any, Sequence

from buttress.domain.contract import EvaluationSummary
from buttress.domain.finding import Finding, Severity
from buttress.domain.graph import DependencyGraph


def export_graph_json(graph: DependencyGraph, *, indent: int = 2) -> str:
    """Serialize full DependencyGraph to formatted JSON string."""
    return json.dumps(graph.to_dict(), indent=indent)


def export_report_json(
    findings: Sequence[Finding],
    summary: EvaluationSummary,
    *,
    indent: int = 2,
) -> str:
    """Serialize evaluation findings and summary statistics to JSON string."""
    findings_by_severity = {severity.value: 0 for severity in Severity}
    for finding in findings:
        findings_by_severity[finding.severity.value] += 1
    payload: dict[str, Any] = {
        "passed": summary.passed,
        "total_contracts": summary.total_contracts,
        "passed_contracts": summary.passed_contracts,
        "failed_contracts": summary.failed_contracts,
        "total_findings": len(findings),
        "findings_by_severity": findings_by_severity,
        "execution_time_seconds": summary.total_execution_time_seconds,
        "findings": [f.to_dict() for f in findings],
    }
    return json.dumps(payload, indent=indent)

