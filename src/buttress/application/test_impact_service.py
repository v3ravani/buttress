"""Test impact analysis application service.

Identifies affected tests from git differences using dependency graph reachability.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from buttress.analysis.scanner import ProjectScanner
from buttress.application.git_revision import scan_git_revision
from buttress.configuration.discovery import discover_source_roots, find_config_file
from buttress.configuration.loader import load_config
from buttress.configuration.models import ButtressConfig
from buttress.domain.exceptions import ButtressError, VcsError
from buttress.domain.module import Project
from buttress.infrastructure.vcs.git_adapter import GitAdapter


def _map_paths_to_modules(
    paths: list[Path], repo_root: Path, project: Project
) -> set[str]:
    """Map repository-relative paths to module names in a scanned project snapshot."""
    relative_paths: set[Path] = set()
    for path in paths:
        try:
            relative_paths.add(path.resolve().relative_to(repo_root.resolve()))
        except ValueError:
            continue

    modules: set[str] = set()
    for module_name, module in project.modules.items():
        for source_file in module.source_files:
            try:
                relative_path = source_file.path.resolve().relative_to(project.root_path.resolve())
            except ValueError:
                continue
            if relative_path in relative_paths:
                modules.add(module_name)
                break
    return modules


def _is_within_project_source_roots(path: Path, repo_root: Path, project: Project) -> bool:
    """Return whether a repository path was under a source root in a scanned snapshot."""
    try:
        relative_path = path.resolve().relative_to(repo_root.resolve())
    except ValueError:
        return False
    for source_root in project.source_roots:
        try:
            relative_root = source_root.resolve().relative_to(project.root_path.resolve())
            relative_path.relative_to(relative_root)
            return True
        except ValueError:
            continue
    return False


def _is_test_path(path: Path, tests_dir: Path) -> bool:
    """Return whether a path is inside the project's discovered test directory."""
    try:
        path.resolve().relative_to(tests_dir.resolve())
        return True
    except ValueError:
        return False


@dataclass
class TestImpactResult:
    """Result container for test impact analysis evaluation."""

    __test__ = False

    changed_files: list[Path]
    changed_modules: set[str]
    affected_modules: set[str]
    affected_test_files: list[Path]
    is_full_run_required: bool = False
    reason: str = ""

    @property
    def is_git_repository(self) -> bool:
        """True if analyzed workspace is inside a valid Git repository."""
        return "not a Git working tree" not in self.reason

    @property
    def run_all_tests(self) -> bool:
        """Alias for is_full_run_required."""
        return self.is_full_run_required

    @property
    def impacted_modules(self) -> set[str]:
        """Alias for affected_modules."""
        return self.affected_modules

    @property
    def impacted_test_files(self) -> list[Path]:
        """Alias for affected_test_files."""
        return self.affected_test_files


def _full_run_result(
    test_files: list[Path], reason: str, changed_files: Optional[list[Path]] = None
) -> TestImpactResult:
    """Build the standard conservative full-test result."""
    return TestImpactResult(
        changed_files=changed_files or [],
        changed_modules=set(),
        affected_modules=set(),
        affected_test_files=test_files,
        is_full_run_required=True,
        reason=reason,
    )


