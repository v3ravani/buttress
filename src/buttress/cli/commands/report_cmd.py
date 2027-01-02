"""Module dependency and usage report CLI command (`buttress report`)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import click
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from buttress.application.analysis_service import AnalysisService
from buttress.application.context import ApplicationContext
from buttress.configuration.precedence import resolve_project_configuration

console = Console()
err_console = Console(stderr=True)


@click.command(name="report")
@click.argument("module_name", required=True)
@click.option(
    "--dependencies",
    is_flag=True,
    help="Include outgoing dependencies.",
)
@click.option(
    "--usages",
    is_flag=True,
    help="Include incoming dependencies (dependents).",
)
@click.option(
    "--external",
    is_flag=True,
    help="Include external third-party dependencies.",
)
@click.option(
    "-o",
    "--output",
    "output_file",
    type=click.Path(file_okay=True, dir_okay=False, path_type=Path),
    default=None,
    help="Save report to file.",
)
@click.option(
    "-f",
    "--format",
    "output_format",
    type=click.Choice(["terminal", "json"], case_sensitive=False),
    default="terminal",
    help="Report output format.",
)
@click.pass_obj
def report_cmd(
    ctx: ApplicationContext,
    module_name: str,
    dependencies: bool,
    usages: bool,
    external: bool,
    output_file: Optional[Path],
    output_format: str,
) -> None:
    """Generate detailed dependency and usage reports for a module or package."""
    config, _ = resolve_project_configuration(ctx)
    analysis_service = AnalysisService()

    scan_result = analysis_service.scan_project(ctx, config)
    graph = scan_result.graph

    # If neither flag passed, default to showing both dependencies and usages
    show_deps = dependencies or not usages
    show_usages = usages or not dependencies

    deps = sorted(graph.direct_dependencies(module_name)) if show_deps else []
    transitive_deps = sorted(graph.transitive_dependencies(module_name)) if show_deps else []
    dependents = sorted(graph.direct_dependents(module_name)) if show_usages else []

    report_data: dict[str, object] = {
        "module": module_name,
        "direct_dependencies": deps,
        "transitive_dependencies": transitive_deps,
        "direct_dependents": dependents,
        "total_direct_dependencies": len(deps),
        "total_transitive_dependencies": len(transitive_deps),
        "total_dependents": len(dependents),
    }
    ext_mods: list[str] = []
    if external:
        ext_mods = sorted({
            imp.target_module
            for imp in scan_result.external_imports
            if imp.source_module == module_name or imp.source_module.startswith(f"{module_name}.")
        })
        report_data["external_dependencies"] = ext_mods

    if output_format == "json":
        json_str = json.dumps(report_data, indent=2)
        if output_file:
            output_file.parent.mkdir(parents=True, exist_ok=True)
            output_file.write_text(json_str, encoding="utf-8")
            console.print(f"Report saved to [green]{escape(str(output_file))}[/green]")
        else:
            click.echo(json_str)
        return

    # Terminal report
    console.print(f"\n[bold cyan]Dependency Report for '{escape(module_name)}'[/bold cyan]\n")

    if show_deps:
        table_deps = Table(title=f"Direct Dependencies ({len(deps)})", header_style="bold green")
        table_deps.add_column("Target Module", style="yellow")
        for d in deps:
            table_deps.add_row(d)
        console.print(table_deps)
        console.print(f"[dim]Transitive closure count: {len(transitive_deps)} module(s)[/dim]\n")

    if show_usages:
        table_usages = Table(title=f"Incoming Dependents ({len(dependents)})", header_style="bold magenta")
        table_usages.add_column("Dependent Module", style="yellow")
        for u in dependents:
            table_usages.add_row(u)
        console.print(table_usages)
        console.print()

    if external:
        table_ext = Table(title=f"External Dependencies ({len(ext_mods)})", header_style="bold blue")
        table_ext.add_column("External Module", style="yellow")
        for e_mod in ext_mods:
            table_ext.add_row(e_mod)
        console.print(table_ext)
        console.print()

    if output_file:
        output_file.parent.mkdir(parents=True, exist_ok=True)
        lines = [f"Dependency Report for '{module_name}'"]
        if show_deps:
            lines.append(f"Direct Dependencies ({len(deps)}): {', '.join(deps) or '(none)'}")
            lines.append(f"Transitive Dependencies ({len(transitive_deps)}): {', '.join(transitive_deps) or '(none)'}")
        if show_usages:
            lines.append(f"Incoming Dependents ({len(dependents)}): {', '.join(dependents) or '(none)'}")
        if external:
            lines.append(f"External Dependencies ({len(ext_mods)}): {', '.join(ext_mods) or '(none)'}")
        output_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        console.print(f"Report saved to [green]{output_file}[/green]")

