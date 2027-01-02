"""Public Python Project API abstraction."""

from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from typing import Any, Optional, Sequence, cast

from buttress.analysis.manifest_parser import DeclaredDependencies, ManifestParser
from buttress.analysis.scanner import ScanResult
from buttress.application.analysis_service import AnalysisService, ExternalCheckResult
from buttress.application.baseline_service import BaselineService
from buttress.application.context import ApplicationContext
from buttress.application.contract_service import ContractService
from buttress.application.report_service import ReportService
from buttress.application.sync_service import SyncService
from buttress.application.test_impact_service import TestImpactResult, TestImpactService
from buttress.configuration.models import ButtressConfig, resolve_configured_baseline_path
from buttress.configuration.precedence import resolve_project_configuration
from buttress.domain.baseline import Baseline, BaselineComparisonResult
from buttress.domain.contract import EvaluationSummary
from buttress.domain.exceptions import ConfigurationError, SecurityTraversalError
from buttress.domain.finding import Finding, Severity, compute_finding_fingerprint
from buttress.domain.graph import DependencyGraph
from buttress.domain.module import SourceLocation
from buttress.plugins.loader import is_plugin_execution_allowed, require_plugin_trust
from buttress.remediation.models import (
    RemediationPlan,
    RemediationProposal,
    RemediationScope,
    TransactionRecord,
    VerificationResult,
)
from buttress.remediation.service import RemediationService

logger = logging.getLogger(__name__)


