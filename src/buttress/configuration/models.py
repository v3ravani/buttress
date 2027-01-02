"""Pydantic configuration models for Buttress."""

from __future__ import annotations

from enum import Enum
from pathlib import Path
from typing import Any, Optional, Union, cast

from pydantic import BaseModel, ConfigDict, Field, field_validator

from buttress.domain.exceptions import ConfigurationError, SecurityTraversalError
from buttress.domain.finding import Severity
from buttress.utils.path_utils import validate_safe_path


def resolve_configured_baseline_path(
    project_root: Path,
    *,
    baseline_file: Optional[str] = None,
    baseline: Optional[dict[str, Any]] = None,
) -> Path:
    """Resolve a configured baseline destination strictly inside the project root."""
    if baseline is not None and not isinstance(baseline, dict):
        raise ConfigurationError(
            "Configured [baseline] value must be a table.",
            resource=str(project_root),
            details={"setting": "[baseline]", "value": baseline},
            remediation="Set the baseline configuration to a table with a file path.",
        )

    if baseline is not None and "path" in baseline:
        configured_path = baseline["path"]
        setting_name = "[baseline].path"
    elif baseline_file is not None:
        configured_path = baseline_file
        setting_name = "baseline_file"
    else:
        configured_path = "buttress.baseline.json"
        setting_name = "default baseline path"

    if (
        not isinstance(configured_path, str)
        or not configured_path.strip()
        or "\x00" in configured_path
    ):
        raise ConfigurationError(
            f"Configured {setting_name} must be a non-empty, valid path string.",
            resource=str(project_root),
            details={"setting": setting_name, "value": configured_path},
            remediation="Set the baseline path to a file inside the project root.",
        )

    try:
        canonical_root = project_root.resolve(strict=False)
        raw_path = Path(configured_path)
        target_path = (raw_path if raw_path.is_absolute() else canonical_root / raw_path).resolve(
            strict=False
        )
    except (OSError, RuntimeError, ValueError) as exc:
        raise ConfigurationError(
            f"Could not resolve configured {setting_name} '{configured_path}': {exc}",
            resource=str(project_root),
            details={"setting": setting_name, "value": configured_path},
            remediation="Set the baseline path to a valid file inside the project root.",
        ) from exc

    try:
        target_path = validate_safe_path(target_path, canonical_root)
    except SecurityTraversalError as exc:
        raise ConfigurationError(
            f"Configured {setting_name} '{configured_path}' resolves outside "
            f"the project root '{canonical_root}'.",
            resource=str(canonical_root),
            details={
                "setting": setting_name,
                "value": configured_path,
                "resolved_path": str(target_path),
            },
            remediation="Set the baseline path to a file inside the project root.",
        ) from exc

    if target_path == canonical_root or target_path.is_dir():
        raise ConfigurationError(
            f"Configured {setting_name} '{configured_path}' must identify a file, not a directory.",
            resource=str(target_path),
            details={"setting": setting_name, "value": configured_path},
            remediation="Set the baseline path to a file inside the project root.",
        )

    return target_path


DEFAULT_CACHE_SUBDIR = Path(".buttress") / "cache"


def resolve_configured_cache_dir(
    project_root: Path,
    *,
    cache_dir: Optional[str] = None,
) -> Path:
    """Resolve a configured cache directory strictly inside the project root.

    A repository configuration is untrusted input, and ``buttress cache clear``
    deletes this directory recursively, so a ``cache_dir`` that escapes the
    project root is a configuration error rather than a path to honour. An
    explicit ``--cache-dir`` from the command line is the caller's own choice
    and does not go through here.
    """
    try:
        canonical_root = project_root.resolve(strict=False)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ConfigurationError(
            f"Could not resolve the project root '{project_root}': {exc}",
            resource=str(project_root),
            remediation="Run Buttress from a readable project directory.",
        ) from exc

    if cache_dir is None or (isinstance(cache_dir, str) and not cache_dir.strip()):
        return canonical_root / DEFAULT_CACHE_SUBDIR

    if not isinstance(cache_dir, str) or "\x00" in cache_dir:
        raise ConfigurationError(
            "Configured cache_dir must be a non-empty, valid path string.",
            resource=str(canonical_root),
            details={"setting": "cache_dir", "value": cache_dir},
            remediation="Set cache_dir to a directory inside the project root.",
        )

    try:
        raw_path = Path(cache_dir)
        target_path = (raw_path if raw_path.is_absolute() else canonical_root / raw_path).resolve(
            strict=False
        )
    except (OSError, RuntimeError, ValueError) as exc:
        raise ConfigurationError(
            f"Could not resolve configured cache_dir '{cache_dir}': {exc}",
            resource=str(canonical_root),
            details={"setting": "cache_dir", "value": cache_dir},
            remediation="Set cache_dir to a valid directory inside the project root.",
        ) from exc

    try:
        target_path = validate_safe_path(target_path, canonical_root)
    except SecurityTraversalError as exc:
        raise ConfigurationError(
            f"Configured cache_dir '{cache_dir}' resolves outside "
            f"the project root '{canonical_root}'.",
            resource=str(canonical_root),
            details={
                "setting": "cache_dir",
                "value": cache_dir,
                "resolved_path": str(target_path),
            },
            remediation=(
                "Set cache_dir to a directory inside the project root, "
                "or pass --cache-dir to point at a location you choose explicitly."
            ),
        ) from exc

    if target_path == canonical_root:
        raise ConfigurationError(
            f"Configured cache_dir '{cache_dir}' must be a directory inside the project root, "
            "not the project root itself.",
            resource=str(target_path),
            details={"setting": "cache_dir", "value": cache_dir},
            remediation="Set cache_dir to a subdirectory, for example '.buttress/cache'.",
        )

    return target_path


