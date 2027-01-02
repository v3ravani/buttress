"""Configuration migration engine for Import Linter and Tach configurations.

Parses legacy .importlinter INI and tach.toml configurations, converting them into
canonical buttress.toml format.
"""

from __future__ import annotations

import configparser
import copy
from typing import Any

import tomli_w


def _parse_ini_list(raw_val: str) -> list[str]:
    """Parse newline-separated or whitespace-separated list from INI property."""
    lines = raw_val.strip().splitlines()
    items = []
    for line in lines:
        cleaned = line.strip()
        if cleaned and not cleaned.startswith("#"):
            items.append(cleaned)
    return items


def _parse_layers(raw_val: str) -> tuple[list[str | list[str]], list[str]]:
    """Parse an Import Linter ``layers`` block into Buttress layers and optional layers.

    One line is one layer. ``a | b`` on a line is a sibling group, which Buttress stores
    as a list inside the ordered layers. ``(app.opt)`` marks a layer as optional, which
    Buttress keeps in ``optional_layers`` while the layer itself stays in the order.
    """
    layers: list[str | list[str]] = []
    optional: list[str] = []
    for line in raw_val.strip().splitlines():
        cleaned = line.strip()
        if not cleaned or cleaned.startswith("#"):
            continue
        group: list[str] = []
        in_optional_group = False
        for part in cleaned.split("|"):
            name = part.strip()
            if not name:
                continue
            opens_group = name.startswith("(")
            closes_group = name.endswith(")")
            is_optional = in_optional_group or opens_group
            if opens_group:
                name = name.lstrip("(").strip()
            if closes_group and (in_optional_group or opens_group):
                name = name.rstrip(")").strip()
                in_optional_group = False
            elif opens_group:
                in_optional_group = True
            if name and is_optional:
                optional.append(name)
            if name:
                group.append(name)
        if in_optional_group:
            raise ValueError(f"Unclosed optional layer group in '{cleaned}'.")
        if not group:
            continue
        layers.append(group[0] if len(group) == 1 else group)
    return layers, optional


def migrate_import_linter_ini(ini_content: str) -> dict[str, Any]:
    """Convert Import Linter INI configuration into a canonical Buttress configuration dictionary."""
    # Import Linter allows a bare '%' in a contract name or value, and configparser's
    # default interpolation rejects it, so interpolation is off for this file.
    parser = configparser.ConfigParser(interpolation=None)
    parser.read_string(ini_content)

    buttress_config: dict[str, Any] = {
        "project_packages": [],
        "contracts": [],
    }

    if parser.has_section("importlinter"):
        il_sec = parser["importlinter"]
        # root_packages or root_package
        if "root_packages" in il_sec:
            buttress_config["project_packages"] = _parse_ini_list(il_sec["root_packages"])
        elif "root_package" in il_sec:
            buttress_config["project_packages"] = [il_sec["root_package"].strip()]

        if "include_external_packages" in il_sec:
            buttress_config["include_external"] = il_sec.getboolean("include_external_packages")

    # Contracts
    explicit_contract_names = {
        parser[s].get("name", s.split(":")[-1]).strip()
        for s in parser.sections()
        if s.startswith("importlinter:contract:")
    }
    used_contract_names: set[str] = set()

    for sec_name in parser.sections():
        if not sec_name.startswith("importlinter:contract:"):
            continue

        sec = parser[sec_name]
        contract_type = sec.get("type", "").strip().lower()
        contract_name = sec.get("name", sec_name.split(":")[-1]).strip()

        c_dict: dict[str, Any] = {
            "name": contract_name,
            "type": contract_type,
        }

        # Common properties
        if "ignore_imports" in sec:
            c_dict["ignore_imports"] = _parse_ini_list(sec["ignore_imports"])
        if "unmatched_ignore_imports_alerting" in sec:
            alert = sec.get("unmatched_ignore_imports_alerting", "none").strip().lower()
            if alert in ("warn", "warning"):
                c_dict["unmatched_ignore_severity"] = "warning"
            elif alert in ("error", "fatal"):
                c_dict["unmatched_ignore_severity"] = "error"
            else:
                c_dict["unmatched_ignore_severity"] = "hint"

        # Contract-specific properties
        if contract_type == "layers":
            if "layers" in sec:
                layers, optional_layers = _parse_layers(sec["layers"])
                c_dict["layers"] = layers
                if optional_layers:
                    c_dict["optional_layers"] = optional_layers
            if "closed" in sec:
                c_dict["closed"] = sec.getboolean("closed")
            if "containers" in sec:
                c_dict["containers"] = _parse_ini_list(sec["containers"])
            if "optional_layers" in sec:
                merged_optional = list(
                    dict.fromkeys(
                        [
                            *c_dict.get("optional_layers", []),
                            *_parse_ini_list(sec["optional_layers"]),
                        ]
                    )
                )
                c_dict["optional_layers"] = merged_optional
            if "exhaustive" in sec:
                c_dict["exhaustive"] = sec.getboolean("exhaustive")
            if "exhaustive_ignores" in sec:
                c_dict["exhaustive_ignores"] = _parse_ini_list(sec["exhaustive_ignores"])

        elif contract_type == "forbidden":
            if "source_modules" in sec:
                c_dict["source_modules"] = _parse_ini_list(sec["source_modules"])
            if "forbidden_modules" in sec:
                c_dict["forbidden_modules"] = _parse_ini_list(sec["forbidden_modules"])
            if "allow_indirect_imports" in sec:
                c_dict["allow_indirect"] = sec.getboolean("allow_indirect_imports")
            elif "allow_indirect" in sec:
                c_dict["allow_indirect"] = sec.getboolean("allow_indirect")

        elif contract_type == "independence":
            if "modules" in sec:
                c_dict["modules"] = _parse_ini_list(sec["modules"])

        elif contract_type in ("acyclic_siblings", "acyclic-siblings"):
            c_dict["type"] = "acyclic_siblings"
            if "parent_package" in sec:
                c_dict["parent_package"] = sec.get("parent_package", "").strip()
            elif "ancestors" in sec:
                # Import Linter can name several ancestors. Buttress holds one parent
                # per contract, so the append step below expands this temporary list
                # into one contract for each ancestor.
                ancestors = _parse_ini_list(sec["ancestors"])
                if ancestors:
                    c_dict["parent_package"] = ancestors[0]
                    c_dict["_ancestors"] = ancestors
            if "depth" in sec:
                c_dict["max_depth"] = sec.getint("depth")

        ancestors = list(dict.fromkeys(c_dict.pop("_ancestors", [])))
        if len(ancestors) <= 1:
            used_contract_names.add(c_dict["name"])
            buttress_config["contracts"].append(c_dict)
        else:
            for index, ancestor in enumerate(ancestors):
                expanded = copy.deepcopy(c_dict)
                expanded["parent_package"] = ancestor
                if index:
                    base_name = f"{c_dict['name']} ({ancestor})"
                    candidate = base_name
                    suffix = 2
                    while candidate in used_contract_names or candidate in explicit_contract_names:
                        candidate = f"{base_name} #{suffix}"
                        suffix += 1
                    expanded["name"] = candidate
                used_contract_names.add(expanded["name"])
                buttress_config["contracts"].append(expanded)

    return buttress_config