class Project:
    """Public high-level representation of a Python repository configured for Buttress."""

    def __init__(
        self,
        root: Path,
        config: ButtressConfig,
        config_path: Optional[Path] = None,
        profile: Optional[str] = None,
        allow_plugins: Optional[bool] = None,
    ) -> None:
        self.root = root.resolve()
        self.config = config
        self.config_path = config_path
        self._profile = profile
        self._allow_plugins = is_plugin_execution_allowed(allow_plugins)
        self._analysis_service = AnalysisService()
        self._contract_service = ContractService()
        self._remediation_service = RemediationService(project_root=self.root)
        if self.config.plugins:
            self._contract_service.load_plugins(
                self.config.plugins,
                project_root=self.root,
                remediation_registry=self._remediation_service.registry,
                allow_plugins=self._allow_plugins,
            )
        self._sync_service = SyncService()
        self._baseline_service = BaselineService()
        self._report_service = ReportService()
        self._test_impact_service = TestImpactService()
        self._lock = threading.RLock()
        self._cached_scan: Optional[ScanResult] = None

    @classmethod
    def open(
        cls,
        root: str | Path = ".",
        config: Optional[str | Path] = None,
        profile: Optional[str] = None,
        allow_plugins: Optional[bool] = None,
    ) -> Project:
        """Open and configure an existing Python project."""
        root_path = Path(root).resolve()
        cfg_path = Path(config).resolve() if config else None
        effective_allow_plugins = is_plugin_execution_allowed(allow_plugins)

        ctx = ApplicationContext(
            project_root=root_path,
            config_path=cfg_path,
            allow_plugins=effective_allow_plugins,
        )
        cfg, resolved_path = resolve_project_configuration(
            ctx,
            profile=profile,
            allow_plugins=effective_allow_plugins,
        )

        return cls(
            root=root_path,
            config=cfg,
            config_path=resolved_path,
            profile=profile,
            allow_plugins=effective_allow_plugins,
        )

    @property
    def allow_plugins(self) -> bool:
        """Whether repository-defined plugin execution is enabled for this project."""
        return self._allow_plugins

    @property
    def name(self) -> str:
        """Project name."""
        return self.root.name

    @property
    def project_name(self) -> str:
        """Project name alias for backward/forward compatibility."""
        return self.name

    @property
    def source_roots(self) -> list[str]:
        """Configured source roots."""
        with self._lock:
            return list(self.config.source_roots)

    @property
    def modules(self) -> list[str]:
        """Configured module paths."""
        with self._lock:
            return [m.path for m in self.config.modules]

    @property
    def contracts(self) -> list[dict[str, Any]]:
        """Configured contract declarations."""
        with self._lock:
            return list(self.config.contracts)

    def _apply_reloaded_config(
        self,
        reloaded_cfg: ButtressConfig,
        resolved_cfg_path: Optional[Path] = None,
    ) -> None:
        """Apply a reloaded configuration and refresh runtime services when plugins or cache_dir change."""
        plugins_changed = list(self.config.plugins) != list(reloaded_cfg.plugins)
        cache_dir_changed = self.config.cache_dir != reloaded_cfg.cache_dir

        if plugins_changed:
            new_contract_service = ContractService()
            new_remediation_service = RemediationService(project_root=self.root)
            if reloaded_cfg.plugins:
                new_contract_service.load_plugins(
                    reloaded_cfg.plugins,
                    project_root=self.root,
                    remediation_registry=new_remediation_service.registry,
                    allow_plugins=self._allow_plugins,
                )
            self._contract_service = new_contract_service
            self._remediation_service = new_remediation_service

        if cache_dir_changed:
            self._analysis_service.scanner.cache_manager = None

        self.config = reloaded_cfg
        if resolved_cfg_path is not None:
            self.config_path = resolved_cfg_path

    def scan(self, force: bool = False) -> ScanResult:
        """Scan project source code and construct the dependency graph."""
        with self._lock:
            if self._cached_scan is None or force:
                if force and self.config_path and self.config_path.is_file():
                    reload_ctx = ApplicationContext(
                        project_root=self.root,
                        config_path=self.config_path,
                        allow_plugins=self._allow_plugins,
                    )
                    reloaded_cfg, resolved_cfg_path = resolve_project_configuration(
                        reload_ctx,
                        profile=self._profile,
                        allow_plugins=self._allow_plugins,
                    )
                    self._apply_reloaded_config(reloaded_cfg, resolved_cfg_path)
                cache_dir = (
                    self._safe_project_subpath(self.config.cache_dir, "cache_dir")
                    if self.config.cache_dir
                    else (self.root / ".buttress" / "cache")
                )
                ctx = ApplicationContext(
                    project_root=self.root,
                    config_path=self.config_path,
                    cache_dir=cache_dir,
                    cache_enabled=True,
                    force_refresh=force,
                )
                self._cached_scan = self._analysis_service.scan_project(ctx, self.config)
            return self._cached_scan

    def check(
        self,
        contract_filter: Optional[Sequence[str]] = None,
        strict: Optional[bool] = None,
    ) -> tuple[list[Finding], list[Finding], EvaluationSummary]:
        """Execute configured architectural contracts against the project dependency graph."""
        with self._lock:
            scan_res = self.scan()
            self._analysis_service.enforce_strict_analysis(scan_res, self.config, strict_override=strict)
            contracts = self._contract_service.build_contracts(
                contract_dicts=self.config.contracts,
                module_policies=self.config.modules,
                deprecated_dependencies=self.config.deprecated_dependencies,
                contract_filter=contract_filter,
            )
            return self._contract_service.evaluate_all(
                graph=scan_res.graph,
                contracts=contracts,
                suppressions=scan_res.suppressions,
                treat_warnings_as_errors=self.config.treat_warnings_as_errors,
            )

    def sync(self, dry_run: bool = True) -> tuple[dict[str, list[str]], bool]:
        """Synchronize declared module dependencies with actual imports."""
        with self._lock:
            if not self.config_path:
                return {}, False
            scan_res = self.scan()
            proposals = self._sync_service.compute_sync_proposals(
                project=scan_res.project,
                graph=scan_res.graph,
                config=self.config,
            )
            applied_proposals, changed = self._sync_service.apply_sync(
                self.config_path,
                proposals,
                dry_run=dry_run,
                project_root=self.root,
            )
            if changed and not dry_run and self.config_path.is_file():
                reload_ctx = ApplicationContext(
                    project_root=self.root,
                    config_path=self.config_path,
                    allow_plugins=self._allow_plugins,
                )
                reloaded_cfg, _ = resolve_project_configuration(
                    reload_ctx,
                    profile=self._profile,
                    allow_plugins=self._allow_plugins,
                )
                self.config.modules = list(reloaded_cfg.modules)
            return applied_proposals, changed

    @property
    def project_root(self) -> Path:
        """Alias for root path."""
        return self.root

    @property
    def graph(self) -> Optional[DependencyGraph]:
        """The scanned dependency graph."""
        with self._lock:
            if self._cached_scan is None:
                self.scan()
            return self._cached_scan.graph if self._cached_scan else None

    @property
    def _scan_result(self) -> Optional[ScanResult]:
        """Internal cached scan result."""
        with self._lock:
            return self._cached_scan

    @property
    def baseline_path(self) -> Path:
        """Resolved path to the project baseline file."""
        with self._lock:
            return resolve_configured_baseline_path(
                self.root,
                baseline_file=getattr(self.config, "baseline_file", None),
                baseline=getattr(self.config, "baseline", None),
            )

    @property
    def baseline(self) -> Optional[Baseline]:
        """The loaded baseline file if present."""
        return self._baseline_service.load_baseline(self.baseline_path)

    def create_baseline(self, output_path: Optional[str | Path] = None) -> Baseline:
        """Generate and save baseline from active violations."""
        active, _, _ = self.check()
        target = Path(output_path).resolve() if output_path else self.baseline_path
        return self._baseline_service.create_or_update_baseline(active, target)

    def compare_baseline(
        self,
        findings: Sequence[Finding],
        baseline_path: Optional[str | Path] = None,
    ) -> BaselineComparisonResult:
        """Compare findings against baseline."""
        target = Path(baseline_path).resolve() if baseline_path else self.baseline_path
        res = self._baseline_service.compare_findings(findings, target)
        if res is None:
            return BaselineComparisonResult(new_findings=list(findings), resolved_entries=[], retained_findings=[])
        return res

    def analyze_test_impact(self, base_ref: str = "HEAD~1") -> TestImpactResult:
        """Analyze test impact against Git base revision."""
        with self._lock:
            cfg = self.config.model_copy(deep=True)
            cfg_path = self.config_path
        ctx = ApplicationContext(project_root=self.root, config_path=cfg_path)
        return self._test_impact_service.run_test_impact_analysis(
            context=ctx,
            config=cfg,
            base_ref=base_ref,
        )

    def export_report(self, format: str = "json") -> str:
        """Export project architecture report in specified format."""
        fmt = format.lower()
        if fmt == "dot":
            return self._report_service.format_dot(self.scan().graph)
        elif fmt == "mermaid":
            return self._report_service.format_mermaid(self.scan().graph)
        elif fmt == "sarif":
            active, _, _ = self.check()
            return self._report_service.format_sarif(active)
        elif fmt == "plain":
            active, _, _ = self.check()
            return self._report_service.format_plain_text(active)
        else:
            # JSON
            active, _, summary = self.check()
            return self._report_service.format_json(active, summary)

    @staticmethod
    def _normalize_contracts_raw(contracts_raw: Any) -> list[dict[str, Any]]:
        """Normalize list or grouped-dict TOML contract declarations into a list of dicts."""
        if isinstance(contracts_raw, dict):
            contracts_list: list[dict[str, Any]] = []
            for c_type, entries in contracts_raw.items():
                if isinstance(entries, list):
                    for entry in entries:
                        if isinstance(entry, dict):
                            item = dict(entry)
                            item.setdefault("type", c_type)
                            contracts_list.append(item)
                elif isinstance(entries, dict):
                    item = dict(entries)
                    item.setdefault("type", c_type)
                    contracts_list.append(item)
            return contracts_list
        if isinstance(contracts_raw, list):
            return [c for c in contracts_raw if isinstance(c, dict)]
        return []

    def add_or_update_contract(
        self,
        contract: dict[str, Any],
        *,
        replace_name: Optional[str] = None,
    ) -> None:
        """Validate and atomically add or update an individual contract without lost updates."""
        self._upsert_contract(contract, replace_name=replace_name, require_existing=False)

    def update_contract(
        self,
        contract_name: str,
        contract: dict[str, Any],
    ) -> bool:
        """Atomically update an existing contract by name, returning False if it does not exist."""
        return self._upsert_contract(contract, replace_name=contract_name, require_existing=True)

    def _upsert_contract(
        self,
        contract: dict[str, Any],
        *,
        replace_name: Optional[str] = None,
        require_existing: bool = False,
    ) -> bool:
        from buttress.configuration.validator import validate_configuration_semantics
        from buttress.utils.atomic_write import update_toml_transaction

        contract_name = contract.get("name")
        if not contract_name or not isinstance(contract_name, str) or not contract_name.strip():
            raise ConfigurationError("Contract 'name' must be a non-empty string.")

        # Validate required contract fields and severity before persisting to disk
        old_key = replace_name or contract_name
        c_type = contract.get("type", "")
        if not isinstance(c_type, str) or not c_type.strip():
            raise ConfigurationError("Contract 'type' must be a non-empty string.")
        severity = contract.get("severity", "error")
        if severity not in ("error", "warning", "info", "hint"):
            raise ConfigurationError(f"Invalid contract severity '{severity}'.")

        with self._lock:
            cfg_file = self.config_path or (self.root / "buttress.toml")
            if require_existing and not cfg_file.is_file():
                return False
            candidate_contract = dict(contract)
            candidate_cfg = ButtressConfig(
                contracts=[candidate_contract],
                plugins=list(self.config.plugins),
            )
            validate_configuration_semantics(
                candidate_cfg,
                config_path=cfg_file if cfg_file.is_file() else None,
                registry=self._contract_service.registry,
                allow_plugins=self._allow_plugins,
            )
            try:
                self._contract_service.registry.create_contract(candidate_contract)
            except ConfigurationError:
                raise
            except (TypeError, ValueError) as exc:
                raise ConfigurationError(f"Invalid contract configuration '{contract_name}': {exc}") from exc

            if not cfg_file.is_file():
                cfg_file.parent.mkdir(parents=True, exist_ok=True)
                cfg_file.write_text("", encoding="utf-8")

            updated = [False]

            def _modify(raw: dict[str, Any]) -> None:
                is_pyproject = cfg_file.name == "pyproject.toml"
                target_dict = raw

                if is_pyproject:
                    tool_section = raw.get("tool") if require_existing else raw.setdefault("tool", {})
                    if tool_section is None and require_existing:
                        return
                    if not isinstance(tool_section, dict):
                        raise ConfigurationError(
                            f"[tool] in '{cfg_file}' must be a TOML table.",
                            resource=str(cfg_file),
                        )

                    buttress_section = (
                        tool_section.get("buttress")
                        if require_existing
                        else tool_section.setdefault("buttress", {})
                    )
                    if buttress_section is None and require_existing:
                        return
                    if not isinstance(buttress_section, dict):
                        raise ConfigurationError(
                            f"[tool.buttress] in '{cfg_file}' must be a TOML table.",
                            resource=str(cfg_file),
                        )
                    target_dict = buttress_section

                contracts_raw = (
                    target_dict.get("contracts", [])
                    if require_existing
                    else target_dict.setdefault("contracts", [])
                )
                contracts_list = self._normalize_contracts_raw(contracts_raw)

                merged_data: Optional[dict[str, Any]] = None
                if require_existing:
                    existing_names = {
                        c["name"] for c in contracts_list if isinstance(c.get("name"), str)
                    }
                    if old_key not in existing_names and target_dict.get("includes"):
                        from buttress.configuration.loader import _load_merged_toml_dict

                        merged_data = _load_merged_toml_dict(
                            cfg_file.resolve(),
                            set(),
                            raw_override=raw,
                        )
                        existing_names |= {
                            c["name"]
                            for c in self._normalize_contracts_raw(merged_data.get("contracts", []))
                            if isinstance(c.get("name"), str)
                        }
                    if old_key not in existing_names:
                        return

                if self._profile:
                    if merged_data is None:
                        from buttress.configuration.loader import _load_merged_toml_dict

                        merged_data = _load_merged_toml_dict(
                            cfg_file.resolve(),
                            set(),
                            raw_override=raw,
                        )
                    profiles = merged_data.get("profiles", {})
                    profile_override = profiles.get(self._profile) if isinstance(profiles, dict) else None
                    if isinstance(profile_override, dict):
                        profile_contracts = self._normalize_contracts_raw(profile_override.get("contracts", []))
                        profile_contract_names = {
                            c["name"] for c in profile_contracts if isinstance(c.get("name"), str)
                        }
                        if contract_name in profile_contract_names or old_key in profile_contract_names:
                            colliding = old_key if old_key in profile_contract_names else contract_name
                            raise ConfigurationError(
                                f"Contract '{colliding}' is defined or overridden by active profile "
                                f"'{self._profile}' and cannot be modified through root-only contract CRUD. "
                                f"Edit [profiles.{self._profile}] in the profile configuration instead.",
                                resource=str(cfg_file),
                            )

                new_list = [
                    c for c in contracts_list
                    if c.get("name") not in (contract_name, old_key)
                ]
                new_list.append(dict(contract))
                target_dict["contracts"] = new_list
                updated[0] = True

            update_toml_transaction(cfg_file, _modify, skip_if_unchanged=require_existing)
            if not updated[0]:
                return False
            reload_ctx = ApplicationContext(
                project_root=self.root,
                config_path=cfg_file,
                allow_plugins=self._allow_plugins,
            )
            reloaded_cfg, resolved_cfg_path = resolve_project_configuration(
                reload_ctx,
                profile=self._profile,
                allow_plugins=self._allow_plugins,
            )
            self._apply_reloaded_config(reloaded_cfg, resolved_cfg_path)
            return True

    def delete_contract(self, contract_name: str) -> bool:
        """Remove a contract by name atomically across processes without lost updates."""
        from buttress.utils.atomic_write import update_toml_transaction

        with self._lock:
            cfg_file = self.config_path or (self.root / "buttress.toml")
            if not cfg_file.is_file():
                return False

            found = False
            missing_table = False

            def _modify(raw: dict[str, Any]) -> None:
                nonlocal found, missing_table
                target_dict = raw
                if cfg_file.name == "pyproject.toml":
                    tool = raw.get("tool")
                    if tool is None or (isinstance(tool, dict) and "buttress" not in tool):
                        missing_table = True
                        return
                    if not isinstance(tool, dict) or not isinstance(tool.get("buttress"), dict):
                        return
                    target_dict = tool["buttress"]

                contracts_raw = target_dict.get("contracts", [])
                contracts_list = self._normalize_contracts_raw(contracts_raw)

                initial_len = len(contracts_list)
                new_list = [c for c in contracts_list if c.get("name") != contract_name]
                if len(new_list) < initial_len:
                    found = True
                    target_dict["contracts"] = new_list

            update_toml_transaction(cfg_file, _modify, skip_if_unchanged=True)
            if missing_table:
                return False

            reload_ctx = ApplicationContext(
                project_root=self.root,
                config_path=cfg_file,
                allow_plugins=self._allow_plugins,
            )
            reloaded_cfg, resolved_cfg_path = resolve_project_configuration(
                reload_ctx,
                profile=self._profile,
                allow_plugins=self._allow_plugins,
            )
            self._apply_reloaded_config(reloaded_cfg, resolved_cfg_path)
            return found

    def save_contracts(self, contracts: list[dict[str, Any]]) -> None:
        """Update in-memory contracts and persist to buttress.toml or pyproject.toml atomically."""
        from buttress.utils.atomic_write import update_toml_transaction

        with self._lock:
            cfg_file = self.config_path or (self.root / "buttress.toml")
            if not cfg_file.is_file():
                cfg_file = self.root / "buttress.toml"
                cfg_file.parent.mkdir(parents=True, exist_ok=True)
                if not cfg_file.exists():
                    cfg_file.write_text("", encoding="utf-8")

            def _modify(raw: dict[str, Any]) -> None:
                if cfg_file.name == "pyproject.toml":
                    tool_section = raw.setdefault("tool", {})
                    if not isinstance(tool_section, dict):
                        raise ConfigurationError(
                            f"[tool] in '{cfg_file}' must be a TOML table.",
                            resource=str(cfg_file),
                        )

                    buttress_section = tool_section.setdefault("buttress", {})
                    if not isinstance(buttress_section, dict):
                        raise ConfigurationError(
                            f"[tool.buttress] in '{cfg_file}' must be a TOML table.",
                            resource=str(cfg_file),
                        )

                    buttress_section["contracts"] = list(contracts)
                else:
                    raw["contracts"] = list(contracts)

            update_toml_transaction(cfg_file, _modify)

            # Mutate in-memory state after successful durability
            self.config.contracts = list(contracts)
            self.config_path = cfg_file

    def get_stale_suppression_findings(self) -> list[Finding]:
        """Materialize stale or unmatched inline suppressions as remediable findings."""
        audit_res = self.audit_contracts()
        stale_list = audit_res.get("stale_suppressions", [])
        findings: list[Finding] = []
        for supp in stale_list:
            file_str = str(supp.get("file") or "").replace("\\", "/")
            line_no = int(supp.get("line") or 0)
            src_mod = str(supp.get("source_module") or "")
            if not file_str or line_no <= 0:
                continue
            rule_label = str(supp.get("rule_name") or "unknown")
            reason = str(supp.get("reason") or f"# buttress: ignore[{rule_label}]")
            fp = compute_finding_fingerprint(
                rule_name="unmatched_ignore_inline",
                contract_type="audit",
                source_module=src_mod or file_str,
                target_module=f"line:{line_no}:{rule_label}",
                relative_file_path=file_str,
            )
            findings.append(
                Finding(
                    id=f"unmatched_ignore_inline_{src_mod or 'module'}_{line_no}",
                    rule_name="unmatched_ignore_inline",
                    contract_type="audit",
                    severity=Severity.WARNING,
                    message=f"Unused or unmatched ignore directive '{reason}' for rule '{rule_label}'.",
                    location=SourceLocation(file_path=Path(file_str), line=line_no, column=0),
                    import_chain=(src_mod,) if src_mod else (),
                    guidance="Remove obsolete '# buttress: ignore' directive or correct the target rule name.",
                    fingerprint=fp,
                    details=dict(supp),
                )
            )
        return findings

    def evaluate_remediations(
        self,
        scope: str = "project",
        file_filter: Optional[str] = None,
        contract_filter: Optional[str] = None,
        rule_filter: Optional[str] = None,
        include_stale_suppressions: bool = False,
    ) -> RemediationPlan:
        """Evaluate architectural findings and compute remediation plan."""
        with self._lock:
            active_violations, _, _ = self.check()
            candidate_findings = list(active_violations)
            if include_stale_suppressions:
                candidate_findings.extend(self.get_stale_suppression_findings())
            remediation_service = self._remediation_service
        rem_scope = RemediationScope(scope) if scope in RemediationScope._value2member_map_ else RemediationScope.PROJECT
        return remediation_service.create_plan(
            findings=candidate_findings,
            project=self,
            scope=rem_scope,
            file_filter=file_filter,
            contract_filter=contract_filter,
            rule_filter=rule_filter,
        )

    def preview_remediation(self, finding_id: str) -> Optional[RemediationProposal]:
        """Generate diff preview for a specific finding."""
        with self._lock:
            active_violations, _, _ = self.check()
            matched = next((f for f in active_violations if f.id == finding_id), None)
            if not matched:
                matched = next((f for f in self.get_stale_suppression_findings() if f.id == finding_id), None)
            if not matched:
                return None
            remediation_service = self._remediation_service
        return remediation_service.evaluate_finding(matched, self)

    def apply_remediations(
        self,
        plan: Optional[RemediationPlan] = None,
        proposal_ids: Optional[Sequence[str]] = None,
        finding_id: Optional[str] = None,
        include_stale_suppressions: bool = False,
    ) -> tuple[TransactionRecord, VerificationResult]:
        """Apply approved remediation plan or individual finding fix with post-fix verification."""
        if plan is None:
            with self._lock:
                active_violations, _, _ = self.check()
                candidate_findings = list(active_violations)
                if finding_id:
                    matched = [f for f in candidate_findings if f.id == finding_id]
                    if not matched:
                        matched = [f for f in self.get_stale_suppression_findings() if f.id == finding_id]
                    candidate_findings = matched
                elif include_stale_suppressions:
                    candidate_findings.extend(self.get_stale_suppression_findings())
                remediation_service = self._remediation_service
            plan = remediation_service.create_plan(
                findings=candidate_findings,
                project=self,
                scope=RemediationScope.VIOLATION if finding_id else RemediationScope.PROJECT,
            )
        else:
            with self._lock:
                remediation_service = self._remediation_service

        return remediation_service.apply_plan(
            plan=plan,
            project=self,
            selected_proposal_ids=proposal_ids,
        )

    def rollback_remediation(self, tx_id: str) -> tuple[TransactionRecord, VerificationResult]:
        """Rollback an applied transaction by transaction ID."""
        with self._lock:
            remediation_service = self._remediation_service
        return remediation_service.rollback(tx_id, self)

    def get_remediation_history(self) -> list[TransactionRecord]:
        """Retrieve persistent remediation transaction history."""
        with self._lock:
            remediation_service = self._remediation_service
        return remediation_service.get_history()

    def get_remediation_rules(self) -> list[dict[str, Any]]:
        """List metadata for all active remediation rules."""
        with self._lock:
            rules = self._remediation_service.registry.list_rules()
        return [
            {
                "rule_id": r.rule_id,
                "name": r.name,
                "description": r.description,
                "supported_contract_types": list(r.supported_contract_types),
                "safety": r.safety.value,
            }
            for r in rules
        ]

    def audit_contracts(self) -> dict[str, Any]:
        """Audit configured contracts for contradictions, conflicts, and ineffectiveness."""
        with self._lock:
            if self._cached_scan is None:
                self.scan()
            assert self._cached_scan is not None
            known_modules = set(self._cached_scan.graph.nodes) if self._cached_scan.graph else set()

            contracts = self._contract_service.build_contracts(
                contract_dicts=self.config.contracts or [],
                module_policies=self.config.modules,
                deprecated_dependencies=self.config.deprecated_dependencies,
            )

            policies = []
            if self.config.modules:
                from buttress.domain.policy import ModulePolicy

                for m in self.config.modules:
                    policies.append(
                        ModulePolicy(
                            path=m.path,
                            depends_on=tuple(m.depends_on),
                            cannot_depend_on=tuple(m.cannot_depend_on),
                            visibility=tuple(m.visibility),
                            is_utility=m.is_utility,
                            is_unchecked=m.is_unchecked,
                            public_interface=tuple(m.public_interface) if m.public_interface else None,
                            exclusive_interface=m.exclusive_interface,
                            domain=m.domain,
                        )
                    )

            conflicts = self._contract_service.check_conflicts(contracts, module_policies=policies)
            ineffective = self._contract_service.check_ineffective_contracts(contracts, known_modules=known_modules)

            # Evaluate configured contracts to capture runtime failures and detect stale inline suppressions
            raw_findings: list[Finding] = []
            evaluation_errors: list[dict[str, str]] = []
            failed_rule_identifiers: set[str] = set()
            for c in contracts:
                try:
                    raw_findings.extend(c.evaluate(self._cached_scan.graph).findings)
                except Exception as exc:
                    c_name = getattr(c, "name", c.__class__.__name__)
                    c_type = str(getattr(c, "contract_type", "") or "")
                    logger.warning("Contract evaluation failed during audit for '%s' (%s): %s", c_name, c_type, exc)
                    evaluation_errors.append({
                        "contract": str(c_name),
                        "contract_type": c_type,
                        "error": f"{type(exc).__name__}: {exc}",
                    })
                    if c_name:
                        failed_rule_identifiers.add(str(c_name))
                    if c_type:
                        failed_rule_identifiers.add(c_type)

            stale_suppressions: list[dict[str, Any]] = []
            if self._cached_scan.suppressions:
                from buttress.domain.suppression import SuppressionManager

                supp_mgr = SuppressionManager(list(self._cached_scan.suppressions))
                supp_mgr.filter_findings(raw_findings)
                for s in supp_mgr.get_unmatched_suppressions():
                    # Avoid misclassifying active suppressions as stale when their target contract failed to evaluate
                    if evaluation_errors and (not s.rule_name or s.rule_name in failed_rule_identifiers):
                        continue
                    stale_suppressions.append({
                        "source_module": s.source_module,
                        "rule_name": s.rule_name,
                        "file": s.location.file_path.as_posix() if s.location else None,
                        "line": s.location.line if s.location else None,
                        "reason": s.reason,
                        "expired": s.is_expired(),
                    })

            return {
                "conflicts": conflicts,
                "ineffective": ineffective,
                "stale_suppressions": stale_suppressions,
                "evaluation_errors": evaluation_errors,
                "total_contracts": len(contracts),
                "healthy": (
                    len(conflicts) == 0
                    and len(ineffective) == 0
                    and len(stale_suppressions) == 0
                    and len(evaluation_errors) == 0
                ),
            }

    def check_external_dependencies(
        self,
        manifest_path: Optional[Path | str] = None,
        include_optional: bool = True,
        include_dev: bool = False,
        strict_conditional: bool = False,
    ) -> ExternalCheckResult:
        """Analyze third-party module imports against declared project requirements."""
        scan_result = self.scan()

        declared_deps: Optional[DeclaredDependencies] = None
        if manifest_path:
            raw = Path(manifest_path)
            m_path = raw.resolve() if raw.is_absolute() else (self.root / raw).resolve()
            try:
                m_path.relative_to(self.root)
            except ValueError as exc:
                raise SecurityTraversalError(
                    path=str(manifest_path),
                    base_dir=str(self.root),
                    reason=f"Manifest path '{manifest_path}' resolves outside project root '{self.root}'.",
                ) from exc
            parser = ManifestParser(self.root)
            declared_deps = parser.parse_file(m_path)

        return self._analysis_service.check_external_dependencies(
            scan_result=scan_result,
            declared_dependencies=declared_deps,
            workspace_root=self.root,
            include_optional=include_optional,
            include_dev=include_dev,
            strict_conditional=strict_conditional,
        )

    _ENV_OVERRIDE_MAP = {
        "strict": "BUTTRESS_STRICT",
        "include_type_checking": "BUTTRESS_INCLUDE_TYPE_CHECKING",
        "treat_warnings_as_errors": "BUTTRESS_TREAT_WARNINGS_AS_ERRORS",
        "cache_dir": "BUTTRESS_CACHE_DIR",
    }

    _EDITABLE_SETTING_KEYS = {
        "source_roots",
        "project_packages",
        "exclude_patterns",
        "include_type_checking",
        "include_external",
        "strict",
        "treat_warnings_as_errors",
        "cache_dir",
        "baseline_file",
        "includes",
        "plugins",
    }

    _RESCAN_REQUIRED_KEYS = {
        "source_roots",
        "project_packages",
        "exclude_patterns",
        "include_type_checking",
        "include_external",
        "plugins",
        "includes",
    }

    def _active_env_overrides(self) -> dict[str, dict[str, Any]]:
        overrides: dict[str, dict[str, Any]] = {}
        for key, env_name in self._ENV_OVERRIDE_MAP.items():
            if env_name in os.environ:
                raw_val = os.environ[env_name]
                effective: Any = raw_val if key == "cache_dir" else raw_val.lower() in ("1", "true", "yes")
                overrides[key] = {"env_var": env_name, "value": effective}
        return overrides

    def _safe_project_subpath(self, rel_or_abs: str, field_name: str) -> Path:
        raw = Path(rel_or_abs)
        resolved = raw.resolve() if raw.is_absolute() else (self.root / raw).resolve()
        try:
            resolved.relative_to(self.root)
        except ValueError as exc:
            from buttress.domain.exceptions import ConfigurationError

            raise ConfigurationError(
                f"Setting '{field_name}' path '{rel_or_abs}' must stay within project root '{self.root}'.",
                resource=str(rel_or_abs),
                remediation="Use a relative path inside the project repository.",
            ) from exc
        return resolved

    def get_settings_payload(self) -> dict[str, Any]:
        """Return effective settings, TOML persisted values, env overrides, and read-only metadata."""
        from buttress.configuration.loader import extract_buttress_section, load_raw_toml

        with self._lock:
            cfg_file = self.config_path or (self.root / "buttress.toml")
            config_exists = cfg_file.is_file()
            raw_section: dict[str, Any] = {}
            if config_exists:
                try:
                    raw_data = load_raw_toml(cfg_file)
                    raw_section = extract_buttress_section(raw_data, cfg_file)
                except Exception:
                    raw_section = {}

            persisted_values = {
                "source_roots": list(raw_section.get("source_roots", [])) if isinstance(raw_section.get("source_roots"), list) else [],
                "project_packages": list(raw_section.get("project_packages", [])) if isinstance(raw_section.get("project_packages"), list) else [],
                "exclude_patterns": list(raw_section.get("exclude_patterns", self.config.exclude_patterns)),
                "include_type_checking": bool(raw_section.get("include_type_checking", True)),
                "include_external": bool(raw_section.get("include_external", False)),
                "strict": bool(raw_section.get("strict", True)),
                "treat_warnings_as_errors": bool(raw_section.get("treat_warnings_as_errors", False)),
                "cache_dir": raw_section.get("cache_dir"),
                "baseline_file": raw_section.get("baseline_file"),
                "includes": list(raw_section.get("includes", [])),
                "plugins": list(raw_section.get("plugins", [])),
            }

            return {
                "config_file": str(cfg_file),
                "config_format": "pyproject.toml" if cfg_file.name == "pyproject.toml" else "buttress.toml",
                "config_exists": config_exists,
                "env_overrides": self._active_env_overrides(),
                "values": {
                    "source_roots": list(self.config.source_roots),
                    "project_packages": list(self.config.project_packages),
                    "exclude_patterns": list(self.config.exclude_patterns),
                    "include_type_checking": bool(self.config.include_type_checking),
                    "include_external": bool(self.config.include_external),
                    "strict": bool(self.config.strict),
                    "treat_warnings_as_errors": bool(self.config.treat_warnings_as_errors),
                    "cache_dir": self.config.cache_dir,
                    "baseline_file": self.config.baseline_file,
                    "includes": list(self.config.includes),
                    "plugins": list(self.config.plugins),
                },
                "persisted_values": persisted_values,
                "readonly": {
                    "project_name": self.name,
                    "project_root": str(self.root),
                    "source_roots_auto_discovered": not bool(raw_section.get("source_roots")),
                    "packages_auto_discovered": not bool(raw_section.get("project_packages")),
                    "cache_enabled": True,
                    "contracts_count": len(self.config.contracts or []),
                    "modules_count": len(self.config.modules or []),
                    "profiles": sorted(list((self.config.profiles or {}).keys())),
                    "analysis_engine": "AST + LibCST + Tarjan SCC",
                    "remediation_backup_dir": ".buttress/backups",
                    "remediation_history_file": ".buttress/remediation_history.json",
                },
            }

    def update_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        """Validate and persist editable Buttress configuration settings cleanly to TOML."""
        from buttress.configuration.loader import load_config
        from buttress.configuration.validator import validate_configuration_semantics
        from buttress.configuration.writer import (
            atomic_update_toml_preserving_comments,
            patch_toml_keys_preserving_comments,
        )
        from buttress.contracts.registry import ContractRegistry

        if not isinstance(updates, dict) or len(updates) == 0:
            raise ConfigurationError("At least one editable configuration setting must be provided.")

        unknown_or_ro = [k for k in updates.keys() if k not in self._EDITABLE_SETTING_KEYS]
        if unknown_or_ro:
            raise ConfigurationError(
                f"Setting(s) {unknown_or_ro} are read-only or unsupported and cannot be modified here."
            )

        with self._lock:
            env_overrides = self._active_env_overrides()
            current_snapshot = self.get_settings_payload()
            current_vals = current_snapshot["values"]

            normalized: dict[str, Any] = {}
            bool_keys = {"strict", "include_type_checking", "include_external", "treat_warnings_as_errors"}
            list_keys = {"source_roots", "project_packages", "exclude_patterns", "includes", "plugins"}
            opt_str_keys = {"cache_dir", "baseline_file"}

            for key, raw_val in updates.items():
                if key in bool_keys:
                    if not isinstance(raw_val, bool):
                        raise ConfigurationError(f"Setting '{key}' must be a boolean true/false value.")
                    if key in env_overrides and raw_val != env_overrides[key]["value"]:
                        env_name = env_overrides[key]["env_var"]
                        raise ConfigurationError(
                            f"Setting '{key}' is currently overridden by environment variable '{env_name}'."
                        )
                    normalized[key] = raw_val
                elif key in list_keys:
                    if not isinstance(raw_val, list) or not all(isinstance(item, str) for item in raw_val):
                        raise ConfigurationError(f"Setting '{key}' must be a list of strings.")
                    cleaned = [item.strip() for item in raw_val if item.strip()]
                    if key == "source_roots":
                        for root_entry in cleaned:
                            resolved_dir = self._safe_project_subpath(root_entry, "source_roots")
                            if not resolved_dir.is_dir():
                                raise ConfigurationError(
                                    f"Source root directory '{root_entry}' does not exist under project root."
                                )
                    elif key == "includes":
                        for inc_entry in cleaned:
                            resolved_inc = self._safe_project_subpath(inc_entry, "includes")
                            if not resolved_inc.is_file():
                                raise ConfigurationError(
                                    f"Included configuration file '{inc_entry}' does not exist."
                                )
                    normalized[key] = cleaned
                elif key in opt_str_keys:
                    if raw_val is None or (isinstance(raw_val, str) and not raw_val.strip()):
                        cleaned_str: Optional[str] = None
                    elif isinstance(raw_val, str):
                        cleaned_str = raw_val.strip()
                        self._safe_project_subpath(cleaned_str, key)
                    else:
                        raise ConfigurationError(f"Setting '{key}' must be a string path or null.")
                    if key in env_overrides and cleaned_str != env_overrides[key]["value"]:
                        env_name = env_overrides[key]["env_var"]
                        raise ConfigurationError(
                            f"Setting '{key}' is currently overridden by environment variable '{env_name}'."
                        )
                    normalized[key] = cleaned_str

            # Determine which keys actually changed relative to current effective values
            changed_keys = {k for k, v in normalized.items() if current_vals.get(k) != v}
            rescan_required = any(k in self._RESCAN_REQUIRED_KEYS for k in changed_keys)

            cfg_file = self.config_path or (self.root / "buttress.toml")
            is_pyproject = cfg_file.name == "pyproject.toml"
            original_text = cfg_file.read_text(encoding="utf-8") if cfg_file.is_file() else ""

            # Validate patched TOML before persisting to disk
            import sys
            if sys.version_info >= (3, 11):
                import tomllib
            else:
                import tomli as tomllib

            patched_text = patch_toml_keys_preserving_comments(
                original_text,
                normalized,
                is_pyproject=is_pyproject,
            )
            parsed_toml = cast(dict[str, Any], tomllib.loads(patched_text) if patched_text.strip() else {})
            candidate_cfg = load_config(
                cfg_file,
                profile=self._profile,
                raw_override=parsed_toml,
                validate_semantics=False,
                allow_plugins=self._allow_plugins,
            )

            test_registry = ContractRegistry(discover_entrypoints=True)
            if candidate_cfg.plugins:
                require_plugin_trust(
                    candidate_cfg.plugins,
                    allow_plugins=self._allow_plugins,
                    resource=str(cfg_file),
                )
                from buttress.plugins.loader import PluginLoader
                loader = PluginLoader(registry=test_registry, project_root=self.root)
                loader.load_all(candidate_cfg.plugins)

            validate_configuration_semantics(
                candidate_cfg,
                config_path=cfg_file,
                registry=test_registry,
                allow_plugins=self._allow_plugins,
            )

            # Persist atomically preserving comments and unrelated TOML sections
            atomic_update_toml_preserving_comments(cfg_file, normalized)

            # Reload active runtime project config cleanly preserving active profile
            reload_ctx = ApplicationContext(
                project_root=self.root,
                config_path=cfg_file,
                allow_plugins=self._allow_plugins,
            )
            reloaded_cfg, cfg_file = resolve_project_configuration(
                reload_ctx,
                profile=self._profile,
                allow_plugins=self._allow_plugins,
            )

            self._apply_reloaded_config(reloaded_cfg, cfg_file)

            if rescan_required or "cache_dir" in changed_keys:
                self._cached_scan = None

            return {
                "status": "saved",
                "rescan_required": rescan_required,
                "changed_keys": sorted(list(changed_keys)),
                "settings": self.get_settings_payload(),
            }


