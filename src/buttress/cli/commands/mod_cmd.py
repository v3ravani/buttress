"""Module boundary management CLI command (`buttress mod`).

Enables inspecting, declaring, editing, and deleting module boundaries.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Optional

import click
from rich.console import Console
from rich.markup import escape
from rich.prompt import Confirm, Prompt
from rich.table import Table

from buttress.application.context import ApplicationContext
from buttress.configuration.discovery import find_config_file
from buttress.configuration.loader import load_config, load_raw_toml
from buttress.domain.exceptions import ConfigurationError

console = Console()
err_console = Console(stderr=True)


def _buttress_table(
    raw: dict[str, Any], config_file: Path, *, create: bool = False
) -> dict[str, Any]:
    """Return the Buttress table, rejecting malformed [tool] sections."""
    if config_file.name != "pyproject.toml":
        return raw
    tool_dict = raw.setdefault("tool", {}) if create else raw.get("tool", {})
    if not isinstance(tool_dict, dict):
        raise ConfigurationError(
            f"[tool] in '{config_file}' must be a TOML table.",
            resource=str(config_file),
            remediation="Define [tool] as a TOML table instead of a scalar or array.",
        )
    buttress_dict = (
        tool_dict.setdefault("buttress", {}) if create else tool_dict.get("buttress", {})
    )
    if not isinstance(buttress_dict, dict):
        raise ConfigurationError(
            f"[tool.buttress] in '{config_file}' must be a TOML table.",
            resource=str(config_file),
            remediation="Define [tool.buttress] as a TOML table instead of a scalar or array.",
        )
    return buttress_dict


@click.command(name="mod")
@click.argument("action_or_path", required=False, type=str)
@click.argument("extra_path", required=False, type=str)
@click.option(
    "-d",
    "--depends-on",
    "depends_on",
    multiple=True,
    type=str,
    help="Target module(s) this module is permitted to import.",
)
@click.option(
    "--cannot-depend-on",
    "cannot_depend_on",
    multiple=True,
    type=str,
    help="Target module(s) strictly prohibited from being imported.",
)
@click.option(
    "--utility/--no-utility",
    "is_utility",
    default=None,
    help="Flag module as a utility (can be imported by all, cannot import project modules).",
)
@click.option(
    "-p",
    "--public-interface",
    "public_interface",
    multiple=True,
    type=str,
    help="Exposed public symbols or submodules.",
)
@click.option(
    "--exclusive/--no-exclusive",
    "exclusive_interface",
    default=None,
    help="Enforce exclusive public interface (unlisted symbols are private).",
)
@click.option(
    "--domain",
    type=str,
    default=None,
    help="Assign module to an architectural domain.",
)
@click.option(
    "--delete",
    is_flag=True,
    help="Remove module boundary declaration from configuration.",
)
@click.option(
    "-l",
    "--list",
    "list_all",
    is_flag=True,
    help="List all configured module boundaries.",
)
@click.option(
    "-i",
    "--interactive",
    "interactive",
    is_flag=True,
    help="Interactively prompt for module boundary configuration.",
)
@click.pass_obj
def mod_cmd(
    ctx: ApplicationContext,
    action_or_path: Optional[str],
    extra_path: Optional[str],
    depends_on: tuple[str, ...],
    cannot_depend_on: tuple[str, ...],
    is_utility: Optional[bool],
    public_interface: tuple[str, ...],
    exclusive_interface: Optional[bool],
    domain: Optional[str],
    delete: bool,
    list_all: bool,
    interactive: bool,
) -> None:
    """Inspect, declare, modify, or delete explicit module boundaries."""
    # Normalize action / path keywords before touching configuration files on disk
    is_list_action = list_all or (action_or_path in ("list", "ls"))
    is_delete_action = delete or (action_or_path in ("delete", "remove", "rm"))

    target_module: Optional[str] = None
    if action_or_path in ("delete", "remove", "rm", "declare", "add"):
        target_module = extra_path
    elif action_or_path not in ("list", "ls"):
        target_module = action_or_path

    config_file = find_config_file(ctx.project_root, ctx.config_path)

    # 1. Handle read-only list without creating buttress.toml on disk
    if is_list_action or (not target_module and not interactive and not is_delete_action):
        if not config_file:
            console.print("[yellow]No module boundaries declared yet.[/yellow]")
            console.print("[dim]Use 'buttress mod <path>' to declare a new boundary.[/dim]")
            return

        config = load_config(
            config_file,
            profile=ctx.profile,
            project_root=ctx.project_root,
            allow_plugins=ctx.allow_plugins,
        )
        table = Table(title=f"Declared Module Boundaries ({config_file.name})", header_style="bold cyan")
        table.add_column("Module Path", style="yellow")
        table.add_column("Depends On (Allowed)", style="green")
        table.add_column("Cannot Depend On (Forbidden)", style="red")
        table.add_column("Public Interface", style="cyan")
        table.add_column("Utility?", style="magenta")
        table.add_column("Domain", style="blue")

        if not config.modules:
            console.print("[yellow]No module boundaries declared yet.[/yellow]")
            console.print("[dim]Use 'buttress mod <path>' to declare a new boundary.[/dim]")
            return

        for m in config.modules:
            table.add_row(
                m.path,
                ", ".join(m.depends_on) if m.depends_on else "[dim]<none>[/dim]",
                ", ".join(m.cannot_depend_on) if m.cannot_depend_on else "[dim]<none>[/dim]",
                ", ".join(m.public_interface) if m.public_interface else "[dim]All public[/dim]",
                "Yes" if m.is_utility else "No",
                m.domain or "[dim]<none>[/dim]",
            )
        console.print(table)
        return

    # 2. Handle delete without creating an empty config if none exists
    if is_delete_action:
        if not target_module:
            err_console.print("[bold red]Error:[/bold red] Module path required for delete.")
            sys.exit(2)
        if not config_file:
            console.print(f"[yellow]Module boundary '{target_module}' was not found in configuration.[/yellow]")
            return
        is_pyproject = config_file.name == "pyproject.toml"
        found = [False]

        def _modify_delete(raw: dict[str, Any]) -> None:
            if is_pyproject:
                tool_dict = raw.get("tool")
                if tool_dict is None:
                    return
                if not isinstance(tool_dict, dict):
                    raise ConfigurationError(
                        f"[tool] in '{config_file}' must be a TOML table.",
                        resource=str(config_file),
                    )
                if "buttress" not in tool_dict:
                    return
                t_dict = tool_dict["buttress"]
                if not isinstance(t_dict, dict):
                    raise ConfigurationError(
                        f"[tool.buttress] in '{config_file}' must be a TOML table.",
                        resource=str(config_file),
                        remediation="Define [tool.buttress] as a TOML table instead of a scalar or array.",
                    )
            else:
                t_dict = raw

            curr_mods = t_dict.get("modules", [])
            if not isinstance(curr_mods, list):
                raise ConfigurationError(
                    f"'modules' in '{config_file}' must be a TOML array.",
                    resource=str(config_file),
                )
            initial_len = len(curr_mods)
            new_mods = []
            for m in curr_mods:
                if not isinstance(m, dict):
                    raise ConfigurationError(
                        f"Entries in 'modules' in '{config_file}' must be TOML tables.",
                        resource=str(config_file),
                    )
                if m.get("path") != target_module:
                    new_mods.append(m)
            if len(new_mods) < initial_len:
                found[0] = True
                t_dict["modules"] = new_mods

        from buttress.utils.atomic_write import update_toml_transaction
        update_toml_transaction(config_file, _modify_delete, skip_if_unchanged=True)
        if not found[0]:
            console.print(f"[yellow]Module boundary '{target_module}' was not found in configuration.[/yellow]")
            return
        console.print(f"[bold green]✓ Successfully removed module boundary '{target_module}'.[/bold green]")
        return

    # 3. Handle interactive mode or flags
    target_path = target_module
    if not target_path and interactive:
        target_path = Prompt.ask("Enter module path (e.g. app.billing)")

    if not target_path:
        err_console.print("[bold red]Error:[/bold red] Module path is required.")
        sys.exit(2)

    if config_file and config_file.is_file():
        raw_data = load_raw_toml(config_file)
        target_dict = _buttress_table(raw_data, config_file)
        raw_modules = target_dict.get("modules", [])
        existing_modules: list[dict[str, Any]] = (
            [m for m in raw_modules if isinstance(m, dict)] if isinstance(raw_modules, list) else []
        )
    else:
        existing_modules = []

    # Find existing entry
    existing_entry = next((m for m in existing_modules if m.get("path") == target_path), None)

    click_ctx = click.get_current_context(silent=True)

    def _is_cli_provided(param_name: str) -> bool:
        return bool(
            click_ctx is not None
            and click_ctx.get_parameter_source(param_name) == click.core.ParameterSource.COMMANDLINE
        )

    has_depends = interactive or _is_cli_provided("depends_on") or bool(depends_on)
    has_cannot = interactive or _is_cli_provided("cannot_depend_on") or bool(cannot_depend_on)
    has_public = interactive or _is_cli_provided("public_interface") or bool(public_interface)
    has_domain = interactive or _is_cli_provided("domain") or domain is not None

    mod_depends = list(depends_on)
    mod_cannot = list(cannot_depend_on)
    mod_utility = is_utility
    mod_public = list(public_interface) if public_interface else None
    mod_exclusive = exclusive_interface
    mod_domain = domain

    if interactive:
        console.print(f"\n[bold cyan]Configuring module boundary: {target_path}[/bold cyan]\n")
        curr_deps = ", ".join(existing_entry.get("depends_on", [])) if existing_entry else ""
        deps_in = Prompt.ask("Allowed dependencies (comma-separated)", default=curr_deps)
        mod_depends = [d.strip() for d in deps_in.split(",") if d.strip()]

        curr_cannot = ", ".join(existing_entry.get("cannot_depend_on", [])) if existing_entry else ""
        cannot_in = Prompt.ask("Forbidden dependencies (comma-separated)", default=curr_cannot)
        mod_cannot = [d.strip() for d in cannot_in.split(",") if d.strip()]

        curr_util = existing_entry.get("is_utility", False) if existing_entry else False
        mod_utility = Confirm.ask("Is this a utility module?", default=curr_util)

        curr_pub = ", ".join(existing_entry.get("public_interface", [])) if existing_entry and existing_entry.get("public_interface") else ""
        pub_in = Prompt.ask("Exposed public symbols (comma-separated, leave blank for all)", default=curr_pub)
        mod_public = [s.strip() for s in pub_in.split(",") if s.strip()] if pub_in else None

        if mod_public:
            curr_excl = existing_entry.get("exclusive_interface", True) if existing_entry else True
            mod_exclusive = Confirm.ask("Enforce exclusive public interface?", default=curr_excl)

        curr_dom = existing_entry.get("domain", "") if existing_entry else ""
        dom_in = Prompt.ask("Architectural domain (optional)", default=curr_dom)
        mod_domain = dom_in.strip() if dom_in.strip() else None

    # Build entry dictionary, preserving unpassed fields from existing configuration
    new_entry: dict[str, Any] = dict(existing_entry) if existing_entry else {}
    new_entry["path"] = target_path

    if has_depends:
        if mod_depends:
            new_entry["depends_on"] = sorted(mod_depends)
        else:
            new_entry.pop("depends_on", None)
    if has_cannot:
        if mod_cannot:
            new_entry["cannot_depend_on"] = sorted(mod_cannot)
        else:
            new_entry.pop("cannot_depend_on", None)
    if mod_utility is not None:
        if mod_utility:
            new_entry["is_utility"] = True
        else:
            new_entry.pop("is_utility", None)
    if has_public:
        if mod_public:
            new_entry["public_interface"] = sorted(mod_public)
        else:
            new_entry.pop("public_interface", None)
    if mod_exclusive is not None:
        new_entry["exclusive_interface"] = mod_exclusive
    if has_domain:
        if mod_domain and mod_domain.strip():
            new_entry["domain"] = mod_domain.strip()
        else:
            new_entry.pop("domain", None)

    # Check for direct conflicts against effective merged dependencies
    conflict = set(new_entry.get("depends_on", [])).intersection(set(new_entry.get("cannot_depend_on", [])))
    if conflict:
        err_console.print(
            f"[bold red]Configuration Conflict:[/bold red] Dependencies {escape(str(sorted(conflict)))} cannot be in both 'depends_on' and 'cannot_depend_on'."
        )
        sys.exit(3)

    if not config_file:
        config_file = ctx.project_root / "buttress.toml"
        config_file.write_text("", encoding="utf-8")

    def _modify_add(raw: dict[str, Any]) -> None:
        t_dict = _buttress_table(raw, config_file, create=True)
        curr_mods = t_dict.get("modules", [])
        if not isinstance(curr_mods, list):
            raise ConfigurationError(
                f"'modules' in '{config_file}' must be a TOML array.",
                resource=str(config_file),
            )
        filtered_modules = [
            m for m in curr_mods if not (isinstance(m, dict) and m.get("path") == target_path)
        ]
        filtered_modules.append(new_entry)
        t_dict["modules"] = filtered_modules

    from buttress.utils.atomic_write import update_toml_transaction
    update_toml_transaction(config_file, _modify_add)
    console.print(f"[bold green]✓ Successfully configured module boundary '{target_path}' in {config_file.name}.[/bold green]\n")

