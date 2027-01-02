"""Configuration utility CLI command suite (`buttress config`)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Optional

import click
from rich.console import Console
from rich.markup import escape

from buttress.application.context import ApplicationContext
from buttress.configuration.discovery import find_config_file
from buttress.configuration.loader import load_config
from buttress.configuration.migration import (
    migrate_import_linter_ini,
    migrate_tach_toml,
    render_to_toml_string,
)
from buttress.configuration.precedence import resolve_project_configuration
from buttress.configuration.schema import generate_json_schema
from buttress.configuration.validator import validate_configuration_semantics
from buttress.configuration.writer import update_pyproject_buttress_config
from buttress.domain.exceptions import ConfigurationError

console = Console()
err_console = Console(stderr=True)


@click.group(name="config")
def config_group() -> None:
    """Validate, inspect, and generate schema for Buttress configuration files."""
    pass


@config_group.command(name="validate")
@click.pass_obj
def config_validate(ctx: ApplicationContext) -> None:
    """Validate syntax and semantic integrity of the active configuration file."""
    config_file = find_config_file(ctx.project_root, ctx.config_path)
    if not config_file:
        err_console.print("[bold red]Error:[/bold red] No configuration file found to validate.")
        sys.exit(3)

    try:
        if ctx.allow_plugins is not None:
            config = load_config(
                config_file,
                profile=ctx.profile,
                project_root=ctx.project_root,
                allow_plugins=ctx.allow_plugins,
            )
            validate_configuration_semantics(config, config_file, allow_plugins=ctx.allow_plugins)
        else:
            config = load_config(config_file, profile=ctx.profile, project_root=ctx.project_root)
            validate_configuration_semantics(config, config_file)
        console.print(f"\n[bold green]✓ Configuration file '{escape(config_file.name)}' is valid and syntactically sound.[/bold green]\n")
        sys.exit(0)
    except ConfigurationError as exc:
        err_console.print(f"\n[bold red]Configuration Validation Failed:[/bold red] {escape(exc.message)}")
        if exc.remediation:
            err_console.print(f"[yellow]Remediation:[/yellow] {escape(exc.remediation)}\n")
        sys.exit(3)


@config_group.command(name="show")
@click.pass_obj
def config_show(ctx: ApplicationContext) -> None:
    """Display normalized effective configuration for current project."""
    config, path = resolve_project_configuration(ctx)
    err_console.print(f"\n[bold cyan]Effective Configuration from {escape(path.name)}:[/bold cyan]\n")
    click.echo(json.dumps(config.model_dump(), indent=2))


@config_group.command(name="schema")
@click.option(
    "-o",
    "--output",
    "output_file",
    type=click.Path(file_okay=True, dir_okay=False, path_type=Path),
    default=None,
    help="Write JSON Schema to file.",
)
def config_schema(output_file: Optional[Path]) -> None:
    """Generate and display or export the official Buttress JSON Schema."""
    schema_dict = generate_json_schema()
    schema_str = json.dumps(schema_dict, indent=2)
    if output_file:
        output_file.parent.mkdir(parents=True, exist_ok=True)
        output_file.write_text(schema_str, encoding="utf-8")
        console.print(f"\n[bold green]✓ JSON Schema exported to {escape(str(output_file))}[/bold green]\n")
    else:
        click.echo(schema_str)


@config_group.command(name="migrate")
@click.option(
    "--from-import-linter",
    "import_linter_file",
    type=click.Path(exists=True, file_okay=True, dir_okay=False, path_type=Path),
    help="Path to legacy .importlinter or INI file to migrate.",
)
@click.option(
    "--from-tach",
    "tach_file",
    type=click.Path(exists=True, file_okay=True, dir_okay=False, path_type=Path),
    help="Path to legacy tach.toml file to migrate.",
)
@click.option(
    "-o",
    "--output",
    "output_file",
    type=click.Path(file_okay=True, dir_okay=False, path_type=Path),
    default=None,
    help="Target path to save migrated buttress.toml (defaults to stdout).",
)
def config_migrate(
    import_linter_file: Optional[Path],
    tach_file: Optional[Path],
    output_file: Optional[Path],
) -> None:
    """Migrate legacy Import Linter or Tach configuration to buttress.toml."""
    if sys.version_info >= (3, 11):
        import tomllib
    else:
        import tomli as tomllib

    if not import_linter_file and not tach_file:
        err_console.print("[bold red]Error:[/bold red] Specify either --from-import-linter or --from-tach.")
        sys.exit(2)

    migrated_dict: dict[str, Any] = {}

    if import_linter_file:
        try:
            content = import_linter_file.read_text(encoding="utf-8")
            migrated_dict = migrate_import_linter_ini(content)
        except Exception as exc:
            err_console.print(f"[bold red]Migration Error:[/bold red] Failed to parse Import Linter file: {escape(str(exc))}")
            sys.exit(3)

    elif tach_file:
        try:
            content = tach_file.read_text(encoding="utf-8")
            tach_dict = tomllib.loads(content)
            migrated_dict = migrate_tach_toml(tach_dict)
        except Exception as exc:
            err_console.print(f"[bold red]Migration Error:[/bold red] Failed to parse Tach TOML file: {escape(str(exc))}")
            sys.exit(3)

    is_pyproject = output_file is not None and output_file.name == "pyproject.toml"

    if output_file:
        if is_pyproject:
            try:
                update_pyproject_buttress_config(output_file, migrated_dict)
            except ConfigurationError as exc:
                err_console.print(f"[bold red]Configuration Error:[/bold red] {escape(exc.message)}")
                sys.exit(3)
        else:
            output_file.parent.mkdir(parents=True, exist_ok=True)
            toml_output = render_to_toml_string(migrated_dict, wrap_tool_buttress=False)
            output_file.write_text(toml_output, encoding="utf-8")
        console.print(f"\n[bold green]✓ Migrated configuration saved to {escape(str(output_file))}[/bold green]\n")
    else:
        click.echo(render_to_toml_string(migrated_dict, wrap_tool_buttress=False))


