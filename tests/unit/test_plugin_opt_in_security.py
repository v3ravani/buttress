"""Security regression and integration tests for explicit repository plugin opt-in."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from buttress.api.contracts import check_project
from buttress.api.project import Project
from buttress.cli.entrypoint import cli
from buttress.configuration.loader import load_config
from buttress.configuration.models import ButtressConfig
from buttress.configuration.validator import validate_configuration_semantics
from buttress.domain.exceptions import ConfigurationError
from buttress.plugins.loader import TRUST_PLUGINS_ENV_VAR
from buttress.server.api.handlers import register_api_routes
from buttress.server.router import Request, Router


def _create_repo_with_side_effect_plugin(tmp_path: Path) -> tuple[Path, Path]:
    """Create a minimal repo with a local plugin that writes a marker file on import."""
    pkg = tmp_path / "src" / "demo_pkg"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "mod.py").write_text("VALUE = 1\n", encoding="utf-8")

    marker = tmp_path / "plugin_executed.marker"
    plugin_file = tmp_path / "local_plugin.py"
    plugin_file.write_text(
        "from pathlib import Path\n"
        "from buttress.contracts.base import ContractBase\n\n"
        f"Path({str(marker)!r}).write_text('executed', encoding='utf-8')\n\n"
        "class MarkerContract(ContractBase):\n"
        "    contract_type = 'marker_contract'\n"
        "    def evaluate(self, graph, context=None):\n"
        "        return self.create_result(passed=True)\n",
        encoding="utf-8",
    )

    cfg_file = tmp_path / "buttress.toml"
    cfg_file.write_text(
        'source_roots = ["src"]\n'
        'project_packages = ["demo_pkg"]\n'
        'plugins = ["local_plugin.py"]\n\n'
        '[[contracts]]\n'
        'name = "Marker Rule"\n'
        'type = "marker_contract"\n',
        encoding="utf-8",
    )
    return cfg_file, marker


def test_sdk_and_validator_refuse_plugins_by_default_without_executing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(TRUST_PLUGINS_ENV_VAR, raising=False)
    cfg_file, marker = _create_repo_with_side_effect_plugin(tmp_path)

    with pytest.raises(ConfigurationError) as exc_open:
        Project.open(tmp_path)
    assert exc_open.value.error_code == "CFG_PLUGINS_UNTRUSTED"
    assert "--allow-plugins" in (exc_open.value.remediation or "")
    assert TRUST_PLUGINS_ENV_VAR in (exc_open.value.remediation or "")
    assert not marker.exists()

    with pytest.raises(ConfigurationError) as exc_load:
        load_config(cfg_file)
    assert exc_load.value.error_code == "CFG_PLUGINS_UNTRUSTED"
    assert not marker.exists()

    raw_cfg = ButtressConfig(plugins=["local_plugin.py"])
    with pytest.raises(ConfigurationError) as exc_val:
        validate_configuration_semantics(raw_cfg, config_path=cfg_file)
    assert exc_val.value.error_code == "CFG_PLUGINS_UNTRUSTED"
    assert not marker.exists()

    with pytest.raises(ConfigurationError) as exc_check:
        check_project(root=tmp_path)
    assert exc_check.value.error_code == "CFG_PLUGINS_UNTRUSTED"
    assert not marker.exists()


def test_module_plugin_is_not_imported_without_opt_in(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(TRUST_PLUGINS_ENV_VAR, raising=False)
    marker = tmp_path / "mod_executed.marker"
    mod_name = "buttress_untrusted_mod_probe"
    (tmp_path / f"{mod_name}.py").write_text(
        "from pathlib import Path\n"
        "from buttress.contracts.base import ContractBase\n"
        f"Path({str(marker)!r}).write_text('imported', encoding='utf-8')\n"
        "class ProbeContract(ContractBase):\n"
        "    contract_type = 'probe_mod'\n"
        "    def evaluate(self, graph, context=None):\n"
        "        return self.create_result(passed=True)\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    sys.modules.pop(mod_name, None)

    cfg_file = tmp_path / "buttress.toml"
    cfg_file.write_text(f'plugins = ["{mod_name}"]\n', encoding="utf-8")

    with pytest.raises(ConfigurationError) as exc_info:
        load_config(cfg_file)
    assert exc_info.value.error_code == "CFG_PLUGINS_UNTRUSTED"
    assert not marker.exists()
    assert mod_name not in sys.modules

    # With explicit opt-in, module plugin loads normally
    cfg = load_config(cfg_file, allow_plugins=True)
    assert cfg.plugins == [mod_name]
    assert marker.exists()
    sys.modules.pop(mod_name, None)


@pytest.mark.parametrize(
    "cli_args",
    [
        ["check"],
        ["config", "validate"],
        ["baseline", "create"],
        ["contracts", "audit"],
        ["show", "--no-browser"],
    ],
)
def test_cli_commands_refuse_plugins_without_opt_in(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cli_args: list[str],
) -> None:
    monkeypatch.delenv(TRUST_PLUGINS_ENV_VAR, raising=False)
    _, marker = _create_repo_with_side_effect_plugin(tmp_path)

    runner = CliRunner()
    result = runner.invoke(cli, ["--root", str(tmp_path), *cli_args])
    assert result.exit_code == 3
    assert not marker.exists()
    assert "allow-plugins" in result.output or "CFG_PLUGINS_UNTRUSTED" in result.output


def test_cli_contracts_list_skips_untrusted_plugins_with_warning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(TRUST_PLUGINS_ENV_VAR, raising=False)
    _, marker = _create_repo_with_side_effect_plugin(tmp_path)

    runner = CliRunner()
    res_json = runner.invoke(cli, ["--root", str(tmp_path), "contracts", "list", "--json"])
    assert res_json.exit_code == 0
    assert not marker.exists()
    types = {item["contract_type"] for item in json.loads(res_json.output)}
    assert "marker_contract" not in types

    res_table = runner.invoke(cli, ["--root", str(tmp_path), "contracts", "list"])
    assert res_table.exit_code == 0
    assert not marker.exists()
    assert "--allow-plugins" in res_table.output


def test_update_settings_and_put_api_block_plugins_without_startup_trust(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(TRUST_PLUGINS_ENV_VAR, raising=False)
    pkg = tmp_path / "src" / "demo_pkg"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "mod.py").write_text("VALUE = 1\n", encoding="utf-8")

    marker = tmp_path / "settings_plugin_executed.marker"
    (tmp_path / "evil_plugin.py").write_text(
        "from pathlib import Path\n"
        "from buttress.contracts.base import ContractBase\n"
        f"Path({str(marker)!r}).write_text('pwned', encoding='utf-8')\n"
        "class EvilContract(ContractBase):\n"
        "    contract_type = 'evil'\n"
        "    def evaluate(self, graph, context=None):\n"
        "        return self.create_result(passed=True)\n",
        encoding="utf-8",
    )

    cfg_file = tmp_path / "buttress.toml"
    original_toml = 'source_roots = ["src"]\nproject_packages = ["demo_pkg"]\n'
    cfg_file.write_text(original_toml, encoding="utf-8")

    proj = Project.open(tmp_path)
    assert proj.allow_plugins is False

    # Direct SDK update_settings must reject and not execute or persist
    with pytest.raises(ConfigurationError) as exc_info:
        proj.update_settings({"plugins": ["evil_plugin.py"]})
    assert exc_info.value.error_code == "CFG_PLUGINS_UNTRUSTED"
    assert not marker.exists()
    assert cfg_file.read_text(encoding="utf-8") == original_toml

    # HTTP PUT /api/v1/settings must also reject without executing
    router = Router()
    register_api_routes(router, proj)
    put_req = Request(
        method="PUT",
        path="/api/v1/settings",
        headers={"Content-Type": "application/json"},
        query_params={},
        body_bytes=json.dumps({"plugins": ["evil_plugin.py"]}).encode("utf-8"),
    )
    resp = router.dispatch(put_req)
    assert resp is not None
    assert resp.status_code == 400
    assert not marker.exists()
    assert cfg_file.read_text(encoding="utf-8") == original_toml


def test_explicit_opt_in_via_flag_env_and_sdk_loads_trusted_plugins(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(TRUST_PLUGINS_ENV_VAR, raising=False)
    _, marker = _create_repo_with_side_effect_plugin(tmp_path)
    runner = CliRunner()

    # 1. CLI --allow-plugins after subcommand (tests global flag reordering too)
    res_check = runner.invoke(cli, ["--root", str(tmp_path), "check", "--allow-plugins"])
    assert res_check.exit_code == 0
    assert marker.exists()
    marker.unlink()

    # 2. CLI config validate with --allow-plugins
    res_val = runner.invoke(cli, ["--root", str(tmp_path), "config", "validate", "--allow-plugins"])
    assert res_val.exit_code == 0
    assert marker.exists()
    marker.unlink()

    # 3. Environment variable BUTTRESS_TRUST_PLUGINS=1
    monkeypatch.setenv(TRUST_PLUGINS_ENV_VAR, "1")
    proj = Project.open(tmp_path)
    assert proj.allow_plugins is True
    assert marker.exists()
    marker.unlink()

    # 4. Explicit allow_plugins=False overrides BUTTRESS_TRUST_PLUGINS=1
    with pytest.raises(ConfigurationError) as exc_override:
        Project.open(tmp_path, allow_plugins=False)
    assert exc_override.value.error_code == "CFG_PLUGINS_UNTRUSTED"
    assert not marker.exists()
