"""Unit tests for Application Layer services in Buttress."""

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from rich.console import Console

from buttress.analysis.scanner import ScanResult
from buttress.application.analysis_service import AnalysisService
from buttress.application.baseline_service import BaselineService
from buttress.application.context import ApplicationContext
from buttress.application.contract_service import ContractService
from buttress.application.report_service import ReportService
from buttress.application.sync_service import SyncService
from buttress.configuration.models import ButtressConfig, ModuleConfig
from buttress.domain.contract import ContractResult, EvaluationSummary
from buttress.domain.finding import Finding, Severity
from buttress.domain.graph import DependencyGraph
from buttress.domain.import_statement import ImportKind, ImportStatement
from buttress.domain.module import Project, SourceLocation
from buttress.domain.suppression import Suppression, SuppressionKind


class TestAnalysisService:
    def test_scan_project(self, tmp_path: Path) -> None:
        mock_scanner = MagicMock()
        mock_scan_result = ScanResult(
            project=MagicMock(),
            graph=DependencyGraph(),
            imports=[],
            suppressions=[],
            unresolved_imports=[],
        )
        mock_scanner.scan.return_value = mock_scan_result

        service = AnalysisService(scanner=mock_scanner)
        ctx = ApplicationContext(project_root=tmp_path)
        config = ButtressConfig()

        result = service.scan_project(ctx, config)
        assert result == mock_scan_result
        mock_scanner.scan.assert_called_once_with(tmp_path, config)

    def test_check_external_dependencies(self) -> None:
        mock_ext_resolver = MagicMock()
        mock_ext_resolver.is_installed_external.side_effect = lambda mod: mod in {"requests", "pydantic"}
        mock_ext_resolver.get_distribution_name.side_effect = lambda mod: {"requests": "requests", "pydantic": "pydantic"}.get(mod)

        loc = SourceLocation(Path("app.py"), 1, 0)
        scan_result = ScanResult(
            project=MagicMock(),
            graph=DependencyGraph(),
            imports=[
                ImportStatement(source_module="app", target_module="requests.get", location=loc, kind=ImportKind.DIRECT),
                ImportStatement(source_module="app", target_module="pydantic", location=loc, kind=ImportKind.DIRECT),
            ],
            suppressions=[],
            unresolved_imports=[
                ImportStatement(source_module="app", target_module="missing_pkg.foo", location=loc, kind=ImportKind.DIRECT),
            ],
        )

        service = AnalysisService(external_resolver=mock_ext_resolver)
        check_res = service.check_external_dependencies(
            scan_result,
            declared_dependencies=["requests"],
        )

        assert "requests" in check_res.declared_dependencies
        assert "pydantic" in check_res.used_external_modules
        assert "pydantic" in check_res.undeclared_modules
        assert "missing_pkg" in check_res.uninstalled_modules


class TestContractService:
    def test_build_contracts_and_filter(self) -> None:
        service = ContractService()
        contract_dicts = [
            {
                "type": "forbidden",
                "name": "Contract1",
                "source_modules": ["a"],
                "forbidden_modules": ["b"],
            },
            {
                "type": "forbidden",
                "name": "Contract2",
                "source_modules": ["c"],
                "forbidden_modules": ["d"],
            },
        ]

        all_contracts = service.build_contracts(contract_dicts)
        assert len(all_contracts) == 2

        filtered = service.build_contracts(contract_dicts, contract_filter=["Contract1"])
        assert len(filtered) == 1
        assert filtered[0].name == "Contract1"

    def test_build_module_policies(self) -> None:
        service = ContractService()
        modules = [
            ModuleConfig(path="core", depends_on=["utils"]),
            ModuleConfig(path="utils", cannot_depend_on=["core"]),
        ]
        contracts = service.build_contracts([], module_policies=modules)
        assert len(contracts) == 1
        assert contracts[0].name == "TachModulePolicies"

    def test_evaluate_all_with_suppressions(self, simple_graph: DependencyGraph) -> None:
        service = ContractService()
        contract_dicts = [
            {
                "type": "forbidden",
                "name": "NoInfraFromInterfaces",
                "source_modules": ["myapp.interfaces"],
                "forbidden_modules": ["myapp.infrastructure"],
            }
        ]
        contracts = service.build_contracts(contract_dicts)

        # Unsuppressed evaluation
        active, suppressed, summary = service.evaluate_all(simple_graph, contracts)
        assert len(active) == 1
        assert len(suppressed) == 0
        assert not summary.passed

        # With suppression matching the rule and source module
        suppression = Suppression(
            kind=SuppressionKind.CONFIG_RULE,
            source_module="myapp.interfaces",
            rule_name="NoInfraFromInterfaces",
        )
        active_supp, suppressed_res, summary2 = service.evaluate_all(
            simple_graph,
            contracts,
            suppressions=[suppression],
        )
        assert len(active_supp) == 0
        assert len(suppressed_res) == 1
        assert summary2.passed is True

    def test_evaluate_all_preserves_failed_result_without_error_or_warning_findings(
        self, simple_graph: DependencyGraph
    ) -> None:
        from buttress.contracts.base import BaseContract, ContractResult

        class _AlwaysFailNoErrorContract(BaseContract):
            contract_type = "always_fail_no_error"

            def __init__(self) -> None:
                super().__init__(
                    name="AlwaysFailNoError",
                    contract_type="always_fail_no_error",
                    severity=Severity.INFO,
                )

            def validate_definition(self) -> None:
                pass

            def evaluate(self, graph: DependencyGraph) -> ContractResult:
                return ContractResult(
                    contract_name=self.name,
                    contract_type=self.contract_type,
                    passed=False,
                    findings=(),
                )

        service = ContractService()
        _, _, summary = service.evaluate_all(
            simple_graph,
            [_AlwaysFailNoErrorContract()],
            treat_warnings_as_errors=True,
        )
        assert summary.passed is False
        assert summary.failed_contracts == 1


