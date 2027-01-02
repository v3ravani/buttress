"""Public interface contract implementation.

Enforces that external modules only consume explicitly exposed public interface symbols.
"""

from __future__ import annotations

import time
from typing import Any, Optional, Sequence

from buttress.contracts.base import (
    IgnoreRule,
    create_unmatched_ignore_findings,
    filter_ignored_edges,
)
from buttress.domain.contract import BaseContract, ContractResult
from buttress.domain.finding import Finding, Severity, compute_finding_fingerprint
from buttress.domain.graph import DependencyGraph


class PublicInterfaceContract(BaseContract):
    """Enforces public interface encapsulation for a designated module or package."""

    def __init__(
        self,
        name: str,
        *,
        module_path: str,
        public_interface: Sequence[str],
        exclusive: bool = True,
        ignore_imports: Optional[Sequence[str]] = None,
        unmatched_ignore_severity: Severity = Severity.WARNING,
        severity: Severity = Severity.ERROR,
        guidance: Optional[str] = None,
        rationale: Optional[str] = None,
        team_owner: Optional[str] = None,
    ) -> None:
        super().__init__(
            name,
            contract_type="public_interface",
            severity=severity,
            guidance=guidance,
            rationale=rationale,
            team_owner=team_owner,
        )
        self.ignore_imports = tuple(ignore_imports or ())
        self.unmatched_ignore_severity = unmatched_ignore_severity
        self.module_path = module_path.strip().strip(".")
        self.public_interface = set(public_interface)
        self.exclusive = exclusive

    def evaluate(self, graph: DependencyGraph, context: Any = None) -> ContractResult:
        """Validate that external modules only access declared public interface symbols."""
        start_time = time.time()
        findings: list[Finding] = []
        # Find all modules belonging to this interface package
        internal_nodes = {
            n for n in graph.nodes
            if n == self.module_path or n.startswith(f"{self.module_path}.")
        }

        ignore_rules = [IgnoreRule(rule) for rule in self.ignore_imports]
        graph = filter_ignored_edges(
            graph,
            ignore_rules,
            edge_in_scope=lambda src, tgt: tgt in internal_nodes and src not in internal_nodes,
        )

        for target_node in sorted(internal_nodes):
            importers = graph.direct_dependents(target_node)
            for importer in sorted(importers):
                # Importers within the package itself are internal and permitted
                if importer in internal_nodes:
                    continue

                edge = graph.get_edge(importer, target_node)
                if not edge:
                    continue

                for site in edge.sites:
                    imported_sym = site.symbol

                    # If imported_sym is provided, check if it is in the public interface
                    if imported_sym and imported_sym not in self.public_interface:
                        fp = compute_finding_fingerprint(
                            rule_name=self.name,
                            contract_type=self.contract_type,
                            source_module=importer,
                            target_module=target_node,
                            imported_symbol=imported_sym,
                            relative_file_path=site.location.file_path.as_posix(),
                        )
                        findings.append(
                            Finding(
                                id=f"interface_breach_{importer}_{target_node}_{imported_sym}",
                                rule_name=self.name,
                                contract_type=self.contract_type,
                                severity=self.severity,
                                message=f"Public interface breach: '{importer}' imports non-public symbol '{imported_sym}' from '{target_node}'.",
                                location=site.location,
                                import_chain=(importer, target_node),
                                guidance=self.guidance or f"Only symbols in public interface ({', '.join(sorted(self.public_interface))}) may be imported from '{self.module_path}'.",
                                rationale=self.rationale,
                                team_owner=self.team_owner,
                                fingerprint=fp,
                            )
                        )
                    elif self.exclusive and target_node != self.module_path:
                        rel_submodule = target_node[len(self.module_path) + 1:] if target_node.startswith(f"{self.module_path}.") else ""
                        if target_node in self.public_interface or (rel_submodule and rel_submodule in self.public_interface):
                            continue
                        # Direct import of internal submodule when interface is exclusive
                        fp = compute_finding_fingerprint(
                            rule_name=self.name,
                            contract_type=self.contract_type,
                            source_module=importer,
                            target_module=target_node,
                            imported_symbol=imported_sym,
                            relative_file_path=site.location.file_path.as_posix(),
                        )
                        finding_id = (
                            f"exclusive_interface_breach_{importer}_{target_node}_{imported_sym}"
                            if imported_sym
                            else f"exclusive_interface_breach_{importer}_{target_node}"
                        )
                        findings.append(
                            Finding(
                                id=finding_id,
                                rule_name=self.name,
                                contract_type=self.contract_type,
                                severity=self.severity,
                                message=f"Exclusive interface breach: '{importer}' directly imports internal submodule '{target_node}' instead of package root '{self.module_path}'.",
                                location=site.location,
                                import_chain=(importer, target_node),
                                guidance=self.guidance or f"Import from '{self.module_path}' instead of internal submodule '{target_node}'.",
                                rationale=self.rationale,
                                team_owner=self.team_owner,
                                fingerprint=fp,
                            )
                        )

        findings.extend(
            create_unmatched_ignore_findings(
                ignore_rules, self.name, self.contract_type, severity=self.unmatched_ignore_severity
            )
        )
        elapsed = time.time() - start_time
        has_error = any(f.severity == Severity.ERROR for f in findings)

        return ContractResult(
            contract_name=self.name,
            contract_type=self.contract_type,
            passed=not has_error,
            findings=tuple(findings),
            execution_time_seconds=elapsed,
        )

