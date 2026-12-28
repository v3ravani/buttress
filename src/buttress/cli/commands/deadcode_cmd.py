"""Unused and dead-code candidate discovery CLI command suite (`buttress deadcode`)."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Optional

import click
from rich.console import Console
from rich.table import Table

from buttress.application.analysis_service import AnalysisService
from buttress.application.context import ApplicationContext
from buttress.configuration.precedence import resolve_project_configuration

console = Console()


@click.group(name="deadcode")
def deadcode_group() -> None:
    """Identify potentially dead or unreferenced modules and symbols."""
    pass


@deadcode_group.command(name="scan")
@click.option(
    "--workspace",
    type=str,
    default=None,
    help="Restrict dead-code scan to a specific workspace.",
)
@click.option(
    "--symbols/--no-symbols",
    default=True,
    help="Include unreferenced public interface symbols in discovery (default: True).",
)
@click.option(
    "-f",
    "--format",
    "output_format",
    type=click.Choice(["terminal", "json"], case_sensitive=False),
    default="terminal",
    help="Output format (terminal, json).",
)
@click.option(
    "-o",
    "--output",
    "output_file",
    type=click.Path(file_okay=True, dir_okay=False, path_type=Path),
    default=None,
    help="Write deadcode analysis report to file.",
)
@click.pass_obj
def deadcode_scan(
    ctx: ApplicationContext,
    workspace: Optional[str],
    symbols: bool,
    output_format: str,
    output_file: Optional[Path],
) -> None:
    """Scan dependency graph for modules and symbols with zero incoming dependent imports."""
    config, _ = resolve_project_configuration(ctx)
    analysis_service = AnalysisService()

    try:
        scan_result = analysis_service.scan_project(ctx, config, workspace=workspace)
    except ValueError as exc:
        console.print(f"[bold red]Workspace Error:[/bold red] {exc}")
        raise click.exceptions.Exit(2) from exc

    graph = scan_result.graph

    # Find modules with in-degree 0 (no incoming imports)
    deadcode_candidates = []
    for mod in sorted(graph.nodes):
        # Exclude entrypoints and root modules like __main__, __init__, cli
        if mod.endswith(".__main__") or mod.endswith(".__init__") or mod.endswith(".cli") or "." not in mod:
            continue
        dependents = graph.direct_dependents(mod)
        if not dependents:
            deadcode_candidates.append(mod)

    # Find unreferenced public interface symbols
    unreferenced_symbols: list[dict[str, str]] = []
    if symbols and config.modules:
        all_imported_symbols: set[tuple[str, str]] = set()
        for src in graph.nodes:
            for tgt in graph.direct_dependencies(src):
                edge = graph.get_edge(src, tgt)
                if edge:
                    for site in edge.sites:
                        if site.symbol:
                            all_imported_symbols.add((tgt, site.symbol))

        for m in config.modules:
            if m.public_interface:
                for sym in m.public_interface:
                    # Check if (m.path, sym) or any submodule of m has an incoming import with this symbol
                    found = False
                    for (tgt_mod, s_name) in all_imported_symbols:
                        if (tgt_mod == m.path or tgt_mod.startswith(f"{m.path}.")) and s_name == sym:
                            found = True
                            break
                    if not found:
                        unreferenced_symbols.append({"module": m.path, "symbol": sym})

    report_data = {
        "project": ctx.project_root.name,
        "total_modules": graph.node_count,
        "deadcode_candidates_count": len(deadcode_candidates),
        "unreferenced_modules": deadcode_candidates,
        "unreferenced_symbols_count": len(unreferenced_symbols),
        "unreferenced_symbols": unreferenced_symbols,
    }

    if output_format == "json":
        json_str = json.dumps(report_data, indent=2)
        if output_file:
            output_file.parent.mkdir(parents=True, exist_ok=True)
            output_file.write_text(json_str, encoding="utf-8")
            console.print(f"Report saved to [green]{output_file}[/green]")
        else:
            click.echo(json_str)
        return

    record_console = Console(record=True, color_system=None, width=100, file=io.StringIO()) if output_file else None
    out_con = record_console or console
    out_con.print(f"\n[bold cyan]Buttress Dead-Code Candidate Scan: {ctx.project_root.name}[/bold cyan]\n")
    if not deadcode_candidates and not unreferenced_symbols:
        out_con.print("[bold green]✓ Zero unreferenced candidate modules or interface symbols discovered.[/bold green]\n")
    else:
        if deadcode_candidates:
            table = Table(title=f"Potentially Unreferenced Modules ({len(deadcode_candidates)})", header_style="bold yellow")
            table.add_column("Module Path", style="cyan")
            table.add_column("Reason", style="dim")
            for candidate in deadcode_candidates:
                table.add_row(candidate, "Zero internal incoming imports")
            out_con.print(table)
            out_con.print()

        if unreferenced_symbols:
            s_table = Table(title=f"Unreferenced Public Interface Symbols ({len(unreferenced_symbols)})", header_style="bold magenta")
            s_table.add_column("Module", style="yellow")
            s_table.add_column("Unreferenced Symbol", style="cyan")
            s_table.add_column("Reason", style="dim")
            for item in unreferenced_symbols:
                s_table.add_row(item["module"], item["symbol"], "Declared in public_interface but never imported by external modules")
            out_con.print(s_table)
            out_con.print()

        out_con.print(
            "[dim]Note: Verify if these modules/symbols are external entrypoints or dynamic imports before deleting.[/dim]\n"
        )

    if output_file and record_console is not None:
        output_file.parent.mkdir(parents=True, exist_ok=True)
        rendered_text = record_console.export_text()
        file_payload = (
            json.dumps(report_data, indent=2)
            if output_file.suffix.lower() == ".json"
            else rendered_text
        )
        output_file.write_text(file_payload, encoding="utf-8")
        console.print(rendered_text)
        console.print(f"Report saved to [green]{output_file}[/green]")