class TestBaselineService:
    def test_save_and_load_baseline(self, tmp_path: Path) -> None:
        service = BaselineService()
        baseline_file = tmp_path / "buttress.baseline.json"

        finding = Finding(
            id="f1",
            rule_name="TestRule",
            contract_type="forbidden",
            severity=Severity.ERROR,
            message="Test violation",
            location=SourceLocation(file_path=Path("foo.py"), line=12, column=0),
            import_chain=("foo", "bar"),
        )

        baseline = service.create_or_update_baseline([finding], baseline_file)
        assert baseline_file.exists()
        assert len(baseline.entries) == 1

        loaded = service.load_baseline(baseline_file)
        assert loaded is not None
        assert len(loaded.entries) == 1
        assert finding.fingerprint in loaded.entries

    def test_load_nonexistent_baseline(self, tmp_path: Path) -> None:
        service = BaselineService()
        assert service.load_baseline(tmp_path / "nonexistent.json") is None

    def test_compare_findings(self, tmp_path: Path) -> None:
        service = BaselineService()
        baseline_file = tmp_path / "buttress.baseline.json"

        f1 = Finding(id="f1", rule_name="R1", contract_type="forbidden", severity=Severity.ERROR, message="m1", import_chain=("a", "b"))
        f2 = Finding(id="f2", rule_name="R2", contract_type="forbidden", severity=Severity.ERROR, message="m2", import_chain=("c", "d"))

        service.create_or_update_baseline([f1], baseline_file)

        # Compare with f1 (retained) and f2 (new)
        cmp_result = service.compare_findings([f1, f2], baseline_file)
        assert cmp_result is not None
        assert len(cmp_result.new_findings) == 1
        assert cmp_result.new_findings[0].fingerprint == f2.fingerprint
        assert len(cmp_result.retained_findings) == 1
        assert len(cmp_result.resolved_entries) == 0