class TestImpactService:
    """Computes impacted tests based on Git diff and dependency graph transitive reachability."""

    __test__ = False

    def __init__(
        self,
        git_adapter: Optional[GitAdapter] = None,
        scanner: Optional[ProjectScanner] = None,
    ) -> None:
        self.git = git_adapter or GitAdapter()
        self.scanner = scanner or ProjectScanner()

    def run_test_impact_analysis(
        self,
        context: Any,
        config: Any,
        base_ref: str = "HEAD~1",
    ) -> TestImpactResult:
        """Execute test impact analysis using application context."""
        root = getattr(context, "project_root", Path.cwd())
        return self.compute_affected_tests(
            repo_dir=root,
            base_ref=base_ref,
            config=config,
        )

    @staticmethod
    def discover_test_files(tests_dir: Path) -> list[Path]:
        """Discover pytest test files matching `test_*.py` or `*_test.py` recursively."""
        if not tests_dir.is_dir():
            return []
        return sorted(set(tests_dir.rglob("test_*.py")) | set(tests_dir.rglob("*_test.py")))

    def compute_affected_tests(
        self,
        repo_dir: Path,
        base_ref: str = "HEAD~1",
        head_ref: str = "HEAD",
        config: Optional[ButtressConfig] = None,
        include_uncommitted: bool = True,
    ) -> TestImpactResult:
        """Analyze changes between revisions and determine affected pytest test files."""
        root = repo_dir.resolve()
        tests_dir = root / "tests"

        # Find all test files in project (support both test_*.py and *_test.py)
        all_test_files = self.discover_test_files(tests_dir)

        # 1. Check if git repo exists; if not, conservative fallback: select all tests
        if not self.git.is_git_repository(root):
            return TestImpactResult(
                changed_files=[],
                changed_modules=set(),
                affected_modules=set(),
                affected_test_files=all_test_files,
                is_full_run_required=True,
                reason="Repository is not a Git working tree; running all tests conservatively.",
            )

        # 2. Get changed paths from Git, preserving deleted and renamed source paths.
        try:
            changes = self.git.get_changed_file_changes(root, base_ref, head_ref)
        except VcsError as exc:
            return _full_run_result(
                all_test_files,
                f"Git comparison failed ({exc.message}); running all tests conservatively.",
            )
        changed_files = list(dict.fromkeys(path for change in changes for path in change.paths))
        if include_uncommitted:
            try:
                uncommitted_changes = self.git.get_uncommitted_file_changes(root)
            except VcsError as exc:
                return _full_run_result(
                    all_test_files,
                    f"Git status failed ({exc.message}); running all tests conservatively.",
                    changed_files,
                )
            changed_path_set = set(changed_files)
            for change in uncommitted_changes:
                if change not in changes:
                    changes.append(change)
                    for path in change.paths:
                        if path not in changed_path_set:
                            changed_files.append(path)
                            changed_path_set.add(path)

        if not changed_files:
            return TestImpactResult(
                changed_files=[],
                changed_modules=set(),
                affected_modules=set(),
                affected_test_files=[],
                is_full_run_required=False,
                reason="Zero modified files detected across revisions.",
            )

        # 3. Check for core configuration changes (pyproject.toml, buttress.toml, conftest.py)
        # Core configuration changes require conservative full test run
        for f in changed_files:
            fname = f.name.lower()
            if fname in {"pyproject.toml", "buttress.toml", "setup.py", "setup.cfg", "conftest.py"}:
                return TestImpactResult(
                    changed_files=changed_files,
                    changed_modules=set(),
                    affected_modules=set(),
                    affected_test_files=all_test_files,
                    is_full_run_required=True,
                    reason=f"Core configuration or fixture changed ({fname}); running all tests.",
                )

        # 4. Resolve project configuration and scan project
        if config is None:
            cfg_path = find_config_file(root)
            config = load_config(cfg_path, project_root=root) if cfg_path else ButtressConfig()

        # Temporarily enable tests scanning and include tests/ so test->source edges resolve
        scan_cfg = config.model_copy(deep=True)
        scan_cfg.exclude_patterns = [p for p in scan_cfg.exclude_patterns if "test" not in p]
        if not scan_cfg.source_roots:
            discovered_roots = discover_source_roots(root)
            scan_cfg.source_roots = [
                "." if p.resolve() == root else p.resolve().relative_to(root).as_posix()
                for p in discovered_roots
            ]
        if tests_dir.is_dir():
            resolved_roots = [
                (root / r).resolve() if r != "." else root for r in scan_cfg.source_roots
            ] or [root]
            if not any(tests_dir == r or r in tests_dir.parents for r in resolved_roots):
                scan_cfg.source_roots = [*scan_cfg.source_roots, "tests"]

        scan_result = self.scanner.scan(root, scan_cfg)
        graph = scan_result.graph
        project = scan_result.project

        # 5. Map current paths and previous identities for deleted or renamed modules.
        current_paths = [change.new_path for change in changes if change.new_path is not None]
        current_changed_modules = _map_paths_to_modules(current_paths, root, project)

        old_python_paths = [
            change.old_path
            for change in changes
            if change.old_path is not None
            and (change.status == "D" or change.status.startswith("R"))
            and change.old_path.suffix in {".py", ".pyi"}
            and not _is_test_path(change.old_path, tests_dir)
        ]
        previous_scan = None
        previous_changed_modules: set[str] = set()
        if old_python_paths:
            try:
                previous_revision = self.git.get_merge_base(root, base_ref, head_ref)
            except VcsError:
                previous_revision = base_ref
            try:
                previous_scan = scan_git_revision(
                    root, previous_revision, config, self.git, include_tests=True
                )
            except ButtressError as exc:
                return _full_run_result(
                    all_test_files,
                    f"Previous Git revision scan failed ({exc.message}); "
                    "running all tests conservatively.",
                    changed_files,
                )
            if previous_scan is None:
                return _full_run_result(
                    all_test_files,
                    f"Cannot analyze previous Git revision '{previous_revision}' for deleted or renamed "
                    "source modules; running all tests conservatively.",
                    changed_files,
                )
            previous_changed_modules = _map_paths_to_modules(
                old_python_paths, root, previous_scan.project
            )
            unresolved_source_paths = [
                path
                for path in old_python_paths
                if _is_within_project_source_roots(path, root, previous_scan.project)
                and not _map_paths_to_modules([path], root, previous_scan.project)
            ]
            if unresolved_source_paths:
                return _full_run_result(
                    all_test_files,
                    "Cannot map deleted or renamed source paths to their previous modules; "
                    "running all tests conservatively.",
                    changed_files,
                )

        all_test_resolved = {p.resolve() for p in all_test_files}
        changed_modules = current_changed_modules | previous_changed_modules
        if not changed_modules:
            # If changed files are Python test files themselves
            test_files_changed = [f.resolve() for f in changed_files if f.resolve() in all_test_resolved]
            if test_files_changed:
                return TestImpactResult(
                    changed_files=changed_files,
                    changed_modules=set(),
                    affected_modules=set(),
                    affected_test_files=test_files_changed,
                    is_full_run_required=False,
                    reason=f"{len(test_files_changed)} test file(s) modified directly.",
                )

            # If changed files are documentation or non-Python assets
            return TestImpactResult(
                changed_files=changed_files,
                changed_modules=set(),
                affected_modules=set(),
                affected_test_files=[],
                is_full_run_required=False,
                reason="No Python source or test modules affected by changes.",
            )

        # 6. Compute dependents against both current and previous dependency graphs.
        affected_current_modules = set(current_changed_modules)
        for mod in current_changed_modules:
            affected_current_modules.update(graph.transitive_dependents(mod))

        affected_previous_modules = set(previous_changed_modules)
        if previous_scan is not None:
            for mod in previous_changed_modules:
                affected_previous_modules.update(previous_scan.graph.transitive_dependents(mod))
        affected_modules = affected_current_modules | affected_previous_modules

        # 7. Identify test files that import any affected module
        selected_tests: set[Path] = set()

        # Also select test files that were directly modified
        for f in changed_files:
            resolved_f = f.resolve()
            if resolved_f in all_test_resolved:
                selected_tests.add(resolved_f)

        for test_file in all_test_files:
            current_test_modules = _map_paths_to_modules([test_file], root, project)
            if any(
                graph.transitive_dependencies(module_name) & affected_current_modules
                for module_name in current_test_modules
            ):
                selected_tests.add(test_file)
                continue

            if previous_scan is not None:
                previous_test_modules = _map_paths_to_modules(
                    [test_file], root, previous_scan.project
                )
                if any(
                    previous_scan.graph.transitive_dependencies(module_name)
                    & affected_previous_modules
                    for module_name in previous_test_modules
                ):
                    selected_tests.add(test_file)

        return TestImpactResult(
            changed_files=changed_files,
            changed_modules=changed_modules,
            affected_modules=affected_modules,
            affected_test_files=sorted(selected_tests),
            is_full_run_required=bool(all_test_files) and len(selected_tests) == len(all_test_files),
            reason=f"Found {len(selected_tests)} test(s) impacted by {len(changed_modules)} changed module(s).",
        )
