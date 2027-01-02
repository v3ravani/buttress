"""Interactive and terminal configuration editor CLI command (`buttress configure`)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import click
from pydantic import ValidationError
from rich.console import Console
from rich.markup import escape
from rich.prompt import Confirm, Prompt
from rich.table import Table

from buttress.application.context import ApplicationContext
from buttress.configuration.discovery import (
    find_config_file,
)
from buttress.configuration.loader import load_config, load_raw_toml
from buttress.configuration.models import LayersContractConfig, ModuleConfig
from buttress.domain.exceptions import ConfigurationError
from buttress.domain.finding import Severity
from buttress.utils.atomic_write import update_toml_transaction

console = Console()
err_console = Console(stderr=True)


@click.command(name="configure")
@click.option(
    "--section",
    type=click.Choice(
        ["modules", "contracts", "layers", "interfaces", "forbidden", "policies", "dimensions"],
        case_sensitive=False,
    ),
    default="modules",
    help="Target configuration section to inspect or configure.",
)
@click.option(
    "--non-interactive",
    is_flag=True,
    help="Display configuration overview without interactive prompts.",
)
@click.pass_obj
def configure_cmd(
    ctx: ApplicationContext,
    section: str,
    non_interactive: bool,
) -> None:
    """Interactively inspect and configure project module boundaries and contracts."""
    config_file = find_config_file(ctx.project_root, ctx.config_path)
    if not config_file:
        err_console.print(
            "[bold red]Error:[/bold red] No Buttress configuration file found. Run 'buttress init' first."
        )
        raise click.exceptions.Exit(3)

    config = load_config(
        config_file,
        profile=ctx.profile,
        project_root=ctx.project_root,
        allow_plugins=ctx.allow_plugins,
    )

    console.print(f"\n[bold cyan]Buttress Configuration Editor ({config_file.name})[/bold cyan]\n")
    console.print(f"Target Section: [bold magenta]{section.upper()}[/bold magenta]\n")

    section = section.lower()

    if section in ("modules", "policies"):
        table = Table(title="Configured Modules and Policies", header_style="bold cyan")
        table.add_column("Module Path", style="yellow")
        table.add_column("Allowed Dependencies (depends_on)")
        table.add_column("Forbidden Dependencies (cannot_depend_on)")
        table.add_column("Domain", style="blue")
        table.add_column("Utility?", style="magenta")
        table.add_column("Public Interface?", style="green")

        if not config.modules:
            console.print("[yellow]No module boundaries or policies configured.[/yellow]")
        else:
            for mod in config.modules:
                table.add_row(
                    mod.path,
                    ", ".join(mod.depends_on) if mod.depends_on else "[dim]<none>[/dim]",
                    ", ".join(mod.cannot_depend_on) if mod.cannot_depend_on else "[dim]<none>[/dim]",
                    mod.domain or "[dim]<none>[/dim]",
                    "Yes" if mod.is_utility else "No",
                    ", ".join(mod.public_interface) if mod.public_interface else "[dim]All[/dim]",
                )
            console.print(table)

    elif section == "contracts":
        table = Table(title="Configured Architectural Contracts", header_style="bold cyan")
        table.add_column("ID / Name", style="yellow")
        table.add_column("Contract Type", style="magenta")
        table.add_column("Severity", style="red")
        table.add_column("Details", style="cyan")

        if not config.contracts:
            console.print("[yellow]No architectural contracts configured.[/yellow]")
        else:
            for c in config.contracts:
                c_type = c.get("type", "unknown")
                details = ""
                if c_type == "layers":
                    if "dimensions" in c:
                        details = f"{len(c['dimensions'])} orthogonal dimensions"
                    else:
                        details = f"{len(c.get('layers', []))} layers"
                elif c_type == "forbidden":
                    details = f"{len(c.get('source_modules', []))} sources -> {len(c.get('forbidden_modules', []))} forbidden"
                elif c_type == "protected":
                    details = f"{len(c.get('packages', []))} packages"
                elif c_type == "independence":
                    details = f"{len(c.get('modules', []))} independent modules"
                elif c_type == "acyclic_siblings":
                    details = f"parent={c.get('parent_package', '<root>')}, recursive={c.get('recursive', True)}"

                table.add_row(
                    c.get("name", c.get("id", "unnamed")),
                    c_type,
                    str(c.get("severity", "error")).upper(),
                    details or "[dim]<none>[/dim]",
                )
            console.print(table)

    elif section == "layers":
        layer_contracts = [c for c in config.contracts if c.get("type") == "layers"]
        if not layer_contracts:
            console.print("[yellow]No layered architecture contracts configured.[/yellow]")
        else:
            for c in layer_contracts:
                c_name = c.get("name", "unnamed")
                table = Table(title=f"Layer Hierarchy: '{c_name}'", header_style="bold cyan")
                table.add_column("Dimension", style="blue")
                table.add_column("Index", style="dim", justify="right")
                table.add_column("Layer Module / Submodules", style="yellow")
                table.add_column("Containers", style="cyan")
                table.add_column("Closed?", style="magenta")
                table.add_column("Optional?", style="green")

                if "dimensions" in c and c["dimensions"]:
                    dims = c["dimensions"]
                    dim_entries = (
                        list(dims.items())
                        if isinstance(dims, dict)
                        else [(d.get("name", f"dim_{i}"), d) for i, d in enumerate(dims)]
                    )
                    for dim_name, dim_data in dim_entries:
                        dim_layers = dim_data.get("layers", []) if isinstance(dim_data, dict) else dim_data
                        dim_containers = ", ".join(dim_data.get("containers", [])) if isinstance(dim_data, dict) and dim_data.get("containers") else "[dim]<root>[/dim]"
                        dim_closed = "Yes" if isinstance(dim_data, dict) and dim_data.get("closed") else "No"
                        dim_optional = set(dim_data.get("optional_layers", [])) if isinstance(dim_data, dict) else set()
                        for idx, layer_item in enumerate(dim_layers):
                            l_name = ", ".join(layer_item) if isinstance(layer_item, list) else str(layer_item)
                            is_opt = "Yes" if _layer_is_optional(layer_item, dim_optional) else "No"
                            table.add_row(dim_name, str(idx), l_name, dim_containers, dim_closed, is_opt)
                else:
                    layers_list = c.get("layers", [])
                    containers = ", ".join(c.get("containers", [])) or "[dim]<root>[/dim]"
                    closed = "Yes" if c.get("closed") else "No"
                    opt_set = set(c.get("optional_layers", []))
                    for idx, layer_item in enumerate(layers_list):
                        l_name = ", ".join(layer_item) if isinstance(layer_item, list) else str(layer_item)
                        is_opt = "Yes" if _layer_is_optional(layer_item, opt_set) else "No"
                        table.add_row("1D (default)", str(idx), l_name, containers, closed, is_opt)

                console.print(table)
                console.print()

    elif section == "interfaces":
        table = Table(title="Configured Public Module Interfaces", header_style="bold cyan")
        table.add_column("Module Path", style="yellow")
        table.add_column("Public Interface Symbols", style="green")
        table.add_column("Exclusive (Strict)?", style="magenta")
        table.add_column("Utility?", style="cyan")
        table.add_column("Domain", style="blue")
        table.add_column("Deprecated Dependencies", style="red")

        modules_with_interfaces = [
            m for m in config.modules
            if m.public_interface is not None or m.exclusive_interface or m.is_utility or m.domain or m.deprecated_dependencies
        ]

        if not modules_with_interfaces:
            console.print("[yellow]No explicit public module interfaces configured.[/yellow]")
            console.print("[dim]Use 'buttress mod <path>' or edit buttress.toml to configure public interfaces.[/dim]")
        else:
            for mod in modules_with_interfaces:
                pub = ", ".join(mod.public_interface) if mod.public_interface else "[dim]All public symbols[/dim]"
                excl = "Yes" if mod.exclusive_interface else "No"
                util = "Yes" if mod.is_utility else "No"
                dom = mod.domain or "[dim]<none>[/dim]"
                deprec = f"{len(mod.deprecated_dependencies)} target(s)" if mod.deprecated_dependencies else "[dim]<none>[/dim]"
                table.add_row(mod.path, pub, excl, util, dom, deprec)
            console.print(table)

    elif section == "forbidden":
        table = Table(title="Forbidden Dependency Rules", header_style="bold cyan")
        table.add_column("Contract Name", style="yellow")
        table.add_column("Source Modules", style="cyan")
        table.add_column("Forbidden Target Modules", style="red")
        table.add_column("Allow Indirect?", style="magenta")
        table.add_column("As Packages?", style="blue")
        table.add_column("Severity", style="red")

        forbidden_contracts = [c for c in config.contracts if c.get("type") == "forbidden"]
        if not forbidden_contracts:
            console.print("[yellow]No forbidden dependency contracts configured.[/yellow]")
        else:
            for c in forbidden_contracts:
                table.add_row(
                    c.get("name", "unnamed"),
                    ", ".join(c.get("source_modules", [])),
                    ", ".join(c.get("forbidden_modules", [])),
                    "Yes" if c.get("allow_indirect") else "No",
                    "Yes" if c.get("as_packages", True) else "No",
                    str(c.get("severity", "error")).upper(),
                )
            console.print(table)

    elif section == "dimensions":
        layer_contracts = [c for c in config.contracts if c.get("type") == "layers" and "dimensions" in c]
        if not layer_contracts:
            console.print("[yellow]No multi-dimensional layer contracts configured.[/yellow]")
        else:
            table = Table(title="Orthogonal Architectural Dimensions", header_style="bold cyan")
            table.add_column("Contract Name", style="yellow")
            table.add_column("Dimension", style="blue")
            table.add_column("Layers (Top -> Bottom)", style="green")
            table.add_column("Containers", style="cyan")
            table.add_column("Closed?", style="magenta")
            table.add_column("Exhaustive?", style="red")

            for c in layer_contracts:
                dims = c["dimensions"]
                dim_entries = (
                    list(dims.items())
                    if isinstance(dims, dict)
                    else [(d.get("name", f"dim_{i}"), d) for i, d in enumerate(dims)]
                )
                for dim_name, dim_data in dim_entries:
                    raw_layers = dim_data.get("layers", []) if isinstance(dim_data, dict) else dim_data
                    layers_str = " -> ".join(
                        ", ".join(layer_item) if isinstance(layer_item, list) else str(layer_item)
                        for layer_item in raw_layers
                    )
                    containers_str = ", ".join(dim_data.get("containers", [])) if isinstance(dim_data, dict) and dim_data.get("containers") else "[dim]<root>[/dim]"
                    closed_str = "Yes" if isinstance(dim_data, dict) and dim_data.get("closed") else "No"
                    exh_str = "Yes" if isinstance(dim_data, dict) and dim_data.get("exhaustive") else "No"
                    table.add_row(
                        c.get("name", "unnamed"),
                        dim_name,
                        layers_str,
                        containers_str,
                        closed_str,
                        exh_str,
                    )
            console.print(table)

    if non_interactive:
        console.print("\n[dim]Run without --non-interactive in a terminal for interactive editing.[/dim]\n")
        return

    if not _is_interactive_tty():
        console.print("\n[green]Use 'buttress sync' to automatically align declared dependencies with code imports.[/green]\n")
        return

    _run_interactive_configure(config_file, section)


def _is_interactive_tty() -> bool:
    """Return True when standard input is attached to an interactive terminal."""
    return bool(sys.stdin.isatty())


def _extract_target_section(
    raw: dict[str, Any],
    config_file: Path,
    *,
    create: bool = False,
) -> dict[str, Any]:
    """Return the Buttress configuration table from raw TOML data."""
    if config_file.name != "pyproject.toml":
        return raw

    tool_section = raw.setdefault("tool", {}) if create else raw.get("tool", {})
    if not isinstance(tool_section, dict):
        raise ConfigurationError(
            f"[tool] in '{config_file}' must be a TOML table.",
            resource=str(config_file),
        )

    buttress_section = tool_section.setdefault("buttress", {}) if create else tool_section.get("buttress", {})
    if not isinstance(buttress_section, dict):
        raise ConfigurationError(
            f"[tool.buttress] in '{config_file}' must be a TOML table.",
            resource=str(config_file),
        )
    return buttress_section


def _load_target_section(config_file: Path) -> dict[str, Any]:
    """Load the Buttress configuration table from disk."""
    raw = load_raw_toml(config_file)
    return _extract_target_section(raw, config_file, create=False)


def _extract_list_field(target: dict[str, Any], key: str, config_file: Path) -> list[Any]:
    """Return a TOML array field from target, failing loudly on non-list values."""
    value = target.get(key)
    if value is None:
        return []
    if not isinstance(value, list):
        raise ConfigurationError(
            f"'{key}' in '{config_file}' must be a TOML array.",
            resource=str(config_file),
            remediation=f"Define '{key}' as a list of tables instead of a scalar or table.",
        )
    return value


def _layer_is_optional(layer_item: Any, optional_layers: set[Any]) -> bool:
    """Return True when a layer or any sibling in its group is optional."""
    if isinstance(layer_item, list):
        return any(str(name) in optional_layers for name in layer_item)
    return str(layer_item) in optional_layers


def _extract_contracts(target: dict[str, Any], config_file: Path) -> list[dict[str, Any]]:
    """Return contracts from list or grouped [contracts.*] TOML declarations."""
    value = target.get("contracts")
    if value is None:
        return []
    if isinstance(value, list):
        contracts: list[dict[str, Any]] = []
        for entry in value:
            if not isinstance(entry, dict):
                raise ConfigurationError(
                    f"'contracts' in '{config_file}' must contain TOML tables.",
                    resource=str(config_file),
                )
            contracts.append(dict(entry))
        return contracts
    if isinstance(value, dict):
        grouped: list[dict[str, Any]] = []
        for contract_type, entries in value.items():
            if isinstance(entries, dict):
                item = dict(entries)
                item.setdefault("type", contract_type)
                grouped.append(item)
            elif isinstance(entries, list):
                for entry in entries:
                    if not isinstance(entry, dict):
                        raise ConfigurationError(
                            f"'contracts.{contract_type}' in '{config_file}' "
                            "must contain TOML tables.",
                            resource=str(config_file),
                        )
                    item = dict(entry)
                    item.setdefault("type", contract_type)
                    grouped.append(item)
            else:
                raise ConfigurationError(
                    f"'contracts.{contract_type}' in '{config_file}' must be a TOML table "
                    "or array of tables.",
                    resource=str(config_file),
                )
        return grouped
    raise ConfigurationError(
        f"'contracts' in '{config_file}' must be a TOML array or grouped tables.",
        resource=str(config_file),
        remediation="Define contracts as [[contracts]] or grouped [contracts.<type>] tables.",
    )


def _store_layer_contract(
    target: dict[str, Any], merged: dict[str, Any], config_file: Path
) -> None:
    """Store a layer contract preserving list or grouped contracts structure."""
    value = target.get("contracts")
    contract_name = merged.get("name")
    if isinstance(value, dict):
        # Grouped [contracts.*] form: update in place where the contract
        # already lives, otherwise add it under the layers group.
        for entries in value.values():
            if isinstance(entries, dict) and entries.get("name") == contract_name:
                entries.clear()
                entries.update(merged)
                return
            if isinstance(entries, list):
                for index, entry in enumerate(entries):
                    if isinstance(entry, dict) and entry.get("name") == contract_name:
                        entries[index] = merged
                        return
        layers_group = value.get("layers")
        if layers_group is None:
            value["layers"] = [merged]
        elif isinstance(layers_group, dict):
            value["layers"] = [layers_group, merged]
        elif isinstance(layers_group, list):
            layers_group.append(merged)
        else:
            raise ConfigurationError(
                f"'contracts.layers' in '{config_file}' must be a TOML table "
                "or array of tables.",
                resource=str(config_file),
            )
        return
    current_items = _extract_list_field(target, "contracts", config_file)
    contracts: list[Any] = [
        c for c in current_items if not (isinstance(c, dict) and c.get("name") == contract_name)
    ]
    contracts.append(merged)
    target["contracts"] = contracts


def _parse_csv(raw_value: str) -> list[str]:
    """Parse a comma-separated string into stripped non-empty items."""
    return [item.strip() for item in raw_value.split(",") if item.strip()]


def _format_layers_csv(layers: list[Any]) -> str:
    """Format 1D layers (including sibling lists) as a prompt default string."""
    parts: list[str] = []
    for item in layers:
        if isinstance(item, list):
            parts.append(" | ".join(str(sub) for sub in item))
        else:
            parts.append(str(item))
    return ", ".join(parts)


def _parse_layers_csv(raw_value: str) -> list[str | list[str]]:
    """Parse comma-separated layers, preserving sibling groups written as 'a | b'."""
    parsed: list[str | list[str]] = []
    for chunk in raw_value.split(","):
        entry = chunk.strip()
        if not entry:
            continue
        if "|" in entry:
            raw_siblings = [s.strip() for s in entry.split("|")]
            if any(not s for s in raw_siblings):
                raise ValueError(f"Empty module name in sibling layer group '{entry}'.")
            parsed.append(raw_siblings if len(raw_siblings) > 1 else raw_siblings[0])
        else:
            parsed.append(entry)
    return parsed


def _flatten_layer_names(layers: list[str | list[str]]) -> list[str]:
    """Flatten single and sibling layer entries for duplicate checking."""
    names: list[str] = []
    for item in layers:
        if isinstance(item, list):
            names.extend(item)
        else:
            names.append(item)
    return names


def _check_layers_contract_editable(existing: dict[str, Any] | None, contract_name: str, config_file: Path) -> None:
    """Ensure an existing contract can be safely edited by the 1D layers editor."""
    if existing is not None and existing.get("type") != "layers":
        err_console.print(
            f"[bold red]Error:[/bold red] Contract '{escape(contract_name)}' already exists "
            f"with type '{escape(str(existing.get('type')))}', not 'layers'."
        )
        raise click.exceptions.Exit(1)

    if existing is not None and "dimensions" in existing and not existing.get("layers"):
        err_console.print(
            f"[bold red]Error:[/bold red] Contract '{escape(contract_name)}' is a multi-dimensional layer contract. "
            f"Edit [contracts.dimensions] in {escape(config_file.name)} directly."
        )
        raise click.exceptions.Exit(1)


def _run_interactive_configure(config_file: Path, section: str = "modules") -> None:
    """Dispatch interactive configuration editing for the selected section."""
    normalized = section.lower()

    if normalized in ("modules", "policies"):
        _configure_modules_interactive(config_file)
    elif normalized == "layers":
        _configure_layers_interactive(config_file)
    elif normalized == "interfaces":
        _configure_interfaces_interactive(config_file)
    elif normalized == "contracts":
        console.print(
            "[yellow]The 'contracts' overview is display-only in 'buttress configure'.[/yellow]\n"
            "[dim]Use 'buttress configure --section layers' to edit layer contracts, "
            "'buttress contracts list' / 'buttress contracts audit' to inspect contracts, "
            f"or edit {config_file.name} directly.[/dim]\n"
        )
    elif normalized == "forbidden":
        console.print(
            "[yellow]The 'forbidden' section is display-only in 'buttress configure'.[/yellow]\n"
            f"[dim]Edit [[contracts]] with type = \"forbidden\" in {config_file.name}, "
            "or use 'buttress mod <path> --cannot-depend-on <target>' for module-level rules.[/dim]\n"
        )
    elif normalized == "dimensions":
        console.print(
            "[yellow]The 'dimensions' section is display-only in 'buttress configure'.[/yellow]\n"
            f"[dim]Edit [contracts.dimensions] in {config_file.name} directly.[/dim]\n"
        )


def _configure_modules_interactive(config_file: Path) -> None:
    """Interactive prompt workflow for adding or updating module policies."""
    if not Confirm.ask("\nWould you like to add or update a module boundary policy?", default=False):
        console.print("\n[green]Use 'buttress sync' to automatically align declared dependencies with code imports.[/green]\n")
        return

    mod_path = Prompt.ask("Module path (e.g. myapp.services)").strip()
    if not mod_path:
        console.print("[yellow]Aborted: empty module path.[/yellow]")
        return

    target_data = _load_target_section(config_file)
    existing_modules = [m for m in _extract_list_field(target_data, "modules", config_file) if isinstance(m, dict)]
    existing = next((m for m in existing_modules if m.get("path") == mod_path), None)

    curr_depends = ", ".join(str(x) for x in existing.get("depends_on", [])) if existing else ""
    curr_cannot = ", ".join(str(x) for x in existing.get("cannot_depend_on", [])) if existing else ""

    raw_depends = Prompt.ask("Allowed depends_on (comma-separated, leave blank for none)", default=curr_depends)
    depends_on = _parse_csv(raw_depends)
    raw_forbidden = Prompt.ask("Forbidden cannot_depend_on (comma-separated, leave blank for none)", default=curr_cannot)
    cannot_depend = _parse_csv(raw_forbidden)

    conflict = set(depends_on).intersection(set(cannot_depend))
    if conflict:
        err_console.print(
            f"[bold red]Configuration Conflict:[/bold red] Dependencies {escape(str(sorted(conflict)))} "
            "cannot be in both 'depends_on' and 'cannot_depend_on'."
        )
        raise click.exceptions.Exit(1)

    preview: dict[str, Any] = dict(existing) if existing else {}
    preview["path"] = mod_path
    preview["depends_on"] = depends_on
    preview["cannot_depend_on"] = cannot_depend
    try:
        ModuleConfig.model_validate(preview)
    except ValidationError as exc:
        err_console.print(f"[bold red]Validation Error:[/bold red] {escape(str(exc))}")
        raise click.exceptions.Exit(1) from exc

    def _apply(raw: dict[str, Any]) -> None:
        target = _extract_target_section(raw, config_file, create=True)
        current_items = _extract_list_field(target, "modules", config_file)
        current_existing = next(
            (m for m in current_items if isinstance(m, dict) and m.get("path") == mod_path),
            None,
        )
        merged: dict[str, Any] = dict(current_existing) if current_existing else {}
        merged["path"] = mod_path
        merged["depends_on"] = depends_on
        merged["cannot_depend_on"] = cannot_depend
        ModuleConfig.model_validate(merged)
        mods: list[Any] = [
            m for m in current_items if not (isinstance(m, dict) and m.get("path") == mod_path)
        ]
        mods.append(merged)
        target["modules"] = mods

    update_toml_transaction(config_file, _apply)
    console.print(
        f"[bold green]✓ Saved module policy '{escape(mod_path)}' to {escape(config_file.name)}.[/bold green]\n"
    )


def _configure_layers_interactive(config_file: Path) -> None:
    """Interactive prompt workflow for adding or updating a 1D layer contract."""
    if not Confirm.ask("\nWould you like to add or update a layer contract?", default=False):
        console.print(f"\n[dim]Edit [[contracts]] in {config_file.name} directly for advanced layer options.[/dim]\n")
        return

    contract_name = Prompt.ask("Layer contract name (e.g. architecture_layers)").strip()
    if not contract_name:
        console.print("[yellow]Aborted: empty contract name.[/yellow]")
        return

    target_data = _load_target_section(config_file)
    existing_contracts = _extract_contracts(target_data, config_file)
    existing = next((c for c in existing_contracts if c.get("name") == contract_name), None)
    _check_layers_contract_editable(existing, contract_name, config_file)

    curr_layers = _format_layers_csv(existing.get("layers", [])) if existing else ""
    curr_containers = ", ".join(str(x) for x in existing.get("containers", [])) if existing else ""
    curr_closed = bool(existing.get("closed", False)) if existing else False
    curr_severity = str(existing.get("severity", Severity.ERROR.value)).lower() if existing else Severity.ERROR.value
    severity_choices = [s.value for s in Severity]
    if curr_severity not in severity_choices:
        curr_severity = Severity.ERROR.value

    raw_layers = Prompt.ask(
        "Layers from top to bottom (comma-separated, use 'a | b' for siblings, at least 2)",
        default=curr_layers,
    )
    try:
        layers_list = _parse_layers_csv(raw_layers)
    except ValueError as exc:
        err_console.print(f"[bold red]Error:[/bold red] {escape(str(exc))}")
        raise click.exceptions.Exit(1) from exc
    if len(layers_list) < 2:
        err_console.print("[bold red]Error:[/bold red] A layer contract must define at least 2 layers.")
        raise click.exceptions.Exit(1)
    flat_names = _flatten_layer_names(layers_list)
    if len(flat_names) != len(set(flat_names)):
        err_console.print(
            f"[bold red]Error:[/bold red] Duplicate layer names are not allowed: {escape(str(flat_names))}"
        )
        raise click.exceptions.Exit(1)

    raw_containers = Prompt.ask("Containers (comma-separated, leave blank for project root)", default=curr_containers)
    containers = _parse_csv(raw_containers)
    closed = Confirm.ask("Enforce closed layers (only adjacent lower layer imports allowed)?", default=curr_closed)
    severity = Prompt.ask("Severity", choices=severity_choices, default=curr_severity)

    preview: dict[str, Any] = dict(existing) if existing else {}
    preview["name"] = contract_name
    preview["type"] = "layers"
    preview["layers"] = layers_list
    if containers:
        preview["containers"] = containers
    else:
        preview.pop("containers", None)
    preview["closed"] = closed
    preview["severity"] = severity

    try:
        LayersContractConfig.model_validate(preview)
    except ValidationError as exc:
        err_console.print(f"[bold red]Validation Error:[/bold red] {escape(str(exc))}")
        raise click.exceptions.Exit(1) from exc

    def _apply(raw: dict[str, Any]) -> None:
        target = _extract_target_section(raw, config_file, create=True)
        current_existing = next(
            (c for c in _extract_contracts(target, config_file) if c.get("name") == contract_name),
            None,
        )
        _check_layers_contract_editable(current_existing, contract_name, config_file)
        merged: dict[str, Any] = dict(current_existing) if current_existing else {}
        merged["name"] = contract_name
        merged["type"] = "layers"
        merged["layers"] = layers_list
        if containers:
            merged["containers"] = containers
        else:
            merged.pop("containers", None)
        merged["closed"] = closed
        merged["severity"] = severity
        LayersContractConfig.model_validate(merged)
        _store_layer_contract(target, merged, config_file)

    update_toml_transaction(config_file, _apply)
    console.print(
        f"[bold green]✓ Saved layer contract '{escape(contract_name)}' to {escape(config_file.name)}.[/bold green]\n"
    )


def _configure_interfaces_interactive(config_file: Path) -> None:
    """Interactive prompt workflow for editing a module's public interface."""
    if not Confirm.ask("\nWould you like to configure a module's public interface?", default=False):
        console.print("\n[green]Use 'buttress mod <path> -p <symbol>' to configure public interfaces non-interactively.[/green]\n")
        return

    mod_path = Prompt.ask("Module path (e.g. myapp.services)").strip()
    if not mod_path:
        console.print("[yellow]Aborted: empty module path.[/yellow]")
        return

    target_data = _load_target_section(config_file)
    existing_modules = [m for m in _extract_list_field(target_data, "modules", config_file) if isinstance(m, dict)]
    existing = next((m for m in existing_modules if m.get("path") == mod_path), None)

    curr_pub = (
        ", ".join(str(s) for s in existing.get("public_interface", []))
        if existing and existing.get("public_interface")
        else ""
    )
    curr_excl = bool(existing.get("exclusive_interface", True)) if existing else True
    has_empty_public = existing is not None and existing.get("public_interface") == []

    raw_pub = Prompt.ask("Exposed public symbols (comma-separated, leave blank for all public symbols)", default=curr_pub)
    pub_symbols = _parse_csv(raw_pub)
    # Pressing Enter on an explicit empty list keeps it empty. Typing a
    # space instead clears it back to all public symbols.
    preserve_empty_public = has_empty_public and raw_pub == ""

    exclusive = (
        Confirm.ask(
            "Enforce exclusive public interface (unlisted symbols are private)?",
            default=curr_excl,
        )
        if pub_symbols or preserve_empty_public
        else False
    )

    preview: dict[str, Any] = dict(existing) if existing else {}
    preview["path"] = mod_path
    if pub_symbols:
        preview["public_interface"] = pub_symbols
        preview["exclusive_interface"] = exclusive
    elif preserve_empty_public:
        preview["public_interface"] = []
        preview["exclusive_interface"] = exclusive
    else:
        preview.pop("public_interface", None)
        preview["exclusive_interface"] = False

    try:
        ModuleConfig.model_validate(preview)
    except ValidationError as exc:
        err_console.print(f"[bold red]Validation Error:[/bold red] {escape(str(exc))}")
        raise click.exceptions.Exit(1) from exc

    def _apply(raw: dict[str, Any]) -> None:
        target = _extract_target_section(raw, config_file, create=True)
        current_items = _extract_list_field(target, "modules", config_file)
        current_existing = next(
            (m for m in current_items if isinstance(m, dict) and m.get("path") == mod_path),
            None,
        )
        merged: dict[str, Any] = dict(current_existing) if current_existing else {}
        merged["path"] = mod_path
        if pub_symbols:
            merged["public_interface"] = pub_symbols
            merged["exclusive_interface"] = exclusive
        elif preserve_empty_public:
            merged["public_interface"] = []
            merged["exclusive_interface"] = exclusive
        else:
            merged.pop("public_interface", None)
            merged["exclusive_interface"] = False
        ModuleConfig.model_validate(merged)
        mods: list[Any] = [
            m for m in current_items if not (isinstance(m, dict) and m.get("path") == mod_path)
        ]
        mods.append(merged)
        target["modules"] = mods

    update_toml_transaction(config_file, _apply)
    console.print(
        f"[bold green]✓ Saved public interface for '{escape(mod_path)}' to {escape(config_file.name)}.[/bold green]\n"
    )

