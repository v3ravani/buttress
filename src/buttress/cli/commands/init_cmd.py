"""Project initialization CLI command (`buttress init`)."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import click
from rich.console import Console
from rich.markup import escape

from buttress.application.context import ApplicationContext
from buttress.configuration.discovery import (
    discover_project_packages,
    discover_source_roots,
)
from buttress.configuration.writer import update_pyproject_buttress_config
from buttress.domain.exceptions import ConfigurationError

console = Console()
err_console = Console(stderr=True)


@click.command(name="init")
@click.option(
    "--config-path",
    type=click.Path(file_okay=True, dir_okay=False, path_type=Path),
    default=None,
    help="Target path for generated configuration file (defaults to buttress.toml).",
)
@click.option(
    "--non-interactive",
    is_flag=True,
    help="Generate configuration without interactive prompts.",
)
@click.option(
    "--template",
    type=click.Choice(["default", "layered", "empty"], case_sensitive=False),
    default="default",
    help="Predefined architecture configuration template.",
)
@click.option(
    "--force",
    is_flag=True,
    help="Overwrite existing configuration file without prompting.",
)
@click.option(
    "-y",
    "--yes",
    is_flag=True,
    help="Automatically approve non-destructive generation prompts.",
)
@click.option(
    "--exclude",
    "exclude_paths",
    multiple=True,
    type=str,
    help="Paths to exclude from analysis.",
)
@click.option(
    "--no-detect",
    is_flag=True,
    help="Skip automatic source root and package detection.",
)
@click.pass_obj
def init_cmd(
    ctx: ApplicationContext,
    config_path: Optional[Path],
    non_interactive: bool,
    template: str,
    force: bool,
    yes: bool,
    exclude_paths: tuple[str, ...],
    no_detect: bool,
) -> None:
    """Initialize Buttress in a Python project repository."""
    if config_path is None:
        target_path = ctx.project_root / "buttress.toml"
    elif config_path.is_absolute():
        target_path = config_path
    else:
        target_path = ctx.project_root / config_path

    if target_path.exists() and not force:
        if non_interactive and not yes:
            err_console.print(
                f"[bold red]Error:[/bold red] Configuration file already exists at {escape(str(target_path))}. "
                "Use --force to overwrite."
            )
            raise click.exceptions.Exit(1)
        if not click.confirm(f"Configuration file {target_path} already exists. Overwrite?"):
            console.print("[yellow]Initialization cancelled.[/yellow]")
            return

    console.print("\n[bold cyan]Buttress — Python Architecture Analysis Initialization[/bold cyan]\n")
    console.print(f"Project root: [green]{escape(str(ctx.project_root))}[/green]")

    source_roots = []
    packages = []

    resolved_root = ctx.project_root.resolve()
    rel_source_roots: list[str] = []
    if not no_detect:
        source_roots = discover_source_roots(resolved_root)
        for sr in source_roots:
            resolved_sr = sr.resolve()
            if resolved_sr == resolved_root:
                rel_source_roots.append(".")
            else:
                try:
                    rel_source_roots.append(resolved_sr.relative_to(resolved_root).as_posix())
                except ValueError:
                    rel_source_roots.append(resolved_sr.as_posix())
        console.print(f"Discovered source roots: [yellow]{rel_source_roots}[/yellow]")

        packages = discover_project_packages(source_roots)
        console.print(f"Discovered Python packages: [yellow]{packages}[/yellow]\n")

    # Build initial config dictionary
    config_dict: dict[str, object] = {
        "source_roots": rel_source_roots if rel_source_roots else ["src"],
        "exclude_patterns": list(exclude_paths) if exclude_paths else ["tests/**", "build/**", "dist/**"],
    }

    if template == "layered" and len(packages) >= 2:
        # Create sample layered contract
        layers_list = [[pkg] for pkg in packages]
        config_dict["contracts"] = [
            {
                "id": "project-layers",
                "name": "Downward architectural layers",
                "type": "layers",
                "layers": layers_list,
            }
        ]
    elif template != "empty" and packages:
        # Declare discovered modules
        config_dict["modules"] = [
            {"path": pkg, "depends_on": []}
            for pkg in packages
        ]

    # Write configuration atomically, preserving existing tables in pyproject.toml
    if target_path.name == "pyproject.toml":
        try:
            update_pyproject_buttress_config(target_path, config_dict)
        except ConfigurationError as exc:
            err_console.print(f"[bold red]Configuration Error:[/bold red] {escape(exc.message)}")
            raise click.exceptions.Exit(3) from None
    else:
        from buttress.utils.atomic_write import atomic_write_toml

        atomic_write_toml(target_path, config_dict)

    console.print(f"[bold green]✓ Successfully initialized Buttress configuration at {escape(str(target_path))}[/bold green]")
    console.print("Next steps:")
    console.print("  1. Run [cyan]buttress scan[/cyan] to inspect discovered imports and modules.")
    console.print("  2. Run [cyan]buttress sync[/cyan] to record discovered module dependencies.")
    console.print("  3. Run [cyan]buttress check[/cyan] to enforce architectural contracts.\n")