class TestSyncService:
    def test_compute_sync_proposals(self, simple_graph: DependencyGraph) -> None:
        service = SyncService()
        project = Project(
            root_path=Path("."),
            source_roots=(Path("src"),),
            modules={},
        )
        config = ButtressConfig(
            modules=[
                ModuleConfig(path="myapp.interfaces"),
                ModuleConfig(path="myapp.services"),
            ]
        )

        proposals = service.compute_sync_proposals(project, simple_graph, config)
        assert "myapp.interfaces" in proposals
        assert "myapp.services" in proposals["myapp.interfaces"]
        assert "myapp.services" in proposals
        assert "myapp.domain" in proposals["myapp.services"]

    def test_apply_sync_dry_run_and_write(self, tmp_path: Path) -> None:
        service = SyncService()
        config_file = tmp_path / "buttress.toml"
        config_file.write_text('[project]\nname = "test"\n\n[[modules]]\npath = "myapp.interfaces"\ndepends_on = []\n', encoding="utf-8")

        proposals = {"myapp.interfaces": ["myapp.services"]}

        # Dry run
        res, changed = service.apply_sync(config_file, proposals, dry_run=True)
        assert changed is True
        # Content unchanged
        assert "myapp.services" not in config_file.read_text(encoding="utf-8")

        # Non-dry run
        res, changed = service.apply_sync(config_file, proposals, dry_run=False)
        assert changed is True
        content = config_file.read_text(encoding="utf-8")
        assert "myapp.services" in content

    def test_apply_sync_skips_domain_toml_owned_modules(self, tmp_path: Path) -> None:
        from buttress.configuration.loader import load_raw_toml

        config_file = tmp_path / "buttress.toml"
        config_file.write_text(
            'source_roots = ["src"]\nproject_packages = ["app"]\n\n'
            '[[modules]]\npath = "app.b"\ndepends_on = []\n',
            encoding="utf-8",
        )
        domain_dir = tmp_path / "src" / "app"
        domain_dir.mkdir(parents=True)
        (domain_dir / "domain.toml").write_text(
            '[[modules]]\npath = "app.a"\ndepends_on = []\n',
            encoding="utf-8",
        )

        service = SyncService()
        _, changed = service.apply_sync(
            config_file,
            {"app.a": ["app.b"], "app.b": []},
            dry_run=False,
        )
        assert changed is False
        raw = load_raw_toml(config_file)
        assert [m["path"] for m in raw["modules"]] == ["app.b"]

    def test_apply_sync_rejects_non_table_tool_and_buttress_sections(self, tmp_path: Path) -> None:
        import pytest

        from buttress.domain.exceptions import ConfigurationError

        service = SyncService()
        for content in ('tool = "oops"\n', '[tool]\nbuttress = "oops"\n'):
            pyproject = tmp_path / "pyproject.toml"
            pyproject.write_text(content, encoding="utf-8")
            for dry_run in (True, False):
                with pytest.raises(ConfigurationError, match="must be a TOML table"):
                    service.apply_sync(pyproject, {"app.a": []}, dry_run=dry_run)

    def test_apply_sync_uses_update_toml_transaction(self, tmp_path: Path, monkeypatch) -> None:
        import buttress.application.sync_service as sync_mod

        config_file = tmp_path / "buttress.toml"
        config_file.write_text(
            '[[modules]]\npath = "app.a"\ndepends_on = []\n',
            encoding="utf-8",
        )
        calls: list[Path] = []
        orig_tx = sync_mod.update_toml_transaction

        def tracked_tx(path, modifier, **kwargs):
            calls.append(path)
            return orig_tx(path, modifier, **kwargs)

        monkeypatch.setattr(sync_mod, "update_toml_transaction", tracked_tx)
        service = SyncService()

        service.apply_sync(config_file, {"app.a": ["app.b"]}, dry_run=True)
        assert calls == []

        _, changed = service.apply_sync(config_file, {"app.a": ["app.b"]}, dry_run=False)
        assert changed is True
        assert calls == [config_file]

    def test_apply_sync_uses_explicit_project_root_for_nested_config(self, tmp_path: Path) -> None:
        from buttress.configuration.loader import load_raw_toml

        cfg_dir = tmp_path / "configs"
        cfg_dir.mkdir()
        config_file = cfg_dir / "buttress.toml"
        config_file.write_text(
            'source_roots = ["../src"]\nproject_packages = ["app"]\n\n'
            '[[modules]]\npath = "app.b"\ndepends_on = []\n',
            encoding="utf-8",
        )
        domain_dir = tmp_path / "src" / "app"
        domain_dir.mkdir(parents=True)
        (domain_dir / "domain.toml").write_text(
            '[[modules]]\npath = "app.a"\ndepends_on = []\n',
            encoding="utf-8",
        )

        service = SyncService()
        _, changed = service.apply_sync(
            config_file,
            {"app.a": ["app.b"], "app.b": []},
            dry_run=False,
            project_root=tmp_path,
        )
        assert changed is False
        assert [m["path"] for m in load_raw_toml(config_file)["modules"]] == ["app.b"]

    def test_apply_sync_unchanged_pyproject_stays_byte_for_byte(self, tmp_path: Path) -> None:
        pyproject = tmp_path / "pyproject.toml"
        original = '[project]\nname = "demo"\nversion = "0.1.0"\n'
        pyproject.write_text(original, encoding="utf-8")

        service = SyncService()
        _, changed = service.apply_sync(pyproject, {}, dry_run=False)
        assert changed is False
        assert pyproject.read_text(encoding="utf-8") == original


