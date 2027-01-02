"""Helpers for analyzing committed Git snapshots without changing the working tree."""

from __future__ import annotations

import io
import subprocess
import tarfile
import tempfile
from pathlib import Path, PurePosixPath
from typing import Optional

from buttress.analysis.scanner import ProjectScanner, ScanResult
from buttress.configuration.discovery import discover_source_roots
from buttress.configuration.models import ButtressConfig
from buttress.domain.exceptions import VcsError
from buttress.infrastructure.vcs.git_adapter import GitAdapter
from buttress.utils.path_utils import resolve_configured_path


def scan_git_revision(
    repo_dir: Path,
    revision: str,
    config: ButtressConfig,
    git: GitAdapter,
    *,
    include_tests: bool = False,
) -> Optional[ScanResult]:
    """Scan Python files at a committed revision, returning None when Git cannot archive it."""
    clean_revision = revision.strip()
    if not clean_revision or clean_revision.startswith("-") or "\x00" in clean_revision:
        return None
    try:
        git._run_git(repo_dir, ["rev-parse", "--verify", f"{clean_revision}^{{commit}}"])
    except VcsError:
        return None

    try:
        archive = subprocess.run(
            [git.git_binary, "archive", "--format=tar", clean_revision],
            cwd=repo_dir,
            capture_output=True,
            check=True,
        )
    except (subprocess.CalledProcessError, FileNotFoundError, OSError):
        return None

    with tempfile.TemporaryDirectory() as temp_dir:
        snapshot_root = Path(temp_dir)
        try:
            with tarfile.open(fileobj=io.BytesIO(archive.stdout), mode="r:*") as tar:
                for member in tar.getmembers():
                    if not member.isfile() or not member.name.endswith((".py", ".pyi")):
                        continue
                    relative_path = PurePosixPath(member.name)
                    if relative_path.is_absolute() or ".." in relative_path.parts:
                        continue
                    destination = (snapshot_root / Path(*relative_path.parts)).resolve()
                    try:
                        destination.relative_to(snapshot_root.resolve())
                    except ValueError:
                        continue
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    source = tar.extractfile(member)
                    if source is not None:
                        with source:
                            destination.write_bytes(source.read())
        except (OSError, tarfile.TarError):
            return None

        scan_config = config.model_copy(deep=True)
        # An absolute root names the working tree, so point it at the same place in the snapshot
        scan_config.source_roots = [
            resolve_configured_path(r, setting_name="source_roots", project_root=repo_dir)
            .relative_to(repo_dir.resolve())
            .as_posix()
            if Path(r).is_absolute()
            else r
            for r in scan_config.source_roots
        ]
        if include_tests and not scan_config.source_roots:
            discovered_roots = discover_source_roots(snapshot_root)
            scan_config.source_roots = [
                "."
                if source_root.resolve() == snapshot_root.resolve()
                else source_root.resolve().relative_to(snapshot_root.resolve()).as_posix()
                for source_root in discovered_roots
            ]
        if include_tests:
            scan_config.exclude_patterns = [
                pattern for pattern in scan_config.exclude_patterns if "test" not in pattern
            ]
            tests_dir = snapshot_root / "tests"
            resolved_roots = [
                (snapshot_root / source_root).resolve()
                if source_root != "."
                else snapshot_root.resolve()
                for source_root in scan_config.source_roots
            ]
            if tests_dir.is_dir() and not any(
                tests_dir == source_root or source_root in tests_dir.parents
                for source_root in resolved_roots
            ):
                scan_config.source_roots.append("tests")

        return ProjectScanner().scan(snapshot_root, scan_config)
