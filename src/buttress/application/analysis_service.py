"""Analysis orchestration application service.

Coordinates project discovery, scanning, external dependency checking, and graph building.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Sequence

from buttress.analysis.external import ExternalDependencyResolver
from buttress.analysis.manifest_parser import (
    DeclaredDependencies,
    ManifestParser,
    normalize_distribution_name,
)
from buttress.analysis.scanner import ProjectScanner, ScanResult
from buttress.analysis.stdlib import is_stdlib_module
from buttress.application.context import ApplicationContext
from buttress.configuration.models import ButtressConfig
from buttress.utils.path_utils import resolve_configured_path


@dataclass
class ExternalCheckResult:
    """Summary of third-party external dependency analysis."""

    declared_dependencies: list[str]
    used_external_modules: list[str]
    undeclared_modules: list[str]
    uninstalled_modules: list[str]
    manifest_sources: list[str] = field(default_factory=list)
    occurrences: dict[str, list[dict[str, Any]]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Convert external check summary to JSON-serializable dictionary."""
        return {
            "declared_dependencies": self.declared_dependencies,
            "used_external_modules": self.used_external_modules,
            "undeclared_modules": self.undeclared_modules,
            "uninstalled_modules": self.uninstalled_modules,
            "manifest_sources": self.manifest_sources,
            "occurrences": self.occurrences,
            "status": "pass" if not self.undeclared_modules and not self.uninstalled_modules else "fail",
        }


