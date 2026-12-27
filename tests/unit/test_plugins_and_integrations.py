"""Unit tests for custom contract plugins, pre-commit integration, and GitHub Actions annotations."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from buttress.cli.entrypoint import cli
from buttress.contracts.base import BaseContract, ContractResult
from buttress.contracts.forbidden import ForbiddenContract
from buttress.domain.finding import Finding, Severity, SourceLocation
from buttress.domain.graph import DependencyGraph
from buttress.integrations.github_actions import (
    escape_data,
    escape_property_value,
    format_github_annotation,
    format_github_annotations,
)
from buttress.integrations.pre_commit import (
    DEFAULT_PRE_COMMIT_CONFIG,
    LOCAL_HOOK_ENTRY_LINES,
    LOCAL_HOOK_SNIPPET,
    generate_pre_commit_config,
    install_pre_commit_hook,
    is_pre_commit_installed,
)
from buttress.plugins.manager import PluginLoadError, PluginManager


class DummyCustomContract(BaseContract):
    """Test custom contract implementation."""

    def __init__(self, name: str = "DummyCustom", **kwargs: Any) -> None:
        super().__init__(name, contract_type="dummy_custom")

    def evaluate(self, graph: DependencyGraph, context: Any = None) -> ContractResult:
        return ContractResult(
            contract_name=self.name,
            contract_type=self.contract_type,
            passed=True,
            findings=(),
            execution_time_seconds=0.001,
        )


class AbstractInvalidContract(BaseContract):
    """Abstract contract without evaluate implementation."""
    pass


class NotAContract:
    """Non-contract class."""
    pass


def test_plugin_manager_validate_valid_contract() -> None:
    pm = PluginManager()
    pm.validate_contract_class(DummyCustomContract, "test.DummyCustomContract")


def test_plugin_manager_reject_non_subclass() -> None:
    pm = PluginManager()
    with pytest.raises(PluginLoadError, match="must inherit from"):
        pm.validate_contract_class(NotAContract, "test.NotAContract")


def test_plugin_manager_reject_abstract_class() -> None:
    pm = PluginManager()
    with pytest.raises(PluginLoadError, match="abstract"):
        pm.validate_contract_class(AbstractInvalidContract, "test.AbstractInvalidContract")


def test_plugin_manager_register_and_instantiate() -> None:
    pm = PluginManager()
    c_type = pm.register_contract_class(DummyCustomContract, name="dummy_custom")
    assert c_type == "dummy_custom"

    cls = pm.registry.get_contract_class("dummy_custom")
    assert cls is DummyCustomContract

    contract_instance = pm.registry.create_contract({"name": "MyRule", "type": "dummy_custom"})
    assert isinstance(contract_instance, DummyCustomContract)
    assert contract_instance.name == "MyRule"


def test_plugin_manager_load_from_string() -> None:
    pm = PluginManager()
    cls = pm.load_from_string("buttress.contracts.forbidden:ForbiddenContract")
    assert cls is ForbiddenContract


def test_plugin_manager_load_from_invalid_string() -> None:
    pm = PluginManager()
    with pytest.raises(PluginLoadError, match="Could not import module"):
        pm.load_from_string("nonexistent.module:SomeContract")


def _parse_pre_commit_repos(content: str) -> list[dict[str, object]]:
    """Minimal dependency-free parser for block-style .pre-commit-config.yaml assertions."""
    repos: list[dict[str, object]] = []
    current_repo: dict[str, object] | None = None
    current_hooks: list[dict[str, str]] | None = None
    current_hook: dict[str, str] | None = None
    repo_indent: int | None = None
    hook_indent: int | None = None

    for raw_line in content.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        if stripped == "repos:":
            continue
        if stripped.startswith("- repo:"):
            if repo_indent is None:
                repo_indent = indent
            if indent == repo_indent:
                current_repo = {"repo": stripped.split(":", 1)[1].split("#", 1)[0].strip().strip("\"'")}
                current_hooks = []
                current_repo["hooks"] = current_hooks
                current_hook = None
                hook_indent = None
                repos.append(current_repo)
                continue
        if current_repo is None or repo_indent is None:
            continue
        if stripped.startswith("rev:") and indent > repo_indent and current_hook is None:
            current_repo["rev"] = stripped.split(":", 1)[1].split("#", 1)[0].strip().strip("\"'")
            continue
        if stripped == "hooks:" and indent > repo_indent:
            continue
        if stripped.startswith("- ") and current_hooks is not None:
            if hook_indent is None:
                hook_indent = indent
            if indent == hook_indent:
                key, val = stripped[2:].split(":", 1)
                current_hook = {key.strip(): val.split("#", 1)[0].strip().strip("\"'")}
                current_hooks.append(current_hook)
                continue
        if current_hook is not None and hook_indent is not None and indent > hook_indent and ":" in stripped:
            key, val = stripped.split(":", 1)
            current_hook[key.strip()] = val.split("#", 1)[0].strip().strip("\"'")

    return repos


def test_pre_commit_single_source_of_truth() -> None:
    entry_block = "\n".join(f"      {line}" for line in LOCAL_HOOK_ENTRY_LINES)
    assert entry_block in LOCAL_HOOK_SNIPPET
    assert DEFAULT_PRE_COMMIT_CONFIG == "repos:\n" + LOCAL_HOOK_SNIPPET


def test_pre_commit_generate_config() -> None:
    content = generate_pre_commit_config()
    repos = _parse_pre_commit_repos(content)
    assert len(repos) == 1
    assert repos[0]["repo"] == "local"
    hooks = repos[0]["hooks"]
    assert isinstance(hooks, list)
    assert len(hooks) == 1
    assert hooks[0]["id"] == "buttress"
    assert hooks[0]["entry"] == "buttress check"
    assert hooks[0]["always_run"] == "true"


def test_pre_commit_install_in_empty_dir() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        assert not is_pre_commit_installed(tmp_path)

        success, msg = install_pre_commit_hook(tmp_path)
        assert success
        assert "Created new" in msg
        assert is_pre_commit_installed(tmp_path)

        # Re-install without force should report already configured
        success2, msg2 = install_pre_commit_hook(tmp_path, force=False)
        assert not success2
        assert "already configured" in msg2

        # Force re-install should succeed idempotently without duplicating hooks
        success3, _ = install_pre_commit_hook(tmp_path, force=True)
        assert success3
        content3 = (tmp_path / ".pre-commit-config.yaml").read_text(encoding="utf-8")
        repos3 = _parse_pre_commit_repos(content3)
        assert len(repos3) == 1
        assert len(repos3[0]["hooks"]) == 1  # type: ignore[arg-type]
        assert repos3[0]["hooks"][0]["id"] == "buttress"  # type: ignore[index]

        success4, _ = install_pre_commit_hook(tmp_path, force=True)
        assert success4
        assert (tmp_path / ".pre-commit-config.yaml").read_text(encoding="utf-8") == content3


def test_pre_commit_force_replaces_existing_without_duplicates() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        cfg = tmp_path / ".pre-commit-config.yaml"
        cfg.write_text(
            "repos:\n"
            "  - repo: https://github.com/astral-sh/ruff-pre-commit\n"
            "    rev: v0.1.0\n"
            "    hooks:\n"
            "      - id: ruff\n"
            "  - repo: local\n"
            "    hooks:\n"
            "      - id: custom-lint\n"
            "        name: Custom Lint\n"
            "        entry: custom-lint\n"
            "        language: system\n"
            "      - id: buttress\n"
            "        name: Old Buttress Hook\n"
            "        entry: buttress check --old\n"
            "        language: system\n",
            encoding="utf-8",
        )

        success, _ = install_pre_commit_hook(tmp_path, force=True)
        assert success
        updated = cfg.read_text(encoding="utf-8")
        repos = _parse_pre_commit_repos(updated)
        assert len(repos) == 2
        assert repos[0] == {
            "repo": "https://github.com/astral-sh/ruff-pre-commit",
            "rev": "v0.1.0",
            "hooks": [{"id": "ruff"}],
        }
        assert repos[1]["repo"] == "local"
        local_hooks = repos[1]["hooks"]
        assert isinstance(local_hooks, list)
        assert [h["id"] for h in local_hooks] == ["custom-lint", "buttress"]
        assert local_hooks[1]["name"] == "Buttress Architecture Check"
        assert local_hooks[1]["entry"] == "buttress check"
        assert "Old Buttress Hook" not in updated

        # Repeated --force remains byte-for-byte idempotent
        success_again, _ = install_pre_commit_hook(tmp_path, force=True)
        assert success_again
        assert cfg.read_text(encoding="utf-8") == updated


def test_pre_commit_force_ignores_buttress_lint_hook() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        cfg = tmp_path / ".pre-commit-config.yaml"
        cfg.write_text(
            "repos:\n"
            "  - repo: local\n"
            "    hooks:\n"
            "      - id: buttress-lint\n"
            "        name: Buttress Lint\n"
            "        entry: buttress-lint --check\n"
            "        language: system\n",
            encoding="utf-8",
        )

        assert not is_pre_commit_installed(tmp_path)

        success, _ = install_pre_commit_hook(tmp_path, force=True)
        assert success
        updated = cfg.read_text(encoding="utf-8")
        repos = _parse_pre_commit_repos(updated)
        all_hooks = [h for r in repos for h in r["hooks"]]  # type: ignore[attr-defined]
        assert [h["id"] for h in all_hooks] == ["buttress-lint", "buttress"]
        assert all_hooks[0]["entry"] == "buttress-lint --check"
        assert all_hooks[1]["entry"] == "buttress check"

        success_again, _ = install_pre_commit_hook(tmp_path, force=True)
        assert success_again
        assert cfg.read_text(encoding="utf-8") == updated


def test_pre_commit_force_preserves_external_repo_with_buttress_id() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        cfg = tmp_path / ".pre-commit-config.yaml"
        external_only = (
            "repos:\n"
            "  # external repo comment\n"
            "  - repo: https://github.com/example/other\n"
            "    rev: v1.2.3\n"
            "    hooks:\n"
            "      - id: buttress\n"
            "        name: External Hook\n"
        )
        cfg.write_text(external_only, encoding="utf-8")

        assert is_pre_commit_installed(tmp_path)
        success, msg = install_pre_commit_hook(tmp_path, force=True)
        assert not success
        assert "Could not safely update" in msg
        assert "already configured" not in msg
        assert cfg.read_text(encoding="utf-8") == external_only

        # CLI must exit 5 when force update cannot safely proceed
        cli_result = CliRunner().invoke(cli, ["--root", tmpdir, "install", "pre-commit", "--force"])
        assert cli_result.exit_code == 5
        assert cfg.read_text(encoding="utf-8") == external_only

        # When both external and local `id: buttress` exist, only local is updated
        both = (
            external_only
            + "  - repo: local\n"
            + "    hooks:\n"
            + "      - id: buttress\n"
            + "        name: Old Local Hook\n"
            + "        entry: buttress check --old\n"
            + "        language: system\n"
        )
        cfg.write_text(both, encoding="utf-8")
        success_both, _ = install_pre_commit_hook(tmp_path, force=True)
        assert success_both
        repos = _parse_pre_commit_repos(cfg.read_text(encoding="utf-8"))
        assert repos[0] == {
            "repo": "https://github.com/example/other",
            "rev": "v1.2.3",
            "hooks": [{"id": "buttress", "name": "External Hook"}],
        }
        assert repos[1]["repo"] == "local"
        assert repos[1]["hooks"][0]["name"] == "Buttress Architecture Check"  # type: ignore[index]


def test_pre_commit_force_handles_quoted_identifiers_and_comments() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        cfg = tmp_path / ".pre-commit-config.yaml"
        cfg.write_text(
            "# top header comment\n"
            "repos:\n"
            '  - repo: "local" # local repo comment\n'
            "    # repo-level note\n"
            "    hooks:\n"
            "      # before buttress comment\n"
            "      - id: 'buttress' # inline id comment\n"
            '        name: "Old Quoted Hook"\n'
            '        entry: "buttress check --old"\n'
            "        language: system\n"
            "      # keep comment for sibling hook\n"
            "      - id: sibling\n"
            "        name: Sibling Hook\n"
            "        entry: sibling\n"
            "        language: system\n",
            encoding="utf-8",
        )

        assert is_pre_commit_installed(tmp_path)
        success, _ = install_pre_commit_hook(tmp_path, force=True)
        assert success
        updated = cfg.read_text(encoding="utf-8")

        for comment in (
            "# top header comment",
            "# local repo comment",
            "# repo-level note",
            "# before buttress comment",
            "# keep comment for sibling hook",
        ):
            assert comment in updated

        repos = _parse_pre_commit_repos(updated)
        assert len(repos) == 1
        assert repos[0]["repo"] == "local"
        hooks = repos[0]["hooks"]
        assert isinstance(hooks, list)
        assert [h["id"] for h in hooks] == ["buttress", "sibling"]
        assert hooks[0]["name"] == "Buttress Architecture Check"
        assert hooks[0]["entry"] == "buttress check"
        assert "Old Quoted Hook" not in updated

        success_again, _ = install_pre_commit_hook(tmp_path, force=True)
        assert success_again
        assert cfg.read_text(encoding="utf-8") == updated


def test_pre_commit_force_deduplicates_multiple_buttress_hooks() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        cfg = tmp_path / ".pre-commit-config.yaml"
        cfg.write_text(
            "repos:\n"
            "  - repo: https://github.com/astral-sh/ruff-pre-commit\n"
            "    rev: v0.5.0\n"
            "    hooks:\n"
            "      - id: ruff\n"
            "  - repo: local\n"
            "    # keep primary repo comment\n"
            "    hooks:\n"
            "      - id: first-local\n"
            "        name: First Local\n"
            "        entry: first-local\n"
            "        language: system\n"
            "      - id: buttress\n"
            "        name: Old One\n"
            "        entry: buttress check --one\n"
            "        language: system\n"
            "      - id: second-local\n"
            "        name: Second Local\n"
            "        entry: second-local\n"
            "        language: system\n"
            "      - id: buttress\n"
            "        name: Old Two\n"
            "        entry: buttress check --two\n"
            "        language: system\n"
            "  - repo: local\n"
            "    hooks:\n"
            "      - id: buttress\n"
            "        name: Old Three\n"
            "        entry: buttress check --three\n"
            "        language: system\n",
            encoding="utf-8",
        )

        success, _ = install_pre_commit_hook(tmp_path, force=True)
        assert success
        updated = cfg.read_text(encoding="utf-8")
        assert "# keep primary repo comment" in updated

        repos = _parse_pre_commit_repos(updated)
        assert len(repos) == 2
        assert repos[0]["repo"] == "https://github.com/astral-sh/ruff-pre-commit"
        assert repos[0]["rev"] == "v0.5.0"
        local_hooks = repos[1]["hooks"]
        assert isinstance(local_hooks, list)
        assert [h["id"] for h in local_hooks] == ["first-local", "buttress", "second-local"]
        assert local_hooks[1]["name"] == "Buttress Architecture Check"
        assert "Old One" not in updated
        assert "Old Two" not in updated
        assert "Old Three" not in updated

        success_again, _ = install_pre_commit_hook(tmp_path, force=True)
        assert success_again
        assert cfg.read_text(encoding="utf-8") == updated


@pytest.mark.parametrize(
    "config_content",
    [
        "repos:\n  - repo: local\n    hooks: [{id: buttress, name: Old, entry: buttress check}]\n",
        'repos:\n  - repo: local\n    hooks: [\n      {id: "buttress", entry: "buttress check"}\n    ]\n',
        "repos: [{repo: local, hooks: [{id: buttress, entry: buttress check}]}]\n",
        "repos:\n  - repo: local\n    hooks:\n      - {id: buttress, name: Old, entry: buttress check}\n",
        (
            "repos:\n"
            "  - repo: local\n"
            "    hooks:\n"
            "      - id: my-arch-check\n"
            "        name: Custom Arch Check\n"
            "        entry: buttress check --custom\n"
            "        language: system\n"
        ),
    ],
)
def test_pre_commit_force_rejects_unsupported_yaml_formats(config_content: str) -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        cfg = tmp_path / ".pre-commit-config.yaml"
        cfg.write_text(config_content, encoding="utf-8")

        assert is_pre_commit_installed(tmp_path)
        success, msg = install_pre_commit_hook(tmp_path, force=True)
        assert not success
        assert "Could not safely update" in msg
        assert "already configured" not in msg
        assert cfg.read_text(encoding="utf-8") == config_content


def test_pre_commit_comments_do_not_trigger_installed_check() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        cfg = tmp_path / ".pre-commit-config.yaml"
        cfg.write_text(
            "# id: buttress\n"
            "# entry: buttress check\n"
            "repos:\n"
            "  - repo: local\n"
            "    hooks:\n"
            "      - id: docs-check\n"
            "        name: Check id: buttress docs\n"
            "        entry: echo ok\n"
            "        language: system\n",
            encoding="utf-8",
        )
        assert not is_pre_commit_installed(tmp_path)


def test_pre_commit_install_append_to_existing() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        existing_cfg = tmp_path / ".pre-commit-config.yaml"
        existing_cfg.write_text("repos:\n  - repo: https://github.com/astral-sh/ruff-pre-commit\n    rev: v0.1.0\n    hooks: [{id: ruff}]\n")

        assert not is_pre_commit_installed(tmp_path)
        success, msg = install_pre_commit_hook(tmp_path)
        assert success
        assert is_pre_commit_installed(tmp_path)

        updated_text = existing_cfg.read_text(encoding="utf-8")
        assert "ruff" in updated_text
        assert "id: buttress" in updated_text


def test_cli_install_pre_commit() -> None:
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        result = runner.invoke(cli, ["--root", tmpdir, "install", "pre-commit"])
        assert result.exit_code == 0
        assert "Success" in result.output


def test_github_actions_escaping() -> None:
    assert escape_property_value("foo,bar:baz%qux\n") == "foo%2Cbar%3Abaz%25qux%0A"
    assert escape_data("hello%world\r\n") == "hello%25world%0D%0A"


def test_github_actions_format_annotation() -> None:
    loc = SourceLocation(file_path=Path("src/app/main.py"), line=42, column=8, end_line=42, end_column=24)
    finding = Finding(
        id="f1",
        rule_name="NoDomainLeak",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Cannot import domain model into presentation",
        location=loc,
        import_chain=("app.pres", "app.domain"),
    )

    anno = format_github_annotation(finding)
    assert anno.startswith("::error ")
    assert "file=src/app/main.py" in anno
    assert "line=42" in anno
    assert "col=8" in anno
    assert "title=Buttress" in anno
    assert "::Cannot import domain model into presentation" in anno


def test_github_actions_format_multiple() -> None:
    f1 = Finding(
        id="f1",
        rule_name="R1",
        contract_type="layers",
        severity=Severity.ERROR,
        message="Err msg",
    )
    f2 = Finding(
        id="f2",
        rule_name="R2",
        contract_type="module_policy",
        severity=Severity.WARNING,
        message="Warn msg",
    )
    res = format_github_annotations([f1, f2])
    lines = res.splitlines()
    assert len(lines) == 2
    assert lines[0].startswith("::error ")
    assert lines[1].startswith("::warning ")

