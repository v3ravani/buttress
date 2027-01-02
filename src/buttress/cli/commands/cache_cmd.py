"""Analysis cache inspection and management CLI command suite (`buttress cache`)."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import click
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from buttress.application.context import ApplicationContext
from buttress.cli.errors import get_output_console
from buttress.configuration.precedence import resolve_project_configuration
from buttress.domain.exceptions import ConfigurationError
from buttress.infrastructure.cache.manager import CacheManager

console = Console()


def _resolve_cache_dir(ctx: ApplicationContext) -> None:
    """Resolve config-specified cache_dir when --cache-dir was not passed explicitly.

    A ``ConfigurationError`` from an unsafe configured ``cache_dir`` is left to
    propagate: falling back to the default directory would let a command act on
    a different path than the configuration asked for, and ``cache clear``
    would delete the wrong one.
    """
    if getattr(ctx, "cache_dir_explicit", False):
        return
    resolve_project_configuration(ctx)


def _assert_clear_target_is_deletable(ctx: ApplicationContext, cache_dir: Path) -> Path:
    """Refuse to recursively delete the project root, a filesystem root, or a home directory.

    This is the second gate, not the containment check: a configured ``cache_dir``
    is already confined by :func:`resolve_configured_cache_dir`, while an explicit
    ``--cache-dir`` is a caller-supplied path that this deliberately allows.

    The resolve-then-``rmtree`` window is a known TOCTOU: closing it needs
    ``dir_fd``-relative removal or ``O_NOFOLLOW`` traversal, which is out of
    scope for this fix.
    """
    try:
        target = cache_dir.resolve(strict=False)
        project_root = ctx.project_root.resolve(strict=False)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ConfigurationError(
            f"Could not resolve cache directory '{cache_dir}' before clearing it: {exc}",
            resource=str(cache_dir),
            remediation="Pass --cache-dir with a resolvable directory path.",
        ) from exc

    if target == project_root:
        raise ConfigurationError(
            f"Refusing to clear the cache at '{target}': that is the project root.",
            resource=str(target),
            remediation="Set cache_dir to a subdirectory, for example '.buttress/cache'.",
        )

    if target.parent == target:
        raise ConfigurationError(
            f"Refusing to clear the cache at '{target}': that is a filesystem root.",
            resource=str(target),
            remediation="Set cache_dir to a directory inside the project.",
        )

    try:
        home_dir: Path | None = Path.home().resolve(strict=False)
    except (OSError, RuntimeError, ValueError):
        home_dir = None

    if home_dir is not None and target == home_dir:
        raise ConfigurationError(
            f"Refusing to clear the cache at '{target}': that is the home directory.",
            resource=str(target),
            remediation="Set cache_dir to a directory inside the project.",
        )

    return target


@click.group(name="cache")
def cache_group() -> None:
    """Inspect, clear, and verify the Buttress analysis and metadata cache."""
    pass


@cache_group.command(name="status")
@click.pass_obj
def cache_status(ctx: ApplicationContext) -> None:
    """Display cache location, entry counts, and disk space usage."""
    _resolve_cache_dir(ctx)
    cache_dir = ctx.cache_dir
    info_con = get_output_console(ctx, console)
    info_con.print("\n[bold cyan]Buttress Analysis Cache Status[/bold cyan]\n")

    if not cache_dir.exists():
        info_con.print(f"Cache location: [yellow]{escape(str(cache_dir))}[/yellow] (Not yet created / empty)\n")
        return

    # Get cache metrics from manager
    mgr = CacheManager(cache_dir, enabled=ctx.cache_enabled)
    stats = mgr.get_stats()

    cache_files = [f for f in cache_dir.rglob("*") if f.is_file()]
    total_size = sum(f.stat().st_size for f in cache_files)

    table = Table(header_style="bold cyan")
    table.add_column("Property", style="yellow")
    table.add_column("Value", overflow="fold")

    table.add_row("Cache Directory", escape(str(cache_dir)))
    table.add_row("Cached Source Files (SQLite)", str(stats.get("file_count", 0)))
    table.add_row("Cached Graph Snapshots", str(stats.get("graph_snapshot_count", 0)))
    table.add_row("Total Files", str(len(cache_files)))
    table.add_row("Size on Disk", f"{total_size / 1024:.2f} KB")
    table.add_row("Cache Enabled", "Yes" if ctx.cache_enabled else "No (bypassed via --no-cache)")

    info_con.print(table)
    info_con.print()


@cache_group.command(name="clear")
@click.option(
    "--all",
    "clear_all",
    is_flag=True,
    default=True,
    help="Clear all cached analysis results, graph snapshots, and SQLite metadata.",
)
@click.pass_obj
def cache_clear(ctx: ApplicationContext, clear_all: bool) -> None:
    """Safely purge cached analysis artifacts."""
    _resolve_cache_dir(ctx)
    cache_dir = _assert_clear_target_is_deletable(ctx, ctx.cache_dir)
    info_con = get_output_console(ctx, console)
    if cache_dir.exists():
        try:
            shutil.rmtree(cache_dir)
        except OSError as exc:
            Console(stderr=True).print(f"\n[bold red]Error:[/bold red] Failed to clear cache at {escape(str(cache_dir))}: {escape(str(exc))}\n")
            sys.exit(5)
        info_con.print(f"\n[bold green]✓ Successfully cleared cache at {escape(str(cache_dir))}[/bold green]\n")
    else:
        info_con.print(f"\n[yellow]Cache at {escape(str(cache_dir))} is already clean.[/yellow]\n")


@cache_group.command(name="verify")
@click.pass_obj
def cache_verify(ctx: ApplicationContext) -> None:
    """Check cache file integrity, directory permissions, and SQLite database consistency."""
    _resolve_cache_dir(ctx)
    cache_dir = ctx.cache_dir
    info_con = get_output_console(ctx, console)
    info_con.print(f"\n[bold cyan]Verifying Cache Integrity: {escape(str(cache_dir))}[/bold cyan]\n")

    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        test_file = cache_dir / ".buttress_verify_probe"
        test_file.write_text("ok", encoding="utf-8")
        test_file.unlink()
    except Exception as exc:
        Console(stderr=True).print(f"[bold red]✗ Cache verification failed:[/bold red] {escape(str(exc))}\n")
        raise click.exceptions.Exit(5) from exc

    db_path = cache_dir / "metadata.sqlite3"
    if db_path.exists():
        mgr = CacheManager(cache_dir, enabled=True)
        if not mgr.verify():
            Console(stderr=True).print(f"[bold red]✗ Cache database integrity check failed for {escape(str(db_path))}.[/bold red]\n")
            raise click.exceptions.Exit(5)
        info_con.print(f"[bold green]✓ Cache directory and SQLite database ({escape(db_path.name)}) verified successfully.[/bold green]\n")
    else:
        info_con.print("[bold green]✓ Cache directory filesystem read/write verified successfully (no database yet).[/bold green]\n")

