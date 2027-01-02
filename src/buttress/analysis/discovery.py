"""Python source file and module inventory discovery.

Scans source roots, maps file paths to ModuleIds, detects PEP 420 namespace packages,
and produces an immutable Project snapshot.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Optional, Sequence

import pathspec

from buttress.domain.module import (
    Module,
    ModuleId,
    Project,
    SourceFile,
)


def compute_file_sha256(path: Path) -> str:
    """Calculate SHA-256 hash of file content."""
    hasher = hashlib.sha256()
    try:
        with path.open("rb") as f:
            while chunk := f.read(65536):
                hasher.update(chunk)
        return hasher.hexdigest()
    except OSError:
        return ""


class SourceInventoryScanner:
    """Scans filesystem roots and indexes all Python modules and files."""

    def __init__(
        self,
        project_root: Path,
        source_roots: Sequence[Path],
        exclude_patterns: Optional[Sequence[str]] = None,
    ) -> None:
        self.project_root = project_root.resolve()
        self.source_roots = [r.resolve() for r in source_roots]
        patterns = list(exclude_patterns or [])
        self._has_negation = any(p.strip().startswith("!") for p in patterns)
        self.spec = pathspec.PathSpec.from_lines("gitignore", patterns)

    def scan_project(self) -> Project:
        """Perform full directory walk and return Project domain entity."""
        modules_by_name: dict[str, list[SourceFile]] = {}

        for s_root in self.source_roots:
            if not s_root.is_dir():
                continue
            self._scan_source_root(s_root, modules_by_name)

        project_modules: dict[str, Module] = {}
        for mod_name, files in modules_by_name.items():
            is_package = any(f.is_package_init for f in files)
            mod_id = ModuleId(mod_name)
            project_modules[mod_name] = Module(
                id=mod_id,
                source_files=tuple(files),
                is_package=is_package,
                is_external=False,
                is_stdlib=False,
            )

        # PEP 420 & Multi-Root Namespaces: Synthesize namespace packages for ancestor modules
        for mod_name in list(project_modules.keys()):
            parts = mod_name.split(".")
            for i in range(1, len(parts)):
                ancestor = ".".join(parts[:i])
                if ancestor not in project_modules:
                    project_modules[ancestor] = Module(
                        id=ModuleId(ancestor),
                        source_files=(),
                        is_package=True,
                        is_external=False,
                        is_stdlib=False,
                    )

        return Project(
            root_path=self.project_root,
            source_roots=tuple(self.source_roots),
            modules=project_modules,
        )

    def _scan_source_root(
        self,
        source_root: Path,
        modules_by_name: dict[str, list[SourceFile]],
    ) -> None:
        """Walk a single source root directory collecting .py and .pyi files with directory pruning."""
        for dirpath, dirnames, filenames in os.walk(source_root, topdown=True, followlinks=False):
            current_dir = Path(dirpath)
            if not self._has_negation:
                kept_dirs: list[str] = []
                for d in dirnames:
                    if d == "__pycache__":
                        continue
                    d_path = current_dir / d
                    rel_src_dir = d_path.relative_to(source_root).as_posix()
                    try:
                        rel_proj_dir = d_path.relative_to(self.project_root).as_posix()
                    except ValueError:
                        # A workspace may use a source root elsewhere in the repository
                        rel_proj_dir = rel_src_dir
                    if (
                        self.spec.match_file(f"{rel_proj_dir}/")
                        or self.spec.match_file(f"{rel_proj_dir}/__dir__")
                        or self.spec.match_file(f"{rel_src_dir}/")
                        or self.spec.match_file(f"{rel_src_dir}/__dir__")
                    ):
                        continue
                    kept_dirs.append(d)
                dirnames[:] = kept_dirs

            for fname in filenames:
                path = current_dir / fname
                if path.suffix not in (".py", ".pyi"):
                    continue

                # Check relative path against exclusion spec
                rel_source_posix = path.relative_to(source_root).as_posix()
                try:
                    rel_project = path.relative_to(self.project_root).as_posix()
                except ValueError:
                    rel_project = rel_source_posix
                if self.spec.match_file(rel_project) or self.spec.match_file(rel_source_posix):
                    continue

                rel_source_path = path.relative_to(source_root)
                is_stub = path.suffix == ".pyi"
                is_init = path.stem == "__init__"

                # Derive module name from relative path parts
                # e.g., ('myapp', 'domain', 'model.py') -> ('myapp', 'domain', 'model')
                parts = list(rel_source_path.parts)
                if is_init:
                    parts = parts[:-1]
                else:
                    parts[-1] = path.stem

                if not parts:
                    continue

                mod_name = ".".join(parts)
                mod_id = ModuleId(mod_name)

                try:
                    stat = path.stat()
                    size = stat.st_size
                    mtime = stat.st_mtime
                except OSError:
                    size = 0
                    mtime = 0.0

                content_hash = compute_file_sha256(path)

                source_file = SourceFile(
                    path=path,
                    relative_path=Path(rel_project),
                    module_id=mod_id,
                    source_root=source_root,
                    is_package_init=is_init,
                    is_stub=is_stub,
                    size_bytes=size,
                    mtime=mtime,
                    content_hash=content_hash,
                )

                modules_by_name.setdefault(mod_name, []).append(source_file)
