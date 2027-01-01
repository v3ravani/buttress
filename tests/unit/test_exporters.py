"""Unit tests for DOT, Mermaid, JSON, and SARIF 2.1.0 exporters."""

import json
import re
from pathlib import Path

from buttress.domain.contract import ContractResult, EvaluationSummary
from buttress.domain.finding import Finding, Severity
from buttress.domain.graph import DependencyEdge, DependencyGraph
from buttress.domain.import_statement import ImportKind, ImportStatement
from buttress.domain.module import SourceLocation
from buttress.infrastructure.exporters.dot import export_graphviz_dot
from buttress.infrastructure.exporters.json_export import (
    export_graph_json,
    export_report_json,
)
from buttress.infrastructure.exporters.mermaid import export_mermaid
from buttress.infrastructure.exporters.sarif import export_sarif


class TestExporters:
    def test_dot_export(self, simple_graph: DependencyGraph) -> None:
        dot_str = export_graphviz_dot(simple_graph)
        assert 'digraph "ButtressDependencyGraph" {' in dot_str
        assert '"myapp.interfaces" -> "myapp.services"' in dot_str
        assert '"myapp.services" -> "myapp.domain"' in dot_str
        assert dot_str.endswith("}\n")

    def test_dot_export_escapes_graph_names_and_node_identifiers(self) -> None:
        source = r'folder\"source'
        target = 'quoted"name'

        graph = DependencyGraph(
            nodes={source, target},
            edges={
                source: {
                    target: DependencyEdge(source=source, target=target),
                }
            },
        )

        dot_str = export_graphviz_dot(graph, graph_name=r'my-"graph\name')

        assert r'digraph "my-\"graph\\name" {' in dot_str
        assert r'    "folder\\\"source";' in dot_str
        assert r'    "quoted\"name";' in dot_str
        assert r'    "folder\\\"source" -> "quoted\"name";' in dot_str

    def test_mermaid_export(self, simple_graph: DependencyGraph) -> None:
        mermaid_str = export_mermaid(simple_graph)
        assert "flowchart TD" in mermaid_str
        assert 'm_myapp_interfaces["myapp.interfaces"]' in mermaid_str
        assert "m_myapp_interfaces --> m_myapp_services" in mermaid_str

    def test_mermaid_export_escapes_quotes_in_labels(self) -> None:
        graph = DependencyGraph(nodes={'a"b'}, edges={})

        mermaid_str = export_mermaid(graph)

        assert 'm_a_b["a#quot;b"]' in mermaid_str

    def test_mermaid_distinct_ids_for_dotted_and_underscore_modules(self) -> None:
        stmts = [
            ImportStatement(
                source_module="foo.bar",
                target_module="foo_bar",
                kind=ImportKind.DIRECT,
                location=SourceLocation(Path("foo/bar.py"), 1, 0),
            ),
            ImportStatement(
                source_module="foo_bar",
                target_module="a-b",
                kind=ImportKind.DIRECT,
                location=SourceLocation(Path("foo_bar.py"), 2, 0),
            ),
            ImportStatement(
                source_module="a.b",
                target_module="other.mod",
                kind=ImportKind.DIRECT,
                location=SourceLocation(Path("a/b.py"), 3, 0),
            ),
        ]
        graph = DependencyGraph.from_import_statements(stmts, extra_nodes={"a_b"})

        mermaid_str = export_mermaid(graph)
        assert mermaid_str == export_mermaid(graph)

        node_defs = re.findall(r'^\s+(m_[A-Za-z0-9_]+)\["([^"]+)"\]$', mermaid_str, flags=re.MULTILINE)
        ids_by_label = {label: node_id for node_id, label in node_defs}

        assert set(ids_by_label.keys()) == {"foo.bar", "foo_bar", "a-b", "a.b", "a_b", "other.mod"}
        assert len(set(ids_by_label.values())) == 6
        assert ids_by_label["other.mod"] == "m_other_mod"
        assert f'{ids_by_label["foo.bar"]} --> {ids_by_label["foo_bar"]}' in mermaid_str
        assert f'{ids_by_label["foo_bar"]} --> {ids_by_label["a-b"]}' in mermaid_str
        assert f'{ids_by_label["a.b"]} --> m_other_mod' in mermaid_str

    def test_json_graph_export(self, simple_graph: DependencyGraph) -> None:
        json_str = export_graph_json(simple_graph)
        data = json.loads(json_str)
        assert data["node_count"] == 4
        assert data["edge_count"] == 3
        assert len(data["nodes"]) == 4

    def test_sarif_export(self) -> None:
        loc = SourceLocation(Path("src/app/core.py"), 42, 5)
        finding = Finding(
            id="viol_01",
            rule_name="LayerCheck",
            contract_type="layers",
            severity=Severity.ERROR,
            message="Layer breach: core cannot import api",
            location=loc,
            import_chain=("app.core", "app.api"),
            rationale="Domain core must remain decoupled from presentation layer.",
            team_owner="Core Architecture",
        )

        sarif_str = export_sarif([finding])
        data = json.loads(sarif_str)

        assert data["version"] == "2.1.0"
        assert len(data["runs"]) == 1
        driver = data["runs"][0]["tool"]["driver"]
        assert driver["name"] == "buttress"
        assert len(driver["rules"]) == 1
        assert driver["rules"][0]["id"] == "LayerCheck"

        results = data["runs"][0]["results"]
        assert len(results) == 1
        res = results[0]
        assert res["ruleId"] == "LayerCheck"
        assert res["level"] == "error"
        assert res["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] == "src/app/core.py"
        assert res["locations"][0]["physicalLocation"]["region"]["startLine"] == 42

    def test_sarif_code_flows_conform_to_oasis_2_1_0_schema(self) -> None:
        """Issue #18: threadFlowLocation entries must use executionOrder + location.message.text (no step/top-level message)."""
        loc = SourceLocation(Path("src/app/ui.py"), 10, 0, end_line=10, end_column=18)
        chain = ("app.ui", "app.services", "app.db")
        finding = Finding(
            id="viol_chain",
            rule_name="NoUiToDb",
            contract_type="forbidden",
            severity=Severity.WARNING,
            message="Forbidden import chain from 'app.ui' to 'app.db'",
            location=loc,
            import_chain=chain,
        )

        data = json.loads(export_sarif([finding]))
        assert set(data.keys()) == {"$schema", "version", "runs"}
        assert data["version"] == "2.1.0"

        run = data["runs"][0]
        assert set(run.keys()) == {"tool", "results"}
        result = run["results"][0]
        assert result["level"] == "warning"

        # Strict OASIS SARIF 2.1.0 allowed keys check on codeFlows -> threadFlows -> threadFlowLocation
        allowed_code_flow_keys = {"message", "threadFlows", "properties"}
        allowed_thread_flow_keys = {"id", "message", "initialState", "immutableState", "locations", "properties"}
        allowed_tfl_keys = {
            "index",
            "location",
            "stack",
            "kinds",
            "taxa",
            "module",
            "state",
            "nestingLevel",
            "executionOrder",
            "executionTimeUtc",
            "importance",
            "webRequest",
            "webResponse",
            "properties",
        }
        allowed_location_keys = {"id", "physicalLocation", "logicalLocations", "message", "annotations", "relationships", "properties"}

        code_flows = result["codeFlows"]
        assert len(code_flows) == 1
        assert set(code_flows[0].keys()) <= allowed_code_flow_keys
        thread_flows = code_flows[0]["threadFlows"]
        assert len(thread_flows) == 1
        assert set(thread_flows[0].keys()) <= allowed_thread_flow_keys

        tfls = thread_flows[0]["locations"]
        assert len(tfls) == len(chain)
        for idx, (tfl, mod) in enumerate(zip(tfls, chain, strict=True)):
            assert set(tfl.keys()) <= allowed_tfl_keys
            assert "step" not in tfl
            assert "message" not in tfl
            assert tfl["executionOrder"] == idx + 1
            assert set(tfl["location"].keys()) <= allowed_location_keys
            assert tfl["location"]["message"] == {"text": f"Module: {mod}"}
            if idx == 0:
                assert tfl["location"]["physicalLocation"]["artifactLocation"]["uri"] == "src/app/ui.py"
                assert tfl["location"]["physicalLocation"]["region"]["startLine"] == 10
                assert tfl["location"]["physicalLocation"]["region"]["startColumn"] == 1
                assert tfl["location"]["physicalLocation"]["region"]["endColumn"] == 19

    def test_sarif_converts_zero_based_columns_to_one_based_coordinates(self) -> None:
        f_zero = Finding(
            id="viol_col0",
            rule_name="LayerCheck",
            contract_type="layers",
            severity=Severity.ERROR,
            message="Col 0 violation",
            location=SourceLocation(Path("src/a.py"), 3, 0),
            import_chain=("app.a", "app.b"),
        )
        f_offset = Finding(
            id="viol_col4",
            rule_name="LayerCheck",
            contract_type="layers",
            severity=Severity.ERROR,
            message="Col 4 violation",
            location=SourceLocation(Path("src/b.py"), 2, 4, end_line=2, end_column=12),
            import_chain=("app.b", "app.c"),
        )

        data = json.loads(export_sarif([f_zero, f_offset]))
        results = data["runs"][0]["results"]
        assert len(results) == 2

        region_zero = results[0]["locations"][0]["physicalLocation"]["region"]
        assert region_zero == {"startLine": 3, "startColumn": 1, "endLine": 3}
        assert "endColumn" not in region_zero

        region_offset = results[1]["locations"][0]["physicalLocation"]["region"]
        assert region_offset == {"startLine": 2, "startColumn": 5, "endLine": 2, "endColumn": 13}
        flow_region = results[1]["codeFlows"][0]["threadFlows"][0]["locations"][0]["location"]["physicalLocation"]["region"]
        assert flow_region == {"startLine": 2, "startColumn": 5, "endLine": 2, "endColumn": 13}

    @staticmethod
    def _report_finding(finding_id: str, severity: Severity) -> Finding:
        return Finding(
            id=finding_id,
            rule_name="LayerCheck",
            contract_type="layers",
            severity=severity,
            message="Violation",
        )

    def test_export_report_json_counts_only_exported_findings(self) -> None:
        error = self._report_finding("error-1", Severity.ERROR)
        warning = self._report_finding("warning-1", Severity.WARNING)
        info = self._report_finding("info-1", Severity.INFO)
        summary = EvaluationSummary(
            results=(
                ContractResult(
                    contract_name="layers",
                    contract_type="layers",
                    passed=False,
                    findings=(error, warning, info),
                ),
            )
        )

        data = json.loads(export_report_json([error], summary))

        assert data["total_findings"] == 1
        assert data["findings_by_severity"] == {
            "error": 1,
            "warning": 0,
            "info": 0,
            "hint": 0,
        }

    def test_export_report_json_counts_partially_filtered_severities(self) -> None:
        findings = [
            self._report_finding("error-1", Severity.ERROR),
            self._report_finding("error-2", Severity.ERROR),
            self._report_finding("warning-1", Severity.WARNING),
            self._report_finding("warning-2", Severity.WARNING),
            self._report_finding("info-1", Severity.INFO),
        ]
        summary = EvaluationSummary(
            results=(
                ContractResult(
                    contract_name="layers",
                    contract_type="layers",
                    passed=False,
                    findings=tuple(findings),
                ),
            )
        )
        exported = [findings[0], findings[2], findings[3]]

        data = json.loads(export_report_json(exported, summary))

        assert data["total_findings"] == 3
        assert data["findings_by_severity"] == {
            "error": 1,
            "warning": 2,
            "info": 0,
            "hint": 0,
        }
        assert sum(data["findings_by_severity"].values()) == data["total_findings"]

    def test_export_report_json_counts_empty_filtered_findings(self) -> None:
        error = self._report_finding("error-1", Severity.ERROR)
        summary = EvaluationSummary(
            results=(
                ContractResult(
                    contract_name="layers",
                    contract_type="layers",
                    passed=False,
                    findings=(error,),
                ),
            )
        )

        data = json.loads(export_report_json([], summary))

        assert data["total_findings"] == 0
        assert data["findings"] == []
        assert data["findings_by_severity"] == {
            "error": 0,
            "warning": 0,
            "info": 0,
            "hint": 0,
        }


def test_export_mermaid_escapes_hash_quotes_and_newlines() -> None:
    graph = DependencyGraph(nodes={'x#quot;y', "n1\nn2", 'a"b'}, edges={})
    out = export_mermaid(graph)
    assert '["x#35;quot;y"]' in out
    assert '["n1#10;n2"]' in out
    assert '["a#quot;b"]' in out
    assert '["n1\nn2"]' not in out

