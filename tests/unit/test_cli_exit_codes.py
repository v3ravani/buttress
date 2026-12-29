"""Regression tests for CLI exit code mapping and exception translation.

Verifies standard CLI exit codes:
- Exit 0: Success
- Exit 1: Architecture violations
- Exit 2: Invalid CLI usage or arguments
- Exit 3: Configuration error
- Exit 4: Analysis incomplete or failed
- Exit 5: Operational error / infrastructure failure
- Exit 130: User interrupted execution
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import click
import pytest
from click.testing import CliRunner
from rich.console import Console

from buttress.cli import entrypoint
from buttress.cli.commands.show_cmd import show
from buttress.cli.entrypoint import cli
from buttress.domain.exceptions import ConfigurationError, PluginLoadError, SecurityTraversalError


def test_cli_exit_0_success():
    """Exit code 0: Successful command execution."""
    runner = CliRunner()
    result = runner.invoke(cli, ["--version"])
    assert result.exit_code == 0
    assert "buttress version" in result.output


def test_cli_exit_2_invalid_flag():
    """Exit code 2: Invalid CLI option / flag."""
    runner = CliRunner()
    result = runner.invoke(cli, ["--non-existent-flag"])
    assert result.exit_code == 2
    assert "Error: No such option" in result.output


def test_cli_exit_2_invalid_subcommand():
    """Exit code 2: Invalid subcommand name."""
    runner = CliRunner()
    result = runner.invoke(cli, ["invalid-subcommand"])
    assert result.exit_code == 2
    assert "Error: No such command" in result.output


def test_cli_exit_3_configuration_error(tmp_path: Path):
    """Exit code 3: Configuration error when parsing invalid TOML syntax."""
    bad_toml = tmp_path / "buttress.toml"
    bad_toml.write_text("[contracts\nfoo = bar", encoding="utf-8")

    runner = CliRunner()
    result = runner.invoke(cli, ["--config", str(bad_toml), "check"])
    assert result.exit_code == 3
    assert "Configuration Error [CFG_INVALID]" in result.output
    assert "Remediation:" in result.output
    # Ensure raw Python traceback is NOT dumped in non-verbose mode
    assert "Traceback (most recent call last):" not in result.output


def test_cli_exit_3_verbose_includes_traceback(tmp_path: Path):
    """Exit code 3 with -v / --verbose includes diagnostic traceback."""
    bad_toml = tmp_path / "buttress.toml"
    bad_toml.write_text("[contracts\nfoo = bar", encoding="utf-8")

    runner = CliRunner()
    result = runner.invoke(cli, ["-v", "--config", str(bad_toml), "check"])
    assert result.exit_code == 3
    assert "Configuration Error [CFG_INVALID]" in result.output
    assert "Diagnostic Traceback:" in result.output


def test_cli_exit_1_architectural_violation(tmp_path: Path):
    """Exit code 1: Architecture contract violation detected during check."""
    src_dir = tmp_path / "pkg"
    src_dir.mkdir()
    (src_dir / "__init__.py").write_text("", encoding="utf-8")
    (src_dir / "a.py").write_text("import pkg.b\n", encoding="utf-8")
    (src_dir / "b.py").write_text("", encoding="utf-8")

    cfg_file = tmp_path / "buttress.toml"
    cfg_file.write_text("""packages = ["pkg"]

