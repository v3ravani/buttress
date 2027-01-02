"""CLI command for launching the Buttress desktop visual architecture platform."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

import click
from rich.console import Console
from rich.markup import escape

from buttress.api.project import Project
from buttress.application.context import ApplicationContext
from buttress.cli.errors import get_exit_code_and_title
from buttress.domain.exceptions import ButtressError
from buttress.server.server import start_server

console = Console()
err_console = Console(stderr=True)


@click.command(name="show")
@click.argument("project_path", default=".", type=click.Path(exists=True, file_okay=False, dir_okay=True, path_type=Path))
@click.option("--port", "-p", default=8765, type=int, help="Port to bind the visual platform server (default: 8765).")
@click.option("--host", default="127.0.0.1", type=str, help="Host address to bind (default: 127.0.0.1).")
@click.option("--no-browser", is_flag=True, default=False, help="Do not automatically open default web browser.")
@click.option("--config", "-c", type=click.Path(exists=True, dir_okay=False, path_type=Path), help="Explicit path to configuration file.")
@click.pass_obj
def show(
    app_ctx: Optional[ApplicationContext],
    project_path: Path,
    port: int,
    host: str,
    no_browser: bool,
    config: Optional[Path],
) -> None:
    """Launch the Buttress visual architecture platform in your desktop browser.

    Starts a local HTTP server and provides an interactive visual workspace
    for exploring packages, dependencies, architectural contracts, and violations.
    """
    effective_root = project_path if project_path != Path(".") else (app_ctx.project_root if app_ctx else project_path)
    effective_config = config or (app_ctx.config_path if app_ctx else None)
    effective_profile = app_ctx.profile if app_ctx else None
    effective_allow_plugins = app_ctx.allow_plugins if app_ctx else None
    try:
        project = Project.open(
            root=effective_root,
            config=effective_config,
            profile=effective_profile,
            allow_plugins=effective_allow_plugins,
        )
    except ButtressError as exc:
        exit_code, title = get_exit_code_and_title(exc)
        err_console.print(f"[bold red]{title}:[/bold red] {escape(str(exc))}")
        sys.exit(exit_code)
    except Exception as exc:
        err_console.print(f"[bold red]Error:[/bold red] Could not open project: {escape(str(exc))}")
        sys.exit(5)

    try:
        start_server(
            project=project,
            host=host,
            port=port,
            open_browser=not no_browser,
        )
    except KeyboardInterrupt:
        console.print("\n[dim]Buttress server stopped.[/dim]")
        sys.exit(0)
    except Exception as exc:
        err_console.print(f"[bold red]Server Error:[/bold red] {escape(str(exc))}")
        sys.exit(5)

