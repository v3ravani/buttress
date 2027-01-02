"""Regression tests for source_roots and [[workspaces]].path containment (#344)."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Callable

import pytest
from click.testing import CliRunner

from buttress.analysis.scanner import ProjectScanner
from buttress.api.project import Project
from buttress.application.analysis_service import AnalysisService
from buttress.application.context import ApplicationContext
from buttress.application.git_revision import scan_git_revision
from buttress.cli.entrypoint import cli
from buttress.configuration.models import ButtressConfig, WorkspaceConfig
from buttress.configuration.precedence import resolve_project_configuration
from buttress.domain.exceptions import ConfigurationError
from buttress.infrastructure.vcs.git_adapter import GitAdapter
from buttress.utils.path_utils import resolve_configured_path

CONFIGURATION_EXIT_CODE = 3


def _package(source_root: Path, name: str) -> None:
    (source_root / name).mkdir(parents=True)
    (source_root / name / "__init__.py").write_text("", encoding="utf-8")


def _link_directory(link: Path, target: Path) -> None:
    """Create a directory symlink, or a junction on Windows accounts that may not create symlinks."""
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)


@pytest.fixture
def project_root(tmp_path: Path) -> Path:
    """A project with one package and one workspace, next to a directory it must not read."""
    root = tmp_path / "project"
    _package(root / "src", "app")
    _package(root / "packages" / "billing" / "src", "billing")
    _package(root / "shared" / "src", "shared")
    _package(tmp_path / "outside", "secret")
    return root


def _relative(root: Path) -> str:
    return "../outside"


def _absolute(root: Path) -> str:
    return (root.parent / "outside").as_posix()


def _symlink(root: Path) -> str:
    _link_directory(root / "linked", root.parent / "outside")
    return "linked"


def _sibling_with_same_prefix(root: Path) -> str:
    _package(root.parent / "project-other", "secret")
    return "../project-other"


escapes = pytest.mark.parametrize("escape", [_relative, _absolute, _symlink, _sibling_with_same_prefix])
Escape = Callable[[Path], str]


def _write_config(root: Path, text: str) -> None:
    (root / "buttress.toml").write_text(text, encoding="utf-8")


def _workspace(path: str, source_roots: list[str]) -> ButtressConfig:
    return ButtressConfig(
        source_roots=["src"],
        workspaces=[WorkspaceConfig(name="billing", path=path, source_roots=source_roots)],
    )


@escapes
def test_scanner_rejects_source_root_outside_project(project_root: Path, escape: Escape) -> None:
    config = ButtressConfig(source_roots=["src", escape(project_root)])
    with pytest.raises(ConfigurationError, match="'source_roots'.*must stay within project root"):
        ProjectScanner().scan(project_root, config)


@escapes
@pytest.mark.parametrize("packages", ["", 'project_packages = ["app"]\n'])
def test_configuration_rejects_source_root_outside_project(
    project_root: Path, escape: Escape, packages: str
) -> None:
    _write_config(project_root, f"{packages}source_roots = {json.dumps([escape(project_root)])}\n")
    with pytest.raises(ConfigurationError, match="'source_roots'"):
        resolve_project_configuration(ApplicationContext(project_root=project_root))


def test_configuration_rejects_discovered_src_that_links_outside(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    _package(tmp_path / "outside", "secret")
    _link_directory(root / "src", tmp_path / "outside")
    with pytest.raises(ConfigurationError, match="'source_roots'"):
        resolve_project_configuration(ApplicationContext(project_root=root))


@escapes
def test_workspace_path_outside_project_is_rejected(project_root: Path, escape: Escape) -> None:
    config = _workspace(escape(project_root), [])
    context = ApplicationContext(project_root=project_root, cache_enabled=False)
    with pytest.raises(ConfigurationError, match=r"'workspaces\.billing\.path'"):
        AnalysisService().scan_project(context, config, workspace="billing")


@pytest.mark.parametrize("source_root", ["../../../outside", "{outside}", "linked"])
def test_workspace_source_root_outside_project_is_rejected(project_root: Path, source_root: str) -> None:
    outside = project_root.parent / "outside"
    _link_directory(project_root / "packages" / "billing" / "linked", outside)
    config = _workspace("packages/billing", [source_root.format(outside=outside.as_posix())])
    context = ApplicationContext(project_root=project_root, cache_enabled=False)
    with pytest.raises(ConfigurationError, match="'source_roots'"):
        AnalysisService().scan_project(context, config, workspace="billing")


@escapes
@pytest.mark.parametrize("command", ["scan", "check", "graph", "check-external"])
def test_cli_rejects_source_root_outside_project(project_root: Path, escape: Escape, command: str) -> None:
    _write_config(project_root, f"source_roots = {json.dumps([escape(project_root)])}\n")
    result = CliRunner().invoke(cli, ["--root", str(project_root), command])
    assert result.exit_code == CONFIGURATION_EXIT_CODE, result.output
    assert "secret" not in result.output


@escapes
@pytest.mark.parametrize("command", ["scan", "check", "check-external"])
def test_cli_rejects_workspace_outside_project(project_root: Path, escape: Escape, command: str) -> None:
    path = json.dumps(escape(project_root))
    _write_config(project_root, f'source_roots = ["src"]\n[[workspaces]]\nname = "billing"\npath = {path}\n')
    result = CliRunner().invoke(cli, ["--root", str(project_root), command, "--workspace", "billing"])
    assert result.exit_code == CONFIGURATION_EXIT_CODE, result.output
    assert "secret" not in result.output


@escapes
def test_settings_and_scan_reject_with_the_same_message(project_root: Path, escape: Escape) -> None:
    _write_config(project_root, 'source_roots = ["src"]\n')
    project = Project.open(project_root)
    source_root = escape(project_root)
    with pytest.raises(ConfigurationError) as from_settings:
        project.update_settings({"source_roots": [source_root]})
    with pytest.raises(ConfigurationError) as from_scan:
        ProjectScanner().scan(project.root, ButtressConfig(source_roots=[source_root]))
    assert from_settings.value.message == from_scan.value.message


def test_path_that_cannot_be_resolved_is_a_configuration_error(project_root: Path) -> None:
    with pytest.raises(ConfigurationError, match="'source_roots'"):
        resolve_configured_path("src\x00", setting_name="source_roots", project_root=project_root)


@pytest.mark.parametrize("source_root", ["src", "./src", "packages/../src", "{root}/src", "inner"])
def test_source_roots_inside_project_still_work(project_root: Path, source_root: str) -> None:
    _link_directory(project_root / "inner", project_root / "src")
    source_root = source_root.format(root=project_root.as_posix())
    _write_config(project_root, f"source_roots = {json.dumps([source_root])}\n")
    config, _ = resolve_project_configuration(ApplicationContext(project_root=project_root))
    assert config.project_packages == ["app"]
    assert "app" in ProjectScanner().scan(project_root, config).project.modules


def test_project_root_itself_still_works(project_root: Path) -> None:
    _package(project_root, "flat")
    result = ProjectScanner().scan(project_root, ButtressConfig(source_roots=["."]))
    assert "flat" in result.project.modules


@pytest.mark.parametrize(
    ("path", "source_roots", "module"),
    [
        ("packages/billing", ["src"], "billing"),
        ("packages/billing", ["../../shared/src"], "shared"),
        (".", ["src"], "app"),
    ],
)
def test_workspaces_inside_project_still_work(
    project_root: Path, path: str, source_roots: list[str], module: str
) -> None:
    context = ApplicationContext(project_root=project_root, cache_enabled=False)
    result = AnalysisService().scan_project(context, _workspace(path, source_roots), workspace="billing")
    assert module in result.project.modules


def test_git_revision_reads_an_absolute_source_root_from_the_revision(project_root: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=project_root, check=True, capture_output=True)

    git("init", "-q")
    git("add", "-A")
    git(
        "-c", "user.name=Buttress tests", "-c", "user.email=buttress-tests@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "-q", "-m", "first",
    )  # fmt: skip
    _package(project_root / "src", "added_later")

    config = ButtressConfig(source_roots=[(project_root / "src").as_posix()])
    result = scan_git_revision(project_root, "HEAD", config, GitAdapter())
    assert result is not None
    assert "app" in result.project.modules
    assert "added_later" not in result.project.modules
