"""Application context and execution environment state.

Coordinates runtime settings across services and commands.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional


@dataclass
class ApplicationContext:
    """Execution context encapsulating project paths, configuration, and runtime flags."""

    project_root: Path
    config_path: Optional[Path] = None
    profile: Optional[str] = None
    cache_dir: Path = field(default_factory=lambda: Path(".buttress/cache"))
    cache_dir_explicit: bool = False
    cache_enabled: bool = True
    force_refresh: bool = False
    verbose: bool = False
    quiet: bool = False
    strict: Optional[bool] = None 
    allow_plugins: Optional[bool] = None
    start_time: float = field(default_factory=time.time)
    config: Optional[Any] = None

    def __post_init__(self) -> None:
        if not isinstance(self.project_root, Path):
            self.project_root = Path(self.project_root)
        if self.config_path and not isinstance(self.config_path, Path):
            self.config_path = Path(self.config_path)
        if not isinstance(self.cache_dir, Path):
            self.cache_dir = Path(self.cache_dir)
        # Ensure cache dir is relative to project root if not absolute
        if not self.cache_dir.is_absolute():
            self.cache_dir = self.project_root / self.cache_dir

    @property
    def elapsed_time(self) -> float:
        """Seconds elapsed since context initialization."""
        return time.time() - self.start_time