class AnalysisService:
    """Application service for code analysis, scanning, and external dependency checking."""

    def __init__(
        self,
        scanner: Optional[ProjectScanner] = None,
        external_resolver: Optional[ExternalDependencyResolver] = None,
    ) -> None:
        self.external_resolver = external_resolver or ExternalDependencyResolver()
        self.scanner = scanner or ProjectScanner(self.external_resolver)

    def scan_project(
        self,
        context: ApplicationContext,
        config: ButtressConfig,
        workspace: Optional[str] = None,
    ) -> ScanResult:
        """Scan project repository and return complete ScanResult domain container."""
        if context.cache_enabled:
            if (
                self.scanner.cache_manager is None
                or self.scanner.cache_manager.cache_dir.resolve() != context.cache_dir.resolve()
            ):
                from buttress.infrastructure.cache.manager import CacheManager
                self.scanner.cache_manager = CacheManager(
                    cache_dir=context.cache_dir,
                    enabled=True,
                    force_refresh=context.force_refresh,
                )
            else:
                self.scanner.cache_manager.enabled = True
                self.scanner.cache_manager.force_refresh = context.force_refresh
        elif self.scanner.cache_manager is not None:
            # Respect explicit no-cache setting while still preserving directory updates
            self.scanner.cache_manager.enabled = False

        # Handle workspace-specific filtering (FIX 4)
        if workspace:
            if not config.workspaces:
                raise ValueError(f"No workspaces defined in configuration; cannot select '{workspace}'.")
            matching_ws = [ws for ws in config.workspaces if ws.name == workspace]
            if not matching_ws:
                known = [ws.name for ws in config.workspaces]
                raise ValueError(f"Workspace '{workspace}' not found in configuration. Available workspaces: {known}")
            ws = matching_ws[0]
            scan_root = resolve_configured_path(
                ws.path,
                setting_name=f"workspaces.{ws.name}.path",
                project_root=context.project_root,
            )
            if not scan_root.is_dir():
                raise ValueError(f"Workspace '{workspace}' root path '{ws.path}' does not exist or is not a directory.")
            # Construct workspace-scoped config
            update_fields: dict[str, Any] = {}
            if ws.packages:
                update_fields["project_packages"] = list(ws.packages)
            if ws.source_roots:
                update_fields["source_roots"] = list(ws.source_roots)
            scan_config = config.model_copy(update=update_fields)
            return self.scanner.scan(scan_root, scan_config, boundary_root=context.project_root)

        return self.scanner.scan(context.project_root, config)

    @staticmethod
    def find_blocking_unresolved_imports(
        scan_result: ScanResult,
        config: ButtressConfig,
        workspace: Optional[str] = None,
    ) -> list[Any]:
        """Return non-conditional unresolved imports that fail strict analysis completeness."""
        sibling_workspace_roots: set[str] = set()
        if workspace and config.workspaces:
            for ws in config.workspaces:
                if ws.name != workspace:
                    for pkg in ws.packages:
                        sibling_workspace_roots.add(pkg.split(".")[0])

        blocking: list[Any] = []
        for stmt in scan_result.unresolved_imports:
            if getattr(stmt, "is_conditional", False):
                continue
            target_root = stmt.target_module.split(".")[0]
            if workspace and target_root in sibling_workspace_roots:
                continue
            blocking.append(stmt)
        return blocking

    @classmethod
    def enforce_strict_analysis(
        cls,
        scan_result: ScanResult,
        config: ButtressConfig,
        *,
        strict_override: Optional[bool] = None,
        workspace: Optional[str] = None,
    ) -> None:
        """Enforce the unified strict-mode policy, raising UnresolvedModuleError when violated."""
        from buttress.domain.exceptions import UnresolvedModuleError

        is_strict = strict_override if strict_override is not None else bool(config.strict)
        if not is_strict:
            return
        blocking = cls.find_blocking_unresolved_imports(scan_result, config, workspace=workspace)
        if not blocking:
            return
        first = blocking[0]
        source_file = str(first.location.file_path) if getattr(first, "location", None) else "<unknown>"
        line = int(first.location.line) if getattr(first, "location", None) else 1
        raise UnresolvedModuleError(
            import_string=first.target_module,
            source_file=source_file,
            line=line,
        )

    def check_external_dependencies(
        self,
        scan_result: ScanResult,
        declared_dependencies: Optional[Sequence[str] | DeclaredDependencies] = None,
        workspace_root: Optional[Path] = None,
        include_optional: bool = True,
        include_dev: bool = False,
        strict_conditional: bool = False,
    ) -> ExternalCheckResult:
        """Analyze third-party module imports against declared project requirements."""
        # 1. Resolve declared dependencies from project manifests if not explicitly provided
        root_dir = workspace_root or (scan_result.project.root_path if scan_result.project else Path.cwd())
        manifest_sources: list[str] = []

        if declared_dependencies is None:
            parser = ManifestParser(root_dir)
            declared_obj = parser.parse_all()
            manifest_sources = [str(p) for p in declared_obj.manifest_sources]
            declared_names = sorted(list(declared_obj.all_declared))
        elif isinstance(declared_dependencies, DeclaredDependencies):
            declared_obj = declared_dependencies
            manifest_sources = [str(p) for p in declared_obj.manifest_sources]
            declared_names = sorted(list(declared_obj.all_declared))
        else:
            declared_obj = DeclaredDependencies(
                production={normalize_distribution_name(d) for d in declared_dependencies}
            )
            declared_names = sorted(list(declared_obj.production))

        # 2. Identify internal project packages so they are not flagged as external
        internal_roots: set[str] = set()
        if scan_result.project:
            internal_roots.update(scan_result.project.modules.keys())
            if hasattr(scan_result.project, "packages"):
                internal_roots.update(scan_result.project.packages)
        for node in scan_result.graph.nodes:
            internal_roots.add(node.split(".")[0])

        used_externals: set[str] = set()
        undeclared: set[str] = set()
        occurrences: dict[str, list[dict[str, Any]]] = {}

        # 3. Process discovered external imports
        all_ext_stmts = list(getattr(scan_result, "external_imports", []))
        for stmt in scan_result.imports:
            root = stmt.target_module.split(".")[0]
            if root not in internal_roots and not is_stdlib_module(root):
                if stmt not in all_ext_stmts:
                    all_ext_stmts.append(stmt)

        for imp in all_ext_stmts:
            root_name = imp.target_module.split(".")[0]
            if root_name in internal_roots or is_stdlib_module(root_name):
                continue

            used_externals.add(root_name)
            dist_name = self.external_resolver.get_distribution_name(root_name) or root_name

            # Check whether either distribution name or root import name is declared
            is_declared = declared_obj.contains(
                dist_name,
                include_optional=include_optional or imp.is_conditional,
                include_dev=include_dev or imp.is_conditional,
            ) or declared_obj.contains(
                root_name,
                include_optional=include_optional or imp.is_conditional,
                include_dev=include_dev or imp.is_conditional,
            )

            if not is_declared:
                undeclared.add(dist_name)
                loc_info = {
                    "source_module": imp.source_module,
                    "target_module": imp.target_module,
                    "file_path": str(imp.location.file_path) if imp.location else "",
                    "line": imp.location.line if imp.location else 0,
                    "column": imp.location.column if imp.location else 0,
                }
                occurrences.setdefault(dist_name, []).append(loc_info)

        # 4. Check for uninstalled external modules
        uninstalled: set[str] = set()
        for imp in scan_result.unresolved_imports:
            root_name = imp.target_module.split(".")[0]
            if root_name in internal_roots or is_stdlib_module(root_name):
                continue
            # Skip conditional fallback imports unless strict_conditional is set
            if imp.is_conditional and not strict_conditional:
                continue
            if not self.external_resolver.is_installed_external(root_name):
                uninstalled.add(root_name)
                loc_info = {
                    "source_module": imp.source_module,
                    "target_module": imp.target_module,
                    "file_path": str(imp.location.file_path) if imp.location else "",
                    "line": imp.location.line if imp.location else 0,
                    "column": imp.location.column if imp.location else 0,
                }
                occurrences.setdefault(root_name, []).append(loc_info)

        return ExternalCheckResult(
            declared_dependencies=declared_names,
            used_external_modules=sorted(used_externals),
            undeclared_modules=sorted(undeclared),
            uninstalled_modules=sorted(uninstalled),
            manifest_sources=manifest_sources,
            occurrences=occurrences,
        )
