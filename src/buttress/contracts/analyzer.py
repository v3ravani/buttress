"""Contract conflict, overlap, and ineffectiveness detection engine.

Analyzes declared contracts and modular policies to identify logical contradictions,
redundant overlaps, and ineffective or unreachable rules targeting non-existent modules.
"""

from __future__ import annotations

import fnmatch
from typing import Optional, Sequence, Set

from buttress.contracts.acyclic_siblings import AcyclicSiblingsContract
from buttress.contracts.base import BaseContract
from buttress.contracts.declarative import DeclarativeCapability, DeclarativeContract
from buttress.contracts.forbidden import ForbiddenContract
from buttress.contracts.independence import IndependenceContract
from buttress.contracts.layers import LayerDefinition, LayersContract
from buttress.contracts.module_policy import ModulePolicyContract
from buttress.contracts.protected import ProtectedContract
from buttress.contracts.public_interface import PublicInterfaceContract
from buttress.domain.policy import ModulePolicy


class ContractAnalyzer:
    """Detects architectural contradictions and dead/ineffective contract rules."""

    @staticmethod
    def detect_conflicts(
        contracts: Sequence[BaseContract],
        module_policies: Optional[Sequence[ModulePolicy]] = None,
    ) -> list[str]:
        """Identify logical contradictions across contracts and policies."""
        conflicts: list[str] = []

        # 1. Check conflicts within ModulePolicies (depends_on vs cannot_depend_on)
        for contract in contracts:
            if isinstance(contract, ModulePolicyContract):
                for pol in contract.policies:
                    for forbidden in pol.cannot_depend_on:
                        for allowed in pol.depends_on:
                            if allowed == forbidden or (allowed != "*" and fnmatch.fnmatchcase(allowed, forbidden)):
                                conflicts.append(
                                    f"Contradiction in module policy '{pol.path}': '{allowed}' is declared in both "
                                    f"depends_on and cannot_depend_on."
                                )

        if module_policies:
            for pol in module_policies:
                for forbidden in pol.cannot_depend_on:
                    for allowed in pol.depends_on:
                        if allowed == forbidden or (allowed != "*" and fnmatch.fnmatchcase(allowed, forbidden)):
                            conflicts.append(
                                f"Contradiction in module policy '{pol.path}': '{allowed}' is declared in both "
                                f"depends_on and cannot_depend_on."
                            )

        # 2. Check conflicts between LayersContract and ForbiddenContract
        layers_contracts = [c for c in contracts if isinstance(c, LayersContract)]
        forbidden_contracts = [c for c in contracts if isinstance(c, ForbiddenContract)]

        for l_c in layers_contracts:
            conflicts.extend(
                ContractAnalyzer._layer_order_conflicts(f"'{l_c.name}'", l_c.layer_defs, forbidden_contracts)
            )
            for dim in l_c.dimension_defs:
                conflicts.extend(
                    ContractAnalyzer._layer_order_conflicts(
                        f"'{l_c.name}' (dimension '{dim.name}')", dim.layer_defs, forbidden_contracts
                    )
                )

        # 3. Check duplicate forbidden contracts with conflicting severity
        seen_forbidden: dict[tuple[tuple[str, ...], tuple[str, ...]], BaseContract] = {}
        for f_c in forbidden_contracts:
            key = (tuple(sorted(f_c.source_modules)), tuple(sorted(f_c.forbidden_modules)))
            if key in seen_forbidden:
                prev = seen_forbidden[key]
                if prev.severity != f_c.severity:
                    conflicts.append(
                        f"Conflicting severity between duplicate Forbidden contracts '{prev.name}' ({prev.severity.value}) "
                        f"and '{f_c.name}' ({f_c.severity.value}) for modules {key[0]} -> {key[1]}."
                    )
            else:
                seen_forbidden[key] = f_c

        # The same policy can arrive both inside a ModulePolicyContract and via module_policies; report each once.
        return list(dict.fromkeys(conflicts))

    @staticmethod
    def _layer_order_conflicts(
        scope: str,
        layer_defs: Sequence[LayerDefinition],
        forbidden_contracts: Sequence[ForbiddenContract],
    ) -> list[str]:
        """Report forbidden dependencies that run from an earlier layer to a later layer.

        Each module inside a sibling group is compared individually; modules in the same group are unordered.
        """
        conflicts: list[str] = []
        for i, upper_def in enumerate(layer_defs):
            for lower_def in layer_defs[i + 1 :]:
                for upper_mod in upper_def.modules:
                    for lower_mod in lower_def.modules:
                        for f_c in forbidden_contracts:
                            upper_forbidden = any(
                                fnmatch.fnmatchcase(upper_mod, src) or fnmatch.fnmatchcase(src, upper_mod)
                                for src in f_c.source_modules
                            )
                            lower_forbidden = any(
                                fnmatch.fnmatchcase(lower_mod, tgt) or fnmatch.fnmatchcase(tgt, lower_mod)
                                for tgt in f_c.forbidden_modules
                            )
                            if upper_forbidden and lower_forbidden:
                                conflicts.append(
                                    f"Contradiction between Layers contract {scope} and Forbidden contract '{f_c.name}': "
                                    f"'{upper_mod}' is ordered above '{lower_mod}' in layers, but explicitly forbidden in '{f_c.name}'."
                                )
        return conflicts

    @staticmethod
    def detect_ineffective_contracts(
        contracts: Sequence[BaseContract],
        known_modules: Sequence[str] | Set[str],
    ) -> list[str]:
        """Identify contracts that reference non-existent modules or are unreachable."""
        mod_set = set(known_modules)
        ineffective_warnings: list[str] = []

        def _has_matching_module(pattern: str) -> bool:
            if pattern in mod_set:
                return True
            for m in mod_set:
                if m.startswith(f"{pattern}.") or fnmatch.fnmatchcase(m, pattern):
                    return True
            return False

        for contract in contracts:
            if isinstance(contract, ForbiddenContract):
                for src in contract.source_modules:
                    if not _has_matching_module(src):
                        ineffective_warnings.append(
                            f"Ineffective contract '{contract.name}': source module '{src}' matches zero project modules."
                        )
                for tgt in contract.forbidden_modules:
                    if not _has_matching_module(tgt):
                        ineffective_warnings.append(
                            f"Ineffective contract '{contract.name}': forbidden module '{tgt}' matches zero project modules."
                        )

            elif isinstance(contract, IndependenceContract):
                for mod in contract.modules:
                    if not _has_matching_module(mod):
                        ineffective_warnings.append(
                            f"Ineffective contract '{contract.name}': module '{mod}' matches zero project modules."
                        )

            elif isinstance(contract, LayersContract):
                containers = list(getattr(contract, "containers", ())) or [""]
                optional = set(getattr(contract, "optional_layers", ()))
                for l_def in getattr(contract, "layer_defs", []):
                    for mod_stem in l_def.modules:
                        if mod_stem in optional:
                            continue
                        candidates = [f"{c}.{mod_stem}" if c else mod_stem for c in containers]
                        if not any(_has_matching_module(cand) for cand in candidates):
                            ineffective_warnings.append(
                                f"Ineffective contract '{contract.name}': layer '{mod_stem}' matches zero project modules."
                            )
                for dim in getattr(contract, "dimension_defs", []):
                    dim_containers = list(dim.containers) if dim.containers else [""]
                    for l_def in dim.layer_defs:
                        for mod_stem in l_def.modules:
                            if mod_stem in dim.optional_layers:
                                continue
                            candidates = [f"{c}.{mod_stem}" if c else mod_stem for c in dim_containers]
                            if not any(_has_matching_module(cand) for cand in candidates):
                                ineffective_warnings.append(
                                    f"Ineffective contract '{contract.name}': layer '{mod_stem}' in dimension '{dim.name}' matches zero project modules."
                                )

            elif isinstance(contract, AcyclicSiblingsContract):
                if not _has_matching_module(contract.parent_package):
                    ineffective_warnings.append(
                        f"Ineffective contract '{contract.name}': parent package '{contract.parent_package}' matches zero project modules."
                    )

            elif isinstance(contract, PublicInterfaceContract):
                if not _has_matching_module(contract.module_path):
                    ineffective_warnings.append(
                        f"Ineffective contract '{contract.name}': module path '{contract.module_path}' matches zero project modules."
                    )

            elif isinstance(contract, ModulePolicyContract):
                for pol in contract.policies:
                    if pol.path != "*" and pol.path != "**" and not _has_matching_module(pol.path):
                        ineffective_warnings.append(
                            f"Ineffective module policy: path '{pol.path}' matches zero project modules."
                        )

            elif isinstance(contract, ProtectedContract):
                for pkg in contract.packages:
                    if pkg != "*" and pkg != "**" and not _has_matching_module(pkg):
                        ineffective_warnings.append(
                            f"Ineffective contract '{contract.name}': protected package '{pkg}' "
                            "matches zero project modules."
                        )
                for imp in contract.allowed_importers:
                    if imp != "*" and imp != "**" and not _has_matching_module(imp):
                        ineffective_warnings.append(
                            f"Ineffective contract '{contract.name}': allowed importer '{imp}' "
                            "matches zero project modules."
                        )
            elif isinstance(contract, DeclarativeContract):
                cap = getattr(contract, "capability", "")
                if cap == DeclarativeCapability.FORBIDDEN_DEPENDENCIES.value:
                    for src in getattr(contract, "source_modules", []):
                        if not _has_matching_module(src):
                            ineffective_warnings.append(
                                f"Ineffective contract '{contract.name}': source module '{src}' matches zero project modules."
                            )
                    for tgt in getattr(contract, "forbidden_modules", []):
                        if not _has_matching_module(tgt):
                            ineffective_warnings.append(
                                f"Ineffective contract '{contract.name}': forbidden module '{tgt}' matches zero project modules."
                            )
                elif cap == DeclarativeCapability.ALLOWED_DEPENDENCIES.value:
                    for src in getattr(contract, "source_modules", []):
                        if not _has_matching_module(src):
                            ineffective_warnings.append(
                                f"Ineffective contract '{contract.name}': source module '{src}' matches zero project modules."
                            )
                    for tgt in getattr(contract, "allowed_targets", []):
                        if not _has_matching_module(tgt):
                            ineffective_warnings.append(
                                f"Ineffective contract '{contract.name}': allowed target '{tgt}' matches zero project modules."
                            )
                elif cap in (DeclarativeCapability.MAX_DEPENDENCY_LIMIT.value, DeclarativeCapability.NAMING_CONVENTION.value):
                    for pat in getattr(contract, "module_patterns", []):
                        if not _has_matching_module(pat):
                            ineffective_warnings.append(
                                f"Ineffective contract '{contract.name}': module pattern '{pat}' matches zero project modules."
                            )
                elif cap == DeclarativeCapability.MODULE_OWNERSHIP.value:
                    for pat in getattr(contract, "ownership_map", {}).keys():
                        if not _has_matching_module(pat):
                            ineffective_warnings.append(
                                f"Ineffective contract '{contract.name}': ownership module pattern '{pat}' matches zero project modules."
                            )
                elif cap == DeclarativeCapability.RESTRICTED_IMPORTS.value:
                    for tgt in getattr(contract, "restricted_targets", []):
                        if not _has_matching_module(tgt):
                            ineffective_warnings.append(
                                f"Ineffective contract '{contract.name}': restricted target '{tgt}' matches zero project modules."
                            )
                    for imp in getattr(contract, "allowed_importers", []):
                        if imp != "*" and not _has_matching_module(imp):
                            ineffective_warnings.append(
                                f"Ineffective contract '{contract.name}': allowed importer '{imp}' matches zero project modules."
                            )

        return ineffective_warnings