[[contracts]]
name = "no_a_to_b"
type = "forbidden"
source_modules = ["pkg.a"]
forbidden_modules = ["pkg.b"]
""", encoding="utf-8")

    runner = CliRunner()
    result = runner.invoke(cli, ["--root", str(tmp_path), "--config", str(cfg_file), "check"])
    assert result.exit_code == 1
    assert "VIOLATION" in result.output or "Violations" in result.output or "no_a_to_b" in result.output


def test_cli_exit_4_analysis_incomplete_strict(tmp_path: Path):
    """Exit code 4: Analysis incomplete due to unresolved imports under --strict-analysis."""
    src_dir = tmp_path / "pkg"
    src_dir.mkdir()
    (src_dir / "__init__.py").write_text("", encoding="utf-8")
    (src_dir / "app.py").write_text("import completely_non_existent_module_xyz\n", encoding="utf-8")

    cfg_file = tmp_path / "buttress.toml"
    cfg_file.write_text('packages = ["pkg"]\n', encoding="utf-8")

    runner = CliRunner()
    result = runner.invoke(cli, ["--root", str(tmp_path), "--config", str(cfg_file), "check", "--strict-analysis"])
    assert result.exit_code == 4
    assert "Analysis Incomplete" in result.output


def test_cli_subprocess_console_script_exit_3(tmp_path: Path):
    """Verify the actual console script or subprocess invocation maps exit code 3."""
    bad_toml = tmp_path / "buttress.toml"
    bad_toml.write_text("[contracts\nfoo = bar", encoding="utf-8")

    proc = subprocess.run(
        [sys.executable, "-m", "buttress", "--config", str(bad_toml), "check"],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 3
    assert "Configuration Error" in proc.stderr or "Configuration Error" in proc.stdout
    assert "Traceback" not in proc.stderr


def test_cli_exit_5_operational_failures_cache_clear_and_install_pre_commit(
    tmp_path: Path, monkeypatch
) -> None:
    """Exit code 5: Operational failures in cache clear and install pre-commit."""
    cache_dir = tmp_path / ".buttress" / "cache"
    cache_dir.mkdir(parents=True)

    def fail_rmtree(*args, **kwargs):
        raise PermissionError("Access denied")

    monkeypatch.setattr("shutil.rmtree", fail_rmtree)
    runner = CliRunner()
    res_cache = runner.invoke(cli, ["--root", str(tmp_path), "cache", "clear"])
    assert res_cache.exit_code == 5

    monkeypatch.setattr(
        "buttress.cli.commands.install_cmd.install_pre_commit_hook",
        lambda root, force=False: (False, "Write permission denied"),
    )
    res_install = runner.invoke(cli, ["--root", str(tmp_path), "install", "pre-commit"])
    assert res_install.exit_code == 5


@pytest.mark.parametrize(
    "exc",
    [
        SecurityTraversalError("../outside.py", "/project"),
        PluginLoadError("broken_plugin", "could not import module"),
    ],
)
def test_show_maps_project_open_infrastructure_errors_to_exit_5(tmp_path: Path, monkeypatch, exc) -> None:
    """show uses the shared exit-code mapping for infrastructure failures."""

    def fail_open(**kwargs):
        raise exc

    monkeypatch.setattr("buttress.cli.commands.show_cmd.Project.open", fail_open)

    result = CliRunner().invoke(show, [str(tmp_path)])

    assert result.exit_code == 5
    assert "Operational Error" in result.output


def test_cli_contracts_audit_configuration_error_exits_3(tmp_path: Path) -> None:
    """Exit code 3: contracts audit propagates ConfigurationError (e.g., unknown --profile)."""
    (tmp_path / "buttress.toml").write_text('source_roots = ["."]\n', encoding="utf-8")
    runner = CliRunner()

    res_term = runner.invoke(cli, ["--root", str(tmp_path), "--profile", "missing", "contracts", "audit"])
    assert res_term.exit_code == 3

    res_json = runner.invoke(cli, ["--root", str(tmp_path), "--profile", "missing", "contracts", "audit", "--json"])
    assert res_json.exit_code == 3


def test_cli_json_treat_warnings_as_errors_reports_failed_summary(tmp_path: Path) -> None:
    """JSON summary agrees with exit code 1 when treat_warnings_as_errors is true."""
    src_dir = tmp_path / "pkg"
    src_dir.mkdir()
    (src_dir / "__init__.py").write_text("", encoding="utf-8")
    (src_dir / "a.py").write_text("import pkg.b\n", encoding="utf-8")
    (src_dir / "b.py").write_text("", encoding="utf-8")

    cfg_file = tmp_path / "buttress.toml"
    cfg_file.write_text(
        """source_roots = ["."]
treat_warnings_as_errors = true

