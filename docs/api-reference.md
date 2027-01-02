# Public Python SDK and REST API Reference

Buttress exposes a high-level Python SDK under `buttress.api` and an embedded loopback REST API under `/api/v1/*` powering the `buttress show` Web UI. Both interfaces delegate directly to shared `ApplicationService` and `Project` orchestration primitives.

## 1. Public Python SDK (`buttress.api`)

All supported programmatic symbols are re-exported from `buttress.api`:

```python
from buttress.api import (
    Project,
    scan_project,
    build_dependency_graph,
    check_project,
    evaluate_contracts,
    check_external_dependencies,
    synchronize_dependencies,
    generate_baseline,
    compare_baseline,
)
```

### Using the `Project` Facade

```python
from pathlib import Path
from buttress.api import Project

project = Project.open(root=Path("."), config=None, profile=None, allow_plugins=None)

# 1. Incremental scan & coupling inspection
scan_res = project.scan(force=False)
graph = scan_res.graph
print("Modules:", graph.node_count, "Edges:", graph.edge_count)

# 2. Evaluate contracts + module policies and compare against baseline
active, suppressed, summary = project.check()
baseline_diff = project.compare_baseline(active)

# 3. Audit contract consistency (conflicts, ineffective rules, stale ignores)
audit = project.audit_contracts()

# 4. Plan LibCST remediations (optionally including stale inline ignore cleanups)
plan = project.evaluate_remediations(scope="project", include_stale_suppressions=True)

# 5. Export reports (json, sarif, dot, mermaid, plain)
sarif_json = project.export_report(format="sarif")
```

> **Configuration Mutations, Thread Safety & Precedence:** `Project` synchronizes configuration mutations, cached scan reads, and replaceable runtime services (`_contract_service`, `_remediation_service`, `scanner.cache_manager`) with `self._lock` (`RLock`), and `analyze_test_impact()` captures a deep-copied `ButtressConfig` snapshot before releasing the lock. Calling `scan(force=True)` reloads configuration from disk and refreshes `ContractService` / `RemediationService` when `plugins` change and resets `cache_manager` when `cache_dir` changes without unnecessary recreation when unchanged. `Project.update_settings()`, `Project.add_or_update_contract()`, and `Project.delete_contract()` persist changes only to the root configuration file (`buttress.toml` or `[tool.buttress]`) while validating and reloading the effective configuration across `includes`, the active `profile`, and environment overrides. `Project.add_or_update_contract()` checks transactionally under the configuration file lock and raises `ConfigurationError` before any disk write if the contract name (or `replace_name`) collides with a contract defined or overridden by the active `profile` (edit `[profiles.<name>]` directly instead). `Project.delete_contract()` returns `True` only when a contract entry is removed from the root configuration file; contracts defined solely in included files or `[profiles.<name>]` overlays return `False` without rewriting the root file.

### Functional Helpers Summary

| Function | Primary Arguments | Returns |
| --- | --- | --- |
| `scan_project(root, force=False, ...)` | `root: Path` | `ScanResult` containing graph, modules, imports, and unresolved counts |
| `build_dependency_graph(root, ...)` | `root: Path`, optional `allow_plugins: bool \| None` | `DependencyGraph` |
| `check_project(root, strict=None, allow_plugins=None, ...)` | `root: Path`, optional `strict: bool \| None`, optional `allow_plugins: bool \| None` | `CheckResult` summarizing contracts, violations, and suppressions (raises `UnresolvedModuleError` when strict mode is active and blocking unresolved imports exist, and `ConfigurationError` with `CFG_PLUGINS_UNTRUSTED` if repository plugins are configured without opt-in) |
| `evaluate_contracts(root, ...)` | `root: Path` | Tuple of `(active_violations, suppressed_violations, EvaluationSummary)` |
| `check_external_dependencies(root, manifest_path=None, include_optional=True, include_dev=False)` | `root: Path`, sandboxed `manifest_path` | `ExternalCheckResult` (`undeclared_modules`, `uninstalled_modules`) |
| `synchronize_dependencies(root, dry_run=True)` | `root: Path` | `(proposals_dict, changed_bool)` previewing or applying `[[modules]]` changes |
| `generate_baseline(root, ...)` | `root: Path` | `Baseline` written atomically to disk |
| `compare_baseline(root, findings, ...)` | `root: Path`, `findings` | `BaselineComparisonResult` (`new_findings`, `retained_findings`, `resolved_entries`) |

