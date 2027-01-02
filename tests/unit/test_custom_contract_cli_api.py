"""Unit tests for custom contracts CLI and public Python API (Milestone M7)."""

from __future__ import annotations

import json
from pathlib import Path

from click.testing import CliRunner

from buttress.cli.entrypoint import cli


def test_public_python_api_exports() -> None:
    """Test that all required custom contract abstractions are exported cleanly from buttress and buttress.api."""
    import buttress
    import buttress.api

    # Top-level buttress exports
    assert hasattr(buttress, "ContractBase")
    assert hasattr(buttress, "ContractMetadata")
    assert hasattr(buttress, "ContractRegistry")
    assert hasattr(buttress, "PluginLoader")
    assert hasattr(buttress, "PluginManager")
    assert hasattr(buttress, "Finding")
    assert hasattr(buttress, "Severity")
    assert hasattr(buttress, "Project")

    # buttress.api exports
    assert hasattr(buttress.api, "ContractBase")
    assert hasattr(buttress.api, "ContractMetadata")
    assert hasattr(buttress.api, "ContractRegistry")
    assert hasattr(buttress.api, "PluginLoader")
    assert hasattr(buttress.api, "PluginManager")
    assert hasattr(buttress.api, "Finding")
    assert hasattr(buttress.api, "Severity")
    assert hasattr(buttress.api, "Project")


def test_cli_contracts_list_table() -> None:
    """Test buttress contracts list outputs formatted Rich table with built-in contracts."""
    runner = CliRunner()
    result = runner.invoke(cli, ["contracts", "list"])
    assert result.exit_code == 0
    assert "Buttress Contract Evaluators" in result.output
    assert "forbidden" in result.output
    assert "layers" in result.output
    assert "Built-in" in result.output


def test_cli_contracts_list_json() -> None:
    """Test buttress contracts list --json returns valid JSON metadata array."""
    runner = CliRunner()
    result = runner.invoke(cli, ["contracts", "list", "--json"])
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert isinstance(data, list)
    assert len(data) >= 7

    types = {item["contract_type"] for item in data}
    assert "forbidden" in types
    assert "layers" in types
    assert "acyclic_siblings" in types
    assert "protected" in types


def test_cli_contracts_filter_flags() -> None:
    """Test --builtin-only and --plugins-only filter flags."""
    runner = CliRunner()
    # Builtin only
    res_b = runner.invoke(cli, ["contracts", "list", "--builtin-only", "--json"])
    assert res_b.exit_code == 0
    data_b = json.loads(res_b.output)
    assert all(item["is_builtin"] for item in data_b)
    assert len(data_b) >= 7

    # Plugins only without custom plugins configured
    res_p = runner.invoke(cli, ["contracts", "list", "--plugins-only", "--json"])
    assert res_p.exit_code == 0
    data_p = json.loads(res_p.output)
    assert all(not item["is_builtin"] for item in data_p)


def test_cli_contracts_with_local_plugin(tmp_path: Path) -> None:
    """Test buttress contracts list discovers and displays local custom plugin."""
    plugin_file = tmp_path / "custom_test_plugin.py"
    plugin_file.write_text(
        """from buttress.contracts.base import ContractBase

class SecurityGateContract(ContractBase):
    contract_type = "security_gate"
    description = "Enforces zero imports from untrusted tiers"
    required_fields = ("tier",)

    def evaluate(self, graph, context=None):
        return self.create_result(passed=True)
""",
        encoding="utf-8",
    )

    config_file = tmp_path / "buttress.toml"
    config_file.write_text(
        """plugins = ["custom_test_plugin.py"]

[[contracts]]
name = "Security Check"
type = "security_gate"
tier = "restricted"
""",
        encoding="utf-8",
    )

    runner = CliRunner()
    result = runner.invoke(
        cli,
        ["--root", str(tmp_path), "--allow-plugins", "contracts", "list", "--json"],
    )
    assert result.exit_code == 0
    data = json.loads(result.output)
    types = {item["contract_type"]: item for item in data}
    assert "security_gate" in types
    assert types["security_gate"]["is_builtin"] is False
    assert types["security_gate"]["description"] == "Enforces zero imports from untrusted tiers"
    assert types["security_gate"]["required_fields"] == ["tier"]


def test_cli_check_executing_custom_contract(tmp_path: Path) -> None:
    """Test buttress check evaluates custom contract plugin from CLI."""
    src_dir = tmp_path / "src" / "demo_pkg"
    src_dir.mkdir(parents=True)
    (src_dir / "__init__.py").write_text("", encoding="utf-8")
    (src_dir / "mod.py").write_text("x = 1\n", encoding="utf-8")

    plugin_file = tmp_path / "pass_rule.py"
    plugin_file.write_text(
        """from buttress.contracts.base import ContractBase

class PassRule(ContractBase):
    contract_type = "pass_rule"
    def evaluate(self, graph, context=None):
        return self.create_result(passed=True)
""",
        encoding="utf-8",
    )

    config_file = tmp_path / "buttress.toml"
    config_file.write_text(
        """source_roots = ["src"]
project_packages = ["demo_pkg"]
plugins = ["pass_rule.py"]

[[contracts]]
name = "My Custom Passing Rule"
type = "pass_rule"
""",
        encoding="utf-8",
    )

    runner = CliRunner()
    result = runner.invoke(
        cli,
        ["--root", str(tmp_path), "--allow-plugins", "check"],
    )
    assert result.exit_code == 0