[[contracts]]
name = "WarnB"
type = "forbidden"
source_modules = ["pkg.a"]
forbidden_modules = ["pkg.b"]
severity = "warning"
""",
        encoding="utf-8",
    )

    runner = CliRunner()
    result = runner.invoke(cli, ["-r", str(tmp_path), "check", "-f", "json"])
    assert result.exit_code == 1
    payload = json.loads(result.output)
    assert payload["passed"] is False
    assert payload["total_contracts"] == 1
    assert payload["passed_contracts"] == 0
    assert payload["failed_contracts"] == 1
    assert payload["total_findings"] == 1

    # Explicit --fail-on error overrides config treat_warnings_as_errors
    override = runner.invoke(cli, ["-r", str(tmp_path), "check", "-f", "json", "--fail-on", "error"])
    assert override.exit_code == 0
    override_payload = json.loads(override.output)
    assert override_payload["passed"] is True
    assert override_payload["passed_contracts"] == 1
    assert override_payload["failed_contracts"] == 0


def test_cli_json_fail_on_warning_flag_reports_failed_summary(tmp_path: Path) -> None:
    """JSON summary agrees with exit code 1 when --fail-on warning is passed."""
    src_dir = tmp_path / "pkg"
    src_dir.mkdir()
    (src_dir / "__init__.py").write_text("", encoding="utf-8")
    (src_dir / "a.py").write_text("import pkg.b\n", encoding="utf-8")
    (src_dir / "b.py").write_text("", encoding="utf-8")

    cfg_file = tmp_path / "buttress.toml"
    cfg_file.write_text(
        """source_roots = ["."]
treat_warnings_as_errors = false

[[contracts]]
name = "WarnB"
type = "forbidden"
source_modules = ["pkg.a"]
forbidden_modules = ["pkg.b"]
severity = "warning"
""",
        encoding="utf-8",
    )

    runner = CliRunner()
    result = runner.invoke(cli, ["-r", str(tmp_path), "check", "-f", "json", "--fail-on", "warning"])
    assert result.exit_code == 1
    payload = json.loads(result.output)
    assert payload["passed"] is False
    assert payload["passed_contracts"] == 0
    assert payload["failed_contracts"] == 1

    # Default error threshold keeps warning-only runs passing
    default_res = runner.invoke(cli, ["-r", str(tmp_path), "check", "-f", "json"])
    assert default_res.exit_code == 0
    default_payload = json.loads(default_res.output)
    assert default_payload["passed"] is True
    assert default_payload["passed_contracts"] == 1
    assert default_payload["failed_contracts"] == 0


def _record_error_console(monkeypatch: pytest.MonkeyPatch) -> Console:
    console = Console(record=True, width=200)
    monkeypatch.setattr(entrypoint, "err_console", console)
    return console


def test_configuration_error_keeps_bracketed_text(monkeypatch: pytest.MonkeyPatch):
    """A [tool.buttress] section name must survive Rich markup in the error output."""
    console = _record_error_console(monkeypatch)
    with pytest.raises(click.exceptions.Exit) as exc_info:
        entrypoint._handle_buttress_error(ConfigurationError("Invalid tag [tool.buttress] in config"))
    assert exc_info.value.exit_code == 3
    assert "[tool.buttress]" in console.export_text()


def test_configuration_error_with_closing_tag_exits_cleanly(monkeypatch: pytest.MonkeyPatch):
    """Text like [/foo] used to raise rich.errors.MarkupError instead of exiting with code 3."""
    console = _record_error_console(monkeypatch)
    with pytest.raises(click.exceptions.Exit) as exc_info:
        entrypoint._handle_buttress_error(ConfigurationError("Invalid tag [/foo] here"))
    assert exc_info.value.exit_code == 3
    assert "[/foo]" in console.export_text()


def test_unexpected_error_keeps_bracketed_text(monkeypatch: pytest.MonkeyPatch):
    """Unexpected exceptions are printed literally, including bracketed text."""
    console = _record_error_console(monkeypatch)
    with pytest.raises(click.exceptions.Exit) as exc_info:
        entrypoint._handle_unexpected_error(RuntimeError("bad [tool.buttress] value"))
    assert exc_info.value.exit_code == 5
    assert "[tool.buttress]" in console.export_text()
