"""Contract execution and policy evaluation application service.

Coordinates contract instantiation, evaluation, suppression filtering, and summary aggregation.
"""

from __future__ import annotations

import time
from typing import Any, Optional, Sequence

from buttress.contracts.analyzer import ContractAnalyzer
from buttress.contracts.module_policy import ModulePolicyContract
from buttress.contracts.registry import ContractRegistry
from buttress.domain.contract import BaseContract, ContractResult, EvaluationSummary
from buttress.domain.finding import Finding, Severity
from buttress.domain.graph import DependencyGraph
from buttress.domain.policy import DeprecatedDependency, ModulePolicy
from buttress.domain.suppression import Suppression, SuppressionManager


class ContractService:
    """Application service for contract loading and policy evaluation."""

    def __init__(self, registry: Optional[ContractRegistry] = None) -> None:
        self.registry = registry or ContractRegistry()

    def load_plugins(
        self,
        plugins: Sequence[str],
        project_root: Optional[Any] = None,
        remediation_registry: Optional[Any] = None,
        *,
        allow_plugins: Optional[bool] = None,
    ) -> list[str]:
        """Load and register custom contract plugins from file or module targets."""
        if not plugins:
            return []
        from buttress.plugins.loader import PluginLoader, require_plugin_trust

        require_plugin_trust(
            plugins,
            allow_plugins=allow_plugins,
            resource=str(project_root) if project_root is not None else None,
        )

        loader = PluginLoader(
            registry=self.registry,
            project_root=project_root,
            remediation_registry=remediation_registry,
        )
        return loader.load_all(plugins)

    def check_conflicts(
        self,
        contracts: Sequence[BaseContract],
        module_policies: Optional[Sequence[ModulePolicy]] = None,
    ) -> list[str]:
        """Detect contradictory or mutually exclusive architectural rules."""
        return ContractAnalyzer.detect_conflicts(contracts, module_policies)

    def check_ineffective_contracts(
        self,
        contracts: Sequence[BaseContract],
        known_modules: Sequence[str] | set[str],
    ) -> list[str]:
        """Detect contracts that target non-existent or unreachable modules."""
        return ContractAnalyzer.detect_ineffective_contracts(contracts, known_modules)

    def build_contracts(
        self,
        contract_dicts: Sequence[dict[str, Any]],
        module_policies: Optional[Sequence[Any]] = None,
        deprecated_dependencies: Optional[Sequence[dict[str, Any]]] = None,
        contract_filter: Optional[Sequence[str]] = None,
    ) -> list[BaseContract]:
        """Instantiate configured contracts and module policy contracts."""
        contracts: list[BaseContract] = []
        filter_set = set(contract_filter) if contract_filter else None

        # Build declared contracts
        for c_dict in contract_dicts:
            c_name = c_dict.get("name", "")
            if filter_set and c_name not in filter_set:
                continue
            contract = self.registry.create_contract(c_dict)
            contracts.append(contract)

        # Build module policy contract if modules or deprecations are defined
        if module_policies or deprecated_dependencies:
            if not filter_set or "TachModulePolicies" in filter_set or "modules" in filter_set:
                global_deprecations = [
                    DeprecatedDependency(
                        source=d.get("source", "*"),
                        target=d.get("target", "*"),
                        reason=d.get("reason"),
                        remove_by=d.get("remove_by"),
                        guidance=d.get("guidance"),
                    )
                    for d in (deprecated_dependencies or [])
                ]

                policies = []
                for m in (module_policies or []):
                    m_deprecations: list[DeprecatedDependency] = []
                    if hasattr(m, "deprecated_dependencies") and m.deprecated_dependencies:
                        for d in m.deprecated_dependencies:
                            m_deprecations.append(
                                DeprecatedDependency(
                                    source=d.get("source", m.path),
                                    target=d.get("target", "*"),
                                    reason=d.get("reason"),
                                    remove_by=d.get("remove_by"),
                                    guidance=d.get("guidance"),
                                )
                            )

                    policies.append(
                        ModulePolicy(
                            path=m.path,
                            depends_on=tuple(m.depends_on),
                            cannot_depend_on=tuple(m.cannot_depend_on),
                            visibility=tuple(m.visibility),
                            is_utility=m.is_utility,
                            is_unchecked=m.is_unchecked,
                            public_interface=(
                                tuple(m.public_interface)
                                if m.public_interface is not None
                                else None
                            ),
                            exclusive_interface=m.exclusive_interface,
                            domain=m.domain,
                            deprecated_dependencies=tuple(m_deprecations),
                        )
                    )

                if global_deprecations:
                    # Evaluate global deprecation directives across all modules (configured and unconfigured)
                    policies.append(
                        ModulePolicy(
                            path="*",
                            depends_on=("*",),
                            deprecated_dependencies=tuple(global_deprecations),
                        )
                    )

                contracts.append(ModulePolicyContract(policies=policies))

        return contracts

    def evaluate_all(
        self,
        graph: DependencyGraph,
        contracts: Sequence[BaseContract],
        suppressions: Optional[Sequence[Suppression]] = None,
        *,
        treat_warnings_as_errors: bool = False,
    ) -> tuple[list[Finding], list[Finding], EvaluationSummary]:
        """Evaluate all contracts, filter suppressions, and return active findings and summary."""
        start_time = time.time()
        results: list[ContractResult] = []
        raw_findings: list[Finding] = []

        for contract in contracts:
            t0 = time.time()
            try:
                res = contract.evaluate(graph)
            except Exception as exc:
                elapsed = time.time() - t0
                c_name = getattr(contract, "name", "UnnamedContract")
                c_type = getattr(contract, "contract_type", "custom")
                import logging
                from pathlib import Path

                from buttress.domain.finding import compute_finding_fingerprint
                from buttress.domain.module import SourceLocation

                logger = logging.getLogger("buttress.contracts")
                logger.debug(
                    "Contract '%s' (%s) evaluation failed with unhandled exception: %s",
                    c_name,
                    c_type,
                    exc,
                    exc_info=True,
                )

                fp = compute_finding_fingerprint(
                    rule_name=c_name,
                    contract_type=c_type,
                    source_module=c_name,
                    target_module="<runtime_error>",
                    imported_symbol="",
                    relative_file_path="",
                )
                error_finding = Finding(
                    id=f"{c_type}_{fp[:12]}",
                    rule_name=c_name,
                    contract_type=c_type,
                    severity=Severity.ERROR,
                    message=f"Contract evaluation crashed with unhandled exception: {type(exc).__name__}: {exc}",
                    location=SourceLocation(file_path=Path("buttress.toml"), line=1, column=1),
                    fingerprint=fp,
                    guidance=f"Fix runtime error in contract '{c_name}': {type(exc).__name__}: {exc}",
                )
                res = ContractResult(
                    contract_name=c_name,
                    contract_type=c_type,
                    passed=False,
                    findings=(error_finding,),
                    execution_time_seconds=elapsed,
                )

            results.append(res)
            raw_findings.extend(res.findings)

        total_time = time.time() - start_time

        # Filter suppressions (inline comments, config ignores)
        supp_mgr = SuppressionManager(list(suppressions or []))
        active_findings, suppressed_findings = supp_mgr.filter_findings(raw_findings)

        suppressed_set = set(id(f) for f in suppressed_findings)
        filtered_results: list[ContractResult] = []
        for res in results:
            kept_findings = tuple(f for f in res.findings if id(f) not in suppressed_set)
            has_failing = any(
                f.severity == Severity.ERROR
                or (treat_warnings_as_errors and f.severity == Severity.WARNING)
                for f in kept_findings
            )
            effective_passed = (
                res.passed and not has_failing
                if len(kept_findings) == len(res.findings)
                else not has_failing
            )
            if len(kept_findings) == len(res.findings) and res.passed == effective_passed:
                filtered_results.append(res)
            else:
                filtered_results.append(
                    ContractResult(
                        contract_name=res.contract_name,
                        contract_type=res.contract_type,
                        passed=effective_passed,
                        findings=kept_findings,
                        execution_time_seconds=res.execution_time_seconds,
                        warnings=res.warnings,
                        metadata=res.metadata,
                    )
                )

        summary = EvaluationSummary(
            results=filtered_results,
            total_execution_time_seconds=total_time,
        )

        return active_findings, suppressed_findings, summary
