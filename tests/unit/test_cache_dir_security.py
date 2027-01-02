"""Regression tests for configured ``cache_dir`` containment.

A repository configuration is untrusted input. A ``cache_dir`` sourced from it
must stay inside the project root, because ``buttress cache clear`` deletes that
directory recursively.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from buttress.api.project import Project
from buttress.cli.entrypoint import cli
from buttress.configuration.models import ButtressConfig
from buttress.domain.exceptions import ConfigurationError


def _write_project(root: Path, *, cache_dir: str | None = None) -> None:
    package = root / "src" / "sample"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "core.py").write_text("class Core: pass\n", encoding="utf-8")
    lines = ['source_roots = ["src"]', 'project_packages = ["sample"]']
    if cache_dir is not None:
        lines.append(f"cache_dir = {json.dumps(cache_dir)}")
    (root / "buttress.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _invoke(root: Path, *args: str, explicit_cache_dir: Path | None = None):
    argv = ["--root", str(root)]
    if explicit_cache_dir is not None:
        argv += ["--cache-dir", str(explicit_cache_dir)]
    argv += ["cache", *args]
    # A wide terminal keeps rich from wrapping the path mid-string in the output.
    return CliRunner(env={"COLUMNS": "400"}).invoke(cli, argv)


def _create_symlink(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target, target_is_directory=True)
    except (NotImplementedError, OSError) as exc:  # pragma: no cover - platform dependent
        pytest.skip(f"Directory symlink creation is unavailable: {exc}")


def test_default_cache_dir_is_inside_the_project(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()

    assert ButtressConfig().get_cache_path(root) == (root.resolve() / ".buttress" / "cache")


def test_in_project_cache_dir_still_works(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    _write_project(root, cache_dir="state/cache")

    config = ButtressConfig(cache_dir="state/cache")
    assert config.get_cache_path(root) == (root.resolve() / "state" / "cache")

    cache_dir = root / "state" / "cache"
    cache_dir.mkdir(parents=True)
    (cache_dir / "metadata.sqlite3").write_text("x", encoding="utf-8")

    result = _invoke(root, "clear")
    assert result.exit_code == 0, result.output
    assert not cache_dir.exists()
    # The project itself is untouched.
    assert (root / "buttress.toml").is_file()


@pytest.mark.parametrize("case", ["traversal", "nested-traversal", "absolute"])
def test_config_cache_dir_outside_the_project_is_rejected(
    tmp_path: Path, case: str
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    if case == "traversal":
        cache_dir = "../outside"
    elif case == "nested-traversal":
        cache_dir = "../../outside/cache"
    else:
        # Built from tmp_path so the case stays absolute on Windows too.
        cache_dir = str(tmp_path / "outside-cache")
    _write_project(root, cache_dir=cache_dir)

    with pytest.raises(ConfigurationError):
        ButtressConfig(cache_dir=cache_dir).get_cache_path(root)


def test_traversal_config_cache_dir_fails_cache_clear_closed(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep me", encoding="utf-8")
    _write_project(root, cache_dir="../outside")

    result = _invoke(root, "clear")

    assert result.exit_code == 3, result.output
    assert (outside / "keep.txt").is_file(), "cache clear deleted a directory outside the project"


def test_escaping_symlink_cache_dir_is_rejected(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    _create_symlink(root / "cache-link", outside)
    _write_project(root, cache_dir="cache-link")

    with pytest.raises(ConfigurationError):
        ButtressConfig(cache_dir="cache-link").get_cache_path(root)

    result = _invoke(root, "clear")
    assert result.exit_code == 3, result.output
    assert outside.is_dir()


def test_project_root_itself_is_rejected_as_cache_dir(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    _write_project(root, cache_dir=".")

    with pytest.raises(ConfigurationError):
        ButtressConfig(cache_dir=".").get_cache_path(root)

    result = _invoke(root, "clear")
    assert result.exit_code == 3, result.output
    assert (root / "buttress.toml").is_file(), "cache clear deleted the project root"


def test_explicit_cli_cache_dir_outside_the_project_is_still_honoured(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    _write_project(root)
    explicit = tmp_path / "explicit-cache"
    explicit.mkdir()
    (explicit / "entry.txt").write_text("x", encoding="utf-8")

    result = _invoke(root, "clear", explicit_cache_dir=explicit)

    assert result.exit_code == 0, result.output
    assert not explicit.exists(), "an explicit --cache-dir should still be cleared"


def test_cache_status_and_verify_use_the_contained_path(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    _write_project(root, cache_dir="state/cache")

    status = _invoke(root, "status")
    assert status.exit_code == 0, status.output
    assert str(root.resolve() / "state" / "cache") in status.output

    verify = _invoke(root, "verify")
    assert verify.exit_code == 0, verify.output
    assert (root / "state" / "cache").is_dir()

def test_environment_cache_dir_is_contained_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "project"
    root.mkdir()
    _write_project(root)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep me", encoding="utf-8")
    monkeypatch.setenv("BUTTRESS_CACHE_DIR", "../outside")

    result = _invoke(root, "clear")

    assert result.exit_code == 3, result.output
    assert (outside / "keep.txt").is_file()


@pytest.mark.parametrize("explicit", ["/", "~"])
def test_explicit_cache_dir_at_root_or_home_is_refused(
    tmp_path: Path, explicit: str
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    _write_project(root)
    target = Path(explicit).expanduser()

    result = _invoke(root, "clear", explicit_cache_dir=target)

    assert result.exit_code == 3, result.output
    assert target.exists()


@pytest.mark.parametrize("subcommand", ["status", "verify"])
def test_cache_status_and_verify_fail_closed_for_outside_config(
    tmp_path: Path, subcommand: str
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    outside = tmp_path / "outside"
    _write_project(root, cache_dir="../outside")

    result = _invoke(root, subcommand)

    assert result.exit_code == 3, result.output
    assert not outside.exists()


@pytest.mark.parametrize("top_command", ["scan", "check"])
def test_scan_and_check_fail_closed_for_outside_config(
    tmp_path: Path, top_command: str
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    outside = tmp_path / "outside"
    _write_project(root, cache_dir="../outside")

    result = CliRunner(env={"COLUMNS": "400"}).invoke(
        cli, ["--root", str(root), top_command]
    )

    assert result.exit_code == 3, result.output
    assert not outside.exists()


def test_sdk_matches_cli_for_project_root_and_outside_cache_dir(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    _write_project(root, cache_dir=".")

    with pytest.raises(ConfigurationError):
        Project.open(root)

    proj = Project(root=root, config=ButtressConfig(cache_dir="."))
    with pytest.raises(ConfigurationError):
        proj.scan()

    with pytest.raises(ConfigurationError):
        proj.update_settings({"cache_dir": "."})

    with pytest.raises(ConfigurationError):
        proj.update_settings({"cache_dir": "../outside"})


def test_nul_byte_cache_dir_is_rejected(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()

    with pytest.raises(ConfigurationError):
        ButtressConfig(cache_dir="cache\x00dir").get_cache_path(root)


def test_cache_clear_works_when_home_cannot_be_resolved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    _write_project(root, cache_dir="state/cache")
    cache_dir = root / "state" / "cache"
    cache_dir.mkdir(parents=True)
    (cache_dir / "metadata.sqlite3").write_text("x", encoding="utf-8")

    def _no_home() -> Path:
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr(Path, "home", staticmethod(_no_home))

    result = _invoke(root, "clear")

    assert result.exit_code == 0, result.output
    assert not cache_dir.exists()
