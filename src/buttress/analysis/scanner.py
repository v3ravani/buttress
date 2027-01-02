"""Full project scanning and analysis orchestrator.

Coordinates source discovery, AST extraction, import resolution, and graph construction.
"""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from buttress.analysis.discovery import SourceInventoryScanner
from buttress.analysis.external import ExternalDependencyResolver
from buttress.analysis.extractor import extract_source_imports
from buttress.analysis.resolver import ImportResolver
from buttress.configuration.models import ButtressConfig
from buttress.domain.exceptions import FileEncodingAnalysisError, UnreadableFileAnalysisError
from buttress.domain.graph import DependencyGraph
from buttress.domain.import_statement import ImportStatement
from buttress.domain.module import Project
from buttress.domain.suppression import Suppression
from buttress.infrastructure.cache.manager import CacheManager
from buttress.utils.path_utils import resolve_configured_path


@dataclass
class ScanResult:
    """Aggregated output of a project source analysis scan."""

    project: Project
    imports: list[ImportStatement]
    suppressions: list[Suppression]
    graph: DependencyGraph
    external_imports: list[ImportStatement] = field(default_factory=list)
    unresolved_imports: list[ImportStatement] = field(default_factory=list)
    dynamic_imports: list[ImportStatement] = field(default_factory=list)
    scanned_files_count: int = 0

    @property
    def files_scanned(self) -> int:
        """Total number of source files scanned."""
        return self.scanned_files_count


class ProjectScanner:
    """High-level static analysis orchestrator for Python repositories."""

    def __init__(
        self,
        external_resolver: Optional[ExternalDependencyResolver] = None,
        cache_manager: Optional[CacheManager] = None,
    ) -> None:
        self.external_resolver = external_resolver or ExternalDependencyResolver()
        self.cache_manager = cache_manager

    def scan(
        self,
        project_root: Path,
        config: ButtressConfig,
        *,
        boundary_root: Optional[Path] = None,
    ) -> ScanResult:
        """Execute complete static analysis scan across configured source roots.

        Source roots must stay within boundary_root, which defaults to project_root. A workspace
        scan passes the repository root, so a workspace can use a source root next to it.
        """
        root = project_root.resolve()
        boundary = boundary_root.resolve() if boundary_root is not None else root
        source_paths = [
            resolve_configured_path(r, setting_name="source_roots", project_root=boundary, base_dir=root)
            for r in config.source_roots
        ] or [root]

        # 1. Discover all source files and construct Project domain model
        inventory_scanner = SourceInventoryScanner(
            project_root=root,
            source_roots=source_paths,
            exclude_patterns=config.exclude_patterns,
        )
        project = inventory_scanner.scan_project()

        # 2. Initialize resolver
        resolver = ImportResolver(
            project=project,
            external_resolver=self.external_resolver,
        )

        all_imports: list[ImportStatement] = []
        external_imports: list[ImportStatement] = []
        all_suppressions: list[Suppression] = []
        unresolved: list[ImportStatement] = []
        dynamic: list[ImportStatement] = []
        scanned_files = 0

        # 3. Extract and resolve imports for each discovered source file
        cache_ctx = self.cache_manager.session() if self.cache_manager else nullcontext()
        with cache_ctx:
            for mod_name, module in project.modules.items():
                for s_file in module.source_files:
                    scanned_files += 1

                    # Query cache first (keyed by active module identity & relative path as well as content)
                    cached = (
                        self.cache_manager.get_cached_file(
                            s_file.path,
                            s_file.content_hash,
                            source_module=mod_name,
                            relative_path=s_file.relative_path,
                        )
                        if self.cache_manager
                        else None
                    )

                    if cached is not None:
                        raw_stmts = cached.to_import_statements(
                            source_module=mod_name,
                            relative_path=s_file.relative_path,
                        )
                        suppressions = cached.to_suppressions(
                            source_module=mod_name,
                            relative_path=s_file.relative_path,
                        )
                    else:
                        try:
                            code_text = s_file.path.read_text(encoding="utf-8")
                        except UnicodeDecodeError as exc:
                            raise FileEncodingAnalysisError(
                                file_path=str(s_file.path),
                                encoding="utf-8",
                                reason=str(exc),
                            ) from exc
                        except OSError as exc:
                            raise UnreadableFileAnalysisError(
                                file_path=str(s_file.path),
                                reason=str(exc),
                            ) from exc

                        raw_stmts, suppressions = extract_source_imports(
                            code_text=code_text,
                            file_path=s_file.relative_path,
                            source_module=mod_name,
                        )

                        if self.cache_manager:
                            self.cache_manager.put_cached_file(
                                file_path=s_file.path,
                                content_hash=s_file.content_hash,
                                mtime=s_file.mtime,
                                size_bytes=s_file.size_bytes,
                                raw_imports=raw_stmts,
                                suppressions=suppressions,
                                source_module=mod_name,
                                relative_path=s_file.relative_path,
                            )

                    all_suppressions.extend(suppressions)

                    for raw_stmt in raw_stmts:
                        # Filter type-checking imports if disabled by configuration
                        if not config.include_type_checking and raw_stmt.is_type_checking:
                            continue

                        resolved_stmt = resolver.resolve(raw_stmt)

                        if resolved_stmt.is_dynamic:
                            dynamic.append(resolved_stmt)

                        # Check resolution status
                        target = resolved_stmt.target_module
                        is_local = resolver.is_project_module(target)
                        is_std = resolver.is_stdlib(target)
                        is_ext = resolver.is_external(target)

                        if is_ext and not is_local and not is_std:
                            external_imports.append(resolved_stmt)

                        if not is_local and not is_std and not is_ext and not resolved_stmt.is_dynamic:
                            unresolved.append(resolved_stmt)

                        # Only include in graph if local or if include_external is enabled
                        if is_local or (config.include_external and (is_ext or is_std)):
                            all_imports.append(resolved_stmt)

        # 4. Construct unified immutable DependencyGraph (including zero-import module paths)
        module_paths = {
            mod_name: mod.source_files[0].relative_path
            for mod_name, mod in project.modules.items()
            if mod.source_files
        }
        graph = DependencyGraph.from_import_statements(
            statements=all_imports,
            extra_nodes=set(project.modules.keys()),
            module_paths=module_paths,
        )

        return ScanResult(
            project=project,
            imports=all_imports,
            suppressions=all_suppressions,
            graph=graph,
            external_imports=external_imports,
            unresolved_imports=unresolved,
            dynamic_imports=dynamic,
            scanned_files_count=scanned_files,
        )