---

## 2. Local HTTP REST API (`/api/v1/*`)

The local server enforces loopback `Host` validation, loopback `Origin` CSRF validation, 10 MB body caps, and serialized access around `ButtressThreadingServer.api_lock`. All JSON error responses use consistent error envelopes (`{"error": {"code": "...", "message": "..."}}`).

### Workspace, Graph & Health Endpoints

| Method & Endpoint | Query / Body | Response Payload Highlights |
| --- | --- | --- |
| `GET /api/v1/project` | None | `project_name`, `project_root`, `config_file`, `config_path`, `source_roots`, `packages`, `total_modules`, `total_edges`, `total_contracts`, `cycles_count`, `cache_enabled` |
| `POST /api/v1/scan` | `?force=true|false` | Fresh scan summary (`files_scanned`, `cache_hits`, `cache_misses`, `modules_count`, `edges_count`, `duration_ms`) |
| `GET /api/v1/graph` | `?package=&module=` | `nodes` (with `id`, `package`, `afferent`, `efferent`, `instability`, `in_cycle`), `edges`, `packages` |
| `GET /api/v1/modules/{module_id}` | Path: dotted `module_id` | Coupling metrics, `file_path`, `direct_imports`, `direct_dependents`, `public_symbols` (`404` if unknown) |
| `GET /api/v1/cycles` | None | Strongly connected components (`cycles`, `count`) |
| `GET /api/v1/health` | None | `package_instability`, `cycle_density`, `contract_health_score`, `cache_stats` |

### Contracts & Violations Endpoints

| Method & Endpoint | Query / Body | Description |
| --- | --- | --- |
| `GET /api/v1/contracts` | None | List all declared contracts (`contracts`, `count`, `config_file`, `config_path`; each contract contains `name`, `type`, `description`, `severity`, and type fields) |
| `GET /api/v1/contracts/types` | None | Schema catalog (`contract_type`, `required_fields`, `optional_fields`, `is_builtin`; includes `exhaustive_ignores` and `unmatched_ignore_severity` on supported types) |
| `GET /api/v1/contracts/audit` | None | Contract consistency audit (`conflicts`, `ineffective`, `stale_suppressions`, `evaluation_errors`, `healthy`) |
| `GET /api/v1/contracts/{contract_name}` | Path: `contract_name` | Fetch one contract by exact name (`404` if absent) |
| `POST /api/v1/contracts` | JSON contract body | Create/update contract and persist cleanly to the active configuration file (`buttress.toml` or `pyproject.toml` `[tool.buttress]`, `201`) |
| `PUT /api/v1/contracts/{contract_name}` | JSON contract body | Update contract fields and validate schema/severity (`200` / `400`) |
| `DELETE /api/v1/contracts/{contract_name}` | Path: `contract_name` | Remove root-defined contract (`200` or `404`; contracts defined only in `includes` or active profiles are not deleted) |
| `POST /api/v1/check` | Optional `{ "apply_baseline": bool }` | Evaluate contracts and return `passed`, `active_count`, `suppressed_count`, `violations` |
| `GET /api/v1/violations/{finding_id}` | Path: `finding_id` | Diagnostic view (`rule_name`, `severity`, `importer`, `imported`, `dependency_chain`, `message`, `location`, `remediation_hint`, `is_suppressed`) |

### Dependencies, Remediation, Verification & Settings Endpoints