def migrate_tach_toml(tach_dict: dict[str, Any]) -> dict[str, Any]:
    """Convert Tach configuration dictionary to canonical Buttress configuration."""
    buttress_config: dict[str, Any] = {
        "modules": [],
    }

    if "source_roots" in tach_dict:
        buttress_config["source_roots"] = list(tach_dict["source_roots"])

    # Tach modules
    modules = tach_dict.get("modules", [])
    for m in modules:
        depends_on: list[str] = []
        deprecated_deps: list[dict[str, Any]] = []
        for dep in m.get("depends_on", []):
            if isinstance(dep, str):
                depends_on.append(dep)
            elif isinstance(dep, dict):
                dep_path = dep.get("path")
                if isinstance(dep_path, str) and dep_path:
                    depends_on.append(dep_path)
                    if dep.get("deprecated"):
                        entry: dict[str, Any] = {"target": dep_path}
                        for key in ("reason", "remove_by", "guidance"):
                            if key in dep and dep[key] is not None:
                                entry[key] = dep[key]
                        deprecated_deps.append(entry)

        mod_entry: dict[str, Any] = {
            "path": m.get("path", ""),
            "depends_on": depends_on,
            "visibility": list(m.get("visibility", ["*"])),
            "is_utility": m.get("utility", False),
            "is_unchecked": m.get("unchecked", False),
        }
        if deprecated_deps:
            mod_entry["deprecated_dependencies"] = deprecated_deps
        if "cannot_depend_on" in m:
            mod_entry["cannot_depend_on"] = list(m["cannot_depend_on"])
        buttress_config["modules"].append(mod_entry)

    # Tach interfaces
    interfaces = tach_dict.get("interfaces", [])
    for iface in interfaces:
        mod_path = iface.get("root", "") or iface.get("path", "")
        expose = iface.get("expose", [])
        if not mod_path:
            continue
        matched = False
        for m in buttress_config["modules"]:
            if m["path"] == mod_path:
                m["public_interface"] = list(expose)
                m["exclusive_interface"] = True
                matched = True
        if not matched:
            buttress_config["modules"].append({
                "path": mod_path,
                "depends_on": ["*"],
                "public_interface": list(expose),
                "exclusive_interface": True,
            })

    return buttress_config


def render_to_toml_string(config_dict: dict[str, Any], wrap_tool_buttress: bool = True) -> str:
    """Render configuration dictionary as valid TOML string."""
    data = {"tool": {"buttress": config_dict}} if wrap_tool_buttress else config_dict
    return tomli_w.dumps(data)