class TestReportService:
    def test_plain_text_formatting(self) -> None:
        service = ReportService()
        finding = Finding(
            id="find1",
            rule_name="RuleX",
            contract_type="forbidden",
            severity=Severity.ERROR,
            message="Violation test",
            location=SourceLocation(file_path=Path("src/a.py"), line=5, column=2),
        )
        out = service.format_plain_text([finding])
        assert "src/a.py:5:2: [error] RuleX: Violation test" in out

    def test_terminal_report_passing_and_failing(self) -> None:
        console = Console(record=True, width=120)
        service = ReportService(console=console)

        summary_ok = EvaluationSummary(results=[], total_execution_time_seconds=0.1)
        service.print_terminal_report([], summary_ok)
        out = console.export_text()
        assert "All architectural contracts passed" in out

        # Failing
        console = Console(record=True, width=120)
        service = ReportService(console=console)
        finding = Finding(
            id="err1",
            rule_name="RuleErr",
            contract_type="forbidden",
            severity=Severity.ERROR,
            message="Violation msg",
            location=SourceLocation(Path("foo.py"), 10, 0),
            guidance="Do not import foo from bar.",
            import_chain=("bar", "foo"),
        )
        summary_fail = EvaluationSummary(
            results=[ContractResult(contract_name="RuleErr", contract_type="forbidden", passed=False, findings=(finding,))],
            total_execution_time_seconds=0.2,
        )
        service.print_terminal_report([finding], summary_fail, verbose=True)
        out_fail = console.export_text()
        assert "Architectural violations detected" in out_fail
        assert "RuleErr" in out_fail
        assert "Do not import foo from bar" in out_fail

    def test_exports(self, simple_graph: DependencyGraph) -> None:
        service = ReportService()
        finding = Finding(
            id="f1",
            rule_name="Rule1",
            contract_type="forbidden",
            severity=Severity.ERROR,
            message="Test message",
            location=SourceLocation(Path("test.py"), 1, 0),
        )
        summary = EvaluationSummary(results=[ContractResult("Rule1", "forbidden", False, (finding,))], total_execution_time_seconds=0.1)

        # JSON
        json_str = service.format_json([finding], summary)
        data = json.loads(json_str)
        assert data["total_findings"] == 1

        # SARIF
        sarif_str = service.format_sarif([finding])
        sarif_data = json.loads(sarif_str)
        assert sarif_data["version"] == "2.1.0"

        # DOT & Mermaid
        dot_str = service.format_dot(simple_graph)
        assert "digraph" in dot_str
        mermaid_str = service.format_mermaid(simple_graph)
        assert "flowchart" in mermaid_str

    def test_explain_and_map(self, simple_graph: DependencyGraph) -> None:
        service = ReportService()

        # Existing chain: myapp.interfaces -> myapp.services -> myapp.domain -> myapp.infrastructure
        explanation = service.explain_relationship(simple_graph, "myapp.interfaces", "myapp.infrastructure")
        assert "Dependency Chain from 'myapp.interfaces' to 'myapp.infrastructure'" in explanation
        assert "'myapp.interfaces' imports 'myapp.services'" in explanation

        # Nonexistent chain
        no_chain = service.explain_relationship(simple_graph, "myapp.infrastructure", "myapp.interfaces")
        assert "No dependency relationship found" in no_chain

        # Dependency map
        dep_map = service.generate_dependency_map(simple_graph)
        assert dep_map["total_modules"] == 4
        assert "myapp.interfaces" in dep_map["modules"]
        assert "myapp.services" in dep_map["modules"]["myapp.interfaces"]["dependencies"]


def test_sync_apply_propagates_unexpected_domain_discovery_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from buttress.application.sync_service import SyncService
    from buttress.configuration.domain import DomainConfigDiscovery

    cfg = tmp_path / "buttress.toml"
    cfg.write_text('modules = []\n', encoding="utf-8")

    def _boom(_root: Path) -> list[object]:
        raise PermissionError("cannot read domain directory")

    monkeypatch.setattr(DomainConfigDiscovery, "discover_domains", _boom)

    with pytest.raises(PermissionError, match="cannot read domain directory"):
        SyncService().apply_sync(cfg, {"app.a": ["app.b"]}, dry_run=False, project_root=tmp_path)


@pytest.mark.parametrize(
    ("content", "expected_message"),
    [
        ('modules = "invalid"\n', "'modules'"),
        ('modules = ["not-a-table"]\n', "TOML table"),
        ('[[modules]]\npath = "app.a"\ndepends_on = "app.b"\n', "'depends_on'"),
        ('[[modules]]\npath = "app.a"\ndepends_on = [123]\n', "'depends_on'"),
    ],
)
def test_sync_apply_rejects_malformed_modules_and_depends_on(
    tmp_path: Path, content: str, expected_message: str
) -> None:
    from buttress.application.sync_service import SyncService
    from buttress.domain.exceptions import ConfigurationError

    cfg = tmp_path / "buttress.toml"
    cfg.write_text(content, encoding="utf-8")

    with pytest.raises(ConfigurationError, match=expected_message):
        SyncService().apply_sync(cfg, {"app.a": ["app.c"]}, dry_run=False, project_root=tmp_path)
    assert cfg.read_text(encoding="utf-8") == content
