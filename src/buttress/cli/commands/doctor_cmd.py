"""Environment and configuration diagnostic CLI command (`buttress doctor`)."""

from __future__ import annotations

import shutil
import sys

import click
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from buttress.application.context import ApplicationContext
from buttress.cli.errors import get_output_console
from buttress.configuration.discovery import discover_source_roots, find_config_file
from buttress.configuration.loader import load_config
from buttress.version import __version__

console = Console()


@click.command(name="doctor")
@click.pass_obj
def doctor_cmd(ctx: ApplicationContext) -> None:
    """Diagnose installation, configuration, python environment, and integration health."""
    info_con = get_output_console(ctx, console)
    info_con.print("\n[bold cyan]Buttress Environment Diagnostics[/bold cyan]\n")

    table = Table(header_style="bold cyan")
    table.add_column("Component", style="yellow")
    table.add_column("Status", width=14)
    table.add_column("Details")
    has_failure = False

    # 1. Installation
    table.add_row("Installation", "[bold green]OK[/bold green]", f"Buttress {__version__}")

    # 2. Python environment
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    py_ok = sys.version_info >= (3, 10)
    if not py_ok:
        has_failure = True
    table.add_row(
        "Python Runtime",
        "[bold green]OK[/bold green]" if py_ok else "[bold red]FAIL[/bold red]",
        f"Python {py_ver} on {sys.platform}",
    )

    # 3. Configuration
    config_file = find_config_file(ctx.project_root, ctx.config_path)
    if config_file:
        try:
            cfg = (
                load_config(
                    config_file,
                    profile=ctx.profile,
                    project_root=ctx.project_root,
                    allow_plugins=ctx.allow_plugins,
                )
                if ctx.allow_plugins is not None
                else load_config(config_file, profile=ctx.profile, project_root=ctx.project_root)
            )
            profile_label = f", profile='{ctx.profile}'" if ctx.profile else ""
            table.add_row(
                "Configuration",
                "[bold green]OK[/bold green]",
                f"{escape(config_file.name)} ({len(cfg.contracts)} contracts, {len(cfg.modules)} modules{escape(profile_label)})",
            )
        except Exception as e:
            has_failure = True
            table.add_row("Configuration", "[bold red]FAIL[/bold red]", f"Configuration error in {escape(config_file.name)}: {escape(str(e))}")
    elif ctx.profile:
        has_failure = True
        table.add_row(
            "Configuration",
            "[bold red]FAIL[/bold red]",
            f"Requested profile '{escape(str(ctx.profile))}' cannot be loaded because no configuration file was found",
        )
    else:
        table.add_row("Configuration", "[yellow]WARNING[/yellow]", "No configuration file found in project root")

    # 4. Source roots
    source_roots = discover_source_roots(ctx.project_root)
    table.add_row(
        "Source Roots",
        "[bold green]OK[/bold green]" if source_roots else "[yellow]WARNING[/yellow]",
        escape(", ".join(p.as_posix() for p in source_roots)) if source_roots else "None discovered (defaulting to project root)",
    )

    # 5. Grimp backend
    try:
        import grimp
        table.add_row("Grimp Backend", "[bold green]OK[/bold green]", f"Grimp {escape(grimp.__version__)}")
    except ImportError:
        has_failure = True
        table.add_row("Grimp Backend", "[bold red]FAIL[/bold red]", "Grimp dependency not found")

    # 6. Cache write access
    try:
        ctx.cache_dir.mkdir(parents=True, exist_ok=True)
        probe = ctx.cache_dir / ".probe"
        probe.write_text("probe", encoding="utf-8")
        probe.unlink()
        table.add_row("Cache Access", "[bold green]OK[/bold green]", escape(str(ctx.cache_dir)))
    except Exception as e:
        has_failure = True
        table.add_row("Cache Access", "[bold red]FAIL[/bold red]", f"Cannot write to cache: {escape(str(e))}")

    # 7. Git integration
    git_bin = shutil.which("git")
    table.add_row(
        "Git Integration",
        "[bold green]OK[/bold green]" if git_bin else "[yellow]UNAVAILABLE[/yellow]",
        escape(git_bin) if git_bin else "git binary not found in PATH",
    )

    # 8. Pytest integration
    try:
        import pytest
        table.add_row("Pytest Integration", "[bold green]AVAILABLE[/bold green]", f"Pytest {pytest.__version__}")
    except ImportError:
        table.add_row("Pytest Integration", "[yellow]NOT INSTALLED[/yellow]", "pytest not installed in environment")

    if has_failure:
        console.print(table)
        console.print("\n[bold red]✗ Diagnostic checks detected one or more failures.[/bold red]\n")
        sys.exit(1)
    info_con.print(table)
    info_con.print("\n[bold green]✓ Diagnostic checks completed.[/bold green]\n")

