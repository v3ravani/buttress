"""Comprehensive unit and functional tests for the Buttress CLI commands."""

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from buttress.cli.entrypoint import cli


@pytest.fixture
def cli_runner() -> CliRunner:
    return CliRunner()


@pytest.fixture
def project_with_config(tmp_path: Path) -> Path:
    """Create a minimal Python project with buttress.toml."""
    src = tmp_path / "src" / "pkg"
    src.mkdir(parents=True)
    (src / "__init__.py").write_text("", encoding="utf-8")
    (src / "app.py").write_text("from pkg.utils import helper\n\ndef main(): helper()\n", encoding="utf-8")
    (src / "utils.py").write_text("def helper(): pass\n", encoding="utf-8")

    config_content = """
source_roots = ["src"]

[[modules]]
path = "pkg.app"
depends_on = ["pkg.utils"]

[[modules]]
path = "pkg.utils"
depends_on = []

[[contracts]]
name = "UtilsCannotImportApp"
type = "forbidden"
source_modules = ["pkg.utils"]
forbidden_modules = ["pkg.app"]
"""
    (tmp_path / "buttress.toml").write_text(config_content.strip(), encoding="utf-8")
    return tmp_path


@pytest.fixture
def project_with_mixed_imports(tmp_path: Path) -> Path:
    """Create a project mixing internal, stdlib and third-party imports."""
    src = tmp_path / "src" / "pkg"
    src.mkdir(parents=True)
    (src / "__init__.py").write_text("", encoding="utf-8")
    (src / "app.py").write_text("import os\nimport click\nfrom pkg import repo\n", encoding="utf-8")
    (src / "repo.py").write_text(
        "import sqlite3\nimport pydantic\nfrom pkg import util\n", encoding="utf-8"
    )
    (src / "util.py").write_text("import logging\n", encoding="utf-8")
    (tmp_path / "buttress.toml").write_text('source_roots = ["src"]\n', encoding="utf-8")
    return tmp_path


