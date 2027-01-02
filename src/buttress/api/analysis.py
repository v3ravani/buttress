"""Public Python analysis and dependency graph API functions."""

from __future__ import annotations

from pathlib import Path
from typing import Optional, Sequence

from buttress.analysis.scanner import ScanResult
from buttress.application.analysis_service import AnalysisService, ExternalCheckResult
from buttress.application.context import ApplicationContext
from buttress.configuration.precedence import resolve_project_configuration
from buttress.domain.graph import DependencyGraph


def scan_project(
    root: str | Path = ".",
    config: Optional[str | Path] = None,
    profile: Optional[str] = None,
    allow_plugins: Optional[bool] = None,
) -> ScanResult:
    """Scan a project repository and return source inventory and dependency graph."""
    root_path = Path(root).resolve()
    cfg_path = Path(config).resolve() if config else None

    ctx = ApplicationContext(
        project_root=root_path,
        config_path=cfg_path,
        allow_plugins=allow_plugins,
    )
    cfg, _ = resolve_project_configuration(ctx, profile=profile, allow_plugins=allow_plugins)

    service = AnalysisService()
    return service.scan_project(ctx, cfg)


def build_dependency_graph(
    root: str | Path = ".",
    config: Optional[str | Path] = None,
    profile: Optional[str] = None,
    allow_plugins: Optional[bool] = None,
) -> DependencyGraph:
    """Build and return the complete DependencyGraph for the specified project."""
    scan_res = scan_project(
        root=root,
        config=config,
        profile=profile,
        allow_plugins=allow_plugins,
    )
    return scan_res.graph


def check_external_dependencies(
    scan_result: ScanResult,
    declared_dependencies: Optional[Sequence[str]] = None,
) -> ExternalCheckResult:
    """Validate third-party imports against declared package dependencies."""
    service = AnalysisService()
    return service.check_external_dependencies(
        scan_result,
        declared_dependencies=list(declared_dependencies) if declared_dependencies is not None else None,
    )

