"""Third-party external dependency check CLI command (`buttress check-external`)."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path
from typing import Optional

import click
from rich.console import Console
from rich.table import Table

from buttress.analysis.manifest_parser import DeclaredDependencies, ManifestParser
from buttress.application.analysis_service import AnalysisService
from buttress.application.context import ApplicationContext
from buttress.cli.errors import get_output_console
from buttress.configuration.precedence import resolve_project_configuration

console = Console()
err_console = Console(stderr=True)


@click.command(name="check-external")
@click.option(
    "--strict",
    is_flag=True,
    help="Fail on any uninstalled or undeclared third-party packages.",
)
@click.option(
    "--include-optional/--no-optional",
    default=True,
    help="Count optional dependencies as declared (default: True).",
)
@click.option(
    "--include-dev/--no-dev",
    default=False,
    help="Count development/test dependencies as declared (default: False).",
)
@click.option(
    "--workspace",
    type=str,
    default=None,
    help="Restrict external dependency check to a named workspace.",
)
@click.option(
    "-m",
    "--manifest",
    type=click.Path(exists=True, file_okay=True, dir_okay=False, path_type=Path),
    default=None,
    help="Explicit dependency manifest path (e.g. pyproject.toml or requirements.txt).",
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
    help="Save report to specified output path.",
)
@click.pass_obj
def check_external_cmd(
    ctx: ApplicationContext,
    strict: bool,
    include_optional: bool,
    include_dev: bool,
    workspace: Optional[str],
    manifest: Optional[Path],
    output_format: str,
    output_file: Optional[Path],
) -> None:
    """Validate external third-party package imports against project dependencies."""
    config, _ = resolve_project_configuration(ctx)
    analysis_service = AnalysisService()

    ws_root = ctx.project_root
    if workspace:
        if not config.workspaces:
            err_console.print("[bold red]Workspace Error:[/bold red] No workspaces defined in configuration.")
            sys.exit(2)
        matching = [w for w in config.workspaces if w.name == workspace]
        if not matching:
            known = [w.name for w in config.workspaces]
            err_console.print(f"[bold red]Workspace Error:[/bold red] Workspace '{workspace}' not found in configuration. Available: {known}")
            sys.exit(2)
        ws_root = (ctx.project_root / matching[0].path).resolve()

    try:
        scan_result = analysis_service.scan_project(ctx, config, workspace=workspace)
    except ValueError as exc:
        err_console.print(f"[bold red]Workspace Error:[/bold red] {exc}")
        sys.exit(2)

    declared_deps_override: Optional[DeclaredDependencies] = None
    if manifest:
        mp = ManifestParser(ws_root)
        declared_deps_override = mp.parse_file(manifest)

    check_result = analysis_service.check_external_dependencies(
        scan_result,
        declared_dependencies=declared_deps_override,
        workspace_root=ws_root,
        include_optional=include_optional,
        include_dev=include_dev,
        strict_conditional=strict,
    )

    data = {
        "manifest_sources": check_result.manifest_sources,
        "declared_dependencies": check_result.declared_dependencies,
        "used_external_modules": check_result.used_external_modules,
        "undeclared_modules": check_result.undeclared_modules,
        "uninstalled_modules": check_result.uninstalled_modules,
        "occurrences": check_result.occurrences,
        "passed": not check_result.undeclared_modules and not check_result.uninstalled_modules,
    }

    failed = bool(check_result.undeclared_modules or (strict and check_result.uninstalled_modules))

    info_con = get_output_console(ctx, console)

    if output_format == "json":
        json_str = json.dumps(data, indent=2)
        if output_file:
            output_file.parent.mkdir(parents=True, exist_ok=True)
            output_file.write_text(json_str, encoding="utf-8")
            info_con.print(f"Report saved to [green]{output_file}[/green]")
        else:
            click.echo(json_str)
        sys.exit(1 if failed else 0)
    else:
        record_console = Console(record=True, color_system=None, width=100, file=io.StringIO()) if output_file else None
        out_con = record_console or (console if failed else info_con)
        out_con.print("\n[bold cyan]Third-Party External Dependency Check[/bold cyan]\n")
        if check_result.manifest_sources:
            manifest_list = ", ".join(check_result.manifest_sources)
            out_con.print(f"[dim]Inspected manifests: {manifest_list}[/dim]\n")

        table = Table(header_style="bold cyan")
        table.add_column("Category", style="yellow")
        table.add_column("Packages / Modules")

        table.add_row("Declared Dependencies", f"{len(check_result.declared_dependencies)} packages" if check_result.declared_dependencies else "[dim]<none>[/dim]")
        table.add_row("Used External Modules", ", ".join(check_result.used_external_modules) or "[dim]<none>[/dim]")
        table.add_row(
            "Undeclared Modules",
            f"[bold red]{', '.join(check_result.undeclared_modules)}[/bold red]" if check_result.undeclared_modules else "[green]None[/green]",
        )
        table.add_row(
            "Uninstalled Modules",
            f"[bold red]{', '.join(check_result.uninstalled_modules)}[/bold red]" if check_result.uninstalled_modules else "[green]None[/green]",
        )

        out_con.print(table)

        if check_result.undeclared_modules:
            out_con.print("\n[bold red]Undeclared External Dependencies Found:[/bold red]")
            for mod in check_result.undeclared_modules:
                occ_list = check_result.occurrences.get(mod, [])
                out_con.print(f"  • [bold red]{mod}[/bold red]")
                for occ in occ_list[:5]:
                    f_path = occ.get("file_path", "")
                    line = occ.get("line", 0)
                    out_con.print(f"    [dim]imported by {occ.get('source_module')} at {f_path}:{line}[/dim]")
                if len(occ_list) > 5:
                    out_con.print(f"    [dim]... and {len(occ_list) - 5} more locations[/dim]")
                out_con.print(f"    [cyan]Remediation: Add '{mod}' to pyproject.toml dependencies or requirements.txt[/cyan]\n")

        if failed:
            out_con.print("[bold red]✗ External dependency check failed.[/bold red]\n")
        elif check_result.uninstalled_modules:
            uninstalled_list = ", ".join(check_result.uninstalled_modules)
            out_con.print(
                f"[bold yellow]⚠ Uninstalled external imports found: {uninstalled_list}[/bold yellow]"
            )
            out_con.print("[dim]Install the missing packages or rerun with --strict to fail on uninstalled imports.[/dim]\n")
        else:
            out_con.print("[bold green]✓ All external imports are installed and declared.[/bold green]\n")

        if output_file and record_console is not None:
            output_file.parent.mkdir(parents=True, exist_ok=True)
            rendered = (
                json.dumps(data, indent=2)
                if output_file.suffix.lower() == ".json"
                else record_console.export_text()
            )
            output_file.write_text(rendered, encoding="utf-8")
            if output_file.suffix.lower() != ".json":
                (console if failed else info_con).print(rendered)
            info_con.print(f"Report saved to [green]{output_file}[/green]")

        sys.exit(1 if failed else 0)
