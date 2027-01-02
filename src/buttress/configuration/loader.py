"""Configuration file loader with support for TOML, pyproject.toml, includes, and profiles."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional, cast

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

from pydantic import ValidationError

from buttress.configuration.models import ButtressConfig
from buttress.configuration.validator import validate_configuration_semantics
from buttress.domain.exceptions import ConfigurationError, SecurityTraversalError
from buttress.utils.path_utils import validate_safe_path

if TYPE_CHECKING:
    from buttress.contracts.registry import ContractRegistry


def load_raw_toml(file_path: Path) -> dict[str, Any]:
    """Read and parse a TOML file into a dictionary with retry resilience for concurrent replacement."""
    last_exc: Optional[Exception] = None
    max_attempts = 15

    for attempt in range(max_attempts):
        try:
            content = file_path.read_text(encoding="utf-8")
            return cast(dict[str, Any], tomllib.loads(content))
        except OSError as exc:
            last_exc = exc
            if attempt < max_attempts - 1:
                time.sleep(0.01 * (attempt + 1))
                continue
            raise ConfigurationError(
                f"Failed to read configuration file '{file_path}': {exc}",
                resource=str(file_path),
                remediation="Verify file permissions and accessibility.",
            ) from exc
        except Exception as exc:  # TOMLDecodeError
            last_exc = exc
            if attempt < max_attempts - 1 and (not file_path.exists() or file_path.stat().st_size == 0):
                time.sleep(0.01 * (attempt + 1))
                continue
            raise ConfigurationError(
                f"Syntax error in configuration file '{file_path}': {exc}",
                resource=str(file_path),
                remediation="Verify TOML formatting and syntax.",
            ) from exc

    raise ConfigurationError(
        f"Failed to load configuration file '{file_path}': {last_exc}",
        resource=str(file_path),
        remediation="Verify file permissions and accessibility.",
    )


def extract_buttress_section(raw_data: dict[str, Any], file_path: Path) -> dict[str, Any]:
    """Extract Buttress configuration table depending on whether file is pyproject.toml or buttress.toml."""
    if file_path.name == "pyproject.toml":
        tool_section = raw_data.get("tool", {})

        if not isinstance(tool_section, dict):
            raise ConfigurationError(
                f"[tool] in '{file_path}' must be a TOML table.",
                resource=str(file_path),
            )

        if "buttress" not in tool_section:
            raise ConfigurationError(
                f"No [tool.buttress] table found in '{file_path}'.",
                resource=str(file_path),
                remediation="Add [tool.buttress] to your pyproject.toml or use a standalone buttress.toml.",
            )

        buttress_section = tool_section["buttress"]

        if not isinstance(buttress_section, dict):
            raise ConfigurationError(
                f"[tool.buttress] in '{file_path}' must be a TOML table.",
                resource=str(file_path),
                remediation="Define [tool.buttress] as a TOML table instead of a scalar or array.",
            )

        return buttress_section

    return raw_data


def _merge_dict_items_by_key(base_list: list[Any], override_list: list[Any], key_field: str) -> list[Any]:
    """Merge lists of dict entries, letting override items replace matching keyed entries."""
    merged: list[Any] = [item for item in base_list]
    index_by_key: dict[str, int] = {
        item[key_field]: idx
        for idx, item in enumerate(merged)
        if isinstance(item, dict) and isinstance(item.get(key_field), str)
    }
    for item in override_list:
        if isinstance(item, dict) and isinstance(item.get(key_field), str) and item[key_field] in index_by_key:
            merged[index_by_key[item[key_field]]] = item
        else:
            merged.append(item)
            if isinstance(item, dict) and isinstance(item.get(key_field), str):
                index_by_key[item[key_field]] = len(merged) - 1
    return merged


def deep_merge_dicts(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Deep merge override dictionary into base dictionary."""
    result = base.copy()
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = deep_merge_dicts(result[key], value)
        elif key == "contracts" and isinstance(result.get(key), list) and isinstance(value, list):
            result[key] = _merge_dict_items_by_key(result[key], value, "name")
        elif key == "modules" and isinstance(result.get(key), list) and isinstance(value, list):
            result[key] = _merge_dict_items_by_key(result[key], value, "path")
        elif isinstance(result.get(key), list) and isinstance(value, list):
            result[key] = list(value)
        else:
            result[key] = value
    return result


def apply_env_overrides(config_dict: dict[str, Any]) -> dict[str, Any]:
    """Apply BUTTRESS_* environment variables to configuration dictionary."""
    result = config_dict.copy()

    if "BUTTRESS_STRICT" in os.environ:
        val = os.environ["BUTTRESS_STRICT"].lower()
        result["strict"] = val in ("1", "true", "yes")

    if "BUTTRESS_INCLUDE_TYPE_CHECKING" in os.environ:
        val = os.environ["BUTTRESS_INCLUDE_TYPE_CHECKING"].lower()
        result["include_type_checking"] = val in ("1", "true", "yes")

    if "BUTTRESS_TREAT_WARNINGS_AS_ERRORS" in os.environ:
        val = os.environ["BUTTRESS_TREAT_WARNINGS_AS_ERRORS"].lower()
        result["treat_warnings_as_errors"] = val in ("1", "true", "yes")

    if "BUTTRESS_CACHE_DIR" in os.environ:
        result["cache_dir"] = os.environ["BUTTRESS_CACHE_DIR"]

    return result


