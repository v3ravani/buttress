"""Core domain entities for modules, files, source locations, and projects."""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional


@dataclass(frozen=True)
class SourceLocation:
    """Precise source coordinate within a Python source file."""

    file_path: Path
    line: int
    column: int
    end_line: Optional[int] = None
    end_column: Optional[int] = None

    def __post_init__(self) -> None:
        if self.line < 1:
            raise ValueError(f"Line number must be >= 1, got {self.line}")
        if self.column < 0:
            raise ValueError(f"Column number must be >= 0, got {self.column}")

    def format_coordinates(self) -> str:
        """Format as path:line:col for terminal and editor links."""
        return f"{self.file_path.as_posix()}:{self.line}:{self.column}"

    def to_dict(self) -> dict[str, Any]:
        """Serialize location to dictionary."""
        return {
            "file_path": self.file_path.as_posix(),
            "line": self.line,
            "column": self.column,
            "end_line": self.end_line,
            "end_column": self.end_column,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SourceLocation:
        """Construct SourceLocation from serialized dictionary."""
        return cls(
            file_path=Path(data["file_path"]),
            line=data["line"],
            column=data["column"],
            end_line=data.get("end_line"),
            end_column=data.get("end_column"),
        )


@dataclass(frozen=True)
class ModuleId:
    """Strongly-typed, normalized identifier for a Python module."""

    name: str

    def __post_init__(self) -> None:
        if not self.name or not isinstance(self.name, str):
            raise ValueError("Module name must be a non-empty string.")
        # Normalize trailing/leading dots and whitespace
        normalized = self.name.strip().strip(".")
        if not normalized:
            raise ValueError("Module name cannot be empty or purely dots.")
        object.__setattr__(self, "name", normalized)

    @property
    def parts(self) -> tuple[str, ...]:
        """Tuple of dotted module components."""
        return tuple(self.name.split("."))

    @property
    def is_root(self) -> bool:
        """True if this is a top-level package or module (no dots)."""
        return len(self.parts) == 1

    @property
    def parent(self) -> Optional[ModuleId]:
        """Parent module or package, or None if this is a root module."""
        parts = self.parts
        if len(parts) <= 1:
            return None
        return ModuleId(".".join(parts[:-1]))

    def root(self) -> ModuleId:
        """Return the top-level root package identifier."""
        return ModuleId(self.parts[0])

    def is_submodule_of(self, other: ModuleId | str) -> bool:
        """Check if this module is a direct or indirect descendant of other."""
        other_name = other.name if isinstance(other, ModuleId) else other.strip(".")
        if self.name == other_name:
            return False
        return self.name.startswith(f"{other_name}.")

    def is_sibling_of(self, other: ModuleId | str) -> bool:
        """Check if this module shares the exact same parent module."""
        other_id = other if isinstance(other, ModuleId) else ModuleId(other)
        return self.parent == other_id.parent and self != other_id

    def matches_pattern(self, pattern: str) -> bool:
        """Match against segment-aware glob pattern (e.g. 'myapp.domain.*' or 'myapp.**')."""
        if pattern in {"*", "**", self.name}:
            return True

        # Unify segment matching across all platforms (case-sensitive):
        # '**' matches zero or more whole segments; other segments match one segment.
        mod_parts = self.name.split(".")
        pat_parts = pattern.split(".")
        n_pat = len(pat_parts)

        dp = [False] * (n_pat + 1)
        dp[0] = True
        for j in range(1, n_pat + 1):
            dp[j] = dp[j - 1] and pat_parts[j - 1] == "**"

        for mod_seg in mod_parts:
            next_dp = [False] * (n_pat + 1)
            for j in range(1, n_pat + 1):
                pat_seg = pat_parts[j - 1]
                if pat_seg == "**":
                    next_dp[j] = next_dp[j - 1] or dp[j]
                else:
                    next_dp[j] = dp[j - 1] and fnmatch.fnmatchcase(mod_seg, pat_seg)
            dp = next_dp
        return dp[n_pat]

    def __str__(self) -> str:
        return self.name

    def __repr__(self) -> str:
        return f"ModuleId('{self.name}')"


@dataclass(frozen=True)
class SourceFile:
    """Record of a discovered physical Python source file or stub."""

    path: Path
    relative_path: Path
    module_id: ModuleId
    source_root: Path
    is_package_init: bool
    is_stub: bool = False
    size_bytes: int = 0
    mtime: float = 0.0
    content_hash: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.path, Path):
            object.__setattr__(self, "path", Path(self.path))
        if not isinstance(self.relative_path, Path):
            object.__setattr__(self, "relative_path", Path(self.relative_path))
        if not isinstance(self.source_root, Path):
            object.__setattr__(self, "source_root", Path(self.source_root))


@dataclass(frozen=True)
class Module:
    """Logical Python module or package comprising one or more source files."""

    id: ModuleId
    source_files: tuple[SourceFile, ...] = field(default_factory=tuple)
    is_package: bool = False
    is_external: bool = False
    is_stdlib: bool = False
    workspace: Optional[str] = None

    @property
    def name(self) -> str:
        return self.id.name

    @property
    def primary_file(self) -> Optional[SourceFile]:
        """Return the primary source file (.py or __init__.py), excluding stubs."""
        for file in self.source_files:
            if not file.is_stub:
                return file
        if self.source_files:
            return self.source_files[0]
        return None

    @property
    def stub_file(self) -> Optional[SourceFile]:
        """Return the .pyi type stub file if present."""
        for file in self.source_files:
            if file.is_stub:
                return file
        return None


@dataclass(frozen=True)
class SourceRoot:
    """A configured or discovered Python source root directory."""

    path: Path
    name: str

    def __post_init__(self) -> None:
        if not isinstance(self.path, Path):
            object.__setattr__(self, "path", Path(self.path))


@dataclass(frozen=True)
class WorkspaceId:
    """Identifier and metadata for a workspace within a monorepo."""

    name: str
    root_path: Path
    source_roots: tuple[Path, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if not isinstance(self.root_path, Path):
            object.__setattr__(self, "root_path", Path(self.root_path))


@dataclass(frozen=True)
class Project:
    """Immutable snapshot of the discovered Python project or monorepo."""

    root_path: Path
    source_roots: tuple[Path, ...]
    modules: dict[str, Module]
    workspaces: dict[str, WorkspaceId] = field(default_factory=dict)

    def get_module(self, name: str) -> Optional[Module]:
        """Lookup module by fully qualified name."""
        return self.modules.get(name)

    def contains_module(self, name: str) -> bool:
        """Check if project contains module."""
        return name in self.modules

    def matching_modules(self, pattern: str) -> list[Module]:
        """Return all modules matching glob or wildcard pattern."""
        return [
            mod for mod in self.modules.values()
            if mod.id.matches_pattern(pattern)
        ]

