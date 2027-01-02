"""Dependency manifest discovery and parsing.

Extracts declared external dependencies from pyproject.toml (PEP 621, Poetry, Flit)
and requirements*.txt files, with canonical distribution and import name normalization.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Set

from buttress.domain.exceptions import ManifestParseError
from buttress.utils.path_utils import validate_safe_path

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

try:
    from packaging.requirements import Requirement
except ImportError:
    Requirement = None  # type: ignore[assignment,misc]

_FALLBACK_BARE_REQUIREMENT_RE = re.compile(
    r"(?P<name>[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)"
    r"(?:\s*\[\s*[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?"
    r"(?:\s*,\s*[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)*\s*\])?"
)

# Words in a requirements file name that mark its packages as development dependencies
_DEV_REQUIREMENTS_WORDS = frozenset(
    {
        "ci", "dev", "devel", "develop", "development", "pytest",
        "test", "testing", "tests", "tox", "unittest", "unittests",
    }
)
_FILE_NAME_WORD_SEPARATOR_RE = re.compile(r"requirements?|[^a-z]+")

# Like in pip, "#" only starts an inline comment after whitespace
_INLINE_COMMENT_RE = re.compile(r"\s#.*", re.DOTALL)

# Options that pip accepts after a requirement in a requirements file.
# Anchor to the end so unknown trailing options or extra tokens still fail parsing.
_REQ_OPTION_VALUE = r"""(?:"[^"]*"|'[^']*'|\S+)"""
_REQUIREMENT_OPTIONS_RE = re.compile(
    rf"(?:\s+(?:--(?:hash|global-option|config-settings?)(?:=| +|\t+){_REQ_OPTION_VALUE}"
    rf"|-C(?:[ \t]*{_REQ_OPTION_VALUE})))+\s*$"
)

# Known distribution name -> top-level import package names
DISTRIBUTION_TO_IMPORTS: dict[str, list[str]] = {
    "pyyaml": ["yaml"],
    "pillow": ["pil"],
    "beautifulsoup4": ["bs4"],
    "opencv-python": ["cv2"],
    "opencv-python-headless": ["cv2"],
    "scikit-learn": ["sklearn"],
    "python-dateutil": ["dateutil"],
    "python-dotenv": ["dotenv"],
    "python-jose": ["jose"],
    "pyjwt": ["jwt"],
    "pyserial": ["serial"],
    "attrs": ["attr"],
    "python-multipart": ["multipart"],
    "protobuf": ["google.protobuf", "google"],
    "google-api-python-client": ["googleapiclient"],
    "google-auth": ["google.auth"],
    "typing-extensions": ["typing_extensions"],
    "pydantic-core": ["pydantic_core"],
    "markupsafe": ["markupsafe"],
    "jinja2": ["jinja2"],
    "msgpack": ["msgpack"],
    "gitpython": ["git"],
}


def normalize_distribution_name(name: str) -> str:
    """Normalize distribution name per PEP 503."""
    return re.sub(r"[-_.]+", "-", name).strip().lower()


_DEPENDENCY_GROUP_NAME_PATTERN = re.compile(
    r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?"
)
_DEPENDENCY_GROUP_NAME_REQUIREMENTS = (
    "names may contain only ASCII letters, digits, '.', '_' or '-', "
    "and must begin and end with an ASCII letter or digit"
)


def _is_valid_dependency_group_name(name: object) -> bool:
    return (
        isinstance(name, str)
        and _DEPENDENCY_GROUP_NAME_PATTERN.fullmatch(name) is not None
    )


def normalize_import_name(name: str) -> str:
    """Normalize import package name."""
    return name.strip().lower().replace("-", "_")


