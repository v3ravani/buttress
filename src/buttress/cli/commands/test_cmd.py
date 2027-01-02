"""Test impact analysis CLI command (`buttress test`)."""

from __future__ import annotations

import os
import shlex
import subprocess
import sys

import click
from rich.console import Console

from buttress.application.context import ApplicationContext
from buttress.application.test_impact_service import TestImpactService
from buttress.configuration.precedence import resolve_project_configuration

console = Console()
err_console = Console(stderr=True)


def _split_pytest_args(pytest_args: str, posix: bool | None = None) -> list[str]:
    """Split --pytest-args without eating Windows path backslashes (issue #307)."""
    if posix is None:
        posix = os.name != "nt"
    if posix:
        return shlex.split(pytest_args, posix=True)

    # Parse Windows arguments with literal backslashes while also handling
    # embedded quotes such as --rootdir="C:\my repo\sub".
    tokens: list[str] = []
    current: list[str] = []
    quote: str | None = None
    in_token = False
    for ch in pytest_args:
        if quote is not None:
            if ch == quote:
                quote = None
            else:
                current.append(ch)
        elif ch in ("'", '"'):
            quote = ch
            in_token = True
        elif ch.isspace():
            if in_token:
                tokens.append("".join(current))
                current = []
                in_token = False
        else:
            current.append(ch)
            in_token = True
    if quote is not None:
        raise ValueError("No closing quotation")
    if in_token:
        tokens.append("".join(current))
    return tokens


@click.command(name="test")
@click.option(
    "--base",
    "base_ref",
    type=str,
    default="HEAD~1",
    help="Base Git revision to compare changes against (defaults to HEAD~1).",
)
@click.option(
    "--head",
    "head_ref",
    type=str,
    default="HEAD",
    help="Target Git revision (defaults to HEAD).",
)
@click.option(
    "--run",
    "execute_tests",
    is_flag=True,
    help="Execute the affected tests via pytest.",
)
@click.option(
    "-a",
    "--all",
    "all_tests",
    is_flag=True,
    help="Select and run all tests unconditionally.",
)
@click.option(
    "--explain",
    is_flag=True,
    help="Explain why each test file was selected.",
)
@click.option(
    "--pytest-args",
    type=str,
    default="",
    help="Additional command-line arguments to pass to pytest.",
)
@click.pass_obj
def test_cmd(
    ctx: ApplicationContext,
    base_ref: str,
    head_ref: str,
    execute_tests: bool,
    all_tests: bool,
    explain: bool,
    pytest_args: str,
) -> None:
    """Analyze changed files and determine or run impacted tests."""
    tests_dir = ctx.project_root / "tests"
    if not tests_dir.is_dir():
        console.print("[yellow]No tests/ directory found in project root.[/yellow]")
        return

    # Discover test files (support both test_*.py and *_test.py)
    discovered_test_files = TestImpactService.discover_test_files(tests_dir)
    all_test_paths = [p.relative_to(ctx.project_root).as_posix() for p in discovered_test_files]

    console.print("\n[bold cyan]Buttress Test Impact Analysis[/bold cyan]\n")
    console.print(f"Total test files discovered: [yellow]{len(all_test_paths)}[/yellow]")

    if all_tests:
        selected_tests = all_test_paths
        console.print("[dim]Running all tests unconditionally (--all specified).[/dim]")
    else:
        service = TestImpactService()
        config, _ = resolve_project_configuration(ctx)
        impact = service.compute_affected_tests(
            repo_dir=ctx.project_root,
            base_ref=base_ref,
            head_ref=head_ref,
            config=config,
            include_uncommitted=True,
        )
        console.print(f"Base ref: [dim]{base_ref}[/dim], Head ref: [dim]{head_ref}[/dim]")
        console.print(f"Impact reasoning: [yellow]{impact.reason}[/yellow]")

        if impact.affected_test_files:
            selected_tests = [p.relative_to(ctx.project_root).as_posix() for p in impact.affected_test_files]
        elif impact.is_full_run_required:
            selected_tests = all_test_paths
        else:
            selected_tests = []

        if explain and selected_tests:
            for t in selected_tests:
                console.print(f"  • [green]{t}[/green] (Impacted via dependency reachability)")

    if not selected_tests:
        console.print("\n[bold green]✓ Zero test files affected by current changes. Nothing to run.[/bold green]\n")
        return

    if execute_tests:
        console.print(f"\n[bold green]Executing {len(selected_tests)} test file(s) with pytest...[/bold green]\n")
        cmd = [sys.executable, "-m", "pytest"] + selected_tests
        if pytest_args:
            try:
                cmd.extend(_split_pytest_args(pytest_args))
            except ValueError as exc:
                err_console.print(f"[bold red]Invalid --pytest-args syntax:[/bold red] {exc}")
                sys.exit(2)
        result = subprocess.run(cmd, cwd=ctx.project_root)
        sys.exit(result.returncode)
    else:
        console.print(f"\n[yellow]Affected test files ({len(selected_tests)}):[/yellow]")
        for t in selected_tests[:10]:
            console.print(f"  {t}")
        if len(selected_tests) > 10:
            console.print(f"  ... and {len(selected_tests) - 10} more.")
        console.print("\n[dim]Run with [bold]--run[/bold] to execute these tests.[/dim]\n")
