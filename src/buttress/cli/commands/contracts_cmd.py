"""Contract discovery and plugin inspection CLI command suite (`buttress contracts`)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Optional

import click
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from buttress.application.context import ApplicationContext
from buttress.cli.errors import get_output_console
from buttress.configuration.discovery import find_config_file
from buttress.configuration.loader import load_config
from buttress.contracts.registry import ContractRegistry
from buttress.domain.exceptions import ConfigurationError
from buttress.plugins.loader import PluginLoader, is_plugin_execution_allowed

console = Console()
err_console = Console(stderr=True)


@click.group(name="contracts", invoke_without_command=True)
@click.pass_context
def contracts_group(ctx: click.Context) -> None:
    """Inspect registered architectural contract types and custom plugins."""
    if ctx.invoked_subcommand is None:
        ctx.invoke(contracts_list)


@contracts_group.command(name="list")
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="Output contract type metadata as structured JSON.",
)
@click.option(
    "--builtin-only",
    is_flag=True,
    help="Only list standard built-in contracts.",
)
@click.option(
    "--plugins-only",
    is_flag=True,
    help="Only list custom plugin contracts.",
)
@click.pass_obj
def contracts_list(
    app_ctx: Optional[ApplicationContext],
    as_json: bool,
    builtin_only: bool,
    plugins_only: bool,
) -> None:
    """List all available built-in and plugin-provided architectural contract evaluators."""
    registry = ContractRegistry(discover_entrypoints=True)

    # Discover plugins defined in project configuration if available
    project_root = app_ctx.project_root if app_ctx else Path.cwd()
    config_path = app_ctx.config_path if app_ctx else None
    profile = app_ctx.profile if app_ctx else None
    allow_plugins = app_ctx.allow_plugins if app_ctx else None

    found_cfg = find_config_file(project_root, config_path)
    if found_cfg:
        try:
            cfg = load_config(
                found_cfg,
                profile=profile,
                project_root=project_root,
                validate_semantics=False,
                allow_plugins=allow_plugins,
            )
            if cfg.plugins:
                if is_plugin_execution_allowed(allow_plugins):
                    loader = PluginLoader(registry=registry, project_root=found_cfg.parent)
                    loader.load_all(cfg.plugins)
                elif not as_json:
                    err_console.print(
                        f"[yellow]Warning: Skipping repository plugins from {escape(found_cfg.name)} "
                        "(pass --allow-plugins or set BUTTRESS_TRUST_PLUGINS=1 to trust them).[/yellow]"
                    )
        except ConfigurationError:
            if profile:
                raise
            if not as_json:
                err_console.print(f"[yellow]Warning: Could not load project plugins from {escape(found_cfg.name)}.[/yellow]")
        except Exception as exc:
            if not as_json:
                err_console.print(f"[yellow]Warning: Could not load project plugins from {escape(found_cfg.name)}: {escape(str(exc))}[/yellow]")
    elif profile:
        raise ConfigurationError(
            f"Requested configuration profile '{profile}' cannot be activated because no configuration file was found.",
            resource=str(project_root),
            remediation="Create buttress.toml / pyproject.toml defining [profiles.<name>] or pass --config PATH.",
        )

    metadata_list = registry.list_metadata()

    if builtin_only:
        metadata_list = [m for m in metadata_list if m.is_builtin]
    elif plugins_only:
        metadata_list = [m for m in metadata_list if not m.is_builtin]

    if as_json:
        data = [m.to_dict() for m in metadata_list]
        click.echo(json.dumps(data, indent=2))
        return

    table = Table(
        title=f"Buttress Contract Evaluators ({len(metadata_list)} available)",
        header_style="bold magenta",
        show_lines=True,
    )
    table.add_column("Type", style="bold cyan", no_wrap=True)
    table.add_column("Class", style="white")
    table.add_column("Origin", style="green", no_wrap=True)
    table.add_column("Required Fields", style="yellow")
    table.add_column("Description", style="dim")

    for meta in metadata_list:
        if getattr(meta, "source", "") == "custom_builder":
            origin_label = "[bold purple]Custom Builder[/bold purple]"
        elif meta.is_builtin:
            origin_label = "[green]Built-in[/green]"
        else:
            origin_label = "[magenta]Custom Plugin[/magenta]"
        req_str = ", ".join(meta.required_fields) if meta.required_fields else "(none)"
        table.add_row(
            meta.contract_type,
            meta.class_name,
            origin_label,
            req_str,
            meta.description,
        )

    console.print()
    console.print(table)
    console.print()


@contracts_group.command(name="audit")
@click.option(
    "-f",
    "--format",
    "output_format",
    type=click.Choice(["terminal", "json"], case_sensitive=False),
    default="terminal",
    show_default=True,
    help="Output format (terminal or json).",
)
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="Output contract audit results as structured JSON.",
)
@click.option(
    "--strict",
    is_flag=True,
    help="Exit non-zero if ineffective contracts or stale inline suppressions are detected.",
)
@click.pass_obj
def contracts_audit(
    app_ctx: Optional[ApplicationContext],
    output_format: str,
    as_json: bool,
    strict: bool,
) -> None:
    """Audit project contracts for contradictions, conflicts, and ineffectiveness."""
    from buttress.api.project import Project

    use_json = as_json or output_format.lower() == "json"
    project_root = app_ctx.project_root if app_ctx else Path.cwd()
    config_path = app_ctx.config_path if app_ctx else None
    profile = app_ctx.profile if app_ctx else None
    allow_plugins = app_ctx.allow_plugins if app_ctx else None

    try:
        project = Project.open(
            root=project_root,
            config=config_path,
            profile=profile,
            allow_plugins=allow_plugins,
        )
        audit_res = project.audit_contracts()
    except Exception as exc:
        from buttress.cli.errors import get_exit_code_and_title
        from buttress.domain.exceptions import ButtressError

        if isinstance(exc, ButtressError):
            exit_code, _ = get_exit_code_and_title(exc)
        else:
            exit_code = 5
        if use_json:
            click.echo(json.dumps({"error": str(exc)}, indent=2))
        else:
            err_console.print(f"[bold red]Contract Audit Error:[/bold red] {escape(str(exc))}")
        sys.exit(exit_code)

    conflicts = audit_res.get("conflicts", [])
    ineffective = audit_res.get("ineffective", [])
    stale_suppressions = audit_res.get("stale_suppressions", [])
    evaluation_errors = audit_res.get("evaluation_errors", [])

    if use_json:
        click.echo(json.dumps(audit_res, indent=2))
        if evaluation_errors:
            sys.exit(4)
        if conflicts or (strict and (ineffective or stale_suppressions)):
            sys.exit(1)
        return

    total = audit_res.get("total_contracts", 0)
    info_con = get_output_console(app_ctx, console)

    info_con.print()
    info_con.print(f"[bold cyan]Auditing {total} architectural contract(s)...[/bold cyan]")
    info_con.print()

    if not conflicts and not ineffective and not stale_suppressions and not evaluation_errors:
        info_con.print("[bold green]✓ All contracts are healthy and consistent. No conflicts, ineffectiveness, or stale suppressions detected.[/bold green]")
        info_con.print()
        return

    if evaluation_errors:
        console.print(f"[bold red]Contract Evaluation Errors ({len(evaluation_errors)}):[/bold red]")
        for err in evaluation_errors:
            console.print(f"  [red]•[/red] {escape(str(err.get('contract', '<unknown>')))}: {escape(str(err.get('error', '')))}")
        console.print()

    if conflicts:
        console.print(f"[bold red]Conflicts & Contradictions ({len(conflicts)}):[/bold red]")
        for c in conflicts:
            console.print(f"  [red]•[/red] {escape(str(c))}")
        console.print()

    if ineffective:
        console.print(f"[bold yellow]Ineffective or Dead Contracts ({len(ineffective)}):[/bold yellow]")
        for ineff in ineffective:
            console.print(f"  [yellow]•[/yellow] {escape(str(ineff))}")
        console.print()

    if stale_suppressions:
        console.print(f"[bold yellow]Stale Inline Suppressions ({len(stale_suppressions)}):[/bold yellow]")
        for supp in stale_suppressions:
            loc = f"{supp.get('file')}:{supp.get('line')}" if supp.get("file") else supp.get("source_module", "<unknown>")
            console.print(f"  [yellow]•[/yellow] {escape(str(supp.get('rule_name', 'ignore')))} at {escape(str(loc))}")
        console.print()

    if evaluation_errors:
        sys.exit(4)
    if conflicts or (strict and (ineffective or stale_suppressions)):
        sys.exit(1)