| Method & Endpoint | Parameters | Description |
| --- | --- | --- |
| `GET /api/v1/dependencies/external` | `?include_optional=&include_dev=&strict_conditional=&manifest=` | Third-party dependency audit (`manifest` restricted to `project_root`; returns `403` on traversal, `400` on invalid/missing manifests) |
| `GET /api/v1/dependencies/path` | `?source=&target=` | Shortest dependency chain between two modules |
| `GET /api/v1/remediations/rules` | None | List registered built-in and entry-point remediation rules |
| `GET /api/v1/remediations/plan` | `?scope=project|file|contract|violation&file=&contract=&rule=&include_stale=true|false` | Compute proposals, AST diffs, `safe_eligible_proposals_count`, and conflict reports (`400` on invalid scope, `422` `ANALYSIS_INCOMPLETE` on strict unresolved imports) |
| `GET /api/v1/remediations/preview/{finding_id}` | Path: `finding_id` | Preview unified diff and line-change counts for one finding (`404` when missing, `422` `ANALYSIS_INCOMPLETE` on strict unresolved imports) |
| `POST /api/v1/remediations/apply` | JSON `{ "finding_id": "...", "scope": "project|file|contract|violation", "file": "...", "contract": "...", "rule": "...", "selected_proposal_ids": [...], "safe_only": bool, "include_stale": bool }` | Execute transactional patch batch + verification (`file` required when `scope` is `file`, `contract` required when `scope` is `contract`; `200` / `400` / `403` / `409` / `422` `ANALYSIS_INCOMPLETE`) |
| `GET /api/v1/remediations/history` | None | Return `TransactionRecord` list sorted newest first |
| `POST /api/v1/remediations/undo` | JSON `{ "tx_id": "..." }` | Restore pre-fix backups atomically and mark transaction rolled back |
| `GET /api/v1/baseline` | None | Read active baseline metadata (`exists`, `count`, `created_at`, `baseline_file`, `entries`) |
| `POST /api/v1/baseline` | None (body ignored) | Create or refresh active baseline file atomically (`status`, `count`, `baseline_file`, `entries`) |
| `GET /api/v1/baseline/diff` | None | Compare current check results against saved baseline |
| `GET /api/v1/sync/preview` | None | Preview pending `[[modules]]` `depends_on` proposals (`proposals`, `changed`, `config_file`) |
| `POST /api/v1/sync/apply` | None (body ignored) | Write synchronized module policies to the active configuration file (`status`, `changed`, `proposals`, `config_file`) |
| `GET /api/v1/test-impact` | None | List modified files, impacted modules, and targeted pytest file paths |
| `GET /api/v1/reports/export` | `?format=json|sarif|dot|mermaid|plain` | Return rendered compliance artifact with download-ready MIME type |
| `GET /api/v1/settings` | None | Editable schema, current values, active `env_overrides`, and readonly runtime info |
| `PUT /api/v1/settings` | JSON `{ ...settings... }` | Validate editable keys against effective config (`includes`, active `profile`, env overrides) and persist comment-preserving TOML updates |
| `GET /api/v1/help/cli` | None | Live introspected Click CLI commands, flags, examples, and troubleshooting catalog |
| `GET /api/v1/about` | None | Verified package metadata (`version`, `license`, `git_commit`, developer links, GitHub docs URLs) |
| `GET /api/v1/docs/{doc_id}` | Path: `doc_id` | Read cataloged repository documentation markdown content (`DOC_CATALOG` allowlist) |

### Response & Error Envelopes

Successful API calls return HTTP `200` (or `201` on creation / `204` on preflight) with UTF-8 JSON payloads. Rejections use a structured error envelope:

```json
{
  "error": {
    "code": "FORBIDDEN",
    "message": "Cross-origin request rejected for security."
  }
}
```

Example `POST /api/v1/check` response:

```json
{
  "passed": false,
  "active_count": 1,
  "suppressed_count": 0,
  "violations": [
    {
      "id": "f4a9c2b1...",
      "rule_name": "Clean Layered Architecture",
      "contract_type": "layers",
      "severity": "error",
      "importer": "ecommerce.domain",
      "imported": "ecommerce.web",
      "message": "Module 'ecommerce.domain' cannot import upward layer 'ecommerce.web'.",
      "is_suppressed": false
    }
  ]
}
```
