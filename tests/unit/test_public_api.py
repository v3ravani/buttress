"""Unit tests for Buttress Public Python API."""

import threading
from pathlib import Path
from typing import Any, Callable

import pytest

from buttress.api import (
    CheckResult,
    Project,
    build_dependency_graph,
    check_external_dependencies,
    check_project,
    compare_baseline,
    evaluate_contracts,
    generate_baseline,
    scan_project,
    synchronize_dependencies,
)
from buttress.configuration.models import ButtressConfig
from buttress.contracts.forbidden import ForbiddenContract
from buttress.domain.exceptions import ConfigurationError, ConflictingConfigurationError


@pytest.fixture
def project_dir(tmp_path: Path) -> Path:
    src = tmp_path / "src" / "myapp"
    src.mkdir(parents=True)
    (src / "__init__.py").write_text("", encoding="utf-8")
    (src / "service.py").write_text("from myapp.dao import db_query\n", encoding="utf-8")
    (src / "dao.py").write_text("def db_query(): pass\n", encoding="utf-8")

    cfg = """
source_roots = ["src"]

[[modules]]
path = "myapp.service"
depends_on = ["myapp.dao"]

[[modules]]
path = "myapp.dao"
depends_on = []

[[contracts]]
name = "DaoCannotImportService"
type = "forbidden"
source_modules = ["myapp.dao"]
forbidden_modules = ["myapp.service"]
"""
    (tmp_path / "buttress.toml").write_text(cfg.strip(), encoding="utf-8")
    return tmp_path