@dataclass
class DeclaredDependencies:
    """Container for parsed project dependency declarations."""

    production: set[str] = field(default_factory=set)
    optional: set[str] = field(default_factory=set)
    development: set[str] = field(default_factory=set)
    manifest_sources: list[Path] = field(default_factory=list)
    dependency_group_requirements: list[tuple[str, list[str]]] = field(default_factory=list)

    @property
    def all_declared(self) -> set[str]:
        """All declared dependency names (normalized)."""
        return self.production | self.optional | self.development

    def contains(self, dist_or_import: str, include_optional: bool = True, include_dev: bool = True) -> bool:
        """Check if distribution or import name matches any declared dependency."""
        target_norm = normalize_distribution_name(dist_or_import)
        target_imp = normalize_import_name(dist_or_import)

        candidates = set(self.production)
        if include_optional:
            candidates |= self.optional
        if include_dev:
            candidates |= self.development

        for declared in candidates:
            dec_norm = normalize_distribution_name(declared)
            if target_norm == dec_norm:
                return True

            # Check known distribution-to-import mapping
            mapped_imports = DISTRIBUTION_TO_IMPORTS.get(dec_norm, [])
            for imp in mapped_imports:
                if target_imp == normalize_import_name(imp):
                    return True

            # Check reverse mapping
            for dist_k, imp_list in DISTRIBUTION_TO_IMPORTS.items():
                if target_norm == dist_k and dec_norm == normalize_distribution_name(dist_k):
                    return True
                if dec_norm == dist_k and target_imp in [normalize_import_name(x) for x in imp_list]:
                    return True

        return False


