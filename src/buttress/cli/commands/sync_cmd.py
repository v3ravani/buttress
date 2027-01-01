"""Dependency synchronization CLI command (`buttress sync`)."""

from __future__ import annotations

from typing import Optional

import click
from rich.console import Console
from rich.table import Table

from buttress.application.analysis_service import AnalysisService
from buttress.application.context import ApplicationContext
from buttress.application.sync_service import SyncService
from buttress.configuration.discovery import find_config_file
from buttress.configuration.precedence import resolve_project_configuration

console = Console()
err_console = Console(stderr=True)


@click.command(name="sync")
@click.option(
    "--add-missing",
    is_flag=True,
    help="Propose adding newly discovered dependency declarations.",
)
@click.option(
    "--remove-unused",
    is_flag=True,
    help="Propose removing stale or unused dependency declarations.",
)
@click.option(
    "-i",
    "--interactive",
    is_flag=True,
    help="Interactively review and approve each proposed dependency update.",
)
@click.option(
    "--workspace",
    type=str,
    default=None,
    help="Restrict synchronization to a named workspace.",
)
@click.option(
    "--dry-run",
    is_flag=True,
    default=False,
    help="Display proposed synchronization diff without modifying configuration.",
)
@click.option(
    "--apply",
    is_flag=True,
    help="Atomically apply proposed dependency updates to configuration file.",
)
@click.pass_obj
def sync_cmd(
    ctx: ApplicationContext,
    add_missing: bool,
    remove_unused: bool,
    interactive: bool,
    workspace: Optional[str],
    dry_run: bool,
    apply: bool,
) -> None:
    """Synchronize declared module dependencies with actual source code imports."""
    config_file = find_config_file(ctx.project_root, ctx.config_path)
    if not config_file:
        err_console.print(
            "[bold red]Error:[/bold red] No configuration file found to sync. Run 'buttress init' first."
        )
        raise click.exceptions.Exit(3)

    config, _ = resolve_project_configuration(ctx)
    analysis_service = AnalysisService()
    sync_service = SyncService()

    try:
        scan_result = analysis_service.scan_project(ctx, config, workspace=workspace)
    except ValueError as exc:
        err_console.print(f"[bold red]Workspace Error:[/bold red] {exc}")
        raise click.exceptions.Exit(2) from exc

    proposals = sync_service.compute_sync_proposals(
        scan_result.project,
        scan_result.graph,
        config,
        workspace=workspace,
    )

    console.print(f"\n[bold cyan]Buttress Dependency Synchronization ({config_file.name})[/bold cyan]\n")

    # Map existing dependencies by module path
    existing_by_path: dict[str, list[str]] = {
        m.path: list(m.depends_on) for m in config.modules
    }

    # Handle interactive synchronization
    if interactive:
        accepted_proposals: dict[str, list[str]] = {}
        accept_all = False

        for mod_path, proposed_deps in sorted(proposals.items()):
            curr_deps = existing_by_path.get(mod_path, [])
            additions = [d for d in proposed_deps if d not in curr_deps]
            removals = [d for d in curr_deps if d not in proposed_deps]

            if not additions and not removals:
                accepted_proposals[mod_path] = list(curr_deps)
                continue

            console.print(f"[bold yellow]Module:[/bold yellow] [bold]{mod_path}[/bold]")
            approved_deps = list(curr_deps)

            # Process additions
            if not remove_unused or add_missing:
                for add_dep in additions:
                    if accept_all:
                        approved_deps.append(add_dep)
                        continue
                    ans = click.prompt(
                        f"  [+] Add dependency '{add_dep}'?",
                        type=click.Choice(["y", "n", "a", "q"], case_sensitive=False),
                        default="y",
                    )
                    if ans.lower() == "q":
                        console.print("[yellow]Sync aborted by user.[/yellow]")
                        return
                    elif ans.lower() == "a":
                        accept_all = True
                        approved_deps.append(add_dep)
                    elif ans.lower() == "y":
                        approved_deps.append(add_dep)

            # Process removals
            if not add_missing or remove_unused:
                for rem_dep in removals:
                    if accept_all:
                        if rem_dep in approved_deps:
                            approved_deps.remove(rem_dep)
                        continue
                    ans = click.prompt(
                        f"  [-] Remove unused dependency '{rem_dep}'?",
                        type=click.Choice(["y", "n", "a", "q"], case_sensitive=False),
                        default="y",
                    )
                    if ans.lower() == "q":
                        console.print("[yellow]Sync aborted by user.[/yellow]")
                        return
                    elif ans.lower() == "a":
                        accept_all = True
                        if rem_dep in approved_deps:
                            approved_deps.remove(rem_dep)
                    elif ans.lower() == "y":
                        if rem_dep in approved_deps:
                            approved_deps.remove(rem_dep)

            accepted_proposals[mod_path] = sorted(list(set(approved_deps)))

        # Save accepted proposals (previewed only when --dry-run is set)
        _, changed = sync_service.apply_sync(
            config_file,
            accepted_proposals,
            dry_run=dry_run,
            project_root=ctx.project_root,
        )
        if changed and dry_run:
            console.print("\n[yellow]No configuration changes were applied (dry run).[/yellow]\n")
        elif changed:
            console.print(f"\n[bold green]✓ Successfully applied approved dependencies to {config_file.name}.[/bold green]\n")
        else:
            console.print("\n[dim]No changes were accepted.[/dim]\n")
        return

    # Apply --add-missing / --remove-unused filters consistently for non-interactive mode
    filtered_proposals: dict[str, list[str]] = {}
    do_add = not remove_unused or add_missing
    do_remove = not add_missing or remove_unused
    for mod_path, discovered_deps in sorted(proposals.items()):
        curr_deps = existing_by_path.get(mod_path, [])
        next_deps = set(curr_deps)
        if do_add:
            next_deps.update(d for d in discovered_deps if d not in next_deps)
        if do_remove:
            next_deps.intersection_update(discovered_deps)
        filtered_proposals[mod_path] = sorted(next_deps)

    # Non-interactive display
    table = Table(title="Observed Source Dependencies", header_style="bold cyan")
    table.add_column("Module Path", style="yellow")
    table.add_column("Discovered Dependencies (depends_on)")

    for mod_path, deps in sorted(filtered_proposals.items()):
        table.add_row(mod_path, ", ".join(deps) if deps else "[dim]<none>[/dim]")

    console.print(table)

    should_write = apply and not dry_run

    if should_write:
        _, changed = sync_service.apply_sync(
            config_file,
            filtered_proposals,
            dry_run=False,
            project_root=ctx.project_root,
        )
        if changed:
            console.print(f"\n[bold green]✓ Successfully updated {config_file.name} with synchronized dependencies.[/bold green]\n")
        else:
            console.print("\n[bold green]✓ Configuration is already perfectly synchronized with source code.[/bold green]\n")
    else:
        console.print("\n[yellow]No configuration changes were applied (dry run).[/yellow]")
        console.print("[dim]Run with [bold]--apply[/bold] or [bold]--interactive[/bold] to update configuration file.[/dim]\n")