class TestPublicApi:
    def test_project_open_and_properties(self, project_dir: Path) -> None:
        project = Project.open(project_dir)
        assert project.name == project_dir.name
        assert "src" in project.source_roots
        assert "myapp.service" in project.modules
        assert len(project.contracts) == 1

    def test_scan_project_and_build_graph(self, project_dir: Path) -> None:
        scan_res = scan_project(project_dir)
        assert "myapp.service" in scan_res.project.modules
        assert len(scan_res.imports) >= 1

        graph = build_dependency_graph(project_dir)
        assert graph.has_edge("myapp.service", "myapp.dao")
        assert not graph.has_edge("myapp.dao", "myapp.service")

    def test_check_project_passing(self, project_dir: Path) -> None:
        result = check_project(project_dir)
        assert isinstance(result, CheckResult)
        assert result.passed
        assert result.error_count == 0
        assert len(result.active_findings) == 0

    def test_check_project_failing(self, project_dir: Path) -> None:
        # Cause violation
        dao = project_dir / "src" / "myapp" / "dao.py"
        dao.write_text("import myapp.service\n", encoding="utf-8")

        result = check_project(project_dir)
        assert not result.passed
        assert result.error_count >= 1
        assert any("DaoCannotImportService" in f.rule_name for f in result.active_findings)

    def test_project_instance_methods(self, project_dir: Path) -> None:
        project = Project.open(project_dir)
        scan_res = project.scan()
        assert scan_res is not None

        active, supp, summary = project.check()
        assert summary.passed

        proposals, changed = project.sync(dry_run=True)
        assert "myapp.service" in proposals

    def test_evaluate_contracts_directly(self, project_dir: Path) -> None:
        graph = build_dependency_graph(project_dir)
        contract = ForbiddenContract(
            name="ManualContract",
            source_modules=["myapp.service"],
            forbidden_modules=["myapp.dao"],
        )
        active, suppressed, summary = evaluate_contracts(graph, [contract])
        assert len(active) == 1
        assert active[0].rule_name == "ManualContract"

    def test_baseline_api(self, project_dir: Path, tmp_path: Path) -> None:
        # Create a finding
        contract = ForbiddenContract(
            name="ManualContract",
            source_modules=["myapp.service"],
            forbidden_modules=["myapp.dao"],
        )
        graph = build_dependency_graph(project_dir)
        active, _, _ = evaluate_contracts(graph, [contract])

        baseline_file = tmp_path / "baseline.json"
        baseline = generate_baseline(active, baseline_file)
        assert baseline_file.exists()
        assert len(baseline.entries) == 1

        cmp_res = compare_baseline(active, baseline_file)
        assert cmp_res is not None
        assert not cmp_res.has_new_violations
        assert len(cmp_res.retained_findings) == 1

    def test_synchronize_dependencies_api(self, project_dir: Path) -> None:
        proposals, changed = synchronize_dependencies(project_dir, dry_run=True)
        assert "myapp.service" in proposals
        assert "myapp.dao" in proposals["myapp.service"]
        assert changed is False

    def test_check_external_dependencies_api(self, project_dir: Path) -> None:
        scan_res = scan_project(project_dir)
        ext_res = check_external_dependencies(scan_res, declared_dependencies=["pydantic"])
        assert "pydantic" in ext_res.declared_dependencies

    def test_check_external_dependencies_empty_list(self, project_dir: Path) -> None:
        (project_dir / "requirements.txt").write_text("click>=8.0", encoding="utf-8")
        service = project_dir / "src" / "myapp" / "service.py"
        service.write_text("import click", encoding="utf-8")
        scan_res = scan_project(project_dir)
        explicit = check_external_dependencies(scan_res, declared_dependencies=[])
        assert explicit.declared_dependencies == []
        assert explicit.undeclared_modules == ["click"]
        auto = check_external_dependencies(scan_res, declared_dependencies=None)
        assert auto.declared_dependencies == ["click"]
        assert auto.undeclared_modules == []

    def test_add_and_delete_contract_with_table_arrays(self, tmp_path: Path) -> None:
        toml_content = """
source_roots = ["src"]

[[contracts.forbidden]]
name = "InitialForbidden"
source_modules = ["a"]
forbidden_modules = ["b"]
"""
        (tmp_path / "buttress.toml").write_text(toml_content.strip(), encoding="utf-8")
        project = Project.open(tmp_path)
        assert len(project.contracts) == 1
        assert project.contracts[0]["name"] == "InitialForbidden"

        # Add or update contract
        new_c = {
            "name": "NewRule",
            "type": "custom",
            "capability": "forbidden_dependencies",
            "source_modules": ["x"],
            "forbidden_modules": ["y"],
        }
        project.add_or_update_contract(new_c)
        assert len(project.contracts) == 2

        # Delete contract
        deleted = project.delete_contract("InitialForbidden")
        assert deleted is True
        assert len(project.contracts) == 1
        assert project.contracts[0]["name"] == "NewRule"

    def test_project_audit_contracts(self, project_dir: Path) -> None:
        project = Project.open(project_dir)
        audit_res = project.audit_contracts()
        assert "conflicts" in audit_res
        assert "ineffective" in audit_res
        assert "healthy" in audit_res
        assert audit_res["healthy"] is True
        assert len(audit_res["conflicts"]) == 0

    def test_project_check_external_dependencies(self, project_dir: Path) -> None:
        project = Project.open(project_dir)
        ext_res = project.check_external_dependencies(include_optional=True)
        assert ext_res is not None
        assert hasattr(ext_res, "declared_dependencies")
        assert hasattr(ext_res, "to_dict")
        data = ext_res.to_dict()
        assert "declared_dependencies" in data
        assert "status" in data

    def test_check_project_loads_plugins_deprecated_and_treat_warnings_as_errors(self, tmp_path: Path) -> None:
        src = tmp_path / "src"
        pkg = src / "myapp"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        (pkg / "old.py").write_text("", encoding="utf-8")
        (pkg / "caller.py").write_text("import myapp.old\n", encoding="utf-8")
        (tmp_path / "custom_plug.py").write_text(
            "from buttress.contracts.base import ContractBase\n"
            "class PlugContract(ContractBase):\n"
            "    contract_type = 'plug_ok'\n"
            "    def evaluate(self, graph, context=None):\n"
            "        return self.create_result(passed=True)\n",
            encoding="utf-8",
        )
        (tmp_path / "buttress.toml").write_text(
            'source_roots = ["src"]\n'
            'project_packages = ["myapp"]\n'
            'plugins = ["custom_plug.py"]\n'
            'treat_warnings_as_errors = true\n\n'
            '[[contracts]]\n'
            'name = "Plug"\n'
            'type = "plug_ok"\n\n'
            '[[deprecated_dependencies]]\n'
            'target_module = "myapp.old"\n'
            'replacement = "myapp.new"\n'
            'severity = "warning"\n',
            encoding="utf-8",
        )

        res = check_project(root=tmp_path, allow_plugins=True)
        assert res.warning_count >= 1
        assert res.passed is False

    def test_check_and_check_project_treat_warnings_as_errors(self, tmp_path: Path) -> None:
        pkg = tmp_path / "src" / "myapp"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        (pkg / "old.py").write_text("", encoding="utf-8")
        (pkg / "caller.py").write_text("import myapp.old\n", encoding="utf-8")
        (tmp_path / "buttress.toml").write_text(
            'source_roots = ["src"]\n'
            'project_packages = ["myapp"]\n'
            'treat_warnings_as_errors = true\n\n'
            '[[deprecated_dependencies]]\n'
            'source = "myapp.caller"\n'
            'target = "myapp.old"\n'
            'reason = "Migrate to myapp.new"\n',
            encoding="utf-8",
        )

        api_res = check_project(root=tmp_path)
        assert api_res.warning_count >= 1
        assert api_res.passed is False
        assert api_res.summary.passed is False
        assert api_res.summary.failed_contracts >= 1

        project = Project.open(tmp_path)
        findings, _, summary = project.check()
        assert any(f.severity.value == "warning" for f in findings)
        assert summary.passed is False
        assert summary.failed_contracts >= 1

        # Positive control: when treat_warnings_as_errors is false, summary passes
        (tmp_path / "buttress.toml").write_text(
            'source_roots = ["src"]\n'
            'project_packages = ["myapp"]\n'
            'treat_warnings_as_errors = false\n\n'
            '[[deprecated_dependencies]]\n'
            'source = "myapp.caller"\n'
            'target = "myapp.old"\n'
            'reason = "Migrate to myapp.new"\n',
            encoding="utf-8",
        )
        api_ok = check_project(root=tmp_path)
        assert api_ok.warning_count >= 1
        assert api_ok.passed is True
        assert api_ok.summary.passed is True
        _, _, summary_ok = Project.open(tmp_path).check()
        assert summary_ok.passed is True

    def test_project_sync_and_update_settings_preserve_profile(self, tmp_path: Path) -> None:
        pkg = tmp_path / "myapp"
        pkg.mkdir()
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        (pkg / "a.py").write_text("import myapp.b\n", encoding="utf-8")
        (pkg / "b.py").write_text("", encoding="utf-8")
        cfg = tmp_path / "buttress.toml"
        cfg.write_text(
            'source_roots = ["."]\n'
            'project_packages = ["myapp"]\n\n'
            '[profiles.ci]\n'
            'treat_warnings_as_errors = true\n',
            encoding="utf-8",
        )

        proj = Project.open(tmp_path, profile="ci")
        assert proj.config.treat_warnings_as_errors is True

        proj.update_settings({"strict": False})
        assert proj.config.strict is False
        assert proj.config.treat_warnings_as_errors is True

        proj.sync(dry_run=False)
        assert proj.config.treat_warnings_as_errors is True

    def test_update_settings_resolves_includes_and_rejects_invalid_effective_config(
        self, tmp_path: Path
    ) -> None:
        pkg = tmp_path / "myapp"
        pkg.mkdir()
        (pkg / "__init__.py").write_text("", encoding="utf-8")

        inc = tmp_path / "base.toml"
        inc.write_text(
            'project_packages = ["myapp"]\n'
            'treat_warnings_as_errors = true\n\n'
            '[[contracts]]\n'
            'name = "IncludedForbidden"\n'
            'type = "forbidden"\n'
            'source_modules = ["myapp.a"]\n'
            'forbidden_modules = ["myapp.b"]\n',
            encoding="utf-8",
        )

        cfg = tmp_path / "buttress.toml"
        original_cfg = (
            'source_roots = ["."]\n'
            'includes = ["base.toml"]\n'
        )
        cfg.write_text(original_cfg, encoding="utf-8")

        proj = Project.open(tmp_path)
        assert proj.config.treat_warnings_as_errors is True
        assert [c["name"] for c in proj.contracts] == ["IncludedForbidden"]

        # Valid update preserves included settings and contracts
        proj.update_settings({"strict": False})
        assert proj.config.strict is False
        assert proj.config.treat_warnings_as_errors is True
        assert [c["name"] for c in proj.contracts] == ["IncludedForbidden"]

        # Removing includes or pointing to a conflicting include fails validation and leaves disk untouched
        before_bad = cfg.read_text(encoding="utf-8")
        bad_inc = tmp_path / "bad.toml"
        bad_inc.write_text(
            '[[modules]]\n'
            'path = "myapp.a"\n'
            'depends_on = ["myapp.b"]\n'
            'cannot_depend_on = ["myapp.b"]\n',
            encoding="utf-8",
        )
        with pytest.raises(ConflictingConfigurationError, match="conflicting declarations"):
            proj.update_settings({"includes": ["base.toml", "bad.toml"]})
        assert cfg.read_text(encoding="utf-8") == before_bad

    def test_update_settings_resolves_active_profile_with_includes(self, tmp_path: Path) -> None:
        pkg = tmp_path / "myapp"
        pkg.mkdir()
        (pkg / "__init__.py").write_text("", encoding="utf-8")

        inc = tmp_path / "base.toml"
        inc.write_text(
            'project_packages = ["myapp"]\n'
            'treat_warnings_as_errors = false\n\n'
            '[[contracts]]\n'
            'name = "BaseRule"\n'
            'type = "forbidden"\n'
            'source_modules = ["myapp.a"]\n'
            'forbidden_modules = ["myapp.b"]\n',
            encoding="utf-8",
        )

        cfg = tmp_path / "buttress.toml"
        cfg.write_text(
            'source_roots = ["."]\n'
            'includes = ["base.toml"]\n\n'
            '[profiles.ci]\n'
            'treat_warnings_as_errors = true\n'
            'baseline_file = "ci.baseline.json"\n',
            encoding="utf-8",
        )

        proj = Project.open(tmp_path, profile="ci")
        assert proj.config.treat_warnings_as_errors is True
        assert proj.config.baseline_file == "ci.baseline.json"

        proj.update_settings({"strict": False})
        assert proj.config.strict is False
        assert proj.config.treat_warnings_as_errors is True
        assert proj.config.baseline_file == "ci.baseline.json"
        assert [c["name"] for c in proj.contracts] == ["BaseRule"]

        # Make the active profile semantically invalid while keeping TOML syntactically valid
        cfg.write_text(
            'source_roots = ["."]\n'
            'includes = ["base.toml"]\n\n'
            '[profiles.ci]\n'
            'treat_warnings_as_errors = true\n'
            'baseline_file = "ci.baseline.json"\n\n'
            '[[profiles.ci.modules]]\n'
            'path = "myapp.a"\n'
            'depends_on = ["myapp.b"]\n'
            'cannot_depend_on = ["myapp.b"]\n',
            encoding="utf-8",
        )
        before_semantic_fail = cfg.read_bytes()
        with pytest.raises(ConflictingConfigurationError, match="conflicting declarations"):
            proj.update_settings({"strict": True})
        assert cfg.read_bytes() == before_semantic_fail

        # Updating includes to a missing path also fails cleanly without writing
        with pytest.raises(ConfigurationError):
            proj.update_settings({"includes": ["missing.toml"]})
        assert cfg.read_bytes() == before_semantic_fail

    def test_contract_crud_preserves_includes_and_profiles_and_matches_fresh_open(
        self, tmp_path: Path
    ) -> None:
        pkg = tmp_path / "myapp"
        pkg.mkdir()
        (pkg / "__init__.py").write_text("", encoding="utf-8")

        inc = tmp_path / "included.toml"
        inc_original = (
            'project_packages = ["myapp"]\n\n'
            '[[contracts]]\n'
            'name = "IncludedRule"\n'
            'type = "forbidden"\n'
            'source_modules = ["myapp.api"]\n'
            'forbidden_modules = ["myapp.db"]\n'
        )
        inc.write_text(inc_original, encoding="utf-8")

        cfg = tmp_path / "buttress.toml"
        cfg.write_text(
            'source_roots = ["."]\n'
            'includes = ["included.toml"]\n\n'
            '[[contracts]]\n'
            'name = "RootRule"\n'
            'type = "forbidden"\n'
            'source_modules = ["myapp.cli"]\n'
            'forbidden_modules = ["myapp.internal"]\n\n'
            '[profiles.strict_ci]\n'
            'treat_warnings_as_errors = true\n\n'
            '[[profiles.strict_ci.contracts]]\n'
            'name = "ProfileRule"\n'
            'type = "forbidden"\n'
            'source_modules = ["myapp.web"]\n'
            'forbidden_modules = ["myapp.infra"]\n',
            encoding="utf-8",
        )

        proj = Project.open(tmp_path, profile="strict_ci")
        assert {c["name"] for c in proj.contracts} == {"IncludedRule", "RootRule", "ProfileRule"}

        # 1. Adding a new root contract preserves included and profile contracts
        proj.add_or_update_contract(
            {
                "name": "AddedRootRule",
                "type": "forbidden",
                "source_modules": ["myapp.jobs"],
                "forbidden_modules": ["myapp.ui"],
            }
        )
        assert {c["name"] for c in proj.contracts} == {
            "IncludedRule",
            "RootRule",
            "ProfileRule",
            "AddedRootRule",
        }
        assert proj.contracts == Project.open(tmp_path, profile="strict_ci").contracts
        # 2. Updating an inherited contract in root overrides it in effective config
        proj.add_or_update_contract(
            {
                "name": "IncludedRule",
                "type": "forbidden",
                "source_modules": ["myapp.api"],
                "forbidden_modules": ["myapp.legacy"],
            }
        )
        effective_inc = next(c for c in proj.contracts if c["name"] == "IncludedRule")
        assert effective_inc["forbidden_modules"] == ["myapp.legacy"]
        assert proj.contracts == Project.open(tmp_path, profile="strict_ci").contracts
        # 3. Deleting a root-defined contract removes it while preserving included & profile contracts
        assert proj.delete_contract("RootRule") is True
        assert {c["name"] for c in proj.contracts} == {
            "IncludedRule",
            "ProfileRule",
            "AddedRootRule",
        }
        assert proj.contracts == Project.open(tmp_path, profile="strict_ci").contracts
        # 4. Deleting the root override of IncludedRule restores the included contract;
        #    a subsequent delete of IncludedRule returns False and leaves included.toml untouched
        assert proj.delete_contract("IncludedRule") is True
        restored_inc = next(c for c in proj.contracts if c["name"] == "IncludedRule")
        assert restored_inc["forbidden_modules"] == ["myapp.db"]

        before_noop_inc = cfg.read_bytes()
        assert proj.delete_contract("IncludedRule") is False
        assert cfg.read_bytes() == before_noop_inc
        assert any(c["name"] == "IncludedRule" for c in proj.contracts)
        assert inc.read_text(encoding="utf-8") == inc_original

        # 5. Deleting a contract defined only in the active profile returns False and keeps it
        before_noop_prof = cfg.read_bytes()
        assert proj.delete_contract("ProfileRule") is False
        assert cfg.read_bytes() == before_noop_prof
        assert any(c["name"] == "ProfileRule" for c in proj.contracts)
        assert proj.contracts == Project.open(tmp_path, profile="strict_ci").contracts

    def test_add_or_update_contract_rejects_active_profile_collisions(
        self, tmp_path: Path
    ) -> None:
        pkg = tmp_path / "myapp"
        pkg.mkdir()
        (pkg / "__init__.py").write_text("", encoding="utf-8")

        inc = tmp_path / "included.toml"
        inc_original = (
            'project_packages = ["myapp"]\n\n'
            '[[contracts]]\n'
            'name = "IncludedOnly"\n'
            'type = "forbidden"\n'
            'source_modules = ["myapp.a"]\n'
            'forbidden_modules = ["myapp.b"]\n\n'
            '[[profiles.ci.contracts]]\n'
            'name = "InheritedProfileRule"\n'
            'type = "forbidden"\n'
            'source_modules = ["myapp.x"]\n'
            'forbidden_modules = ["myapp.y"]\n\n'
            '[profiles.grouped_ci.contracts.forbidden]\n'
            'name = "GroupedProfileRule"\n'
            'source_modules = ["myapp.g1"]\n'
            'forbidden_modules = ["myapp.g2"]\n'
        )
        inc.write_text(inc_original, encoding="utf-8")

        cfg = tmp_path / "buttress.toml"
        cfg.write_text(
            'source_roots = ["."]\n'
            'includes = ["included.toml"]\n\n'
            '[[contracts]]\n'
            'name = "RootAndProfile"\n'
            'type = "forbidden"\n'
            'source_modules = ["myapp.r1"]\n'
            'forbidden_modules = ["myapp.r2"]\n\n'
            '[[contracts]]\n'
            'name = "RootOnly"\n'
            'type = "forbidden"\n'
            'source_modules = ["myapp.r3"]\n'
            'forbidden_modules = ["myapp.r4"]\n\n'
            '[profiles.ci]\n'
            'treat_warnings_as_errors = true\n\n'
            '[[profiles.ci.contracts]]\n'
            'name = "ProfileOnly"\n'
            'type = "forbidden"\n'
            'source_modules = ["myapp.p1"]\n'
            'forbidden_modules = ["myapp.p2"]\n\n'
            '[[profiles.ci.contracts]]\n'
            'name = "RootAndProfile"\n'
            'type = "forbidden"\n'
            'source_modules = ["myapp.p3"]\n'
            'forbidden_modules = ["myapp.p4"]\n',
            encoding="utf-8",
        )

        proj = Project.open(tmp_path, profile="ci")
        before_cfg = cfg.read_bytes()

        # 1. Updating a contract defined only in the active profile fails
        with pytest.raises(ConfigurationError, match="active profile 'ci'"):
            proj.add_or_update_contract(
                {
                    "name": "ProfileOnly",
                    "type": "forbidden",
                    "source_modules": ["myapp.p1"],
                    "forbidden_modules": ["myapp.other"],
                }
            )
        assert cfg.read_bytes() == before_cfg

        # 2. Updating a contract defined in an included profile fails
        with pytest.raises(ConfigurationError, match="active profile 'ci'"):
            proj.add_or_update_contract(
                {
                    "name": "InheritedProfileRule",
                    "type": "forbidden",
                    "source_modules": ["myapp.x"],
                    "forbidden_modules": ["myapp.z"],
                }
            )
        assert cfg.read_bytes() == before_cfg

        # 3. Updating a root contract that is overridden by the active profile fails
        with pytest.raises(ConfigurationError, match="active profile 'ci'"):
            proj.add_or_update_contract(
                {
                    "name": "RootAndProfile",
                    "type": "forbidden",
                    "source_modules": ["myapp.r1"],
                    "forbidden_modules": ["myapp.other"],
                }
            )
        assert cfg.read_bytes() == before_cfg

        # 4. replace_name where old name collides with active profile fails
        with pytest.raises(ConfigurationError, match="active profile 'ci'"):
            proj.add_or_update_contract(
                {
                    "name": "RenamedRule",
                    "type": "forbidden",
                    "source_modules": ["myapp.p1"],
                    "forbidden_modules": ["myapp.p2"],
                },
                replace_name="ProfileOnly",
            )
        assert cfg.read_bytes() == before_cfg

        # 5. replace_name where new name collides with active profile fails
        with pytest.raises(ConfigurationError, match="active profile 'ci'"):
            proj.add_or_update_contract(
                {
                    "name": "ProfileOnly",
                    "type": "forbidden",
                    "source_modules": ["myapp.r3"],
                    "forbidden_modules": ["myapp.r4"],
                },
                replace_name="RootOnly",
            )
        assert cfg.read_bytes() == before_cfg

        # 6. Normal root update & overriding an included-only contract still succeeds
        proj.add_or_update_contract(
            {
                "name": "IncludedOnly",
                "type": "forbidden",
                "source_modules": ["myapp.a"],
                "forbidden_modules": ["myapp.c"],
            }
        )
        updated_inc = next(c for c in proj.contracts if c["name"] == "IncludedOnly")
        assert updated_inc["forbidden_modules"] == ["myapp.c"]
        assert inc.read_text(encoding="utf-8") == inc_original

        # 7. Grouped-dict profile contracts inherited via includes are also protected
        proj_grouped = Project.open(tmp_path, profile="grouped_ci")
        before_grouped_cfg = cfg.read_bytes()
        with pytest.raises(ConfigurationError, match="active profile 'grouped_ci'"):
            proj_grouped.add_or_update_contract(
                {
                    "name": "GroupedProfileRule",
                    "type": "forbidden",
                    "source_modules": ["myapp.g1"],
                    "forbidden_modules": ["myapp.g3"],
                }
            )
        assert cfg.read_bytes() == before_grouped_cfg

    def test_delete_contract_noop_preserves_root_toml_bytes_and_comments(
        self, tmp_path: Path
    ) -> None:
        pkg = tmp_path / "myapp"
        pkg.mkdir()
        (pkg / "__init__.py").write_text("", encoding="utf-8")

        inc = tmp_path / "base.toml"
        inc.write_text(
            'project_packages = ["myapp"]\n\n'
            '[[contracts]]\n'
            'name = "IncludedRule"\n'
            'type = "forbidden"\n'
            'source_modules = ["myapp.a"]\n'
            'forbidden_modules = ["myapp.b"]\n',
            encoding="utf-8",
        )

        # Case A: buttress.toml with comments and no [[contracts]] key
        cfg = tmp_path / "buttress.toml"
        cfg_text = (
            '# Preserve this top comment\n'
            'source_roots = ["."]\n'
            'includes = ["base.toml"]\n\n'
            '[profiles.ci]\n'
            'treat_warnings_as_errors = true\n'
        )
        cfg.write_text(cfg_text, encoding="utf-8")
        before_cfg_bytes = cfg.read_bytes()

        proj = Project.open(tmp_path, profile="ci")
        assert proj.delete_contract("IncludedRule") is False
        assert cfg.read_bytes() == before_cfg_bytes

        # Case B: pyproject.toml with [tool.buttress] and grouped contract dict
        cfg.unlink()
        pyproj = tmp_path / "pyproject.toml"
        pyproj_text = (
            '[project]\n'
            'name = "myapp"\n'
            'version = "0.1.0"\n\n'
            '# Keep this pyproject comment\n'
            '[tool.buttress]\n'
            'source_roots = ["."]\n'
            'includes = ["base.toml"]\n\n'
            '[tool.buttress.contracts.forbidden]\n'
            'name = "RootGrouped"\n'
            'source_modules = ["myapp.c"]\n'
            'forbidden_modules = ["myapp.d"]\n'
        )
        pyproj.write_text(pyproj_text, encoding="utf-8")
        before_pyproj_bytes = pyproj.read_bytes()

        proj2 = Project.open(tmp_path, config=pyproj)
        assert proj2.delete_contract("IncludedRule") is False
        assert pyproj.read_bytes() == before_pyproj_bytes

    def test_add_or_update_contract_detects_profile_collision_from_stale_project_instance(
        self, tmp_path: Path
    ) -> None:
        from buttress.utils.atomic_write import update_toml_transaction

        pkg = tmp_path / "myapp"
        pkg.mkdir()
        (pkg / "__init__.py").write_text("", encoding="utf-8")

        cfg = tmp_path / "buttress.toml"
        cfg.write_text(
            '# Keep this comment and formatting\n'
            'source_roots = ["."]\n'
            'project_packages = ["myapp"]\n\n'
            '[profiles.ci]\n'
            'treat_warnings_as_errors = true\n',
            encoding="utf-8",
        )

        # Open Project before another writer adds RaceRule to [profiles.ci]
        proj = Project.open(tmp_path, profile="ci")

        def _add_profile_rule(raw: dict[str, object]) -> None:
            profiles = raw.setdefault("profiles", {})
            assert isinstance(profiles, dict)
            ci = profiles.setdefault("ci", {})
            assert isinstance(ci, dict)
            ci["contracts"] = [
                {
                    "name": "RaceRule",
                    "type": "forbidden",
                    "source_modules": ["myapp.a"],
                    "forbidden_modules": ["myapp.b"],
                }
            ]

        update_toml_transaction(cfg, _add_profile_rule)
        before_bytes = cfg.read_bytes()

        with pytest.raises(ConfigurationError, match="active profile 'ci'"):
            proj.add_or_update_contract(
                {
                    "name": "RaceRule",
                    "type": "forbidden",
                    "source_modules": ["myapp.a"],
                    "forbidden_modules": ["myapp.c"],
                }
            )
        assert cfg.read_bytes() == before_bytes

        # A non-colliding root contract still succeeds
        proj.add_or_update_contract(
            {
                "name": "SafeRootRule",
                "type": "forbidden",
                "source_modules": ["myapp.x"],
                "forbidden_modules": ["myapp.y"],
            }
        )
        assert {c["name"] for c in proj.contracts} == {"RaceRule", "SafeRootRule"}

    def test_add_or_update_contract_serializes_profile_collision_check_under_transaction_lock(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import buttress.utils.atomic_write as atomic_write_module
        from buttress.configuration.loader import load_raw_toml

        pkg = tmp_path / "myapp"
        pkg.mkdir()
        (pkg / "__init__.py").write_text("", encoding="utf-8")

        cfg = tmp_path / "buttress.toml"
        cfg.write_text(
            'source_roots = ["."]\n'
            'project_packages = ["myapp"]\n\n'
            '[profiles.ci]\n'
            'treat_warnings_as_errors = true\n',
            encoding="utf-8",
        )

        proj = Project.open(tmp_path, profile="ci")
        original_update_toml_transaction = atomic_write_module.update_toml_transaction

        lock_acquired = threading.Event()
        allow_commit = threading.Event()
        caller_reached_tx = threading.Event()
        caller_done = threading.Event()
        writer_errors: list[BaseException] = []
        caller_errors: list[BaseException] = []

        def _contending_writer(raw: dict[str, Any]) -> None:
            lock_acquired.set()
            assert allow_commit.wait(timeout=5.0), "Timed out waiting for permission to commit"
            profiles = raw.setdefault("profiles", {})
            assert isinstance(profiles, dict)
            ci = profiles.setdefault("ci", {})
            assert isinstance(ci, dict)
            ci["contracts"] = [
                {
                    "name": "ContendedRule",
                    "type": "forbidden",
                    "source_modules": ["myapp.a"],
                    "forbidden_modules": ["myapp.b"],
                }
            ]

        def _run_writer() -> None:
            try:
                original_update_toml_transaction(cfg, _contending_writer)
            except BaseException as exc:
                writer_errors.append(exc)

        def _run_add_contract() -> None:
            try:
                proj.add_or_update_contract(
                    {
                        "name": "ContendedRule",
                        "type": "forbidden",
                        "source_modules": ["myapp.a"],
                        "forbidden_modules": ["myapp.c"],
                    }
                )
            except BaseException as exc:
                caller_errors.append(exc)
            finally:
                caller_done.set()

        writer_thread = threading.Thread(target=_run_writer, name="contending-writer")
        caller_thread = threading.Thread(target=_run_add_contract, name="contract-mutation")

        def _wrapped_transaction(
            config_path: Path,
            modifier: Callable[[dict[str, Any]], None],
            *,
            timeout: float = 15.0,
            skip_if_unchanged: bool = False,
        ) -> dict[str, Any]:
            if threading.current_thread() is caller_thread:
                caller_reached_tx.set()
            return original_update_toml_transaction(
                config_path,
                modifier,
                timeout=timeout,
                skip_if_unchanged=skip_if_unchanged,
            )

        monkeypatch.setattr(atomic_write_module, "update_toml_transaction", _wrapped_transaction)

        try:
            writer_thread.start()
            assert lock_acquired.wait(timeout=5.0), (
                "Timed out waiting for competing writer to acquire transaction lock"
            )

            caller_thread.start()
            assert caller_reached_tx.wait(timeout=5.0), (
                "Timed out waiting for add_or_update_contract() to reach update_toml_transaction()"
            )
            assert not caller_done.is_set(), (
                "add_or_update_contract() finished before acquiring the transaction lock"
            )

            # Release the competing writer only after add_or_update_contract() has reached
            # update_toml_transaction(). An unlocked pre-check would already have passed
            # before this point and missed ContendedRule.
            allow_commit.set()

            writer_thread.join(timeout=5.0)
            caller_thread.join(timeout=5.0)
            assert not writer_thread.is_alive(), "Competing writer thread did not terminate"
            assert not caller_thread.is_alive(), "Contract mutation thread did not terminate"
        finally:
            allow_commit.set()
            if writer_thread.is_alive():
                writer_thread.join(timeout=5.0)
            if caller_thread.is_alive():
                caller_thread.join(timeout=5.0)

        assert not writer_errors, f"Competing writer raised unexpected error: {writer_errors}"
        assert caller_done.is_set()
        assert len(caller_errors) == 1, f"Expected ConfigurationError, got: {caller_errors}"
        assert isinstance(caller_errors[0], ConfigurationError)
        assert "active profile 'ci'" in str(caller_errors[0])

        raw_after = load_raw_toml(cfg)
        assert "contracts" not in raw_after
        assert [c["name"] for c in raw_after["profiles"]["ci"]["contracts"]] == ["ContendedRule"]

    def test_project_config_mutations_serialize_under_project_lock(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Issue #107: sync, add_or_update_contract, delete_contract, save_contracts, and scan serialize on _lock."""
        import threading

        (tmp_path / "src" / "app").mkdir(parents=True)
        (tmp_path / "src" / "app" / "__init__.py").write_text("", encoding="utf-8")
        (tmp_path / "src" / "app" / "core.py").write_text("import app.helper\n", encoding="utf-8")
        (tmp_path / "src" / "app" / "helper.py").write_text("VAL = 1\n", encoding="utf-8")
        cfg = tmp_path / "buttress.toml"
        cfg.write_text(
            'source_roots = ["src"]\nproject_packages = ["app"]\n\n'
            '[[contracts]]\nname = "Initial"\ntype = "forbidden"\n'
            'source_modules = ["app.helper"]\nforbidden_modules = ["app.core"]\n',
            encoding="utf-8",
        )

        proj = Project.open(tmp_path)
        scan_entered = threading.Event()
        release_scan = threading.Event()
        orig_scan_project = proj._analysis_service.scan_project

        def blocking_scan_project(ctx: Any, config: Any, workspace: Any = None) -> Any:
            scan_entered.set()
            assert release_scan.wait(timeout=5.0)
            return orig_scan_project(ctx, config, workspace=workspace)

        monkeypatch.setattr(proj._analysis_service, "scan_project", blocking_scan_project)

        mutation_finished = threading.Event()
        mutation_errors: list[BaseException] = []

        def _run_add() -> None:
            try:
                proj.add_or_update_contract(
                    {
                        "name": "AddedRule",
                        "type": "forbidden",
                        "source_modules": ["app.core"],
                        "forbidden_modules": ["app.helper"],
                    }
                )
            except BaseException as exc:  # pragma: no cover - asserted empty
                mutation_errors.append(exc)
            finally:
                mutation_finished.set()

        scan_errors: list[BaseException] = []

        def _run_scan() -> None:
            try:
                proj.scan(force=True)
            except BaseException as exc:  # pragma: no cover - asserted empty
                scan_errors.append(exc)

        t_scan = threading.Thread(target=_run_scan)
        t_add = threading.Thread(target=_run_add)

        t_scan.start()
        try:
            assert scan_entered.wait(timeout=5.0)
            t_add.start()
            # add_or_update_contract must block on proj._lock while scan(force=True) holds it
            assert not mutation_finished.wait(timeout=0.1)
            release_scan.set()
            t_scan.join(timeout=5.0)
            t_add.join(timeout=5.0)
        finally:
            release_scan.set()
            if t_scan.is_alive():
                t_scan.join(timeout=5.0)
            if t_add.is_alive():
                t_add.join(timeout=5.0)

        assert not scan_errors
        assert not mutation_errors
        assert {c["name"] for c in proj.contracts} == {"Initial", "AddedRule"}

        # Concurrent save_contracts, delete_contract, and sync(dry_run=False) also succeed safely
        monkeypatch.undo()
        barrier = threading.Barrier(3)
        concurrent_errors: list[BaseException] = []

        def _do_save() -> None:
            try:
                barrier.wait(timeout=5.0)
                proj.save_contracts(
                    [
                        {
                            "name": "SavedRule",
                            "type": "forbidden",
                            "source_modules": ["app.helper"],
                            "forbidden_modules": ["app.core"],
                        }
                    ]
                )
            except BaseException as exc:  # pragma: no cover
                concurrent_errors.append(exc)

        def _do_delete() -> None:
            try:
                barrier.wait(timeout=5.0)
                proj.delete_contract("AddedRule")
            except BaseException as exc:  # pragma: no cover
                concurrent_errors.append(exc)

        def _do_sync() -> None:
            try:
                barrier.wait(timeout=5.0)
                proj.sync(dry_run=False)
            except BaseException as exc:  # pragma: no cover
                concurrent_errors.append(exc)

        threads = [threading.Thread(target=fn) for fn in (_do_save, _do_delete, _do_sync)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5.0)
            assert not t.is_alive()

        assert not concurrent_errors
        # Lock is released cleanly even after an exception in add_or_update_contract
        with pytest.raises(ConfigurationError):
            proj.add_or_update_contract({"name": "", "type": "forbidden"})
        assert proj.sync(dry_run=True) is not None

    def test_scan_force_refreshes_plugins_and_cache_dir_without_unnecessary_recreation(
        self, tmp_path: Path
    ) -> None:
        """Issue #107: scan(force=True) reloads plugins and cache_dir only when changed."""
        (tmp_path / "src" / "pkg").mkdir(parents=True)
        (tmp_path / "src" / "pkg" / "__init__.py").write_text("", encoding="utf-8")
        (tmp_path / "src" / "pkg" / "mod.py").write_text("VALUE = 1\n", encoding="utf-8")

        (tmp_path / "plugin_a.py").write_text(
            "from buttress.domain.contract import BaseContract, ContractResult\n"
            "from buttress.remediation.rules.base import BaseRemediationRule\n"
            "from buttress.remediation.models import FixabilityStatus, RemediationProposal\n\n"
            "class AlphaContract(BaseContract):\n"
            "    contract_type = 'custom_alpha'\n"
            "    def evaluate(self, graph):\n"
            "        return ContractResult(contract_name=self.name, contract_type=self.contract_type, passed=True)\n\n"
            "class AlphaRemediation(BaseRemediationRule):\n"
            "    rule_id = 'rem_alpha'\n"
            "    name = 'Alpha Remediation'\n"
            "    description = 'Alpha'\n"
            "    def can_remediate(self, finding, context=None): return False\n"
            "    def evaluate(self, finding, context=None):\n"
            "        return RemediationProposal(proposal_id='p', finding_id=finding.id, rule_id=self.rule_id, rule_name=self.name, fixability=FixabilityStatus.MANUAL, explanation='a')\n\n"
            "def register(registry):\n"
            "    registry.register('custom_alpha', AlphaContract)\n\n"
            "def register_remediations(registry):\n"
            "    registry.register(AlphaRemediation())\n",
            encoding="utf-8",
        )
        (tmp_path / "plugin_b.py").write_text(
            "from buttress.domain.contract import BaseContract, ContractResult\n"
            "from buttress.remediation.rules.base import BaseRemediationRule\n"
            "from buttress.remediation.models import FixabilityStatus, RemediationProposal\n\n"
            "class BetaContract(BaseContract):\n"
            "    contract_type = 'custom_beta'\n"
            "    def evaluate(self, graph):\n"
            "        return ContractResult(contract_name=self.name, contract_type=self.contract_type, passed=True)\n\n"
            "class BetaRemediation(BaseRemediationRule):\n"
            "    rule_id = 'rem_beta'\n"
            "    name = 'Beta Remediation'\n"
            "    description = 'Beta'\n"
            "    def can_remediate(self, finding, context=None): return False\n"
            "    def evaluate(self, finding, context=None):\n"
            "        return RemediationProposal(proposal_id='p', finding_id=finding.id, rule_id=self.rule_id, rule_name=self.name, fixability=FixabilityStatus.MANUAL, explanation='b')\n\n"
            "def register(registry):\n"
            "    registry.register('custom_beta', BetaContract)\n\n"
            "def register_remediations(registry):\n"
            "    registry.register(BetaRemediation())\n",
            encoding="utf-8",
        )

        cfg = tmp_path / "buttress.toml"
        cfg.write_text(
            'source_roots = ["src"]\n'
            'project_packages = ["pkg"]\n'
            'cache_dir = ".cache_a"\n'
            'plugins = ["plugin_a.py"]\n',
            encoding="utf-8",
        )

        proj = Project.open(tmp_path, allow_plugins=True)
        proj.scan()
        assert proj._contract_service.registry.is_registered("custom_alpha")
        assert not proj._contract_service.registry.is_registered("custom_beta")
        assert any(r.rule_id == "rem_alpha" for r in proj._remediation_service.registry.list_rules())
        assert (tmp_path / ".cache_a" / "metadata.sqlite3").is_file()
        cache_mgr_a = proj._analysis_service.scanner.cache_manager
        assert cache_mgr_a is not None
        assert cache_mgr_a.store.db_path == (tmp_path / ".cache_a" / "metadata.sqlite3").resolve()

        # Unchanged plugins and cache_dir -> services and cache_manager are NOT recreated
        orig_contract_svc = proj._contract_service
        orig_remediation_svc = proj._remediation_service
        proj.scan(force=True)
        assert proj._contract_service is orig_contract_svc
        assert proj._remediation_service is orig_remediation_svc
        assert proj._analysis_service.scanner.cache_manager is cache_mgr_a

        # Change both plugins and cache_dir on disk, then scan(force=True)
        cfg.write_text(
            'source_roots = ["src"]\n'
            'project_packages = ["pkg"]\n'
            'cache_dir = ".cache_b"\n'
            'plugins = ["plugin_b.py"]\n',
            encoding="utf-8",
        )
        proj.scan(force=True)
        assert proj._contract_service is not orig_contract_svc
        assert proj._remediation_service is not orig_remediation_svc
        assert proj._contract_service.registry.is_registered("custom_beta")
        assert not proj._contract_service.registry.is_registered("custom_alpha")
        rem_ids = {r.rule_id for r in proj._remediation_service.registry.list_rules()}
        assert "rem_beta" in rem_ids
        assert "rem_alpha" not in rem_ids

        cache_mgr_b = proj._analysis_service.scanner.cache_manager
        assert cache_mgr_b is not None
        assert cache_mgr_b is not cache_mgr_a
        assert (tmp_path / ".cache_b" / "metadata.sqlite3").is_file()
        assert cache_mgr_b.store.db_path == (tmp_path / ".cache_b" / "metadata.sqlite3").resolve()

        # Normal repeated scan continues to work with new cache_dir
        res_repeat = proj.scan()
        assert res_repeat.graph.has_node("pkg.mod")

        # Removing all plugins clears custom registrations
        cfg.write_text(
            'source_roots = ["src"]\n'
            'project_packages = ["pkg"]\n'
            'cache_dir = ".cache_b"\n'
            'plugins = []\n',
            encoding="utf-8",
        )
        proj.scan(force=True)
        assert not proj._contract_service.registry.is_registered("custom_beta")
        assert all(r.rule_id != "rem_beta" for r in proj._remediation_service.registry.list_rules())

    def test_analyze_test_impact_and_check_external_dependencies_snapshot_safely(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Issue #107: analyze_test_impact() and check_external_dependencies() use consistent locked snapshots."""
        import threading

        (tmp_path / "src" / "pkg").mkdir(parents=True)
        (tmp_path / "src" / "pkg" / "__init__.py").write_text("", encoding="utf-8")
        (tmp_path / "src" / "pkg" / "mod.py").write_text("VALUE = 1\n", encoding="utf-8")
        cfg = tmp_path / "buttress.toml"
        cfg.write_text('source_roots = ["src"]\nproject_packages = ["pkg"]\n', encoding="utf-8")
        (tmp_path / "pyproject.toml").write_text('[project]\nname = "demo"\ndependencies = []\n', encoding="utf-8")

        proj = Project.open(tmp_path)

        # 1. analyze_test_impact captures consistent (config_path, config) and releases _lock before running
        captured: dict[str, Any] = {}
        impact_entered = threading.Event()
        release_impact = threading.Event()

        def fake_run_impact(context: Any, config: Any, base_ref: str = "HEAD~1") -> str:
            captured["config_path"] = context.config_path
            captured["config"] = config
            impact_entered.set()
            assert release_impact.wait(timeout=5.0)
            return "impact-ok"

        monkeypatch.setattr(proj._test_impact_service, "run_test_impact_analysis", fake_run_impact)

        update_done = threading.Event()
        t_impact = threading.Thread(target=lambda: captured.setdefault("result", proj.analyze_test_impact()))
        t_impact.start()
        try:
            assert impact_entered.wait(timeout=5.0)
            # Concurrent update_settings() must NOT deadlock on proj._lock while impact analysis runs
            proj.update_settings({"strict": False})
            update_done.set()
            release_impact.set()
            t_impact.join(timeout=5.0)
        finally:
            release_impact.set()
            if t_impact.is_alive():
                t_impact.join(timeout=5.0)

        assert update_done.is_set()
        assert captured["result"] == "impact-ok"
        assert captured["config_path"] == cfg.resolve()
        assert captured["config"].strict is True

        # 2. check_external_dependencies passes local scan_result even if _cached_scan is cleared concurrently
        orig_check_ext = proj._analysis_service.check_external_dependencies
        ext_results: list[Any] = []
        ext_errors: list[BaseException] = []

        def instrumented_check_ext(*args: Any, **kwargs: Any) -> Any:
            # Simulate concurrent _cached_scan invalidation after scan() returned
            proj._cached_scan = None
            return orig_check_ext(*args, **kwargs)

        monkeypatch.setattr(proj._analysis_service, "check_external_dependencies", instrumented_check_ext)
        try:
            ext_results.append(proj.check_external_dependencies())
        except BaseException as exc:  # pragma: no cover
            ext_errors.append(exc)

        assert not ext_errors
        assert len(ext_results) == 1
        assert ext_results[0].to_dict()["status"] == "pass"

    def test_analyze_test_impact_deep_snapshot_isolated_from_save_contracts_and_sync(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Issue #107: analyze_test_impact() deep-copies config so concurrent save_contracts()/sync() cannot mutate it."""
        import threading

        (tmp_path / "src" / "pkg").mkdir(parents=True)
        (tmp_path / "src" / "pkg" / "__init__.py").write_text("", encoding="utf-8")
        (tmp_path / "src" / "pkg" / "a.py").write_text("import pkg.b\n", encoding="utf-8")
        (tmp_path / "src" / "pkg" / "b.py").write_text("VAL = 1\n", encoding="utf-8")
        cfg = tmp_path / "buttress.toml"
        cfg.write_text(
            'source_roots = ["src"]\n'
            'project_packages = ["pkg"]\n\n'
            '[[contracts]]\n'
            'name = "OrigRule"\n'
            'type = "forbidden"\n'
            'source_modules = ["pkg.b"]\n'
            'forbidden_modules = ["pkg.a"]\n',
            encoding="utf-8",
        )

        proj = Project.open(tmp_path)
        assert [c["name"] for c in proj.config.contracts] == ["OrigRule"]
        assert proj.config.modules == []

        captured: dict[str, Any] = {}
        impact_entered = threading.Event()
        release_impact = threading.Event()

        def fake_run_impact(context: Any, config: Any, base_ref: str = "HEAD~1") -> str:
            captured["config"] = config
            captured["contracts_before"] = [c["name"] for c in config.contracts]
            captured["modules_before"] = [m.path for m in config.modules]
            impact_entered.set()
            assert release_impact.wait(timeout=5.0)
            captured["contracts_after"] = [c["name"] for c in config.contracts]
            captured["modules_after"] = [m.path for m in config.modules]
            return "ok"

        monkeypatch.setattr(proj._test_impact_service, "run_test_impact_analysis", fake_run_impact)

        t_impact = threading.Thread(target=lambda: captured.setdefault("result", proj.analyze_test_impact()))
        t_impact.start()
        try:
            assert impact_entered.wait(timeout=5.0)
            # In-place mutations in save_contracts() and sync() must not deadlock AND must not mutate captured config
            proj.save_contracts(
                [
                    {
                        "name": "MutatedRule",
                        "type": "forbidden",
                        "source_modules": ["pkg.a"],
                        "forbidden_modules": ["pkg.b"],
                    }
                ]
            )
            _, changed = proj.sync(dry_run=False)
            assert changed is True
            release_impact.set()
            t_impact.join(timeout=5.0)
        finally:
            release_impact.set()
            if t_impact.is_alive():
                t_impact.join(timeout=5.0)

        assert captured["result"] == "ok"
        assert captured["config"] is not proj.config
        assert captured["contracts_before"] == ["OrigRule"]
        assert captured["contracts_after"] == ["OrigRule"]
        assert captured["modules_before"] == []
        assert captured["modules_after"] == []
        assert [c["name"] for c in proj.contracts] == ["MutatedRule"]
        assert "pkg.a" in proj.modules

        # Lock is released cleanly if run_test_impact_analysis raises an exception
        def raising_impact(*_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("impact boom")

        monkeypatch.setattr(proj._test_impact_service, "run_test_impact_analysis", raising_impact)
        with pytest.raises(RuntimeError, match="impact boom"):
            proj.analyze_test_impact()
        assert proj.scan() is not None

    def test_remediation_operations_reflect_plugin_refresh_and_apply_rollback_safely(
        self, tmp_path: Path
    ) -> None:
        """Issue #107: remediation methods see refreshed plugin registry and apply/rollback without deadlocks."""
        import threading

        (tmp_path / "src" / "pkg").mkdir(parents=True)
        (tmp_path / "src" / "pkg" / "__init__.py").write_text("", encoding="utf-8")
        (tmp_path / "src" / "pkg" / "bad.py").write_text("SECRET = 1\n", encoding="utf-8")
        (tmp_path / "src" / "pkg" / "caller.py").write_text("import pkg.bad\n", encoding="utf-8")

        (tmp_path / "rem_plugin.py").write_text(
            "from buttress.domain.contract import BaseContract, ContractResult\n"
            "from buttress.remediation.rules.base import BaseRemediationRule\n"
            "from buttress.remediation.models import FixabilityStatus, RemediationProposal\n\n"
            "class CustomContract(BaseContract):\n"
            "    contract_type = 'custom_rem_contract'\n"
            "    def evaluate(self, graph):\n"
            "        return ContractResult(contract_name=self.name, contract_type=self.contract_type, passed=True)\n\n"
            "class CustomRemRule(BaseRemediationRule):\n"
            "    rule_id = 'custom_rem_rule'\n"
            "    name = 'Custom Rem Rule'\n"
            "    description = 'Custom remediation rule'\n"
            "    def can_remediate(self, finding, context=None): return False\n"
            "    def evaluate(self, finding, context=None):\n"
            "        return RemediationProposal(proposal_id='p', finding_id=finding.id, rule_id=self.rule_id, rule_name=self.name, fixability=FixabilityStatus.MANUAL, explanation='custom')\n\n"
            "def register(registry):\n"
            "    registry.register('custom_rem_contract', CustomContract)\n\n"
            "def register_remediations(registry):\n"
            "    registry.register(CustomRemRule())\n",
            encoding="utf-8",
        )

        cfg = tmp_path / "buttress.toml"
        cfg.write_text(
            'source_roots = ["src"]\n'
            'project_packages = ["pkg"]\n\n'
            '[[contracts]]\n'
            'name = "NoBad"\n'
            'type = "forbidden"\n'
            'source_modules = ["pkg.caller"]\n'
            'forbidden_modules = ["pkg.bad"]\n',
            encoding="utf-8",
        )

        proj = Project.open(tmp_path, allow_plugins=True)
        assert all(r["rule_id"] != "custom_rem_rule" for r in proj.get_remediation_rules())

        # Refresh plugins via update_settings() -> get_remediation_rules() & evaluate_remediations() see new registry
        proj.update_settings({"plugins": ["rem_plugin.py"]})
        assert any(r["rule_id"] == "custom_rem_rule" for r in proj.get_remediation_rules())

        # Concurrent get_remediation_rules() during plugin toggle remains consistent
        errors: list[BaseException] = []
        observed_valid: list[bool] = []
        barrier = threading.Barrier(2)

        def _toggle_plugins() -> None:
            try:
                barrier.wait(timeout=5.0)
                proj.update_settings({"plugins": []})
            except BaseException as exc:  # pragma: no cover
                errors.append(exc)

        def _read_rules() -> None:
            try:
                barrier.wait(timeout=5.0)
                rules = proj.get_remediation_rules()
                observed_valid.append(any(r["rule_id"] == "remove_unused_forbidden_import" for r in rules))
            except BaseException as exc:  # pragma: no cover
                errors.append(exc)

        t1 = threading.Thread(target=_toggle_plugins)
        t2 = threading.Thread(target=_read_rules)
        t1.start()
        t2.start()
        t1.join(timeout=5.0)
        t2.join(timeout=5.0)
        assert not errors
        assert observed_valid == [True]
        assert all(r["rule_id"] != "custom_rem_rule" for r in proj.get_remediation_rules())

        # Full remediation evaluate -> preview -> apply -> rollback works without deadlocking on nested scan/check
        plan = proj.evaluate_remediations()
        assert len(plan.eligible_proposals) == 1
        finding_id = plan.proposals[0].finding_id
        preview = proj.preview_remediation(finding_id)
        assert preview is not None
        tx_rec, ver_res = proj.apply_remediations(finding_id=finding_id)
        assert tx_rec.tx_id
        assert ver_res.passed is True
        assert "import pkg.bad" not in (tmp_path / "src" / "pkg" / "caller.py").read_text(encoding="utf-8")

        rb_rec, _ = proj.rollback_remediation(tx_rec.tx_id)
        assert rb_rec.rolled_back is True
        assert "import pkg.bad" in (tmp_path / "src" / "pkg" / "caller.py").read_text(encoding="utf-8")

    @pytest.mark.parametrize("extra", ["", "[tool.other]\nenabled = true\n"])
    def test_delete_contract_preserves_foreign_pyproject_contracts(self, tmp_path: Path, extra: str) -> None:
        cfg = tmp_path / "pyproject.toml"
        original = ('# Owned by another tool\n[[contracts]]\nname = "Foreign"\n' + extra).encode()
        cfg.write_bytes(original)
        project = Project(root=tmp_path, config=ButtressConfig(), config_path=cfg)

        assert project.delete_contract("Foreign") is False
        assert cfg.read_bytes() == original

    def test_add_contract_creates_missing_pyproject_tables(self, tmp_path: Path) -> None:
        cfg = tmp_path / "pyproject.toml"
        cfg.write_text(
            '[project]\nname = "demo"\nversion = "1.0"\n\n'
            '[tool.other]\nsetting = true\n',
            encoding="utf-8",
        )

        project = Project(
            root=tmp_path,
            config=ButtressConfig(),
            config_path=cfg,
        )
        project.add_or_update_contract({
            "name": "TestRule",
            "type": "forbidden",
            "source_modules": ["app.a"],
            "forbidden_modules": ["app.b"],
        })

        try:
            import tomllib
        except ModuleNotFoundError:
            import tomli as tomllib
        data = tomllib.loads(cfg.read_text(encoding="utf-8"))
        assert data["project"]["name"] == "demo"
        assert data["tool"]["other"]["setting"] is True
        assert data["tool"]["buttress"]["contracts"][0]["name"] == "TestRule"

    def test_save_contracts_creates_missing_pyproject_tables(self, tmp_path: Path) -> None:
        cfg = tmp_path / "pyproject.toml"
        cfg.write_text('[project]\nname = "demo"\n', encoding="utf-8")

        project = Project(
            root=tmp_path,
            config=ButtressConfig(),
            config_path=cfg,
        )
        project.save_contracts([{
            "name": "SavedRule",
            "type": "forbidden",
            "source_modules": ["app.a"],
            "forbidden_modules": ["app.b"],
        }])

        try:
            import tomllib
        except ModuleNotFoundError:
            import tomli as tomllib
        data = tomllib.loads(cfg.read_text(encoding="utf-8"))
        assert data["project"]["name"] == "demo"
        assert data["tool"]["buttress"]["contracts"][0]["name"] == "SavedRule"



    @pytest.mark.parametrize(
        "method_name, toml_content",
        [
            ("add_or_update_contract", 'tool = "invalid"\n'),
            ("save_contracts", 'tool = "invalid"\n'),
            ("add_or_update_contract", '[tool]\nbuttress = "invalid"\n'),
            ("save_contracts", '[tool]\nbuttress = "invalid"\n'),
        ],
    )
    def test_contract_save_rejects_malformed_pyproject_without_corruption(
        self, tmp_path: Path, method_name: str, toml_content: str
    ) -> None:
        cfg = tmp_path / "pyproject.toml"
        cfg.write_text(toml_content, encoding="utf-8")

        project = Project(
            root=tmp_path,
            config=ButtressConfig(),
            config_path=cfg,
        )

        contract = {
            "name": "TestRule",
            "type": "forbidden",
            "source_modules": ["app.a"],
            "forbidden_modules": ["app.b"],
        }

        with pytest.raises(ConfigurationError):
            if method_name == "add_or_update_contract":
                project.add_or_update_contract(contract)
            else:
                project.save_contracts([contract])

        assert cfg.read_text(encoding="utf-8") == toml_content
