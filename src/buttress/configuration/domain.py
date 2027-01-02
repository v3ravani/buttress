"""Decentralized domain configuration and monorepo workspace discovery.

Enables team-partitioned domain files (domain.toml / buttress.toml), module prefixing,
workspace scoping, and cross-domain dependency resolution.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Sequence

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

from buttress.configuration.models import ModuleConfig
from buttress.domain.exceptions import ConfigurationError


def _canonicalize_module_path(module_prefix: Optional[str], path: str) -> str:
    if not module_prefix or path in ("*", "**") or path == module_prefix or path.startswith(f"{module_prefix}."):
        return path
    if not path:
        return module_prefix
    return f"{module_prefix}.{path}"


def _canonicalize_dependency(module_prefix: Optional[str], entry: str) -> str:
    if module_prefix and entry.startswith(".") and entry.lstrip("."):
        return f"{module_prefix}.{entry.lstrip('.')}"
    return entry


@dataclass(frozen=True)
class DomainConfig:
    """Decentralized architecture domain configuration."""

    name: str
    root_path: Path
    module_prefix: Optional[str] = None
    modules: tuple[ModuleConfig, ...] = field(default_factory=tuple)
    owner: Optional[str] = None
    description: Optional[str] = None

    def canonicalize_module_path(self, path: str) -> str:
        """Resolve local path to canonical dotted module path using module_prefix."""
        return _canonicalize_module_path(self.module_prefix, path)


class DomainConfigDiscovery:
    """Discovers and resolves domain-level configurations across monorepo workspaces."""

    DOMAIN_FILE_NAMES = ("domain.toml", "buttress.domain.toml")

    @classmethod
    def discover_domains(cls, project_root: Path) -> list[DomainConfig]:
        """Scan project subdirectories for domain configuration files."""
        domains: list[DomainConfig] = []

        resolved_root = project_root.resolve()
        for domain_file_name in cls.DOMAIN_FILE_NAMES:
            for file_path in resolved_root.rglob(domain_file_name):
                try:
                    rel_parts = file_path.resolve().relative_to(resolved_root).parts
                except ValueError:
                    rel_parts = file_path.parts
                # Avoid hidden directories or build folders within project_root
                if any(part.startswith(".") or part in ("build", "dist", "__pycache__") for part in rel_parts):
                    continue

                try:
                    domain = cls.load_domain_file(file_path, project_root)
                    domains.append(domain)
                except Exception as exc:
                    raise ConfigurationError(
                        f"Failed to load domain configuration from '{file_path}': {exc}",
                        resource=str(file_path),
                        remediation="Check domain TOML syntax and structure.",
                    ) from exc

        return domains

    @classmethod
    def load_domain_file(cls, file_path: Path, project_root: Path) -> DomainConfig:
        """Parse a single domain.toml configuration file."""
        content = file_path.read_text(encoding="utf-8")
        data = tomllib.loads(content)

        # Top-level domain metadata
        domain_sec = data.get("domain", data)
        domain_name = domain_sec.get("name", file_path.parent.name)
        module_prefix = domain_sec.get("module_prefix")
        owner = domain_sec.get("owner")
        description = domain_sec.get("description")

        # Modules
        raw_modules = domain_sec.get("modules", data.get("modules", []))
        module_configs: list[ModuleConfig] = []

        for m in raw_modules:
            local_path = m.get("path", "")
            canonical_path = _canonicalize_module_path(module_prefix, local_path)
            canonical_depends = [_canonicalize_dependency(module_prefix, dep) for dep in m.get("depends_on", [])]
            canonical_cannot_depend = [
                _canonicalize_dependency(module_prefix, dep) for dep in m.get("cannot_depend_on", [])
            ]

            module_configs.append(
                ModuleConfig(
                    path=canonical_path,
                    depends_on=canonical_depends,
                    cannot_depend_on=canonical_cannot_depend,
                    visibility=list(m.get("visibility", ["*"])),
                    is_utility=m.get("utility", False),
                    is_unchecked=m.get("unchecked", False),
                    public_interface=list(m.get("public_interface", [])) if "public_interface" in m else None,
                    exclusive_interface=m.get("exclusive_interface", False),
                    domain=domain_name,
                )
            )

        return DomainConfig(
            name=domain_name,
            root_path=file_path.parent,
            module_prefix=module_prefix,
            modules=tuple(module_configs),
            owner=owner,
            description=description,
        )

    @classmethod
    def resolve_cross_domain_policies(
        cls,
        domains: Sequence[DomainConfig],
    ) -> list[ModuleConfig]:
        """Aggregate all domain modules into a unified policy list with conflict checking."""
        aggregated: list[ModuleConfig] = []
        seen_paths: dict[str, str] = {}

        for dom in domains:
            for mod in dom.modules:
                if mod.path in seen_paths:
                    prev_domain = seen_paths[mod.path]
                    raise ConfigurationError(
                        f"Duplicate module declaration across domains: module '{mod.path}' is declared in both "
                        f"domain '{prev_domain}' and domain '{dom.name}'.",
                        remediation="Ensure each Python module is owned by exactly one domain.",
                    )
                seen_paths[mod.path] = dom.name
                aggregated.append(mod)

        return aggregated