class ContractType(str, Enum):
    """Supported built-in contract types."""

    FORBIDDEN = "forbidden"
    PROTECTED = "protected"
    LAYERS = "layers"
    INDEPENDENCE = "independence"
    ACYCLIC_SIBLINGS = "acyclic_siblings"
    MODULE_POLICY = "module_policy"
    PUBLIC_INTERFACE = "public_interface"
    CUSTOM = "custom"
    DECLARATIVE = "declarative"


class BaseContractConfig(BaseModel):
    """Base schema for any architectural contract configuration."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    name: str = Field(..., description="Unique human-readable identifier for the contract.")
    type: str = Field(..., description="Contract type identifier.")
    severity: Severity = Field(default=Severity.ERROR, description="Finding severity on violation.")
    guidance: Optional[str] = Field(default=None, description="Actionable failure remediation guidance.")
    rationale: Optional[str] = Field(default=None, description="Architectural reasoning or policy rationale.")
    team_owner: Optional[str] = Field(default=None, description="Responsible team or owner.")
    ignore_imports: list[str] = Field(
        default_factory=list,
        description="List of import expressions to ignore within this contract (e.g. 'pkg.a -> pkg.b').",
    )
    unmatched_ignore_severity: Severity = Field(
        default=Severity.WARNING,
        description="Severity when an ignore expression does not match any actual imports.",
    )


class ForbiddenContractConfig(BaseContractConfig):
    """Forbidden dependencies contract configuration."""

    type: str = Field(default=ContractType.FORBIDDEN.value)
    source_modules: list[str] = Field(
        ...,
        description="List of modules or glob patterns that are forbidden from importing target_modules.",
    )
    forbidden_modules: list[str] = Field(
        ...,
        description="List of forbidden target modules or glob patterns.",
    )
    allow_indirect: bool = Field(
        default=False,
        description="If True, only direct imports are forbidden; indirect dependencies are permitted.",
    )
    as_packages: bool = Field(
        default=True,
        description="If True, treats each module name as an entire package including all its subpackages/submodules.",
    )


class ProtectedContractConfig(BaseContractConfig):
    """Protected modules contract configuration."""

    type: str = Field(default=ContractType.PROTECTED.value)
    packages: list[str] = Field(
        ...,
        description="List of protected package roots.",
    )
    allowed_importers: list[str] = Field(
        ...,
        description="List of modules permitted to import from the protected packages.",
    )


class DimensionOptionsConfig(BaseModel):
    """Per-dimension layer configuration when declared as a mapping value."""

    model_config = ConfigDict(extra="ignore")

    layers: list[Union[str, list[str]]] = Field(
        ...,
        description="Ordered list of architectural layers from top to bottom within this dimension.",
    )
    containers: list[str] = Field(default_factory=list)
    optional_layers: list[str] = Field(default_factory=list)
    exhaustive: bool = Field(default=False)
    exhaustive_ignores: list[str] = Field(default_factory=list)
    closed: bool = Field(
        default=False,
        description="Enforce strict closed layers: imports permitted only to immediately adjacent lower layer.",
    )


class DimensionConfig(DimensionOptionsConfig):
    """Configuration for an orthogonal architectural layer dimension."""

    name: str = Field(..., description="Name of the architectural dimension (e.g. 'technical', 'domain').")


class LayersContractConfig(BaseContractConfig):
    """Layered architecture contract configuration."""

    type: str = Field(default=ContractType.LAYERS.value)
    layers: list[Union[str, list[str]]] = Field(
        default_factory=list,
        description="Ordered list of layers (top to bottom). Each entry is a layer name or a list of sibling submodules.",
    )
    containers: list[str] = Field(
        default_factory=list,
        description="Package containers within which the layer hierarchy applies.",
    )
    optional_layers: list[str] = Field(
        default_factory=list,
        description="Layers that are allowed to be absent in one or more containers.",
    )
    exhaustive: bool = Field(
        default=False,
        description="If True, all submodules within containers must belong to a defined layer.",
    )
    exhaustive_ignores: list[str] = Field(
        default_factory=list,
        description="Modules exempted from exhaustive layer checking.",
    )
    closed: bool = Field(
        default=False,
        description="Enforce strict closed layers: imports permitted only to immediately adjacent lower layer.",
    )
    dimensions: Optional[
        Union[
            dict[str, Union[list[Union[str, list[str]]], DimensionOptionsConfig]],
            list[DimensionConfig],
        ]
    ] = Field(
        default=None,
        description="Multi-dimensional layer planes (e.g. horizontal layers and vertical slices).",
    )


class IndependenceContractConfig(BaseContractConfig):
    """Independence contract asserting zero dependencies between a set of modules."""

    type: str = Field(default=ContractType.INDEPENDENCE.value)
    modules: list[str] = Field(
        ...,
        description="List of modules that must not depend on each other directly or indirectly.",
    )


class AcyclicSiblingsContractConfig(BaseContractConfig):
    """Acyclic siblings contract asserting no cycles among sibling packages."""

    type: str = Field(default=ContractType.ACYCLIC_SIBLINGS.value)
    parent_package: str = Field(
        ...,
        description="Parent package whose direct subpackages must not form dependency cycles.",
    )
    recursive: bool = Field(
        default=True,
        description="Recursively validate sibling relationships at all package depths under parent.",
    )
    max_depth: Optional[int] = Field(
        default=None,
        description="Maximum package nesting depth to evaluate (None for unlimited).",
    )


class DeclarativeContractConfig(BaseContractConfig):
    """Generic declarative custom contract configuration."""

    type: str = Field(default=ContractType.CUSTOM.value)
    capability: str = Field(
        default="forbidden_dependencies",
        description="Declarative capability: forbidden_dependencies, allowed_dependencies, max_dependency_limit, naming_convention, module_ownership, or restricted_imports.",
    )
    source_pattern: Optional[str] = None
    forbidden_pattern: Optional[str] = None
    source_modules: list[str] = Field(default_factory=list)
    forbidden_modules: list[str] = Field(default_factory=list)
    allow_indirect: bool = False
    as_packages: bool = True
    exceptions: list[str] = Field(default_factory=list)
    allowed_targets: list[str] = Field(default_factory=list)
    module_pattern: Optional[str] = None
    metric: str = "efferent"
    max_count: Optional[int] = None
    required_prefix: Optional[str] = None
    required_suffix: Optional[str] = None
    regex_pattern: Optional[str] = None
    ownership_map: dict[str, str] = Field(default_factory=dict)
    disallow_cross_boundary: bool = True
    allowed_cross_boundary: list[Union[str, dict[str, str]]] = Field(default_factory=list)
    restricted_targets: list[str] = Field(default_factory=list)
    allowed_importers: list[str] = Field(default_factory=list)


class ModuleConfig(BaseModel):
    """Tach-compatible explicit module boundary policy."""

    model_config = ConfigDict(extra="ignore")

    path: str = Field(..., description="Target module or package path (e.g. 'myapp.domain').")
    depends_on: list[str] = Field(
        default_factory=list,
        description="Explicit list of modules this module is permitted to import.",
    )
    cannot_depend_on: list[str] = Field(
        default_factory=list,
        description="Explicit list of modules this module is forbidden from importing.",
    )
    visibility: list[str] = Field(
        default_factory=lambda: ["*"],
        description="List of modules permitted to depend on this module.",
    )
    is_utility: bool = Field(
        default=False,
        description="Utility module flag: can be imported by any module, but cannot depend on project modules.",
    )
    is_unchecked: bool = Field(
        default=False,
        description="Unchecked module flag: exempt from architectural boundary checks.",
    )
    public_interface: Optional[list[str]] = Field(
        default=None,
        description="List of exposed symbols or submodules. If specified, other modules may only import these.",
    )
    exclusive_interface: bool = Field(
        default=False,
        description="If True, only symbols explicitly in public_interface may be imported from outside.",
    )
    domain: Optional[str] = Field(
        default=None,
        description="Optional domain grouping for monorepository domain architectures.",
    )
    deprecated_dependencies: list[dict[str, Any]] = Field(
        default_factory=list,
        description="Deprecated target dependencies with optional reason, remove_by date, and guidance.",
    )


class WorkspaceConfig(BaseModel):
    """Configuration for a monorepo workspace."""

    model_config = ConfigDict(extra="ignore")

    name: str = Field(..., description="Unique workspace identifier.")
    path: str = Field(..., description="Relative filesystem path to workspace root.")
    packages: list[str] = Field(default_factory=list, description="Top-level package names in this workspace.")
    source_roots: list[str] = Field(default_factory=list, description="Source roots relative to workspace path.")


class ButtressConfig(BaseModel):
    """Complete root configuration schema for Buttress."""

    model_config = ConfigDict(extra="ignore")

    source_roots: list[str] = Field(
        default_factory=list,
        description="List of directory paths to treat as Python source roots (e.g. ['src']).",
    )
    project_packages: list[str] = Field(
        default_factory=list,
        description="List of top-level package names that belong to the project.",
    )
    exclude_patterns: list[str] = Field(
        default_factory=lambda: [
            "tests/**",
            ".*/**",
            "build/**",
            "dist/**",
            "__pycache__/**",
            "*.egg-info/**",
        ],
        description="Glob patterns of files and directories to exclude from analysis.",
    )
    include_type_checking: bool = Field(
        default=True,
        description="Whether to analyze imports wrapped in 'if TYPE_CHECKING:' blocks.",
    )
    include_external: bool = Field(
        default=False,
        description="Whether to include third-party external dependencies in contracts and graph.",
    )
    strict: bool = Field(
        default=True,
        description="Whether incomplete analysis or unresolvable imports fail the run.",
    )
    treat_warnings_as_errors: bool = Field(
        default=False,
        description="Whether WARNING severity findings should result in a non-zero exit code.",
    )
    cache_dir: Optional[str] = Field(
        default=None,
        description="Custom directory path for cache storage (defaults to '.buttress/cache').",
    )
    includes: list[str] = Field(
        default_factory=list,
        description="Paths to additional configuration files to merge.",
    )
    plugins: list[str] = Field(
        default_factory=list,
        description="List of custom contract plugin files or module paths to load.",
    )
    contracts: list[dict[str, Any]] = Field(
        default_factory=list,
        description="List of architectural contracts to enforce.",
    )

    @field_validator("contracts", mode="before")
    @classmethod
    def normalize_contracts_list(cls, v: Any) -> list[dict[str, Any]]:
        """Normalize contracts whether declared as a list of dicts or a dictionary of table-arrays."""
        if isinstance(v, list):
            return cast(list[dict[str, Any]], v)
        if isinstance(v, dict):
            normalized: list[dict[str, Any]] = []
            for c_type, entries in v.items():
                if isinstance(entries, list):
                    for index, entry in enumerate(entries):
                        if not isinstance(entry, dict):
                            raise ValueError(
                                f"Contract group '{c_type}': entry at index {index} must be a table, "
                                f"got {type(entry).__name__} ({entry!r})."
                            )
                        item = dict(entry)
                        item.setdefault("type", c_type)
                        normalized.append(item)
                elif isinstance(entries, dict):
                    item = dict(entries)
                    item.setdefault("type", c_type)
                    normalized.append(item)
                else:
                    raise ValueError(
                        f"Contract group '{c_type}' must be a table or array of tables, "
                        f"got {type(entries).__name__} ({entries!r})."
                    )
            return normalized
        return cast(list[dict[str, Any]], v)
    modules: list[ModuleConfig] = Field(
        default_factory=list,
        description="List of Tach-compatible explicit module boundary declarations.",
    )
    deprecated_dependencies: list[dict[str, Any]] = Field(
        default_factory=list,
        description="Global deprecated dependency directives.",
    )
    profiles: dict[str, dict[str, Any]] = Field(
        default_factory=dict,
        description="Environment-specific configuration profiles (e.g. ci, dev).",
    )
    workspaces: list[WorkspaceConfig] = Field(
        default_factory=list,
        description="List of declared monorepo workspaces.",
    )
    baseline_file: Optional[str] = Field(
        default=None,
        description="Custom path to the baseline violations file (defaults to 'buttress.baseline.json').",
    )
    baseline: Optional[dict[str, Any]] = Field(
        default=None,
        description="Baseline configuration directives (e.g. path).",
    )

    def get_cache_path(self, project_root: Path) -> Path:
        """Resolve the effective cache directory strictly inside the project root."""
        return resolve_configured_cache_dir(project_root, cache_dir=self.cache_dir)

    def get_baseline_path(self, project_root: Path) -> Path:
        """Resolve the effective baseline file path strictly inside the project root."""
        return resolve_configured_baseline_path(
            project_root,
            baseline_file=self.baseline_file,
            baseline=self.baseline,
        )