def _load_merged_toml_dict(
    file_path: Path,
    visited: set[Path],
    *,
    raw_override: Optional[dict[str, Any]] = None,
    allowed_root: Optional[Path] = None,
) -> dict[str, Any]:
    """Recursively load and merge included TOML configuration dictionaries."""
    canonical_path = file_path.resolve()
    boundary = allowed_root.resolve() if allowed_root is not None else canonical_path.parent
    if canonical_path in visited:
        raise ConfigurationError(
            f"Circular configuration include detected: '{canonical_path}'",
            resource=str(canonical_path),
        )
    next_visited = visited | {canonical_path}

    raw_data = raw_override if raw_override is not None else load_raw_toml(canonical_path)
    buttress_dict = extract_buttress_section(raw_data, canonical_path)

    merged_data: dict[str, Any] = {}
    includes = buttress_dict.get("includes", [])
    if not isinstance(includes, list):
        raise ConfigurationError(
            f"Configuration 'includes' in '{canonical_path}' must be a list of file paths.",
            resource=str(canonical_path),
        )
    config_dir = canonical_path.parent

    for inc_str in includes:
        if not isinstance(inc_str, str) or not inc_str.strip():
            raise ConfigurationError(
                f"Invalid include entry {inc_str!r} in '{canonical_path}'.",
                resource=str(canonical_path),
            )
        raw_inc = Path(inc_str)
        candidate_inc = raw_inc if raw_inc.is_absolute() else (config_dir / raw_inc)
        try:
            inc_path = validate_safe_path(candidate_inc, boundary)
        except SecurityTraversalError as exc:
            raise ConfigurationError(
                f"Included configuration file '{inc_str}' must stay within '{boundary}'.",
                resource=str(canonical_path),
                remediation="Use a relative path inside the project repository.",
            ) from exc
        if not inc_path.is_file():
            raise ConfigurationError(
                f"Included configuration file '{inc_str}' not found at '{inc_path}'.",
                resource=str(canonical_path),
            )
        inc_buttress = _load_merged_toml_dict(
            inc_path,
            next_visited,
            allowed_root=boundary,
        )
        merged_data = deep_merge_dicts(merged_data, inc_buttress)

    return deep_merge_dicts(merged_data, buttress_dict)


def load_config(
    file_path: Path,
    *,
    profile: Optional[str] = None,
    visited_files: Optional[set[Path]] = None,
    raw_override: Optional[dict[str, Any]] = None,
    registry: Optional[ContractRegistry] = None,
    validate_semantics: bool = True,
    project_root: Optional[Path] = None,
    allow_plugins: Optional[bool] = None,
) -> ButtressConfig:
    """Load, merge includes/profiles/env, validate, and return typed ButtressConfig."""
    visited = visited_files or set()
    canonical_path = file_path.resolve()
    merged_data = _load_merged_toml_dict(
        canonical_path,
        visited,
        raw_override=raw_override,
        allowed_root=project_root,
    )

    # Apply profile if requested
    if profile:
        profiles = merged_data.get("profiles", {})
        if not isinstance(profiles, dict) or profile not in profiles:
            available = list(profiles.keys()) if isinstance(profiles, dict) else []
            remediation = (
                f"Available profiles: {', '.join(available)}."
                if available
                else f"Define [profiles.{profile}] in '{canonical_path.name}'."
            )
            raise ConfigurationError(
                f"Requested configuration profile '{profile}' does not exist.",
                resource=str(canonical_path),
                details={"available_profiles": available},
                remediation=remediation,
            )
        profile_override = profiles[profile]
        if not isinstance(profile_override, dict):
            raise ConfigurationError(
                f"Profile '{profile}' in '{canonical_path}' must be a TOML table.",
                resource=str(canonical_path),
            )
        merged_data = deep_merge_dicts(merged_data, profile_override)

    # Apply environment variable overrides
    merged_data = apply_env_overrides(merged_data)

    # Validate against Pydantic schema
    try:
        config = ButtressConfig(**merged_data)
    except ValidationError as exc:
        errors_summary = []
        for err in exc.errors():
            loc = " -> ".join(str(part) for part in err["loc"])
            errors_summary.append(f"{loc}: {err['msg']}")
        raise ConfigurationError(
            f"Validation error in configuration '{canonical_path}':\n" + "\n".join(errors_summary),
            resource=str(canonical_path),
            details={"validation_errors": exc.errors()},
            remediation="Review configuration fields against schema or run 'buttress config schema'.",
        ) from exc

    # Run semantic validation (duplicate contract names, invalid layer structures, etc.)
    if validate_semantics:
        validate_configuration_semantics(
            config,
            config_path=canonical_path,
            registry=registry,
            allow_plugins=allow_plugins,
        )

    return config

