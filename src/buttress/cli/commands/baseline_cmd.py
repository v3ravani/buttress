"""Baseline violation management CLI command suite (`buttress baseline`)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Optional

import click
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from buttress.application.analysis_service import AnalysisService
from buttress.application.baseline_service import BaselineService
from buttress.application.context import ApplicationContext
from buttress.application.contract_service import ContractService
from buttress.configuration.models import resolve_configured_baseline_path
from buttress.configuration.precedence import resolve_project_configuration

console = Console()
err_console = Console(stderr=True)


def _configured_baseline_path(config: Any, project_root: Path) -> Path:
    return resolve_configured_baseline_path(
        project_root,
        baseline_file=getattr(config, "baseline_file", None),
        baseline=getattr(config, "baseline", None),
    )


def _evaluate_active_findings(ctx: ApplicationContext) -> tuple[Any, Any, list[Any]]:
    """Run shared scan and contract evaluation matching `buttress check`."""
    config, _ = resolve_project_configuration(ctx)
    analysis_service = AnalysisService()
    contract_service = ContractService()
    if config.plugins:
        contract_service.load_plugins(
            config.plugins,
            project_root=ctx.project_root,
            allow_plugins=ctx.allow_plugins,
        )

    scan_result = analysis_service.scan_project(ctx, config)
    contracts = contract_service.build_contracts(
        contract_dicts=config.contracts,
        module_policies=config.modules,
        deprecated_dependencies=config.deprecated_dependencies,
    )
    active_findings, _, _ = contract_service.evaluate_all(
        graph=scan_result.graph,
        contracts=contracts,
        suppressions=scan_result.suppressions,
    )
    return config, BaselineService(), active_findings


@click.group(name="baseline")
def baseline_group() -> None:
    """Manage architectural violation baselines for gradual adoption and drift tracking."""
    pass


@baseline_group.command(name="create")
@click.option(
    "-o",
    "--output",
    "output_file",
    type=click.Path(file_okay=True, dir_okay=False, path_type=Path),
    default=None,
    help="Target baseline path (defaults to buttress.baseline.json in project root).",
)
@click.pass_obj
def baseline_create(ctx: ApplicationContext, output_file: Optional[Path]) -> None:
    """Evaluate contracts and capture all current violations into a new baseline."""
    config, baseline_service, active_findings = _evaluate_active_findings(ctx)

    if output_file is None:
        target_path = _configured_baseline_path(config, ctx.project_root)
    elif output_file.is_absolute():
        target_path = output_file
    else:
        target_path = ctx.project_root / output_file
    baseline = baseline_service.create_or_update_baseline(active_findings, target_path)

    console.print(
        f"\n[bold green]✓ Successfully generated baseline with {len(baseline.entries)} violation(s) "
        f"at {escape(str(target_path))}[/bold green]\n"
    )


@baseline_group.command(name="update")
@click.pass_obj
def baseline_update(ctx: ApplicationContext) -> None:
    """Refresh the existing project baseline with currently evaluated findings."""
    config, _ = resolve_project_configuration(ctx)
    target_path = _configured_baseline_path(config, ctx.project_root)
    if not target_path.exists():
        err_console.print(
            f"[bold red]Error:[/bold red] Baseline file does not exist at {escape(str(target_path))}. "
            "Use 'buttress baseline create' to create one."
        )
        sys.exit(3)

    _, baseline_service, active_findings = _evaluate_active_findings(ctx)
    baseline = baseline_service.create_or_update_baseline(active_findings, target_path)
    console.print(
        f"\n[bold green]✓ Successfully updated baseline with {len(baseline.entries)} violation(s) "
        f"at {escape(str(target_path))}[/bold green]\n"
    )


@baseline_group.command(name="diff")
@click.pass_obj
def baseline_diff(ctx: ApplicationContext) -> None:
    """Compare current project violations against recorded baseline."""
    config, _ = resolve_project_configuration(ctx)
    baseline_service = BaselineService()

    target_path = _configured_baseline_path(config, ctx.project_root)
    baseline = baseline_service.load_baseline(target_path)
    if not baseline:
        err_console.print(f"[bold red]Error:[/bold red] Baseline not found at {escape(str(target_path))}.")
        sys.exit(3)

    _, _, active_findings = _evaluate_active_findings(ctx)
    cmp_res = baseline.compare_with_findings(active_findings)

    console.print(f"\n[bold cyan]Baseline Comparison ({escape(target_path.name)})[/bold cyan]\n")
    table = Table(header_style="bold cyan")
    table.add_column("Category", style="yellow")
    table.add_column("Count")

    table.add_row("New Violations (Regressions)", f"[bold red]{len(cmp_res.new_findings)}[/bold red]" if cmp_res.new_findings else "[green]0[/green]")
    table.add_row("Retained (Known Baseline)", f"[yellow]{len(cmp_res.retained_findings)}[/yellow]")
    table.add_row("Resolved (Fixed Since Baseline)", f"[bold green]{len(cmp_res.resolved_entries)}[/bold green]")
    console.print(table)

    if cmp_res.has_new_violations:
        console.print("\n[bold red]✗ Architectural regressions detected beyond baseline.[/bold red]\n")
        sys.exit(1)
    else:
        console.print("\n[bold green]✓ No new violations beyond established baseline.[/bold green]\n")
        sys.exit(0)


@baseline_group.command(name="inspect")
@click.pass_obj
def baseline_inspect(ctx: ApplicationContext) -> None:
    """Inspect contents and recorded violation entries in buttress.baseline.json."""
    config, _ = resolve_project_configuration(ctx)
    baseline_service = BaselineService()
    target_path = _configured_baseline_path(config, ctx.project_root)
    baseline = baseline_service.load_baseline(target_path)
    if not baseline:
        err_console.print(f"[bold red]Error:[/bold red] Baseline not found at {escape(str(target_path))}.")
        sys.exit(3)

    console.print(f"\n[bold cyan]Baseline: {escape(target_path.name)}[/bold cyan]")
    console.print(f"Version: [green]{baseline.version}[/green]")
    console.print(f"Generated at: [yellow]{baseline.generated_at}[/yellow]")
    console.print(f"Total entries: [bold]{len(baseline.entries)}[/bold]\n")

    table = Table(title="Recorded Entries", header_style="bold magenta")
    table.add_column("Rule", style="cyan", no_wrap=True)
    table.add_column("Type", style="yellow")
    table.add_column("Source → Target")
    table.add_column("Fingerprint", style="dim")

    for fp, entry in baseline.entries.items():
        rel = f"{entry.source_module} → {entry.target_module or '<unknown>'}"
        table.add_row(escape(entry.rule_name), escape(entry.contract_type), escape(rel), fp[:12] + "...")
    console.print(table)
    console.print()

