"""Architecture enforcement CLI command (`buttress check`)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

import click
from rich.console import Console

from buttress.application.analysis_service import AnalysisService
from buttress.application.baseline_service import BaselineService
from buttress.application.context import ApplicationContext
from buttress.application.contract_service import ContractService
from buttress.application.report_service import ReportService
from buttress.cli.errors import get_output_console
from buttress.configuration.models import resolve_configured_baseline_path
from buttress.configuration.precedence import resolve_project_configuration
from buttress.domain.contract import EvaluationSummary
from buttress.domain.finding import Severity

console = Console()
err_console = Console(stderr=True)


@click.command(name="check")
@click.option(
    "-c",
    "--contract",
    "contract_filters",
    multiple=True,
    type=str,
    help="Restrict evaluation to specific contract names or IDs.",
)
@click.option(
    "--workspace",
    type=str,
    default=None,
    help="Restrict architectural evaluation to a named workspace.",
)
@click.option(
    "--fail-on",
    type=click.Choice(["error", "warning"], case_sensitive=False),
    default="error",
    help="Minimum severity level that triggers non-zero exit code (defaults to error).",
)
@click.option(
    "--show-suppressed",
    is_flag=True,
    help="Include suppressed violations in the output.",
)
@click.option(
    "--show-baselined",
    is_flag=True,
    help="Include accepted baseline findings in the output.",
)
@click.option(
    "--no-baseline",
    is_flag=True,
    help="Bypass baseline matching and evaluate all findings as active.",
)
@click.option(
    "--strict-analysis/--no-strict-analysis",
    default=None,
    help="Override config 'strict' setting: fail if any source imports cannot be resolved.",
)
@click.option(
    "-f",
    "--format",
    "output_format",
    type=click.Choice(["terminal", "text", "json", "sarif", "github"], case_sensitive=False),
    default="terminal",
    help="Output report format (terminal, text, json, sarif, github).",
)
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="Output report as JSON (shorthand for -f json).",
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
def check_cmd(
    ctx: ApplicationContext,
    contract_filters: tuple[str, ...],
    workspace: Optional[str],
    fail_on: str,
    show_suppressed: bool,
    show_baselined: bool,
    no_baseline: bool,
    strict_analysis: Optional[bool],
    output_format: str,
    as_json: bool,
    output_file: Optional[Path],
) -> None:
    """Validate project source code against architectural contracts and policies."""
    if as_json:
        output_format = "json"
    config, _ = resolve_project_configuration(ctx)

    analysis_service = AnalysisService()
    contract_service = ContractService()
    if config.plugins:
        contract_service.load_plugins(
            config.plugins,
            project_root=ctx.project_root,
            allow_plugins=ctx.allow_plugins,
        )
    baseline_service = BaselineService()
    info_con = get_output_console(ctx, console)
    report_service = ReportService(console=console)

    # 1. Scan project
    try:
        scan_result = analysis_service.scan_project(ctx, config, workspace=workspace)
    except ValueError as exc:
        err_console.print(f"[bold red]Workspace Error:[/bold red] {exc}")
        sys.exit(2)

    is_strict = strict_analysis if strict_analysis is not None else bool(config.strict)
    blocking_unresolved = (
        analysis_service.find_blocking_unresolved_imports(scan_result, config, workspace=workspace)
        if is_strict
        else []
    )
    if is_strict and blocking_unresolved:
        err_console.print(
            f"[bold red]Analysis Incomplete:[/bold red] Found {len(blocking_unresolved)} "
            "unresolved import(s) with strict analysis enabled."
        )
        sys.exit(4)

    # 2. Build and evaluate contracts
    contracts = contract_service.build_contracts(
        contract_dicts=config.contracts,
        module_policies=config.modules,
        deprecated_dependencies=config.deprecated_dependencies,
        contract_filter=list(contract_filters) if contract_filters else None,
    )

    if not contracts:
        if output_format == "terminal" and not output_file:
            info_con.print("[yellow]No architectural contracts or module policies configured to evaluate.[/yellow]")
            sys.exit(0)
        empty_summary = EvaluationSummary()
        rendered_empty = ""
        if output_format == "text":
            rendered_empty = report_service.format_plain_text([])
        elif output_format == "json":
            rendered_empty = report_service.format_json([], empty_summary)
        elif output_format == "sarif":
            rendered_empty = report_service.format_sarif([])
        elif output_format == "github":
            rendered_empty = report_service.format_github([], ctx.project_root)
        elif output_file:
            if output_file.suffix == ".json":
                rendered_empty = report_service.format_json([], empty_summary)
            elif output_file.suffix == ".sarif":
                rendered_empty = report_service.format_sarif([])
            else:
                rendered_empty = report_service.format_plain_text([])
        if output_file and rendered_empty:
            output_file.parent.mkdir(parents=True, exist_ok=True)
            output_file.write_text(rendered_empty, encoding="utf-8")
            info_con.print(f"Report exported to [green]{output_file}[/green]")
        elif rendered_empty:
            click.echo(rendered_empty)
        sys.exit(0)

    current_click_ctx = click.get_current_context(silent=True)
    fail_on_source = (
        current_click_ctx.get_parameter_source("fail_on") if current_click_ctx else None
    )
    effective_fail_on = fail_on.lower()
    if (
        config.treat_warnings_as_errors
        and fail_on_source == click.core.ParameterSource.DEFAULT
    ):
        effective_fail_on = "warning"
    fail_on_warnings = effective_fail_on == "warning"

    active_findings, suppressed_findings, summary = contract_service.evaluate_all(
        graph=scan_result.graph,
        contracts=contracts,
        suppressions=scan_result.suppressions,
        treat_warnings_as_errors=fail_on_warnings,
    )

    # 3. Handle baseline comparison
    baseline_file = resolve_configured_baseline_path(
        ctx.project_root,
        baseline_file=getattr(config, "baseline_file", None),
        baseline=getattr(config, "baseline", None),
    )
    baselined_findings = []

    if not no_baseline and baseline_file.is_file():
        comparison = baseline_service.compare_findings(active_findings, baseline_file)
        if comparison:
            active_findings = comparison.new_findings
            baselined_findings = comparison.retained_findings

    # Findings to report
    display_findings = list(active_findings)
    if show_suppressed:
        display_findings.extend(suppressed_findings)
    if show_baselined:
        display_findings.extend(baselined_findings)

    # 4. Format report output
    rendered_output = ""
    if output_format == "text":
        rendered_output = report_service.format_plain_text(display_findings)
    elif output_format == "json":
        rendered_output = report_service.format_json(display_findings, summary)
    elif output_format == "sarif":
        rendered_output = report_service.format_sarif(display_findings)
    elif output_format == "github":
        rendered_output = report_service.format_github(display_findings, ctx.project_root)
    else:
        # Terminal format
        report_service.print_terminal_report(
            display_findings,
            summary,
            verbose=ctx.verbose,
            quiet=ctx.quiet,
        )

    if output_file and not rendered_output:
        if output_file.suffix == ".json":
            rendered_output = report_service.format_json(display_findings, summary)
        elif output_file.suffix == ".sarif":
            rendered_output = report_service.format_sarif(display_findings)
        else:
            rendered_output = report_service.format_plain_text(display_findings)

    if output_file and rendered_output:
        output_file.parent.mkdir(parents=True, exist_ok=True)
        output_file.write_text(rendered_output, encoding="utf-8")
        info_con.print(f"Report exported to [green]{output_file}[/green]")
    elif rendered_output and output_format != "terminal":
        click.echo(rendered_output)

    # 5. Determine exit code (respect config.treat_warnings_as_errors unless CLI --fail-on explicitly overridden)
    threshold_severity = Severity.WARNING if fail_on_warnings else Severity.ERROR
    failing_violations = [
        f for f in active_findings
        if f.severity == Severity.ERROR or (threshold_severity == Severity.WARNING and f.severity == Severity.WARNING)
    ]

    if failing_violations:
        sys.exit(1)

    sys.exit(0)