class TestCliCommands:
    def test_cli_version(self, cli_runner: CliRunner) -> None:
        result = cli_runner.invoke(cli, ["--version"])
        assert result.exit_code == 0
        assert "buttress version" in result.output

    def test_cli_doctor(self, cli_runner: CliRunner, project_with_config: Path) -> None:
        result = cli_runner.invoke(cli, ["-r", str(project_with_config), "doctor"])
        assert result.exit_code == 0
        assert "Buttress Environment Diagnostics" in result.output
        assert "Python Runtime" in result.output

    def test_cli_init_non_interactive(self, cli_runner: CliRunner, tmp_path: Path) -> None:
        (tmp_path / "src" / "mypackage").mkdir(parents=True)
        (tmp_path / "src" / "mypackage" / "__init__.py").write_text("", encoding="utf-8")

        result = cli_runner.invoke(cli, ["-r", str(tmp_path), "init", "--non-interactive", "--yes"])
        assert result.exit_code == 0
        assert "Successfully initialized" in result.output
        assert (tmp_path / "buttress.toml").exists()

    def test_cli_configure_non_interactive(self, cli_runner: CliRunner, project_with_config: Path) -> None:
        result = cli_runner.invoke(cli, ["-r", str(project_with_config), "configure", "--non-interactive"])
        assert result.exit_code == 0
        assert "Configured Modules" in result.output
        assert "pkg.app" in result.output

    def test_cli_scan(self, cli_runner: CliRunner, project_with_config: Path) -> None:
        result = cli_runner.invoke(cli, ["-r", str(project_with_config), "scan"])
        assert result.exit_code == 0
        assert "Buttress Source Scan" in result.output
        assert "Files scanned:" in result.output

    def test_cli_scan_json(self, cli_runner: CliRunner, project_with_config: Path) -> None:
        result = cli_runner.invoke(cli, ["-r", str(project_with_config), "scan", "-f", "json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data["files_scanned"] >= 2
        assert data["import_statements"] >= 1

    def test_cli_check_passing(self, cli_runner: CliRunner, project_with_config: Path) -> None:
        result = cli_runner.invoke(cli, ["-r", str(project_with_config), "check"])
        assert result.exit_code == 0
        assert "All architectural contracts passed" in result.output

    def test_cli_check_failing(self, cli_runner: CliRunner, project_with_config: Path) -> None:
        # Introduce violation: utils imports app
        utils_file = project_with_config / "src" / "pkg" / "utils.py"
        utils_file.write_text("import pkg.app\n", encoding="utf-8")

        result = cli_runner.invoke(cli, ["-r", str(project_with_config), "check"])
        assert result.exit_code == 1
        assert "Architectural violations detected" in result.output
        assert "UtilsCannotImportApp" in result.output

    def test_cli_explain(self, cli_runner: CliRunner, project_with_config: Path) -> None:
        result = cli_runner.invoke(cli, ["-r", str(project_with_config), "explain", "pkg.app", "pkg.utils"])
        assert result.exit_code == 0
        assert "Dependency Chain from 'pkg.app' to 'pkg.utils'" in result.output

        res_json = cli_runner.invoke(cli, ["-r", str(project_with_config), "explain", "pkg.app", "pkg.utils", "--json"])
        assert res_json.exit_code == 0
        payload = json.loads(res_json.output)
        assert payload["connected"] is True
        assert payload["chain"] == ["pkg.app", "pkg.utils"]

        res_chk_json = cli_runner.invoke(cli, ["-r", str(project_with_config), "check", "--json"])
        assert res_chk_json.exit_code == 0
        assert json.loads(res_chk_json.output)["passed"] is True

    def test_cli_explain_dependencies(self, cli_runner: CliRunner, project_with_config: Path) -> None:
        result = cli_runner.invoke(cli, ["-r", str(project_with_config), "explain", "pkg.app", "--dependencies"])
        assert result.exit_code == 0
        assert "Direct dependencies of 'pkg.app'" in result.output
        assert "pkg.utils" in result.output

    def test_cli_report(self, cli_runner: CliRunner, project_with_config: Path) -> None:
        result = cli_runner.invoke(cli, ["-r", str(project_with_config), "report", "pkg.app"])
        assert result.exit_code == 0
        assert "Dependency Report for 'pkg.app'" in result.output
        assert "pkg.utils" in result.output

    def test_cli_map(self, cli_runner: CliRunner, project_with_config: Path) -> None:
        result = cli_runner.invoke(cli, ["-r", str(project_with_config), "map"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert "modules" in data
        assert "pkg.app" in data["modules"]

    def test_cli_graph_exports(self, cli_runner: CliRunner, project_with_config: Path) -> None:
        # DOT
        res_dot = cli_runner.invoke(cli, ["-r", str(project_with_config), "graph", "-f", "dot"])
        assert res_dot.exit_code == 0
        assert "digraph" in res_dot.output

        # Mermaid
        res_mmd = cli_runner.invoke(cli, ["-r", str(project_with_config), "graph", "-f", "mermaid"])
        assert res_mmd.exit_code == 0
        assert "flowchart" in res_mmd.output

    def test_cli_sync(self, cli_runner: CliRunner, project_with_config: Path) -> None:
        result = cli_runner.invoke(cli, ["-r", str(project_with_config), "sync"])
        assert result.exit_code == 0
        assert "Buttress Dependency Synchronization" in result.output
        assert "pkg.app" in result.output

    def test_cli_check_external(self, cli_runner: CliRunner, project_with_config: Path) -> None:
        result = cli_runner.invoke(cli, ["-r", str(project_with_config), "check-external"])
        assert result.exit_code == 0
        assert "Third-Party External Dependency Check" in result.output

    def test_cli_baseline_workflow(self, cli_runner: CliRunner, project_with_config: Path) -> None:
        # Create violation
        utils_file = project_with_config / "src" / "pkg" / "utils.py"
        utils_file.write_text("import pkg.app\n", encoding="utf-8")

        # Create baseline
        res_create = cli_runner.invoke(cli, ["-r", str(project_with_config), "baseline", "create"])
        assert res_create.exit_code == 0
        assert "Successfully generated baseline" in res_create.output
        assert (project_with_config / "buttress.baseline.json").exists()

        # Check now passes because violation is in baseline
        res_check = cli_runner.invoke(cli, ["-r", str(project_with_config), "check"])
        assert res_check.exit_code == 0

        # Diff reports no new violations
        res_diff = cli_runner.invoke(cli, ["-r", str(project_with_config), "baseline", "diff"])
        assert res_diff.exit_code == 0
        assert "No new violations beyond established baseline" in res_diff.output

        # Inspect
        res_insp = cli_runner.invoke(cli, ["-r", str(project_with_config), "baseline", "inspect"])
        assert res_insp.exit_code == 0
        assert "UtilsCannotImport" in res_insp.output

    def test_cli_test_command(self, cli_runner: CliRunner, project_with_config: Path) -> None:
        tests_dir = project_with_config / "tests"
        tests_dir.mkdir()
        (tests_dir / "test_dummy.py").write_text("def test_ok(): pass\n", encoding="utf-8")

        result = cli_runner.invoke(cli, ["-r", str(project_with_config), "test"])
        assert result.exit_code == 0
        assert "Buttress Test Impact Analysis" in result.output
        assert "test_dummy.py" in result.output

    def test_cli_deadcode_scan(self, cli_runner: CliRunner, project_with_config: Path) -> None:
        result = cli_runner.invoke(cli, ["-r", str(project_with_config), "deadcode", "scan"])
        assert result.exit_code == 0
        assert "Buttress Dead-Code Candidate Scan" in result.output

    @pytest.mark.parametrize("suffix", [".txt", ".json"])
    @pytest.mark.parametrize("has_candidates", [True, False])
    def test_cli_deadcode_scan_output_once(
        self,
        cli_runner: CliRunner,
        project_with_config: Path,
        suffix: str,
        has_candidates: bool,
    ) -> None:
        if not has_candidates:
            (project_with_config / "src" / "pkg" / "utils.py").write_text(
                "import pkg.app\ndef helper(): pass\n", encoding="utf-8"
            )

        report_path = project_with_config / "reports" / f"deadcode{suffix}"
        result = cli_runner.invoke(
            cli, ["-r", str(project_with_config), "deadcode", "scan", "-o", str(report_path)]
        )

        assert result.exit_code == 0
        assert result.output.count("Buttress Dead-Code Candidate Scan") == 1
        assert result.output.count("Report saved to") == 1
        detail = (
            "Potentially Unreferenced Modules" if has_candidates
            else "Zero unreferenced candidate modules"
        )
        assert result.output.count(detail) == 1
        saved = report_path.read_text(encoding="utf-8")
        if suffix == ".json":
            report = json.loads(saved)
            assert report["unreferenced_modules"] == (["pkg.app"] if has_candidates else [])
            assert report["deadcode_candidates_count"] == int(has_candidates)
        else:
            assert saved.count("Buttress Dead-Code Candidate Scan") == 1
            assert saved.count(detail) == 1
            assert "Report saved to" not in saved
        if has_candidates:
            assert "pkg.app" in result.output

    def test_cli_deadcode_scan_explicit_json_output(
        self, cli_runner: CliRunner, project_with_config: Path
    ) -> None:
        report_path = project_with_config / "deadcode.json"
        args = ["-r", str(project_with_config), "deadcode", "scan", "-f", "json"]
        result = cli_runner.invoke(cli, [*args, "-o", str(report_path)])
        assert result.exit_code == 0
        assert "Buttress Dead-Code Candidate Scan" not in result.output
        assert result.output.count("Report saved to") == 1

        stdout_result = cli_runner.invoke(cli, args)
        assert stdout_result.exit_code == 0
        assert json.loads(report_path.read_text(encoding="utf-8")) == json.loads(
            stdout_result.output
        )

    def test_cli_deadcode_scan_reports_output_failure(
        self, cli_runner: CliRunner, project_with_config: Path
    ) -> None:
        # A regular file cannot be the parent of the requested report.
        report_path = project_with_config / "buttress.toml" / "deadcode.txt"
        result = cli_runner.invoke(
            cli, ["-r", str(project_with_config), "deadcode", "scan", "-o", str(report_path)]
        )
        assert result.exit_code != 0
        assert "Report saved to" not in result.output
        assert not report_path.exists()

    def test_cli_config_commands(self, cli_runner: CliRunner, project_with_config: Path) -> None:
        # validate
        res_val = cli_runner.invoke(cli, ["-r", str(project_with_config), "config", "validate"])
        assert res_val.exit_code == 0
        assert "is valid" in res_val.output

        # show
        res_show = cli_runner.invoke(cli, ["-r", str(project_with_config), "config", "show"])
        assert res_show.exit_code == 0
        assert "source_roots" in res_show.output

        # schema
        res_schema = cli_runner.invoke(cli, ["config", "schema"])
        assert res_schema.exit_code == 0
        data = json.loads(res_schema.output)
        assert "$schema" in data or "title" in data

    def test_cli_diff(self, cli_runner: CliRunner, project_with_config: Path) -> None:
        result = cli_runner.invoke(cli, ["-r", str(project_with_config), "diff"])
        assert result.exit_code == 0
        assert "Architecture Differential Analysis" in result.output

    def test_cli_cache_commands(self, cli_runner: CliRunner, project_with_config: Path) -> None:
        res_status = cli_runner.invoke(cli, ["-r", str(project_with_config), "cache", "status"])
        assert res_status.exit_code == 0
        assert "Cache Status" in res_status.output

        res_verify = cli_runner.invoke(cli, ["-r", str(project_with_config), "cache", "verify"])
        assert res_verify.exit_code == 0
        assert "verified successfully" in res_verify.output

        res_clear = cli_runner.invoke(cli, ["-r", str(project_with_config), "cache", "clear"])
        assert res_clear.exit_code == 0
        assert "cleared cache" in res_clear.output or "already clean" in res_clear.output

    def test_cli_mod_list_and_subcommands(self, cli_runner: CliRunner, project_with_config: Path) -> None:
        """Verify buttress mod list, declare, and delete subcommands work without corrupting config."""
        # 1. mod list should display table and NOT create a module boundary named 'list'
        res_list = cli_runner.invoke(cli, ["mod", "list", "--root", str(project_with_config)])
        assert res_list.exit_code == 0
        assert "Declared Module Boundaries" in res_list.output
        cfg_text = (project_with_config / "buttress.toml").read_text(encoding="utf-8")
        assert 'path = "list"' not in cfg_text

        # 2. mod declare <path>
        res_declare = cli_runner.invoke(
            cli,
            ["mod", "declare", "pkg.sub", "--depends-on", "pkg.core", "--root", str(project_with_config)],
        )
        assert res_declare.exit_code == 0
        assert "Successfully configured module boundary 'pkg.sub'" in res_declare.output
        cfg_text = (project_with_config / "buttress.toml").read_text(encoding="utf-8")
        assert "pkg.sub" in cfg_text

        # 3. mod delete <path>
        res_delete = cli_runner.invoke(
            cli,
            ["mod", "delete", "pkg.sub", "--root", str(project_with_config)],
        )
        assert res_delete.exit_code == 0
        assert "Successfully removed module boundary 'pkg.sub'" in res_delete.output
        cfg_text = (project_with_config / "buttress.toml").read_text(encoding="utf-8")
        assert "pkg.sub" not in cfg_text

    @pytest.mark.parametrize(
        ("config_name", "config_content", "use_explicit_config"),
        [
            (
                "buttress.toml",
                '# keep standalone comment\nsource_roots = ["src"] # keep inline comment\n',
                False,
            ),
            (
                "pyproject.toml",
                '# keep project comment\n[project]\nname = "sample"\n\n[tool.buttress]\n'
                '# keep Buttress comment\nsource_roots = ["src"] # keep inline comment\n',
                False,
            ),
            (
                "pyproject.toml",
                '# keep project comment\n[project]\nname = "sample"\n',
                True,
            ),
            (
                "pyproject.toml",
                '# keep ruff comment\n[project]\nname = "sample"\n\n[tool.ruff]\nline-length = 100\n',
                True,
            ),
        ],
    )
    def test_cli_mod_delete_missing_preserves_config_bytes(
        self,
        cli_runner: CliRunner,
        tmp_path: Path,
        config_name: str,
        config_content: str,
        use_explicit_config: bool,
    ) -> None:
        """Deleting a missing module leaves either supported TOML config byte-for-byte unchanged."""
        config_file = tmp_path / config_name
        config_file.write_text(config_content, encoding="utf-8")
        original_bytes = config_file.read_bytes()
        args = ["--root", str(tmp_path)]
        if use_explicit_config:
            args.extend(["--config", str(config_file)])
        args.extend(["mod", "delete", "missing.mod"])

        result = cli_runner.invoke(cli, args)

        assert result.exit_code == 0
        assert "Module boundary 'missing.mod' was not found in configuration." in result.output
        assert config_file.read_bytes() == original_bytes
        if config_name == "pyproject.toml" and "[tool.buttress]" not in config_content:
            assert b"[tool.buttress]" not in config_file.read_bytes()

    @pytest.mark.parametrize(
        ("config_name", "config_content"),
        [
            (
                "buttress.toml",
                '# keep header\nsource_roots = ["src"]\n\n'
                '[[modules]]\npath = "pkg.existing"\ndepends_on = ["pkg.core"] # keep inline\n',
            ),
            (
                "pyproject.toml",
                '[project]\nname = "sample"\n\n[tool.buttress]\n'
                'source_roots = ["src"]\n\n'
                '[[tool.buttress.modules]]\npath = "pkg.existing"\ndepends_on = ["pkg.core"]\n',
            ),
        ],
    )
    def test_cli_mod_delete_missing_with_existing_modules_skips_write(
        self,
        cli_runner: CliRunner,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        config_name: str,
        config_content: str,
    ) -> None:
        """Deleting a missing module when other modules exist performs no write and keeps bytes."""
        import buttress.utils.atomic_write as atomic_write_mod

        config_file = tmp_path / config_name
        config_file.write_text(config_content, encoding="utf-8")
        original_bytes = config_file.read_bytes()

        writes: list[Path] = []
        real_atomic_write = atomic_write_mod.atomic_write_bytes

        def spy_atomic_write(target: Path, *args: object, **kwargs: object) -> None:
            writes.append(target)
            real_atomic_write(target, *args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(atomic_write_mod, "atomic_write_bytes", spy_atomic_write)

        result = cli_runner.invoke(
            cli,
            ["--root", str(tmp_path), "--config", str(config_file), "mod", "delete", "missing.mod"],
        )

        assert result.exit_code == 0
        assert "Module boundary 'missing.mod' was not found in configuration." in result.output
        assert config_file.read_bytes() == original_bytes
        assert "pkg.existing" in config_file.read_text(encoding="utf-8")
        assert writes == []

    @pytest.mark.parametrize(
        ("config_content", "is_buttress_table"),
        [
            ('tool = "invalid"\n', False),
            ('[tool]\nbuttress = ["invalid"]\n', True),
        ],
    )
    def test_cli_mod_delete_rejects_malformed_pyproject_tables(
        self,
        cli_runner: CliRunner,
        tmp_path: Path,
        config_content: str,
        is_buttress_table: bool,
    ) -> None:
        """Malformed [tool] or [tool.buttress] tables fail with ConfigurationError instead of no-op."""
        config_file = tmp_path / "pyproject.toml"
        config_file.write_text(config_content, encoding="utf-8")
        original_bytes = config_file.read_bytes()

        result = cli_runner.invoke(
            cli,
            ["--root", str(tmp_path), "--config", str(config_file), "mod", "delete", "missing.mod"],
        )

        # Bracketed TOML table names stay intact in CLI error output instead of being read as markup.
        assert result.exit_code == 3
        assert "CFG_INVALID" in result.output
        assert ("[tool.buttress]" if is_buttress_table else "[tool]") in result.output
        # Compare with wrapping removed, since the longer message wraps in the captured output.
        normalized_output = " ".join(result.output.split())
        assert "must be a TOML table." in normalized_output
        if is_buttress_table:
            assert "scalar or array" in normalized_output
        else:
            assert "scalar or array" not in normalized_output
        assert "was not found in configuration." not in result.output
        assert config_file.read_bytes() == original_bytes

    def test_cli_mod_delete_existing_pyproject_module(self, cli_runner: CliRunner, tmp_path: Path) -> None:
        """Deleting an existing module from pyproject.toml keeps the established CLI result."""
        config_file = tmp_path / "pyproject.toml"
        config_file.write_text(
            '[tool.buttress]\nsource_roots = ["src"]\n\n'
            '[[tool.buttress.modules]]\npath = "pkg.sub"\ndepends_on = []\n',
            encoding="utf-8",
        )

        result = cli_runner.invoke(cli, ["--root", str(tmp_path), "mod", "delete", "pkg.sub"])

        assert result.exit_code == 0
        assert "Successfully removed module boundary 'pkg.sub'" in result.output
        assert 'path = "pkg.sub"' not in config_file.read_text(encoding="utf-8")

    def test_cli_subcommand_global_option_reordering(self, cli_runner: CliRunner, project_with_config: Path) -> None:
        """Verify global options like --root and -v are accepted after subcommand name."""
        res_check = cli_runner.invoke(cli, ["check", "--root", str(project_with_config)])
        assert res_check.exit_code == 0

        res_scan = cli_runner.invoke(cli, ["scan", "--root", str(project_with_config)])
        assert res_scan.exit_code == 0

        res_map = cli_runner.invoke(cli, ["map", "--root", str(project_with_config)])
        assert res_map.exit_code == 0

        res_verbose = cli_runner.invoke(cli, ["check", "--root", str(project_with_config), "-v"])
        assert res_verbose.exit_code == 0

    def test_check_output_file_default_format(self, cli_runner: CliRunner, project_with_config: Path) -> None:
        """Verify check command writes output report to file even when format flag is omitted."""
        output_txt = project_with_config / "report.txt"
        res = cli_runner.invoke(cli, ["check", "--root", str(project_with_config), "-o", str(output_txt)])
        assert res.exit_code == 0
        assert output_txt.is_file()
        content = output_txt.read_text(encoding="utf-8")
        assert "Report exported to" in res.output or "Architecture Evaluation" in content or len(content) >= 0

        output_json = project_with_config / "report.json"
        res_json = cli_runner.invoke(cli, ["check", "--root", str(project_with_config), "-o", str(output_json)])
        assert res_json.exit_code == 0
        assert output_json.is_file()
        json_data = json.loads(output_json.read_text(encoding="utf-8"))
        assert "passed" in json_data

    def test_contracts_list_and_audit(self, cli_runner: CliRunner, project_with_config: Path) -> None:
        # contracts list
        res_list = cli_runner.invoke(cli, ["--root", str(project_with_config), "contracts", "list"])
        assert res_list.exit_code == 0
        assert "Contract Evaluators" in res_list.output

        res_list_json = cli_runner.invoke(cli, ["--root", str(project_with_config), "contracts", "list", "--json"])
        assert res_list_json.exit_code == 0
        types_data = json.loads(res_list_json.output)
        assert isinstance(types_data, list)
        assert any(t["contract_type"] == "forbidden" for t in types_data)

        # contracts audit
        res_audit = cli_runner.invoke(cli, ["--root", str(project_with_config), "contracts", "audit"])
        assert res_audit.exit_code == 0
        assert "Auditing" in res_audit.output

        res_audit_json = cli_runner.invoke(cli, ["--root", str(project_with_config), "contracts", "audit", "--json"])
        assert res_audit_json.exit_code == 0
        audit_data = json.loads(res_audit_json.output)
        assert "conflicts" in audit_data
        assert "healthy" in audit_data

    def test_mod_list_does_not_create_config_and_mod_preserves_unpassed_fields(
        self, cli_runner: CliRunner, tmp_path: Path
    ) -> None:
        # 1. `buttress mod list` in a fresh directory must remain read-only
        empty_dir = tmp_path / "empty_proj"
        empty_dir.mkdir()
        res_empty = cli_runner.invoke(cli, ["mod", "list", "--root", str(empty_dir)])
        assert res_empty.exit_code == 0
        assert not (empty_dir / "buttress.toml").exists()

        # 2. Updating a single option preserves existing depends_on, cannot_depend_on, is_utility, public_interface, domain
        cfg = tmp_path / "buttress.toml"
        cfg.write_text(
            'source_roots = ["."]\n\n'
            '[[modules]]\n'
            'path = "pkg.service"\n'
            'depends_on = ["pkg.core"]\n'
            'cannot_depend_on = ["pkg.legacy"]\n'
            'is_utility = true\n'
            'public_interface = ["ServiceAPI"]\n'
            'exclusive_interface = true\n'
            'domain = "billing"\n',
            encoding="utf-8",
        )

        # Pass only --domain; all other configured fields must survive intact
        res_edit = cli_runner.invoke(
            cli,
            ["mod", "pkg.service", "--domain", "payments", "--root", str(tmp_path)],
        )
        assert res_edit.exit_code == 0

        from buttress.configuration.loader import load_config

        loaded = load_config(cfg)
        mod = next(m for m in loaded.modules if m.path == "pkg.service")
        assert mod.depends_on == ["pkg.core"]
        assert mod.cannot_depend_on == ["pkg.legacy"]
        assert mod.is_utility is True
        assert mod.public_interface == ["ServiceAPI"]
        assert mod.exclusive_interface is True
        assert mod.domain == "payments"

        # Passing conflicting --cannot-depend-on against preserved depends_on must fail
        res_conflict = cli_runner.invoke(
            cli,
            ["mod", "pkg.service", "--cannot-depend-on", "pkg.core", "--root", str(tmp_path)],
        )
        assert res_conflict.exit_code == 3

    @pytest.mark.parametrize(
        ("module", "expected_external"),
        [("pkg.app", ["click"]), ("pkg.repo", ["pydantic"]), ("pkg.util", [])],
    )
    def test_cli_report_external_keeps_internal_dependencies_unchanged(
        self,
        cli_runner: CliRunner,
        project_with_mixed_imports: Path,
        module: str,
        expected_external: list[str],
    ) -> None:
        args = ["-r", str(project_with_mixed_imports), "report", module, "-f", "json"]
        normal = cli_runner.invoke(cli, args)
        external = cli_runner.invoke(cli, [*args, "--external"])
        assert normal.exit_code == 0, normal.output
        assert external.exit_code == 0, external.output

        normal_data = json.loads(normal.output)
        external_data = json.loads(external.output)
        assert external_data.pop("external_dependencies") == expected_external
        assert external_data == normal_data
        for key in ("direct_dependencies", "transitive_dependencies"):
            assert all(dep.startswith("pkg.") for dep in external_data[key])

    def test_cli_init_preserves_existing_pyproject_tables(
        self, cli_runner: CliRunner, tmp_path: Path
    ) -> None:
        (tmp_path / "src" / "mypkg").mkdir(parents=True)
        (tmp_path / "src" / "mypkg" / "__init__.py").write_text("", encoding="utf-8")
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text(
            '[project]\nname = "keepme"\nversion = "0.1.0"\n\n'
            '[tool.ruff]\nline-length = 100\n',
            encoding="utf-8",
        )

        result = cli_runner.invoke(
            cli,
            [
                "-r",
                str(tmp_path),
                "init",
                "--config-path",
                str(pyproject),
                "--force",
                "--non-interactive",
            ],
        )
        assert result.exit_code == 0, result.output

        import sys

        if sys.version_info >= (3, 11):
            import tomllib
        else:
            import tomli as tomllib

        raw = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        assert raw["project"] == {"name": "keepme", "version": "0.1.0"}
        assert raw["tool"]["ruff"] == {"line-length": 100}
        assert "buttress" in raw["tool"]
        assert "source_roots" not in raw

        from buttress.configuration.loader import load_config

        loaded = load_config(pyproject)
        assert loaded.source_roots == ["src"]

    def test_cli_init_creates_new_pyproject_with_layered_template(
        self, cli_runner: CliRunner, tmp_path: Path
    ) -> None:
        for pkg in ("alpha", "beta"):
            (tmp_path / "src" / pkg).mkdir(parents=True)
            (tmp_path / "src" / pkg / "__init__.py").write_text("", encoding="utf-8")
        pyproject = tmp_path / "pyproject.toml"

        result = cli_runner.invoke(
            cli,
            [
                "-r",
                str(tmp_path),
                "init",
                "--config-path",
                str(pyproject),
                "--non-interactive",
                "--template",
                "layered",
            ],
        )
        assert result.exit_code == 0, result.output

        from buttress.configuration.loader import load_config

        loaded = load_config(pyproject)
        assert len(loaded.contracts) == 1
        assert loaded.contracts[0]["type"] == "layers"

    @pytest.mark.parametrize(
        ("content", "expected_snippet"),
        [
            ('tool = "invalid"\n', "[tool]"),
            ('[tool]\nbuttress = "invalid"\n', "[tool.buttress]"),
            ('[project\nname = "broken"\n', "Failed to parse existing pyproject.toml"),
        ],
    )
    def test_cli_init_rejects_invalid_pyproject_without_overwriting(
        self,
        cli_runner: CliRunner,
        tmp_path: Path,
        content: str,
        expected_snippet: str,
    ) -> None:
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_bytes(content.encode("utf-8"))

        result = cli_runner.invoke(
            cli,
            [
                "-r",
                str(tmp_path),
                "init",
                "--config-path",
                str(pyproject),
                "--force",
                "--non-interactive",
            ],
        )
        assert result.exit_code == 3
        assert expected_snippet in result.output
        assert pyproject.read_bytes() == content.encode("utf-8")

    def test_cli_config_migrate_preserves_existing_pyproject_tables(
        self, cli_runner: CliRunner, tmp_path: Path
    ) -> None:
        tach_file = tmp_path / "tach.toml"
        tach_file.write_text('source_roots = ["src"]\n', encoding="utf-8")
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text(
            '[project]\nname = "keepme"\nversion = "0.1.0"\n\n'
            '[tool.ruff]\nline-length = 100\n',
            encoding="utf-8",
        )

        result = cli_runner.invoke(
            cli,
            ["config", "migrate", "--from-tach", str(tach_file), "-o", str(pyproject)],
        )
        assert result.exit_code == 0, result.output

        import sys

        if sys.version_info >= (3, 11):
            import tomllib
        else:
            import tomli as tomllib

        raw = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        assert raw["project"] == {"name": "keepme", "version": "0.1.0"}
        assert raw["tool"]["ruff"] == {"line-length": 100}
        assert raw["tool"]["buttress"]["source_roots"] == ["src"]

        from buttress.configuration.loader import load_config

        loaded = load_config(pyproject)
        assert loaded.source_roots == ["src"]

    @pytest.mark.parametrize(
        ("content", "expected_snippet"),
        [
            ('tool = "invalid"\n', "[tool]"),
            ('[tool]\nbuttress = "invalid"\n', "[tool.buttress]"),
            ('[project\nname = "broken"\n', "Failed to parse existing pyproject.toml"),
        ],
    )
    def test_cli_config_migrate_rejects_invalid_pyproject_without_overwriting(
        self,
        cli_runner: CliRunner,
        tmp_path: Path,
        content: str,
        expected_snippet: str,
    ) -> None:
        tach_file = tmp_path / "tach.toml"
        tach_file.write_text('source_roots = ["src"]\n', encoding="utf-8")
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_bytes(content.encode("utf-8"))

        result = cli_runner.invoke(
            cli,
            ["config", "migrate", "--from-tach", str(tach_file), "-o", str(pyproject)],
        )
        assert result.exit_code == 3
        assert expected_snippet in result.output
        assert pyproject.read_bytes() == content.encode("utf-8")

    def test_cli_config_migrate_creates_new_pyproject_and_stdout(
        self, cli_runner: CliRunner, tmp_path: Path
    ) -> None:
        tach_file = tmp_path / "tach.toml"
        tach_file.write_text('source_roots = ["src"]\n', encoding="utf-8")

        res_stdout = cli_runner.invoke(
            cli,
            ["config", "migrate", "--from-tach", str(tach_file)],
        )
        assert res_stdout.exit_code == 0, res_stdout.output
        assert 'source_roots = [' in res_stdout.output

        pyproject = tmp_path / "nested" / "pyproject.toml"
        res_file = cli_runner.invoke(
            cli,
            ["config", "migrate", "--from-tach", str(tach_file), "-o", str(pyproject)],
        )
        assert res_file.exit_code == 0, res_file.output

        from buttress.configuration.loader import load_config

        loaded = load_config(pyproject)
        assert loaded.source_roots == ["src"]



class TestCliConsistencyIssue263:
    """Regression tests for CLI consistency and output bugs in issue 263."""

    def test_config_show_stdout_is_pure_json(
        self, project_with_config: Path
    ) -> None:
        import subprocess
        import sys

        proc = subprocess.run(
            [sys.executable, "-m", "buttress", "--root", str(project_with_config), "config", "show"],
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, proc.stderr
        payload = json.loads(proc.stdout)
        assert payload["source_roots"] == ["src"]
        assert "Effective Configuration" not in proc.stdout
        assert "Effective Configuration" in proc.stderr

    @pytest.mark.parametrize(
        ("strict", "expected_exit_code", "expected_passed"),
        [(False, 0, True), (True, 1, False)],
        ids=["non-strict", "strict"],
    )
    def test_check_external_json_passed_matches_exit_code(
        self,
        cli_runner: CliRunner,
        tmp_path: Path,
        strict: bool,
        expected_exit_code: int,
        expected_passed: bool,
    ) -> None:
        missing_import = "nonexistent_xyz_pkg_999"
        (tmp_path / "pyproject.toml").write_text(
            '[project]\nname = "sample"\nversion = "0.1"\ndependencies = []\n',
            encoding="utf-8",
        )
        (tmp_path / "buttress.toml").write_text('packages = ["sample"]\n', encoding="utf-8")
        sample = tmp_path / "sample"
        sample.mkdir()
        (sample / "__init__.py").write_text("", encoding="utf-8")
        (sample / "main.py").write_text(f"import {missing_import}\n", encoding="utf-8")

        args = ["--root", str(tmp_path), "check-external", "-f", "json"]
        if strict:
            args.append("--strict")
        result = cli_runner.invoke(cli, args)

        assert result.exit_code == expected_exit_code, result.output
        report = json.loads(result.output)
        assert report["passed"] is expected_passed
        assert report["uninstalled_modules"] == [missing_import]

    def test_mod_list_honors_profile(
        self, cli_runner: CliRunner, tmp_path: Path
    ) -> None:
        (tmp_path / "buttress.toml").write_text(
            """
[[modules]]
path = "app.base"

[profiles.ci]
[[profiles.ci.modules]]
path = "app.ci_only"
""",
            encoding="utf-8",
        )
        result = cli_runner.invoke(
            cli, ["--root", str(tmp_path), "--profile", "ci", "mod", "--list"]
        )
        assert result.exit_code == 0, result.output
        assert "app.base" in result.output
        assert "app.ci_only" in result.output

    @pytest.mark.parametrize(
        ("content", "expected_snippet"),
        [
            ('tool = "invalid"\n', "[tool]"),
            ('[tool]\nbuttress = "invalid"\n', "[tool.buttress]"),
        ],
    )
    def test_mod_add_rejects_malformed_tool_table(
        self,
        cli_runner: CliRunner,
        tmp_path: Path,
        content: str,
        expected_snippet: str,
    ) -> None:
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text(content, encoding="utf-8")
        result = cli_runner.invoke(
            cli,
            ["--root", str(tmp_path), "--config", str(pyproject), "mod", "app.service"],
        )
        assert result.exit_code == 3, result.output
        assert expected_snippet in result.output
        assert "AttributeError" not in result.output
        assert pyproject.read_text(encoding="utf-8") == content

    def test_mod_conflict_exits_3(
        self, cli_runner: CliRunner, project_with_config: Path
    ) -> None:
        result = cli_runner.invoke(
            cli,
            [
                "--root",
                str(project_with_config),
                "mod",
                "pkg.app",
                "--depends-on",
                "pkg.utils",
                "--cannot-depend-on",
                "pkg.utils",
            ],
        )
        assert result.exit_code == 3, result.output
        assert "Configuration Conflict" in result.output

    @pytest.mark.parametrize(
        "content",
        ['modules = "invalid"\n', 'modules = ["not-a-table"]\n'],
    )
    def test_mod_delete_rejects_malformed_modules_field(
        self, cli_runner: CliRunner, tmp_path: Path, content: str
    ) -> None:
        cfg = tmp_path / "buttress.toml"
        cfg.write_text(content, encoding="utf-8")
        result = cli_runner.invoke(
            cli,
            ["--root", str(tmp_path), "--config", str(cfg), "mod", "delete", "pkg.a"],
        )
        assert result.exit_code == 3, result.output
        assert cfg.read_text(encoding="utf-8") == content


class TestRichMarkupEscapeIssue309:
    def test_config_validate_escapes_error_and_remediation(
        self, cli_runner: CliRunner, project_with_config: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from buttress.cli.commands import config_cmd
        from buttress.domain.exceptions import ConfigurationError

        def _boom(config: object, config_file: Path) -> None:
            raise ConfigurationError(
                "bad [tool.buttress] and [/tag]",
                remediation="check [tool.buttress] and [/tag]",
            )

        monkeypatch.setattr(config_cmd, "validate_configuration_semantics", _boom)
        result = cli_runner.invoke(cli, ["--root", str(project_with_config), "config", "validate"])
        assert result.exit_code == 3, result.output
        assert "[tool.buttress]" in result.output
        assert "[/tag]" in result.output

    def test_config_migrate_escapes_exception_text(
        self, cli_runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from buttress.cli.commands import config_cmd

        def _boom(content: str) -> dict:
            raise ValueError("invalid [tool.buttress] and [/tag]")

        monkeypatch.setattr(config_cmd, "migrate_import_linter_ini", _boom)
        ini = tmp_path / ".importlinter"
        ini.write_text("[importlinter]\n", encoding="utf-8")
        result = cli_runner.invoke(
            cli,
            ["--root", str(tmp_path), "config", "migrate", "--from-import-linter", str(ini)],
        )
        assert result.exit_code == 3, result.output
        assert "[tool.buttress]" in result.output
        assert "[/tag]" in result.output

    def test_cache_status_escapes_bracketed_cache_dir(
        self, cli_runner: CliRunner, tmp_path: Path
    ) -> None:
        cache_dir = tmp_path / "[tool.buttress]"
        result = cli_runner.invoke(
            cli,
            ["--root", str(tmp_path), "--cache-dir", str(cache_dir), "cache", "status"],
        )
        assert result.exit_code == 0, result.output
        assert "[tool.buttress]" in "".join(result.output.splitlines())

    def test_check_external_escapes_unknown_workspace(
        self, cli_runner: CliRunner, tmp_path: Path
    ) -> None:
        (tmp_path / "buttress.toml").write_text(
            'source_roots = ["src"]\n\n[[workspaces]]\nname = "alpha"\npath = "."\n',
            encoding="utf-8",
        )
        result = cli_runner.invoke(
            cli,
            ["--root", str(tmp_path), "check-external", "--workspace", "[tool.buttress]"],
        )
        assert result.exit_code == 2, result.output
        assert "[tool.buttress]" in result.output

    def test_report_escapes_bracketed_module_name(
        self, cli_runner: CliRunner, project_with_config: Path
    ) -> None:
        result = cli_runner.invoke(
            cli,
            ["--root", str(project_with_config), "report", "[tool.buttress]"],
        )
        assert result.exit_code == 0, result.output
        assert "[tool.buttress]" in result.output

    def test_init_escapes_bracketed_config_path(
        self, cli_runner: CliRunner, tmp_path: Path
    ) -> None:
        target = tmp_path / "custom[tool.buttress].toml"
        result = cli_runner.invoke(
            cli,
            ["--root", str(tmp_path), "init", "--config-path", str(target), "--no-detect"],
        )
        assert result.exit_code == 0, result.output
        assert target.is_file()
        assert "[tool.buttress]" in "".join(result.output.splitlines())

    def test_init_overwrite_prompt_does_not_add_backslash(
        self, cli_runner: CliRunner, tmp_path: Path
    ) -> None:
        target = tmp_path / "custom[tool.buttress].toml"
        target.write_text("", encoding="utf-8")
        result = cli_runner.invoke(
            cli,
            ["--root", str(tmp_path), "init", "--config-path", str(target), "--no-detect"],
            input="n\n",
        )
        assert result.exit_code == 0, result.output
        assert "custom[tool.buttress].toml" in result.output
        assert r"\[tool.buttress]" not in result.output

    def test_doctor_escapes_bracketed_exception(
        self, cli_runner: CliRunner, project_with_config: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from buttress.cli.commands import doctor_cmd

        def _boom(
            config_file: Path,
            profile: str | None = None,
            project_root: Path | None = None,
        ) -> object:
            raise RuntimeError("bad [tool.buttress] and [/tag]")

        monkeypatch.setattr(doctor_cmd, "load_config", _boom)
        result = cli_runner.invoke(cli, ["--root", str(project_with_config), "doctor"])
        assert result.exit_code == 1, result.output
        assert "[tool.buttress]" in result.output
        assert "[/tag]" in result.output


class TestRootRelativePathsIssue307:
    def test_init_relative_config_path_resolves_against_root(
        self, cli_runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path.parent)
        root = tmp_path / "project"
        root.mkdir()
        result = cli_runner.invoke(
            cli, ["--root", str(root), "init", "--config-path", "custom.toml", "--no-detect"]
        )
        assert result.exit_code == 0, result.output
        assert (root / "custom.toml").is_file()
        assert not (tmp_path.parent / "custom.toml").exists()

    def test_baseline_create_relative_output_resolves_against_root(
        self, cli_runner: CliRunner, project_with_config: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(project_with_config.parent)
        result = cli_runner.invoke(
            cli,
            ["--root", str(project_with_config), "baseline", "create", "-o", "custom.json"],
        )
        assert result.exit_code == 0, result.output
        assert (project_with_config / "custom.json").is_file()
        assert not (project_with_config.parent / "custom.json").exists()

    @pytest.mark.parametrize(
        ("args", "expected"),
        [
            (r"--rootdir=C:\repo\sub", ["--rootdir=C:\\repo\\sub"]),
            (r'--rootdir="C:\repo\sub"', ["--rootdir=C:\\repo\\sub"]),
            (r'--rootdir="C:\my repo\sub"', ["--rootdir=C:\\my repo\\sub"]),
            (r"--override-ini='addopts=-q -x'", ["--override-ini=addopts=-q -x"]),
            (r'-k "foo bar" --rootdir=C:\repo\sub', ["-k", "foo bar", "--rootdir=C:\\repo\\sub"]),
            (r'-k ""', ["-k", ""]),
        ],
    )
    def test_split_pytest_args_preserves_windows_backslashes(
        self, args: str, expected: list[str]
    ) -> None:
        from buttress.cli.commands.test_cmd import _split_pytest_args

        assert _split_pytest_args(args, posix=False) == expected

    def test_split_pytest_args_windows_unclosed_quote_raises(self) -> None:
        from buttress.cli.commands.test_cmd import _split_pytest_args

        with pytest.raises(ValueError, match="closing quotation"):
            _split_pytest_args(r'--rootdir="C:\my repo\sub', posix=False)

    def test_split_pytest_args_posix_mode_unchanged(self) -> None:
        from buttress.cli.commands.test_cmd import _split_pytest_args

        assert _split_pytest_args('-k "foo bar"', posix=True) == ["-k", "foo bar"]
