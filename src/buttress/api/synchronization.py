"""Public Python dependency synchronization API functions."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from buttress.application.analysis_service import AnalysisService
from buttress.application.context import ApplicationContext
from buttress.application.sync_service import SyncService
from buttress.configuration.discovery import find_config_file
from buttress.configuration.precedence import resolve_project_configuration


def synchronize_dependencies(
    root: str | Path = ".",
    config: Optional[str | Path] = None,
    dry_run: bool = True,
) -> tuple[dict[str, list[str]], bool]:
    """Compute and optionally apply observed source dependencies to the configuration file."""
    root_path = Path(root).resolve()
    cfg_file = find_config_file(root_path, Path(config).resolve() if config else None)
    if not cfg_file:
        return {}, False

    ctx = ApplicationContext(project_root=root_path, config_path=cfg_file)
    cfg, _ = resolve_project_configuration(ctx)

    analysis_service = AnalysisService()
    sync_service = SyncService()

    scan_result = analysis_service.scan_project(ctx, cfg)
    proposals = sync_service.compute_sync_proposals(
        scan_result.project,
        scan_result.graph,
        cfg,
    )

    return sync_service.apply_sync(cfg_file, proposals, dry_run=dry_run, project_root=root_path)

