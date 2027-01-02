"""Public Python contract and policy evaluation API functions."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Sequence

from buttress.api.analysis import scan_project
from buttress.application.contract_service import ContractService
from buttress.domain.contract import BaseContract, EvaluationSummary
from buttress.domain.finding import Finding, Severity
from buttress.domain.graph import DependencyGraph
from buttress.domain.suppression import Suppression


@dataclass(frozen=True)
class CheckResult:
    """Structured result of executing architectural checks on a project."""

    passed: bool
    active_findings: tuple[Finding, ...]
    suppressed_findings: tuple[Finding, ...]
    summary: EvaluationSummary

    @property
    def error_count(self) -> int:
        return sum(1 for f in self.active_findings if f.severity == Severity.ERROR)

    @property
    def warning_count(self) -> int:
        return sum(1 for f in self.active_findings if f.severity == Severity.WARNING)


def evaluate_contracts(
    graph: DependencyGraph,
    contracts: Sequence[BaseContract],
    suppressions: Optional[Sequence[Suppression]] = None,
) -> tuple[list[Finding], list[Finding], EvaluationSummary]:
    """Evaluate contract instances directly against a DependencyGraph."""
    service = ContractService()
    return service.evaluate_all(graph, contracts, suppressions=suppressions)


def check_project(
    root: str | Path = ".",
    config: Optional[str | Path] = None,
    profile: Optional[str] = None,
    contract_filter: Optional[Sequence[str]] = None,
    strict: Optional[bool] = None,
    allow_plugins: Optional[bool] = None,
) -> CheckResult:
    """High-level Python API to validate all architectural contracts for a project."""
    scan_res = scan_project(
        root=root,
        config=config,
        profile=profile,
        allow_plugins=allow_plugins,
    )

    # Load project config to get contracts
    from buttress.application.analysis_service import AnalysisService
    from buttress.application.context import ApplicationContext
    from buttress.configuration.precedence import resolve_project_configuration

    ctx = ApplicationContext(
        project_root=Path(root).resolve(),
        config_path=Path(config).resolve() if config else None,
        allow_plugins=allow_plugins,
    )
    cfg, _ = resolve_project_configuration(ctx, profile=profile, allow_plugins=allow_plugins)

    AnalysisService.enforce_strict_analysis(scan_res, cfg, strict_override=strict)

    service = ContractService()
    if cfg.plugins:
        service.load_plugins(
            cfg.plugins,
            project_root=ctx.project_root,
            allow_plugins=allow_plugins,
        )

    contracts = service.build_contracts(
        contract_dicts=cfg.contracts,
        module_policies=cfg.modules,
        deprecated_dependencies=cfg.deprecated_dependencies,
        contract_filter=contract_filter,
    )

    active, suppressed, summary = service.evaluate_all(
        graph=scan_res.graph,
        contracts=contracts,
        suppressions=scan_res.suppressions,
        treat_warnings_as_errors=cfg.treat_warnings_as_errors,
    )

    failing_severities = (
        {Severity.ERROR, Severity.WARNING}
        if cfg.treat_warnings_as_errors
        else {Severity.ERROR}
    )
    passed = not any(f.severity in failing_severities for f in active)

    return CheckResult(
        passed=passed,
        active_findings=tuple(active),
        suppressed_findings=tuple(suppressed),
        summary=summary,
    )

