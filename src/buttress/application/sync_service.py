"""Dependency synchronization application service.

Synchronizes declared module dependencies with actual source code dependencies.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from buttress.configuration.domain import DomainConfigDiscovery
from buttress.configuration.loader import load_raw_toml
from buttress.configuration.models import ButtressConfig
from buttress.domain.exceptions import ConfigurationError
from buttress.domain.graph import DependencyGraph
from buttress.domain.module import Project
from buttress.utils.atomic_write import update_toml_transaction


def _validate_and_get_target_dict(
    raw_data: dict[str, Any],
    config_path: Path,
    *,
    is_pyproject: bool,
    create_missing: bool,
) -> dict[str, Any]:
    """Return the root buttress table, rejecting non-table [tool]/[tool.buttress] values."""
    if not is_pyproject:
        return raw_data

    tool_section = raw_data.setdefault("tool", {}) if create_missing else raw_data.get("tool")
    if tool_section is None:
        return {}
    if not isinstance(tool_section, dict):
        raise ConfigurationError(
            f"[tool] in '{config_path}' must be a TOML table.",
            resource=str(config_path),
            remediation="Set [tool] to a TOML table.",
        )

    buttress_section = (
        tool_section.setdefault("buttress", {}) if create_missing else tool_section.get("buttress")
    )
    if buttress_section is None:
        return {}
    if not isinstance(buttress_section, dict):
        raise ConfigurationError(
            f"[tool.buttress] in '{config_path}' must be a TOML table.",
            resource=str(config_path),
            remediation="Set [tool.buttress] to a TOML table.",
        )
    return buttress_section


def _discover_domain_module_paths(project_root: Path) -> set[str]:
    """Return canonical module paths declared in decentralized domain.toml files."""
    domain_configs = DomainConfigDiscovery.discover_domains(project_root)
    return {
        mod.path
        for domain in domain_configs
        for mod in domain.modules
        if mod.path
    }


class SyncService:
    """Application service for automatic dependency synchronization (buttress sync)."""

    def compute_sync_proposals(
        self,
        project: Project,
        graph: DependencyGraph,
        config: ButtressConfig,
        *,
        workspace: Optional[str] = None,
    ) -> dict[str, list[str]]:
        """Compute the actual dependencies for each declared module in the project."""
        proposals: dict[str, list[str]] = {}

        # If modules are declared in config, filter to the active workspace when scoped
        if config.modules:
            if workspace:
                discovered_modules = set(project.modules.keys())
                target_paths = [
                    m.path
                    for m in config.modules
                    if any(
                        mod == m.path or mod.startswith(f"{m.path}.")
                        for mod in discovered_modules
                    )
                ]
            else:
                target_paths = [m.path for m in config.modules]
        else:
            target_paths = list(project.modules.keys())

        for mod_path in target_paths:
            # Find all nodes in graph belonging to this module
            governed_nodes = [
                n for n in graph.nodes
                if n == mod_path or n.startswith(f"{mod_path}.")
            ]

            actual_deps: set[str] = set()
            for src_node in governed_nodes:
                for tgt_node in graph.direct_dependencies(src_node):
                    # Exclude internal dependencies
                    if tgt_node == mod_path or tgt_node.startswith(f"{mod_path}."):
                        continue
                    # Find root package or top module for dependency
                    actual_deps.add(tgt_node)

            proposals[mod_path] = sorted(actual_deps)

        return proposals

    def apply_sync(
        self,
        config_path: Path,
        proposals: dict[str, list[str]],
        *,
        dry_run: bool = False,
        project_root: Optional[Path] = None,
    ) -> tuple[dict[str, list[str]], bool]:
        """Apply proposed dependencies back to configuration file."""
        if not config_path.is_file():
            return proposals, False

        is_pyproject = config_path.name == "pyproject.toml"
        domain_owned_paths = _discover_domain_module_paths(project_root or config_path.parent)

        def _compute_updated_modules(
            raw_data: dict[str, Any],
        ) -> tuple[list[dict[str, Any]], bool]:
            target_dict = _validate_and_get_target_dict(
                raw_data,
                config_path,
                is_pyproject=is_pyproject,
                create_missing=False,
            )
            existing_modules = target_dict.get("modules", [])
            if not isinstance(existing_modules, list):
                raise ConfigurationError(
                    f"'modules' in '{config_path}' must be a TOML array.",
                    resource=str(config_path),
                    remediation="Define 'modules' as an array of tables ([[modules]]).",
                )
            changed = False
            new_modules_list: list[dict[str, Any]] = []
            seen_paths: set[str] = set()

            for index, mod_item in enumerate(existing_modules):
                if not isinstance(mod_item, dict):
                    raise ConfigurationError(
                        f"Entry {index} in 'modules' in '{config_path}' must be a TOML table.",
                        resource=str(config_path),
                        remediation="Define each module entry as a TOML table under [[modules]].",
                    )
                path = mod_item.get("path")
                entry = mod_item.copy()
                if isinstance(path, str):
                    seen_paths.add(path)
                    if path in proposals:
                        new_deps = proposals[path]
                        raw_depends = entry.get("depends_on", [])
                        if not isinstance(raw_depends, list) or not all(
                            isinstance(dep, str) for dep in raw_depends
                        ):
                            raise ConfigurationError(
                                f"'depends_on' for module '{path}' in '{config_path}' must be a list of strings.",
                                resource=str(config_path),
                                remediation="Set 'depends_on' to an array of module name strings.",
                            )
                        old_deps = sorted(raw_depends)
                        if old_deps != new_deps:
                            entry["depends_on"] = new_deps
                            changed = True
                new_modules_list.append(entry)

            for path, new_deps in sorted(proposals.items()):
                if path not in seen_paths and path not in domain_owned_paths:
                    new_modules_list.append({"path": path, "depends_on": new_deps})
                    changed = True

            return new_modules_list, changed

        if dry_run:
            raw_data = load_raw_toml(config_path)
            _, changed = _compute_updated_modules(raw_data)
            return proposals, changed

        changed_flag = [False]

        def _modify(raw_data: dict[str, Any]) -> None:
            new_modules_list, changed = _compute_updated_modules(raw_data)
            if changed:
                target_dict = _validate_and_get_target_dict(
                    raw_data,
                    config_path,
                    is_pyproject=is_pyproject,
                    create_missing=True,
                )
                target_dict["modules"] = new_modules_list
                changed_flag[0] = True

        update_toml_transaction(config_path, _modify, skip_if_unchanged=True)
        return proposals, changed_flag[0]

