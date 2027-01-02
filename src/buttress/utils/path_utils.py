"""Cross-platform path normalization, validation, and module identity resolution.

Ensures seamless compatibility across Windows, Linux, and macOS filesystems,
handling drive letters, directory separators, relative path anchoring, and path traversal protection.
"""

from __future__ import annotations

import os
from pathlib import Path

from buttress.domain.exceptions import ConfigurationError, SecurityTraversalError
from buttress.domain.module import ModuleId


def _normalize_resolved_path(resolved: Path) -> Path:
    """Normalize Windows drive letter casing on an already-resolved Path."""
    if os.name == "nt" and resolved.drive:
        drive = resolved.drive.upper()
        return Path(f"{drive}{str(resolved)[len(drive):]}")
    return resolved


def _resolve_strict(path: Path | str) -> Path:
    """Resolve a path strictly without falling back to an un-normalized path."""
    return _normalize_resolved_path(Path(path).resolve())


def _resolve_contained_paths(target_path: Path | str, base_dir: Path | str) -> tuple[Path, Path]:
    """Resolve target_path and base_dir strictly and verify target resides within base_dir."""
    if "\x00" in str(target_path) or "\x00" in str(base_dir):
        raise SecurityTraversalError(
            path=str(target_path),
            base_dir=str(base_dir),
            reason="Path contains embedded NUL byte.",
        )
    try:
        base = _resolve_strict(base_dir)
        target = _resolve_strict(target_path)
    except (RuntimeError, OSError) as exc:
        raise SecurityTraversalError(
            path=str(target_path),
            base_dir=str(base_dir),
            reason=f"Unable to resolve path safely: {exc}",
        ) from exc

    try:
        target.relative_to(base)
    except ValueError as exc:
        raise SecurityTraversalError(
            path=str(target),
            base_dir=str(base),
            reason=f"Path '{target}' escapes allowed base directory '{base}'",
        ) from exc

    return target, base


def normalize_path(path: Path | str) -> Path:
    """Normalize path resolving redundant separators, relative segments, and Windows drive casing."""
    p = Path(path)
    try:
        return _resolve_strict(p)
    except (RuntimeError, OSError):
        # Fallback if path doesn't exist or permissions prevent full resolution
        return p


def to_posix_path(path: Path | str) -> str:
    """Convert any filesystem path or string to a canonical forward-slash POSIX representation."""
    if isinstance(path, str):
        # Replace backslashes
        posix_str = path.replace("\\", "/")
        # Strip redundant consecutive slashes while preserving UNC prefixes.
        parts = [p for p in posix_str.split("/") if p]

        if posix_str.startswith("//") and not posix_str.startswith("///"):
            prefix = "//"
        elif posix_str.startswith("/"):
            prefix = "/"
        else:
            prefix = ""

        return prefix + "/".join(parts)
    return path.as_posix()


def is_safe_subpath(target_path: Path | str, base_dir: Path | str) -> bool:
    """Check that target_path resides within base_dir and does not escape via traversal (..)."""
    try:
        _resolve_contained_paths(target_path, base_dir)
        return True
    except SecurityTraversalError:
        return False


def validate_safe_path(target_path: Path | str, base_dir: Path | str) -> Path:
    """Validate that target_path does not escape base_dir, raising SecurityTraversalError if breached."""
    target, _ = _resolve_contained_paths(target_path, base_dir)
    return target


def resolve_configured_path(
    configured_path: str,
    *,
    setting_name: str,
    project_root: Path,
    base_dir: Path | None = None,
) -> Path:
    """Resolve a path from project configuration, rejecting it if it leaves project_root.

    Relative paths start at base_dir, which defaults to project_root. Symlinks are followed
    before the check, so a link inside the project cannot point a setting outside it.
    """
    try:
        return validate_safe_path((base_dir or project_root) / configured_path, project_root)
    except (SecurityTraversalError, ValueError) as exc:
        raise ConfigurationError(
            f"Setting '{setting_name}' path '{configured_path}' must stay within project root '{project_root}'.",
            resource=configured_path,
            remediation="Use a relative path inside the project repository.",
        ) from exc


def path_to_module_id(file_path: Path | str, source_root: Path | str) -> ModuleId:
    """Convert a Python source or stub path relative to source root into a canonical ModuleId.

    Handles:
    - Normal .py files: src/app/services/orders.py -> app.services.orders
    - Package inits: src/app/services/__init__.py -> app.services
    - Type stubs: src/app/services/__init__.pyi -> app.services
    - Single module stubs: src/app/services/orders.pyi -> app.services.orders
    """
    p_file = Path(file_path)
    p_root = Path(source_root)

    try:
        rel = p_file.relative_to(p_root)
    except ValueError:
        # Try after normalization
        rel = normalize_path(p_file).relative_to(normalize_path(p_root))

    parts = list(rel.parts)
    if not parts:
        raise ValueError(f"Path '{file_path}' equals source root '{source_root}', cannot derive ModuleId.")

    # Check for __init__
    stem = Path(parts[-1]).stem
    suffix = Path(parts[-1]).suffix

    if suffix not in (".py", ".pyi"):
        raise ValueError(f"File '{file_path}' is not a Python source or stub (.py, .pyi).")

    if stem == "__init__":
        mod_parts = parts[:-1]
    else:
        mod_parts = list(parts[:-1]) + [stem]

    if not mod_parts:
        raise ValueError("Root __init__ at source root cannot form a valid module name.")

    return ModuleId(".".join(mod_parts))


def module_id_to_relative_path(
    module_id: ModuleId | str,
    is_package: bool = False,
    is_stub: bool = False,
) -> Path:
    """Convert ModuleId to expected relative filesystem path."""
    name = module_id.name if isinstance(module_id, ModuleId) else module_id
    parts = name.split(".")
    ext = ".pyi" if is_stub else ".py"

    if is_package:
        return Path(*parts) / f"__init__{ext}"
    return Path(*parts[:-1]) / f"{parts[-1]}{ext}" if len(parts) > 1 else Path(f"{parts[0]}{ext}")