class ManifestParser:
    """Discovers and parses dependency declarations from project manifests."""

    def __init__(self, workspace_root: Optional[Path] = None) -> None:
        self.workspace_root = workspace_root or Path.cwd()

    def discover_manifests(self, target_dir: Optional[Path] = None) -> list[Path]:
        """Find supported dependency manifests in project root and immediate subdirs."""
        search_dir = target_dir or self.workspace_root
        manifests: list[Path] = []

        # 1. pyproject.toml
        pyproject = search_dir / "pyproject.toml"
        if pyproject.is_file():
            manifests.append(pyproject)

        # 2. requirements*.txt
        try:
            for req in search_dir.glob("requirements*.txt"):
                if req.is_file():
                    manifests.append(req)
            req_dir = search_dir / "requirements"
            if req_dir.is_dir():
                for req in req_dir.glob("*.txt"):
                    if req.is_file():
                        manifests.append(req)
        except OSError as exc:
            raise ManifestParseError(
                manifest_path=str(search_dir),
                reason=f"Failed to scan directory for dependency manifests: {exc}",
            ) from exc

        # 3. setup.cfg
        setup_cfg = search_dir / "setup.cfg"
        if setup_cfg.is_file():
            manifests.append(setup_cfg)

        return sorted(list(set(manifests)))

    def parse_file(self, path: Path) -> DeclaredDependencies:
        """Dispatch manifest parsing for a single explicit file path by format."""
        if path.name == "pyproject.toml":
            return self.parse_pyproject(path)
        if path.suffix == ".cfg":
            return self.parse_setup_cfg(path)
        return self.parse_requirements_file(path)

    def parse_all(self, target_dir: Optional[Path] = None) -> DeclaredDependencies:
        """Parse all manifests discovered in target_dir (default: the workspace root)."""
        manifests = self.discover_manifests(target_dir)
        result = DeclaredDependencies()
        # Shared so a file that is both discovered and included with -r is parsed and reported once
        visited: Set[Path] = set()

        for manifest in manifests:
            if manifest.name == "pyproject.toml":
                deps = self.parse_pyproject(manifest)
                result.production |= deps.production
                result.optional |= deps.optional
                result.development |= deps.development
                result.manifest_sources.extend(deps.manifest_sources)
                result.dependency_group_requirements.extend(deps.dependency_group_requirements)
            elif manifest.suffix == ".txt":
                deps = self.parse_requirements_file(manifest, visited, target_dir)
                result.production |= deps.production
                result.development |= deps.development
                result.manifest_sources.extend(deps.manifest_sources)
            elif manifest.name == "setup.cfg":
                deps = self.parse_setup_cfg(manifest)
                result.production |= deps.production
                result.optional |= deps.optional
                result.development |= deps.development
                result.manifest_sources.extend(deps.manifest_sources)

        return result

    def parse_pyproject(self, path: Path) -> DeclaredDependencies:
        """Parse pyproject.toml dependencies (PEP 621, Poetry, Flit, dependency-groups)."""
        if not path.is_file():
            raise ManifestParseError(str(path), "Manifest file does not exist or is not a file.")

        deps = DeclaredDependencies()
        try:
            content = path.read_text(encoding="utf-8")
            data = tomllib.loads(content)
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
            raise ManifestParseError(str(path), str(exc)) from exc

        # PEP 621 [project.dependencies]
        project = data.get("project", {})
        if not isinstance(project, dict):
            raise ManifestParseError(str(path), "Expected [project] section to be a table.")

        raw_project_deps = project.get("dependencies", [])
        if not isinstance(raw_project_deps, list):
            raise ManifestParseError(str(path), "Expected [project].dependencies to be a list.")
        for req_str in raw_project_deps:
            if not isinstance(req_str, str):
                raise ManifestParseError(str(path), "Expected string entries in [project].dependencies.")
            name = self._extract_req_name(req_str, path)
            if name:
                deps.production.add(name)

        # PEP 621 [project.optional-dependencies]
        opt_deps = project.get("optional-dependencies", {})
        if not isinstance(opt_deps, dict):
            raise ManifestParseError(str(path), "Expected [project.optional-dependencies] to be a table.")
        for group, req_list in opt_deps.items():
            if not isinstance(req_list, list):
                raise ManifestParseError(str(path), f"Expected list in [project.optional-dependencies.{group}].")
            is_dev_group = group.lower() in {"dev", "development", "test", "tests", "testing", "lint", "ci"}
            target_set = deps.development if is_dev_group else deps.optional
            for req_str in req_list:
                if not isinstance(req_str, str):
                    raise ManifestParseError(str(path), f"Expected string entries in [project.optional-dependencies.{group}].")
                name = self._extract_req_name(req_str, path)
                if name:
                    target_set.add(name)

        # PEP 735 [dependency-groups]
        resolved_groups = self._resolve_dependency_groups(path, data.get("dependency-groups", {}))
        deps.dependency_group_requirements.extend(resolved_groups)
        for _group, req_list in resolved_groups:
            for req_item in req_list:
                name = self._extract_req_name(req_item, path)
                if name:
                    deps.development.add(name)

        # Poetry [tool.poetry.dependencies]
        tool_sec = data.get("tool", {})
        if isinstance(tool_sec, dict):
            poetry = tool_sec.get("poetry", {})
            if isinstance(poetry, dict):
                p_deps = poetry.get("dependencies", {})
                if isinstance(p_deps, dict):
                    for pkg_name in p_deps:
                        if pkg_name.lower() != "python":
                            deps.production.add(normalize_distribution_name(pkg_name))

                # Poetry group dependencies [tool.poetry.group.<name>.dependencies]
                p_groups = poetry.get("group", {})
                if isinstance(p_groups, dict):
                    for _group_name, group_data in p_groups.items():
                        if isinstance(group_data, dict):
                            g_deps = group_data.get("dependencies", {})
                            if isinstance(g_deps, dict):
                                for pkg_name in g_deps:
                                    deps.development.add(normalize_distribution_name(pkg_name))

            # Flit [tool.flit.metadata.requires]
            flit_sec = tool_sec.get("flit")
            if flit_sec is not None:
                if not isinstance(flit_sec, dict):
                    raise ManifestParseError(str(path), "Expected [tool.flit] to be a table.")
                flit_meta = flit_sec.get("metadata")
                if flit_meta is not None:
                    if not isinstance(flit_meta, dict):
                        raise ManifestParseError(str(path), "Expected [tool.flit.metadata] to be a table.")
                    flit_reqs = flit_meta.get("requires", [])
                    if isinstance(flit_reqs, list):
                        for req_str in flit_reqs:
                            if isinstance(req_str, str):
                                name = self._extract_req_name(req_str, path)
                                if name:
                                    deps.production.add(name)

        deps.manifest_sources.append(path)
        return deps

    @staticmethod
    def _resolve_dependency_groups(
        path: Path,
        dependency_groups: object,
    ) -> list[tuple[str, list[str]]]:
        """Expand PEP 735 includes while retaining each group's original requirements."""
        if not isinstance(dependency_groups, dict):
            raise ManifestParseError(str(path), "Expected [dependency-groups] to be a table.")

        groups: dict[str, tuple[str, list[object]]] = {}
        for group_name, entries in dependency_groups.items():
            if not _is_valid_dependency_group_name(group_name):
                raise ManifestParseError(
                    str(path),
                    f"Invalid dependency-group name {group_name!r}: "
                    f"{_DEPENDENCY_GROUP_NAME_REQUIREMENTS}.",
                )
            if not isinstance(entries, list):
                raise ManifestParseError(
                    str(path),
                    f"Expected list in [dependency-groups.{group_name}].",
                )

            normalized_name = normalize_distribution_name(group_name)
            if normalized_name in groups:
                first_name = groups[normalized_name][0]
                raise ManifestParseError(
                    str(path),
                    f"Dependency-group names '{first_name}' and '{group_name}' "
                    f"normalize to the same name '{normalized_name}'.",
                )
            groups[normalized_name] = (group_name, entries)

        resolved: dict[str, list[str]] = {}
        active: list[str] = []

        def resolve_group(normalized_name: str) -> list[str]:
            if normalized_name in active:
                cycle_start = active.index(normalized_name)
                cycle = active[cycle_start:] + [normalized_name]
                cycle_names = " -> ".join(f"'{groups[name][0]}'" for name in cycle)
                raise ManifestParseError(
                    str(path),
                    f"Dependency-group include cycle detected: {cycle_names}.",
                    remediation="Remove an include-group reference that makes the cycle.",
                )
            if normalized_name in resolved:
                return list(resolved[normalized_name])

            group_name, entries = groups[normalized_name]
            active.append(normalized_name)
            try:
                requirements: list[str] = []
                for entry in entries:
                    if isinstance(entry, str):
                        requirements.append(entry)
                        continue
                    if not isinstance(entry, dict):
                        raise ManifestParseError(
                            str(path),
                            f"Invalid entry in [dependency-groups.{group_name}]. "
                            "Expected a requirement string or include-group table.",
                        )
                    if set(entry) != {"include-group"}:
                        if "include-group" in entry:
                            raise ManifestParseError(
                                str(path),
                                f"Invalid include in [dependency-groups.{group_name}]: "
                                "the table must contain only 'include-group'.",
                            )
                        raise ManifestParseError(
                            str(path),
                            f"Invalid entry in [dependency-groups.{group_name}]. "
                            "Expected a requirement string or include-group table.",
                        )

                    included_name = entry["include-group"]
                    if not isinstance(included_name, str) or not included_name:
                        raise ManifestParseError(
                            str(path),
                            f"Invalid include in [dependency-groups.{group_name}]: "
                            "'include-group' must be a non-empty string.",
                        )
                    if not _is_valid_dependency_group_name(included_name):
                        raise ManifestParseError(
                            str(path),
                            f"Invalid include-group target name {included_name!r}: "
                            f"{_DEPENDENCY_GROUP_NAME_REQUIREMENTS}.",
                        )
                    normalized_included_name = normalize_distribution_name(included_name)
                    if normalized_included_name not in groups:
                        raise ManifestParseError(
                            str(path),
                            f"Dependency group '{group_name}' includes missing group "
                            f"'{included_name}'.",
                            remediation=(
                                "Define the referenced group in the dependency-groups table or correct "
                                "the include-group name."
                            ),
                        )
                    requirements.extend(resolve_group(normalized_included_name))

                resolved[normalized_name] = requirements
                return list(requirements)
            finally:
                active.pop()

        return [
            (group_name, resolve_group(normalized_name))
            for normalized_name, (group_name, _entries) in groups.items()
        ]

    def parse_requirements_file(
        self,
        path: Path,
        visited: Optional[Set[Path]] = None,
        base_dir: Optional[Path] = None,
    ) -> DeclaredDependencies:
        """Parse requirements.txt file with recursive -r inclusion support.

        The file and its includes must be inside base_dir (default: workspace_root).
        """
        deps = DeclaredDependencies()
        base_dir = base_dir or self.workspace_root
        visited = visited if visited is not None else set()
        resolved_path = validate_safe_path(path, base_dir)
        if resolved_path in visited:
            return deps
        if not resolved_path.is_file():
            raise ManifestParseError(
                str(path),
                f"Requirements file not found: '{resolved_path}'.",
                remediation="Verify the requirements file and any nested -r/-requirement include paths exist.",
            )
        visited.add(resolved_path)

        name_words = _FILE_NAME_WORD_SEPARATOR_RE.split(resolved_path.name.lower())
        is_dev = not _DEV_REQUIREMENTS_WORDS.isdisjoint(name_words)

        try:
            lines = resolved_path.read_text(encoding="utf-8-sig").splitlines()
        except (OSError, UnicodeDecodeError) as exc:
            raise ManifestParseError(str(path), str(exc)) from exc

        for line in self._join_continued_lines(lines):
            line = line.strip()
            if not line or line.startswith("#"):
                continue

            # Nested requirements: -r / --requirement directives (confined to base_dir)
            include_target = self._extract_requirement_include(line)
            if include_target is not None:
                if not include_target:
                    raise ManifestParseError(str(path), "Empty -r/--requirement include directive.")
                sub_file = validate_safe_path(resolved_path.parent / include_target, base_dir)
                sub_deps = self.parse_requirements_file(sub_file, visited, base_dir)
                deps.production |= sub_deps.production
                deps.development |= sub_deps.development
                deps.manifest_sources.extend(sub_deps.manifest_sources)
                continue

            # Skip options (-f, -i, -c, --extra-index-url, etc.)
            if line.startswith("-"):
                continue

            name = self._extract_req_name(line, resolved_path)
            if name:
                if is_dev:
                    deps.development.add(name)
                else:
                    deps.production.add(name)

        deps.manifest_sources.append(path)
        return deps

    def parse_setup_cfg(self, path: Path) -> DeclaredDependencies:
        """Parse setup.cfg install_requires and extras_require."""
        if not path.is_file():
            raise ManifestParseError(str(path), "Manifest file does not exist or is not a file.")

        import configparser

        deps = DeclaredDependencies()
        cfg = configparser.ConfigParser(interpolation=None)
        try:
            content = path.read_text(encoding="utf-8-sig")
            cfg.read_string(content, source=str(path))
            install_reqs = cfg.get("options", "install_requires", fallback="") if cfg.has_section("options") else ""
            extras = list(cfg.items("options.extras_require")) if cfg.has_section("options.extras_require") else []
        except (OSError, UnicodeDecodeError, configparser.Error) as exc:
            raise ManifestParseError(str(path), str(exc)) from exc

        for line in install_reqs.splitlines():
            name = self._extract_req_name(line, path)
            if name:
                deps.production.add(name)

        for extra, val in extras:
            is_dev = extra.lower() in {"dev", "test", "docs"}
            target_set = deps.development if is_dev else deps.optional
            for line in val.splitlines():
                name = self._extract_req_name(line, path)
                if name:
                    target_set.add(name)
        deps.manifest_sources.append(path)
        return deps

    @staticmethod
    def _join_continued_lines(lines: list[str]) -> Iterator[str]:
        """Join lines that end with a backslash. Like in pip, a comment line ends the sequence."""
        joined = ""
        for line in lines:
            is_comment = line.lstrip().startswith("#")
            if line.endswith("\\") and not is_comment:
                joined += line[:-1]
                continue
            yield f"{joined} {line}" if is_comment else joined + line
            joined = ""
        if joined:
            yield joined

    @staticmethod
    def _extract_requirement_include(line: str) -> Optional[str]:
        """Extract the target path from a -r / --requirement directive, or None if not an include."""
        if line.startswith("--requirement="):
            raw_target = line.split("=", 1)[1]
        elif line.startswith(("-r ", "--requirement ", "--requirement\t")):
            raw_target = line.split(maxsplit=1)[1]
        elif line.startswith("-r") and not line.startswith("--"):
            raw_target = line[2:]
        else:
            return None

        target = raw_target.strip()
        # A whitespace-prefixed hash inside a quoted filename is part of the path.
        quoted = re.fullmatch(r"""(["'])(.*?)\1(?:\s+#.*)?""", target)
        if quoted:
            return quoted.group(2).strip()
        return _INLINE_COMMENT_RE.sub("", target).strip()

    def _extract_req_name(self, req_str: str, manifest_path: Path) -> Optional[str]:
        """Extract clean distribution name from requirement specification."""
        clean = req_str.strip()
        if not clean or clean.startswith("#"):
            return None

        clean = _INLINE_COMMENT_RE.sub("", clean)
        if manifest_path.suffix.lower() not in {".toml", ".cfg"}:
            clean = _REQUIREMENT_OPTIONS_RE.sub("", clean)
        clean = clean.strip()

        if Requirement is not None:
            try:
                req = Requirement(clean)
                return normalize_distribution_name(req.name)
            except ValueError as exc:
                raise ManifestParseError(
                    str(manifest_path),
                    f"Invalid requirement {clean!r}: {exc}",
                ) from exc

        match = _FALLBACK_BARE_REQUIREMENT_RE.fullmatch(clean)
        if match:
            return normalize_distribution_name(match.group("name"))
        raise ManifestParseError(
            str(manifest_path),
            f"Cannot safely parse requirement {clean!r} without packaging; "
            "the fallback supports only bare project names and extras.",
        )
