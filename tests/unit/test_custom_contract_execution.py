"""Unit tests for custom contract execution engine and resilient findings integration (Milestone M6)."""

from __future__ import annotations

from pathlib import Path

from buttress.api.project import Project
from buttress.application.contract_service import ContractService
from buttress.contracts.base import ContractBase, ContractResult
from buttress.domain.finding import Severity, SourceLocation
from buttress.domain.graph import DependencyGraph


class SimplePassingCustomContract(ContractBase):
    contract_type = "simple_pass"

    def evaluate(self, graph: DependencyGraph, context: object = None) -> ContractResult:
        return self.create_result(passed=True)


class SimpleFailingCustomContract(ContractBase):
    contract_type = "simple_fail"

    def evaluate(self, graph: DependencyGraph, context: object = None) -> ContractResult:
        finding = self.create_finding(
            message="Custom failure detected in architecture",
            source_module="app.services",
            target_module="app.legacy",
            location=SourceLocation(file_path=Path("src/app/services.py"), line=15, column=5),
            severity=Severity.ERROR,
            guidance="Do not import legacy services directly",
        )
        return self.create_result(passed=False, findings=[finding])


class BuggyCrashingCustomContract(ContractBase):
    contract_type = "buggy_crash"

    def evaluate(self, graph: DependencyGraph, context: object = None) -> ContractResult:
        # Deliberately raise an unhandled runtime error
        raise ZeroDivisionError("Simulated unhandled defect inside custom plugin evaluator")


def test_custom_contract_service_passing_evaluation() -> None:
    """Test evaluating a passing custom contract via ContractService."""
    service = ContractService()
    contract = SimplePassingCustomContract(name="PassRule")
    graph = DependencyGraph.from_import_statements([])

    active, suppressed, summary = service.evaluate_all(graph, [contract])
    assert len(active) == 0
    assert len(suppressed) == 0
    assert len(summary.results) == 1
    assert summary.results[0].passed is True
    assert summary.results[0].contract_name == "PassRule"


def test_custom_contract_service_failing_evaluation() -> None:
    """Test evaluating a failing custom contract produces valid structured findings."""
    service = ContractService()
    contract = SimpleFailingCustomContract(name="FailRule")
    graph = DependencyGraph.from_import_statements([])

    active, suppressed, summary = service.evaluate_all(graph, [contract])
    assert len(active) == 1
    assert len(suppressed) == 0
    assert len(summary.results) == 1
    assert summary.results[0].passed is False

    finding = active[0]
    assert finding.rule_name == "FailRule"
    assert finding.contract_type == "simple_fail"
    assert finding.severity == Severity.ERROR
    assert "Custom failure detected" in finding.message
    assert finding.guidance == "Do not import legacy services directly"
    assert finding.fingerprint is not None
    assert len(finding.fingerprint) == 64


def test_resilient_evaluation_boundary_catches_unhandled_crash() -> None:
    """Test that a crashed custom contract does not abort evaluation of other contracts."""
    service = ContractService()
    crashing_contract = BuggyCrashingCustomContract(name="CrashRule")
    passing_contract = SimplePassingCustomContract(name="PassRule")
    graph = DependencyGraph.from_import_statements([])

    active, suppressed, summary = service.evaluate_all(
        graph,
        [crashing_contract, passing_contract],
    )

    # 2 contracts evaluated
    assert len(summary.results) == 2

    # Crashing contract was converted to an error result with an ERROR finding
    crash_res = summary.results[0]
    assert crash_res.passed is False
    assert crash_res.contract_name == "CrashRule"
    assert len(crash_res.findings) == 1
    assert "Simulated unhandled defect" in crash_res.findings[0].message
    assert "ZeroDivisionError" in crash_res.findings[0].message
    # Verify no raw traceback or internal file paths leak into user-facing message
    assert "Traceback (most recent call last):" not in crash_res.findings[0].message
    assert "File \"" not in crash_res.findings[0].message

    # Passing contract was still evaluated successfully!
    pass_res = summary.results[1]
    assert pass_res.passed is True
    assert pass_res.contract_name == "PassRule"


def test_project_check_with_custom_contract_plugin(tmp_path: Path) -> None:
    """Test full Project.check() integration loading and executing a custom plugin."""
    src_dir = tmp_path / "src" / "my_app"
    src_dir.mkdir(parents=True)
    (src_dir / "__init__.py").write_text("", encoding="utf-8")
    (src_dir / "service.py").write_text("import os\n", encoding="utf-8")

    # Custom contract file
    plugin_file = tmp_path / "my_rule.py"
    plugin_file.write_text(
        """from buttress.contracts.base import ContractBase

class MyRule(ContractBase):
    contract_type = "my_rule"
    def evaluate(self, graph, context=None):
        return self.create_result(passed=True)
""",
        encoding="utf-8",
    )

    # Configuration
    config_file = tmp_path / "buttress.toml"
    config_file.write_text(
        """source_roots = ["src"]
project_packages = ["my_app"]
plugins = ["my_rule.py"]

[[contracts]]
name = "Custom Pass Contract"
type = "my_rule"
""",
        encoding="utf-8",
    )

    proj = Project.open(tmp_path, allow_plugins=True)
    active, suppressed, summary = proj.check()

    assert len(active) == 0
    assert len(summary.results) == 1
    assert summary.results[0].passed is True
    assert summary.results[0].contract_name == "Custom Pass Contract"
    assert summary.results[0].contract_type == "my_rule"
