"""REST API route handlers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from buttress.api.project import Project
from buttress.domain.exceptions import (
    ButtressError,
    ConfigurationError,
    PluginError,
    SecurityTraversalError,
    UnresolvedModuleError,
)
from buttress.remediation.transaction import (
    RemediationTransactionError,
    RollbackConflictError,
    StaleFileError,
)
from buttress.server.api.metadata import get_about_metadata, get_cli_reference, read_local_doc
from buttress.server.router import (
    Request,
    Response,
    Router,
    error_response,
    json_response,
    text_response,
)


def _json_bool(body: dict[str, Any], key: str) -> bool:
    value = body.get(key, False)
    if not isinstance(value, bool):
        raise ValueError(f"'{key}' must be a JSON boolean.")
    return value


def _parse_remediation_scope(raw_scope: Any) -> str:
    """Validate and normalize remediation scope strings."""
    if raw_scope is None:
        return "project"
    if not isinstance(raw_scope, str):
        raise ValueError(
            f"Invalid remediation scope type '{type(raw_scope).__name__}'. Expected one of: project, file, contract, violation."
        )
    scope = raw_scope.strip().lower()
    if scope not in ("project", "file", "contract", "violation"):
        raise ValueError(
            f"Invalid remediation scope '{scope}'. Expected one of: project, file, contract, violation."
        )
    return scope


def register_api_routes(router: Router, project: Project) -> None:
    """Register all API v1 endpoints onto router using provided Project context."""

    def active_config_file() -> Path:
        cfg_path = getattr(project, "config_path", None)
        return Path(cfg_path) if cfg_path else (project.project_root / "buttress.toml")

    def active_baseline_label() -> str:
        baseline_path = project.baseline_path
        try:
            return baseline_path.relative_to(project.project_root.resolve()).as_posix()
        except ValueError:
            return baseline_path.name

    @router.get("/api/v1/project")
    def get_project(req: Request) -> Response:
        """Return project metadata, discovered packages, and high-level counts."""
        try:
            # Ensure scan has run
            if project.graph is None:
                project.scan()

            graph = project.graph
            modules = list(graph.nodes) if graph else []
            edges_count = graph.edge_count if graph else 0

            # Compute package clusters
            packages = sorted(list({m.split(".")[0] for m in modules}))

            # Find cycles using Tarjan SCC
            cycles = graph.find_cycles() if graph else []

            # Check contracts count
            contracts = project.config.contracts or []
            cfg_file = active_config_file()

            return json_response({
                "project_name": project.name,
                "project_root": str(project.project_root),
                "config_file": cfg_file.name,
                "config_path": str(cfg_file),
                "source_roots": [str(sr) for sr in project.source_roots],
                "packages": packages,
                "total_modules": len(modules),
                "total_edges": edges_count,
                "total_contracts": len(contracts),
                "cycles_count": len(cycles),
                "cache_enabled": True,
                "baseline_file": active_baseline_label(),
            })
        except Exception as exc:
            return error_response(f"Failed to fetch project info: {exc}", status_code=500)

    @router.post("/api/v1/scan")
    def post_scan(req: Request) -> Response:
        """Trigger project scan and rebuild dependency graph."""
        try:
            force = (req.query_param("force", "false") or "false").lower() == "true"
            scan_res = project.scan(force=force)
            graph = project.graph
            modules = list(graph.nodes) if graph else []
            scanned_count = scan_res.scanned_files_count or (len(scan_res.project.modules) if scan_res.project else 0)
            return json_response({
                "status": "success",
                "scanned_files": scanned_count,
                "total_modules": len(modules),
                "total_edges": graph.edge_count if graph else 0,
            })
        except Exception as exc:
            return error_response(f"Scan failed: {exc}", status_code=500)

    @router.get("/api/v1/graph")
    def get_graph(req: Request) -> Response:
        """Return dependency graph nodes and edges with optional package or module filtering."""
        try:
            if project.graph is None:
                project.scan()
            graph = project.graph
            assert graph is not None

            pkg_filter = req.query_param("package")
            selected_module = req.query_param("module")

            # Gather modules
            modules = list(graph.nodes)
            if pkg_filter and pkg_filter != "all":
                modules = [m for m in modules if m == pkg_filter or m.startswith(f"{pkg_filter}.")]

            # If neighborhood around selected module is requested
            if selected_module and graph.has_node(selected_module):
                sub_modules = {selected_module}
                for imp in graph.direct_dependencies(selected_module):
                    sub_modules.add(imp)
                for dep in graph.direct_dependents(selected_module):
                    sub_modules.add(dep)
                modules = [m for m in modules if m in sub_modules]

            # Construct nodes
            nodes: list[dict[str, Any]] = []
            for mod in modules:
                direct_imports = graph.direct_dependencies(mod)
                direct_dependents = graph.direct_dependents(mod)
                ca = len(direct_dependents)
                ce = len(direct_imports)
                instability = (ce / (ca + ce)) if (ca + ce) > 0 else 0.0

                nodes.append({
                    "id": mod,
                    "label": mod.split(".")[-1],
                    "package": mod.split(".")[0],
                    "afferent_ca": ca,
                    "efferent_ce": ce,
                    "instability": round(instability, 2),
                })

            # Construct edges
            nodes_set = set(modules)
            edges: list[dict[str, Any]] = []
            for src, tgts in graph._forward.items():
                if src not in nodes_set:
                    continue
                for tgt, edge in tgts.items():
                    if tgt not in nodes_set:
                        continue
                    edges.append({
                        "id": f"{src}->{tgt}",
                        "source": src,
                        "target": tgt,
                        "weight": edge.count,
                        "is_type_checking": edge.is_type_checking_only,
                        "symbols": [site.symbol for site in edge.sites if site.symbol],
                    })

            # Find cycles to annotate nodes
            cycles = graph.find_cycles()
            cycle_nodes = {m for c in cycles for m in c}
            for n in nodes:
                n["in_cycle"] = n["id"] in cycle_nodes

            return json_response({
                "nodes": nodes,
                "edges": edges,
                "cycles": cycles,
            })
        except Exception as exc:
            return error_response(f"Failed to build graph: {exc}", status_code=500)

    @router.get("/api/v1/modules/{module_id}")
    def get_module(req: Request) -> Response:
        """Return deep inspector details for a specific module."""
        try:
            if project.graph is None:
                project.scan()
            graph = project.graph
            assert graph is not None

            module_id = req.path_params.get("module_id", "")
            if not graph.has_node(module_id):
                return error_response(f"Module '{module_id}' not found in project.", status_code=404)

            direct_imports = graph.direct_dependencies(module_id)
            direct_dependents = graph.direct_dependents(module_id)
            ca = len(direct_dependents)
            ce = len(direct_imports)

            # Find source file if available
            source_file_path = None
            if project._scan_result and project._scan_result.project:
                mod = project._scan_result.project.get_module(module_id)
                if mod and mod.primary_file:
                    source_file_path = str(mod.primary_file.path)

            cycles = graph.find_cycles()
            in_cycle = any(module_id in c for c in cycles)

            return json_response({
                "module_id": module_id,
                "package": module_id.split(".")[0],
                "file_path": source_file_path,
                "in_cycle": in_cycle,
                "afferent_ca": ca,
                "efferent_ce": ce,
                "instability": round(ce / (ca + ce), 2) if (ca + ce) > 0 else 0.0,
                "direct_imports": sorted(list(direct_imports)),
                "direct_dependents": sorted(list(direct_dependents)),
            })
        except Exception as exc:
            return error_response(f"Failed to fetch module details: {exc}", status_code=500)

    @router.get("/api/v1/cycles")
    def get_cycles(req: Request) -> Response:
        """Return circular dependencies computed by Tarjan's SCC algorithm."""
        try:
            if project.graph is None:
                project.scan()
            assert project.graph is not None
            cycles = project.graph.find_cycles()
            return json_response({"cycles": cycles, "count": len(cycles)})
        except Exception as exc:
            return error_response(f"Failed to compute cycles: {exc}", status_code=500)

    @router.get("/api/v1/contracts/types")
    def get_contract_types(req: Request) -> Response:
        """List all registered contract types with introspected metadata."""
        try:
            registry = getattr(project._contract_service, "registry", None)
            if registry is None:
                from buttress.contracts.registry import ContractRegistry
                registry = ContractRegistry()

            metadata_list = registry.list_metadata()
            return json_response({
                "types": [m.to_dict() for m in metadata_list],
                "count": len(metadata_list),
            })
        except Exception as exc:
            return error_response(f"Failed to fetch contract types: {exc}", status_code=500)

    @router.get("/api/v1/contracts/audit")
    def get_contract_audit(req: Request) -> Response:
        """Audit project contracts for contradictions, conflicts, and ineffectiveness."""
        try:
            audit_result = project.audit_contracts()
            return json_response(audit_result)
        except Exception as exc:
            return error_response(f"Contract audit failed: {exc}", status_code=500)

    @router.get("/api/v1/contracts")
    def get_contracts(req: Request) -> Response:
        """Return all declared architectural contracts and module policies."""
        try:
            contracts = project.config.contracts or []
            data: list[dict[str, Any]] = []
            for c in contracts:
                entry = {
                    "name": c.get("name", "UnnamedContract"),
                    "type": c.get("type", "CustomContract"),
                    "description": c.get("description", ""),
                    "severity": c.get("severity", "error"),
                }
                for k, v in c.items():
                    if k not in entry:
                        entry[k] = v
                data.append(entry)
            cfg_file = active_config_file()
            return json_response({
                "contracts": data,
                "count": len(data),
                "config_file": cfg_file.name,
                "config_path": str(cfg_file),
            })
        except Exception as exc:
            return error_response(f"Failed to fetch contracts: {exc}", status_code=500)

    @router.get("/api/v1/contracts/{contract_name}")
    def get_single_contract(req: Request) -> Response:
        """Fetch a specific architectural contract by name."""
        try:
            contract_name = req.path_params.get("contract_name", "")
            if contract_name == "types":
                return get_contract_types(req)
            if contract_name == "audit":
                return get_contract_audit(req)
            contracts = project.config.contracts or []
            matched = next((c for c in contracts if c.get("name") == contract_name), None)
            if not matched:
                return error_response(f"Contract '{contract_name}' not found", status_code=404, code="NOT_FOUND")
            return json_response(matched)
        except Exception as exc:
            return error_response(f"Failed to fetch contract: {exc}", status_code=500)

    @router.post("/api/v1/contracts")
    def post_contracts(req: Request) -> Response:
        """Create or update a contract definition."""
        try:
            try:
                body = req.json()
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                return error_response(f"Invalid JSON request body: {exc}", status_code=400)
            if not isinstance(body, dict):
                return error_response("Request body must be a JSON object", status_code=400)
            name = body.get("name")
            if not name or not isinstance(name, str) or not name.strip():
                return error_response("Contract 'name' must be a non-empty string", status_code=400)
            ctype = body.get("type", "forbidden")
            if not isinstance(ctype, str) or not ctype.strip():
                return error_response("Contract 'type' must be a non-empty string", status_code=400)
            severity = body.get("severity", "error")
            if severity not in ("error", "warning", "info", "hint"):
                return error_response(f"Invalid severity '{severity}'", status_code=400)

            new_contract = {
                "name": name.strip(),
                "type": ctype.strip(),
                "description": body.get("description", ""),
                "severity": severity,
            }
            for k, v in body.items():
                if k not in new_contract:
                    new_contract[k] = v

            project.add_or_update_contract(new_contract)
            return json_response({"status": "created", "contract": new_contract}, status_code=201)
        except (ConfigurationError, ValueError) as exc:
            return error_response(f"Invalid contract configuration: {exc}", status_code=400)
        except Exception as exc:
            return error_response(f"Failed to create contract: {exc}", status_code=500)

    @router.delete("/api/v1/contracts/{contract_name}")
    def delete_contract(req: Request) -> Response:
        """Delete an architectural contract by name."""
        try:
            contract_name = req.path_params.get("contract_name", "")
            deleted = project.delete_contract(contract_name)
            if not deleted:
                return error_response(f"Contract '{contract_name}' not found", status_code=404, code="NOT_FOUND")

            return json_response({"status": "deleted", "contract_name": contract_name})
        except Exception as exc:
            return error_response(f"Failed to delete contract: {exc}", status_code=500)

    @router.put("/api/v1/contracts/{contract_name}")
    def put_contract(req: Request) -> Response:
        """Update an architectural contract by name."""
        try:
            contract_name = req.path_params.get("contract_name", "")
            try:
                body = req.json()
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                return error_response(f"Invalid JSON request body: {exc}", status_code=400)
            if not isinstance(body, dict):
                return error_response("Request body must be a JSON object", status_code=400)

            name = body.get("name") or contract_name
            if not name or not isinstance(name, str) or not name.strip():
                return error_response("Contract 'name' must be a non-empty string", status_code=400)
            ctype = body.get("type", "forbidden")
            if not isinstance(ctype, str) or not ctype.strip():
                return error_response("Contract 'type' must be a non-empty string", status_code=400)
            severity = body.get("severity", "error")
            if severity not in ("error", "warning", "info", "hint"):
                return error_response(f"Invalid severity '{severity}'", status_code=400)

            updated_contract = {
                "name": name.strip(),
                "type": ctype.strip(),
                "description": body.get("description", ""),
                "severity": severity,
            }
            for k, v in body.items():
                if k not in updated_contract:
                    updated_contract[k] = v

            updated = project.update_contract(contract_name, updated_contract)
            if not updated:
                return error_response(
                    f"Contract '{contract_name}' not found", status_code=404, code="NOT_FOUND"
                )
            return json_response({"status": "updated", "contract": updated_contract}, status_code=200)
        except (ConfigurationError, ValueError) as exc:
            return error_response(f"Invalid contract configuration: {exc}", status_code=400)
        except Exception as exc:
            return error_response(f"Failed to update contract: {exc}", status_code=500)

    @router.get("/api/v1/violations/{finding_id}")
    def get_violation(req: Request) -> Response:
        """Deep diagnostic view for a specific architectural violation finding."""
        try:
            finding_id = req.path_params.get("finding_id", "")
            active_violations, suppressed_violations, _ = project.check()
            all_findings = active_violations + suppressed_violations

            matched = next(
                (f for f in all_findings if getattr(f, "id", None) == finding_id or getattr(f, "finding_id", None) == finding_id),
                None,
            )
            if not matched:
                return error_response(f"Violation '{finding_id}' not found", status_code=404, code="NOT_FOUND")

            chain = list(getattr(matched, "import_chain", ())) or list(getattr(matched, "dependency_chain", ()))
            importer = chain[0] if chain else getattr(matched, "importer", "")
            imported = chain[-1] if len(chain) > 1 else getattr(matched, "imported", "")

            return json_response({
                "id": getattr(matched, "id", getattr(matched, "finding_id", "")),
                "rule_name": matched.rule_name,
                "severity": matched.severity.value if hasattr(matched.severity, "value") else str(matched.severity),
                "importer": importer,
                "imported": imported,
                "message": matched.message,
                "location": {
                    "file": str(matched.location.file_path) if matched.location and matched.location.file_path else "",
                    "line": matched.location.line if matched.location else None,
                    "column": matched.location.column if matched.location else None,
                } if matched.location else None,
                "dependency_chain": chain,
                "remediation_hint": getattr(matched, "guidance", getattr(matched, "remediation_hint", "")),
                "is_suppressed": matched in suppressed_violations,
            })
        except UnresolvedModuleError as exc:
            return error_response(f"Analysis incomplete: {exc}", status_code=422, code="ANALYSIS_INCOMPLETE")
        except Exception as exc:
            return error_response(f"Failed to fetch violation details: {exc}", status_code=500)

    @router.post("/api/v1/check")
    def post_check(req: Request) -> Response:
        """Execute full architecture evaluation against contracts and policies."""
        try:
            apply_baseline = False
            if req.body_bytes:
                try:
                    body = req.json()
                except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                    return error_response(f"Invalid JSON request body: {exc}", status_code=400)
                if not isinstance(body, dict):
                    return error_response("Request body must be a JSON object", status_code=400)
                try:
                    apply_baseline = _json_bool(body, "apply_baseline")
                except ValueError as exc:
                    return error_response(str(exc), status_code=400, code="BAD_REQUEST")

            active_violations, suppressed_violations, summary = project.check()
            baselined_count = 0
            if apply_baseline and project.baseline is not None:
                cmp = project.compare_baseline(active_violations)
                baselined_count = len(cmp.retained_findings)
                active_violations = cmp.new_findings

            def serialize_finding(f: Any) -> dict[str, Any]:
                chain = list(getattr(f, "import_chain", ())) or list(getattr(f, "dependency_chain", ()))
                importer = chain[0] if chain else getattr(f, "importer", "")
                imported = chain[-1] if len(chain) > 1 else getattr(f, "imported", "")
                return {
                    "id": getattr(f, "id", getattr(f, "finding_id", "")),
                    "rule_name": f.rule_name,
                    "severity": f.severity.value if hasattr(f.severity, "value") else str(f.severity),
                    "importer": importer,
                    "imported": imported,
                    "message": f.message,
                    "location": {
                        "file": str(f.location.file_path) if f.location and f.location.file_path else "",
                        "line": f.location.line if f.location else None,
                        "column": f.location.column if f.location else None,
                    } if f.location else None,
                    "dependency_chain": chain,
                    "remediation_hint": getattr(f, "guidance", getattr(f, "remediation_hint", "")),
                }

            failing_severities = (
                {"error", "warning"} if project.config.treat_warnings_as_errors else {"error"}
            )
            active_failing = [
                f for f in active_violations
                if (f.severity.value if hasattr(f.severity, "value") else str(f.severity)) in failing_severities
            ]
            return json_response({
                "passed": len(active_failing) == 0,
                "active_violations": [serialize_finding(f) for f in active_violations],
                "suppressed_violations": [serialize_finding(f) for f in suppressed_violations],
                "active_count": len(active_violations),
                "suppressed_count": len(suppressed_violations),
                "baseline_applied": apply_baseline,
                "baselined_count": baselined_count,
            })
        except UnresolvedModuleError as exc:
            return error_response(f"Analysis incomplete: {exc}", status_code=422, code="ANALYSIS_INCOMPLETE")
        except Exception as exc:
            return error_response(f"Check failed: {exc}", status_code=500)

    @router.get("/api/v1/baseline")
    def get_baseline(req: Request) -> Response:
        """Return baseline file status, metadata, and all stored entry records."""
        try:
            baseline = project.baseline
            baseline_file = active_baseline_label()
            if baseline is None:
                return json_response({
                    "exists": False,
                    "count": 0,
                    "created_at": None,
                    "baseline_file": baseline_file,
                    "entries": [],
                })
            return json_response({
                "exists": True,
                "count": len(baseline.entries),
                "created_at": baseline.generated_at,
                "baseline_file": baseline_file,
                "entries": [e.to_dict() for e in baseline.entries.values()],
            })
        except ConfigurationError as exc:
            return error_response(exc.message, status_code=400, code=exc.error_code)
        except Exception as exc:
            return error_response(f"Failed to fetch baseline: {exc}", status_code=500)

    @router.post("/api/v1/baseline")
    def post_baseline(req: Request) -> Response:
        """Create or update baseline file from current violations."""
        try:
            baseline = project.create_baseline()
            return json_response({
                "status": "success",
                "count": len(baseline.entries),
                "baseline_file": active_baseline_label(),
                "entries": [e.to_dict() for e in baseline.entries.values()],
            })
        except UnresolvedModuleError as exc:
            return error_response(f"Analysis incomplete: {exc}", status_code=422, code="ANALYSIS_INCOMPLETE")
        except ConfigurationError as exc:
            return error_response(exc.message, status_code=400, code=exc.error_code)
        except Exception as exc:
            return error_response(f"Failed to create baseline: {exc}", status_code=500)

    @router.get("/api/v1/baseline/diff")
    def get_baseline_diff(req: Request) -> Response:
        """Compare current violations against baseline to identify drift and resolved technical debt."""
        try:
            active_violations, _, _ = project.check()
            diff = project.compare_baseline(active_violations)
            return json_response({
                "has_drift": diff.has_drift,
                "new_violations_count": len(diff.new_findings),
                "resolved_violations_count": len(diff.resolved_entries),
                "unchanged_violations_count": len(diff.retained_findings),
                "new_violations": [
                    {
                        "id": getattr(f, "id", ""),
                        "rule_name": f.rule_name,
                        "source": getattr(f, "source_module", ""),
                        "target": getattr(f, "target_module", ""),
                        "message": f.message,
                        "location": str(f.location.file_path) if f.location and f.location.file_path else "",
                    }
                    for f in diff.new_findings
                ],
                "resolved_entries": [e.to_dict() for e in diff.resolved_entries],
            })
        except UnresolvedModuleError as exc:
            return error_response(f"Analysis incomplete: {exc}", status_code=422, code="ANALYSIS_INCOMPLETE")
        except ConfigurationError as exc:
            return error_response(exc.message, status_code=400, code=exc.error_code)
        except Exception as exc:
            return error_response(f"Failed to compute baseline diff: {exc}", status_code=500)

    @router.get("/api/v1/sync/preview")
    def get_sync_preview(req: Request) -> Response:
        """Preview dependency synchronization proposals."""
        try:
            proposals, changed = project.sync(dry_run=True)
            return json_response({
                "proposals": proposals,
                "changed": changed,
                "config_file": active_config_file().name,
            })
        except Exception as exc:
            return error_response(f"Failed to preview sync: {exc}", status_code=500)

    @router.post("/api/v1/sync/apply")
    def post_sync_apply(req: Request) -> Response:
        """Apply dependency synchronization proposals atomically to configuration."""
        try:
            proposals, changed = project.sync(dry_run=False)
            return json_response({
                "status": "applied",
                "changed": changed,
                "proposals": proposals,
                "config_file": active_config_file().name,
            })
        except Exception as exc:
            return error_response(f"Failed to apply sync: {exc}", status_code=500)

    @router.get("/api/v1/test-impact")
    def get_test_impact(req: Request) -> Response:
        """Compute impacted test files based on Git working tree diff."""
        try:
            impact_res = project.analyze_test_impact()
            return json_response({
                "is_git": impact_res.is_git_repository,
                "all_tests_triggered": impact_res.run_all_tests,
                "reason": impact_res.reason,
                "changed_modules": sorted(list(impact_res.changed_modules)),
                "impacted_modules": sorted(list(impact_res.impacted_modules)),
                "impacted_tests": sorted([str(p) for p in impact_res.impacted_test_files]),
            })
        except Exception as exc:
            return error_response(f"Failed to analyze test impact: {exc}", status_code=500)

    @router.get("/api/v1/reports/export")
    def get_report_export(req: Request) -> Response:
        """Generate and export reports in standard formats."""
        try:
            fmt = (req.query_param("format", "json") or "json").lower()
            if fmt == "json":
                content = project.export_report("json")
                return json_response(json.loads(content))
            elif fmt == "sarif":
                content = project.export_report("sarif")
                return text_response(content, content_type="application/sarif+json")
            elif fmt == "dot":
                content = project.export_report("dot")
                return text_response(content, content_type="text/vnd.graphviz")
            elif fmt == "mermaid":
                content = project.export_report("mermaid")
                return text_response(content, content_type="text/plain")
            elif fmt == "plain":
                content = project.export_report("plain")
                return text_response(content, content_type="text/plain")
            else:
                return error_response(f"Unsupported format: {fmt}", status_code=400)
        except Exception as exc:
            return error_response(f"Failed to export report: {exc}", status_code=500)

    @router.get("/api/v1/health")
    def get_health(req: Request) -> Response:
        """Return documented architectural health metrics and stability indexes."""
        try:
            if project.graph is None:
                project.scan()
            assert project.graph is not None

            graph = project.graph
            modules = list(graph.nodes)
            total_m = graph.node_count
            cycles = graph.find_cycles()
            cyclic_nodes = {m for c in cycles for m in c}

            # Calculate package instability index
            pkg_instabilities: dict[str, float] = {}
            packages = list({m.split(".")[0] for m in modules})
            for pkg in packages:
                pkg_mods = {m for m in modules if m == pkg or m.startswith(f"{pkg}.")}
                ca = sum(len(graph.direct_dependents(m) - pkg_mods) for m in pkg_mods)
                ce = sum(len(graph.direct_dependencies(m) - pkg_mods) for m in pkg_mods)
                i = (ce / (ca + ce)) if (ca + ce) > 0 else 0.0
                pkg_instabilities[pkg] = round(i, 3)

            # Cycle density: ratio of nodes in cycles to total nodes
            cycle_density = round(len(cyclic_nodes) / total_m, 3) if total_m > 0 else 0.0

            return json_response({
                "total_modules": total_m,
                "total_edges": graph.edge_count,
                "circular_cycles": len(cycles),
                "cyclic_nodes_count": len(cyclic_nodes),
                "cycle_density": cycle_density,
                "package_instability": pkg_instabilities,
                "formulas": {
                    "instability": "I = Ce / (Ca + Ce), where Ce is efferent coupling (outgoing) and Ca is afferent (incoming)",
                    "cycle_density": "ratio of cyclic modules to total modules in the graph",
                },
            })
        except Exception as exc:
            return error_response(f"Failed to compute health: {exc}", status_code=500)

    @router.get("/api/v1/dependencies/external")
    def get_external_dependencies(req: Request) -> Response:
        """Analyze third-party external dependencies against declared manifests."""
        try:
            include_opt = (req.query_param("include_optional", "true") or "true").lower() == "true"
            include_dev = (req.query_param("include_dev", "false") or "false").lower() == "true"
            strict_cond = (req.query_param("strict_conditional", "false") or "false").lower() == "true"
            manifest = req.query_param("manifest")

            res = project.check_external_dependencies(
                manifest_path=manifest,
                include_optional=include_opt,
                include_dev=include_dev,
                strict_conditional=strict_cond,
            )
            return json_response(res.to_dict())
        except SecurityTraversalError as exc:
            return error_response(exc.message, status_code=403, code=exc.error_code)
        except ConfigurationError as exc:
            return error_response(exc.message, status_code=400, code=exc.error_code)
        except Exception as exc:
            return error_response(f"External dependency check failed: {exc}", status_code=500)

    @router.get("/api/v1/dependencies/path")
    def get_dependency_path(req: Request) -> Response:
        """Compute shortest directed import path between two modules."""
        try:
            source = (req.query_param("source") or "").strip()
            target = (req.query_param("target") or "").strip()
            if not source or not target:
                return error_response("Query parameters 'source' and 'target' are required.", status_code=400)

            if project.graph is None:
                project.scan()
            graph = project.graph
            assert graph is not None

            chain = graph.find_shortest_chain(source, target)
            if not chain:
                return json_response({
                    "source": source,
                    "target": target,
                    "connected": False,
                    "length": 0,
                    "chain": [],
                    "edges": [],
                })

            edges_info: list[dict[str, Any]] = []
            for i in range(len(chain) - 1):
                s = chain[i]
                t = chain[i + 1]
                edge = graph.get_edge(s, t)
                first_site = edge.sites[0] if edge and edge.sites else None
                edges_info.append({
                    "source": s,
                    "target": t,
                    "count": edge.count if edge else 1,
                    "file": first_site.location.file_path.as_posix() if first_site and first_site.location else "",
                    "line": first_site.location.line if first_site and first_site.location else None,
                })

            return json_response({
                "source": source,
                "target": target,
                "connected": True,
                "length": max(0, len(chain) - 1),
                "chain": chain,
                "edges": edges_info,
            })
        except Exception as exc:
            return error_response(f"Failed to compute dependency path: {exc}", status_code=500)

    # ==========================================
    # Auto-Remediation Endpoints
    # ==========================================

    @router.get("/api/v1/remediations/rules")
    def get_remediation_rules(req: Request) -> Response:
        """List all active remediation rules with capability and safety metadata."""
        try:
            rules = project.get_remediation_rules()
            return json_response({"rules": rules, "count": len(rules)})
        except Exception as exc:
            return error_response(f"Failed to fetch remediation rules: {exc}", status_code=500)

    @router.get("/api/v1/remediations/plan")
    def get_remediation_plan(req: Request) -> Response:
        """Evaluate architectural findings and compute remediation proposals and conflict matrix."""
        try:
            try:
                scope = _parse_remediation_scope(req.query_param("scope", "project"))
            except ValueError as exc:
                return error_response(str(exc), status_code=400, code="BAD_REQUEST")
            file_filter = (req.query_param("file") or "").strip() or None
            contract_filter = (req.query_param("contract") or "").strip() or None
            rule_filter = (req.query_param("rule") or "").strip() or None
            if scope == "file" and not file_filter:
                return error_response("'file' is required when scope is 'file'.", status_code=400, code="BAD_REQUEST")
            if scope == "contract" and not contract_filter:
                return error_response("'contract' is required when scope is 'contract'.", status_code=400, code="BAD_REQUEST")
            include_stale = (req.query_param("include_stale", "false") or "false").lower() == "true"

            plan = project.evaluate_remediations(
                scope=scope,
                file_filter=file_filter,
                contract_filter=contract_filter,
                rule_filter=rule_filter,
                include_stale_suppressions=include_stale,
            )
            return json_response(plan.to_dict())
        except UnresolvedModuleError as exc:
            return error_response(f"Analysis incomplete: {exc}", status_code=422, code="ANALYSIS_INCOMPLETE")
        except Exception as exc:
            return error_response(f"Failed to compute remediation plan: {exc}", status_code=500)

    @router.get("/api/v1/remediations/preview/{finding_id}")
    def get_remediation_preview(req: Request) -> Response:
        """Generate detailed source-code diff preview for a specific finding."""
        try:
            finding_id = req.path_params.get("finding_id", "")
            proposal = project.preview_remediation(finding_id)
            if not proposal:
                return error_response(f"Violation '{finding_id}' not found or has no proposal", status_code=404, code="NOT_FOUND")
            return json_response(proposal.to_dict())
        except UnresolvedModuleError as exc:
            return error_response(f"Analysis incomplete: {exc}", status_code=422, code="ANALYSIS_INCOMPLETE")
        except Exception as exc:
            return error_response(f"Failed to generate preview: {exc}", status_code=500)

    @router.post("/api/v1/remediations/apply")
    def post_remediation_apply(req: Request) -> Response:
        """Apply approved remediation proposal(s) under atomic transaction with post-fix verification."""
        try:
            try:
                body = req.json()
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                return error_response(f"Invalid JSON request body: {exc}", status_code=400, code="BAD_REQUEST")
            if body is None:
                body = {}
            if not isinstance(body, dict):
                return error_response("Request body must be a JSON object", status_code=400, code="BAD_REQUEST")
            finding_id = body.get("finding_id")
            if finding_id is not None and (not isinstance(finding_id, str) or not finding_id.strip()):
                return error_response("'finding_id' must be a non-empty string.", status_code=400, code="BAD_REQUEST")
            selected_ids = body.get("selected_proposal_ids")
            if selected_ids is not None:
                if not isinstance(selected_ids, list) or any(
                    not isinstance(pid, str) or not pid.strip() for pid in selected_ids
                ):
                    return error_response(
                        "'selected_proposal_ids' must be a list of non-empty strings.",
                        status_code=400,
                        code="BAD_REQUEST",
                    )
            try:
                scope = _parse_remediation_scope(body.get("scope", "project"))
                include_stale = _json_bool(body, "include_stale")
                safe_only = _json_bool(body, "safe_only")
            except ValueError as exc:
                return error_response(str(exc), status_code=400, code="BAD_REQUEST")

            file_filter = body.get("file")
            if file_filter is not None:
                if not isinstance(file_filter, str) or not file_filter.strip():
                    return error_response("'file' must be a non-empty string.", status_code=400, code="BAD_REQUEST")
                file_filter = file_filter.strip()
            contract_filter = body.get("contract")
            if contract_filter is not None:
                if not isinstance(contract_filter, str) or not contract_filter.strip():
                    return error_response("'contract' must be a non-empty string.", status_code=400, code="BAD_REQUEST")
                contract_filter = contract_filter.strip()
            rule_filter = body.get("rule")
            if rule_filter is not None:
                if not isinstance(rule_filter, str) or not rule_filter.strip():
                    return error_response("'rule' must be a non-empty string.", status_code=400, code="BAD_REQUEST")
                rule_filter = rule_filter.strip()

            if scope == "file" and not file_filter:
                return error_response("'file' is required when scope is 'file'.", status_code=400, code="BAD_REQUEST")
            if scope == "contract" and not contract_filter:
                return error_response("'contract' is required when scope is 'contract'.", status_code=400, code="BAD_REQUEST")

            if finding_id and not safe_only:
                # Apply single finding remediation
                record, verification = project.apply_remediations(finding_id=finding_id)
            else:
                # Apply plan (Fix All or selected IDs)
                plan = project.evaluate_remediations(
                    scope=scope,
                    file_filter=file_filter,
                    contract_filter=contract_filter,
                    rule_filter=rule_filter,
                    include_stale_suppressions=include_stale,
                )
                if safe_only:
                    # Validate and apply the same plan, even for a single finding.
                    safe_ids = [
                        p.proposal_id for p in plan.safe_eligible_proposals
                        if finding_id is None or p.finding_id == finding_id
                    ]
                    if selected_ids is None:
                        selected_ids = safe_ids
                    if (finding_id and not safe_ids) or not set(selected_ids).issubset(safe_ids):
                        return error_response(
                            "'safe_only' requires eligible safe proposals.",
                            status_code=400,
                            code="BAD_REQUEST",
                        )
                record, verification = project.apply_remediations(plan=plan, proposal_ids=selected_ids)

            return json_response({
                "status": "applied",
                "transaction": record.to_dict(),
                "verification": verification.to_dict(),
            })
        except UnresolvedModuleError as exc:
            return error_response(f"Analysis incomplete: {exc}", status_code=422, code="ANALYSIS_INCOMPLETE")
        except SecurityTraversalError as exc:
            return error_response(exc.message, status_code=403, code=exc.error_code)
        except StaleFileError as exc:
            return error_response(f"Remediation aborted: {exc}", status_code=409, code="STALE_FILE_CONFLICT")
        except RemediationTransactionError as exc:
            return error_response(f"Remediation transaction failed: {exc}", status_code=400, code="TRANSACTION_FAILED")
        except Exception as exc:
            return error_response(f"Remediation application failed: {exc}", status_code=500)

    @router.get("/api/v1/remediations/history")
    def get_remediation_history(req: Request) -> Response:
        """Retrieve persistent audit history of applied remediation transactions."""
        try:
            history = project.get_remediation_history()
            return json_response({
                "transactions": [t.to_dict() for t in history],
                "count": len(history),
            })
        except Exception as exc:
            return error_response(f"Failed to fetch remediation history: {exc}", status_code=500)

    @router.post("/api/v1/remediations/undo")
    def post_remediation_undo(req: Request) -> Response:
        """Safely rollback an applied remediation transaction by ID."""
        try:
            try:
                body = req.json()
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                return error_response(f"Invalid JSON request body: {exc}", status_code=400, code="BAD_REQUEST")
            if body is None:
                body = {}
            if not isinstance(body, dict):
                return error_response("Request body must be a JSON object", status_code=400, code="BAD_REQUEST")
            tx_id = body.get("tx_id")
            if not isinstance(tx_id, str) or not tx_id.strip():
                return error_response("Missing or invalid 'tx_id' parameter in request body", status_code=400, code="BAD_REQUEST")

            record, verification = project.rollback_remediation(tx_id)
            return json_response({
                "status": "rolled_back",
                "transaction": record.to_dict(),
                "verification": verification.to_dict(),
            })
        except SecurityTraversalError as exc:
            return error_response(exc.message, status_code=403, code=exc.error_code)
        except RollbackConflictError as exc:
            return error_response(f"Rollback aborted: {exc}", status_code=409, code="ROLLBACK_CONFLICT")
        except RemediationTransactionError as exc:
            return error_response(f"Rollback failed: {exc}", status_code=400, code="ROLLBACK_FAILED")
        except Exception as exc:
            return error_response(f"Rollback failed: {exc}", status_code=500)

    # ==========================================
    # Settings, Help & About Endpoints
    # ==========================================

    @router.get("/api/v1/settings")
    def get_settings(req: Request) -> Response:
        """Return editable settings, raw TOML values, env overrides, and read-only metadata."""
        try:
            return json_response(project.get_settings_payload())
        except Exception as exc:
            return error_response(f"Failed to load settings: {exc}", status_code=500)

    @router.put("/api/v1/settings")
    def put_settings(req: Request) -> Response:
        """Validate and persist editable Buttress configuration values cleanly to TOML."""
        try:
            try:
                body = req.json()
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                return error_response(f"Invalid JSON request body: {exc}", status_code=400, code="BAD_REQUEST")
            if not isinstance(body, dict):
                return error_response("Request body must be a JSON object.", status_code=400, code="BAD_REQUEST")

            result = project.update_settings(body)
            return json_response(result, status_code=200)
        except (ConfigurationError, PluginError, ValueError) as exc:
            return error_response(str(exc), status_code=400, code=getattr(exc, "error_code", "CFG_INVALID"))
        except ButtressError as exc:
            return error_response(exc.message, status_code=400, code=exc.error_code)
        except Exception as exc:
            return error_response(f"Failed to save settings: {exc}", status_code=500)

    @router.get("/api/v1/help/cli")
    def get_help_cli(req: Request) -> Response:
        """Return dynamic CLI command reference introspected from the live Click registry."""
        try:
            return json_response(get_cli_reference())
        except Exception as exc:
            return error_response(f"Failed to introspect CLI reference: {exc}", status_code=500)

    @router.get("/api/v1/about")
    def get_about(req: Request) -> Response:
        """Return verified product, version, docs, and developer metadata."""
        try:
            return json_response(get_about_metadata(project_root=project.root))
        except Exception as exc:
            return error_response(f"Failed to load application metadata: {exc}", status_code=500)

    @router.get("/api/v1/docs/{doc_id}")
    def get_local_doc(req: Request) -> Response:
        """Return markdown content of a repository documentation file if available locally."""
        try:
            doc_id = req.path_params.get("doc_id", "")
            doc_payload = read_local_doc(doc_id)
            if not doc_payload:
                return error_response(f"Documentation '{doc_id}' not found locally.", status_code=404, code="NOT_FOUND")
            return json_response(doc_payload)
        except Exception as exc:
            return error_response(f"Failed to read documentation: {exc}", status_code=500)

