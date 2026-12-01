# Buttress Demo Project Functional & E2E Audit (2026-12-01)

- **Commit:** `af540bef8839f6b805df33462d428d3de54c8220` (`af540be`)
- **Demo Root:** `demo/application` (left in `clean` state after all runs)

---

## 1. Scripted Demo Suites Executed

| Suite / Script | Exit Code | Observed Result | Artifact |
| --- | --- | --- | --- |
| `uv run python demo/scripts/validate_demo.py` | `0` | Clean + Corrupted + Remediation + API + Exports + Git Drift Impact all verified | `demo/results/validation_report.json` |
| `uv run python demo/scripts/validate_cli.py` | `0` | `28` CLI commands executed (`check`, `scan`, `contracts`, `graph`, `map`, `report`, `deadcode`, `cache`, `sync`, `fix`, `baseline`, negative exit-code checks) | `demo/results/cli_validation.json` |
| `C:\Python314\python.exe -m pytest demo/browser-tests/test_demo_browser.py -v` | `0` | **`4 passed in 50.23s`** | — |
| `uv run python demo/audit30nov/run_demo_validation.py` | `0` | `37` checks, AST classification, remediation SHA-256 roundtrip, `10` server checks, SDK strict & bad-profile checks | `demo/audit30nov/validation_evidence.json` |
| `uv run pytest demo/application/tests/test_acme_flow.py -v` | `0` | **`1 passed in 0.18s`** | — |

---

## 2. Detailed Demo Findings (`validation_report.json`)

### 2.1 Clean Scenario (`demo/application` on `clean`)
- `modules_count`: `34`
- `edges_count`: `69`
- `cycles`: `[]` (`0`)
- `active_violations`: `0`, `suppressed_violations`: `0`
- `contracts_evaluated`: `13`
- `missing_expected_clean_edges`: `[]`
- `false_positives`: `[]`
- `baseline_roundtrip_ok`: `true`

### 2.2 Corrupted Scenario
- `modules_count`: `35`
- `edges_count`: `77`
- `cycles`: `1` (`acme.auth -> acme.auth.permissions -> acme.shared -> acme.shared.utils -> acme.users.models -> acme.auth`)
- `total_active_findings`: `52` (`total_suppressed_findings`: `0`)
- `contracts_evaluated`: `13`, `contracts_failed`: `12`
- `expected_vs_actual`: Every expected violation (`VIO-01`, `VIO-02`, etc.) matched expected rule names, severities, and source lines.
- `audit_summary.stale_suppressions`: `1` (`# buttress: ignore[NoSuchRule]` in `src/acme/inventory/service.py:8`)

### 2.3 Remediation & Rollback Roundtrip
- `total_proposals`: `38` (`automatic_proposals`: `8`; rules: `lazy_import_wrapper`, `manual_architectural_redesign`, `remove_unused_forbidden_import`, `wrap_type_checking_guard`)
- Applied `remove_unused_forbidden_import` (`tx_1796137570_6ea8642f`): `calculator_modified: true`, `import_removed_in_file: true`, `unrelated_service_untouched: true`, `verifier_status: "success"`.
- `stale_file_blocked`: `true`
- `rollback_success`: `true`, `rollback_verifier_status: "success"`
- `stale_ignore_remediation`: applied `remove_stale_ignore_comment`, cleared stale suppression, verified, and rolled back cleanly.

### 2.4 Exports & Git Drift Impact
- `exports`: `sarif_valid_2_1_0: true`, `dot_has_digraph: true`, `mermaid_has_flowchart: true`
- `git_drift_impact`: modifying `src/acme/shared/utils.py` impacted `28` modules and `tests/test_acme_flow.py` (`shared_utils_impacts_acme_flow_test: true`).

---

## 3. Supplementary CLI & Error-Path Checks

| Command | Exit Code | Observed Output |
| --- | --- | --- |
| `uv run buttress check --root demo/application --strict-analysis` | `0` | `All architectural contracts passed successfully! Evaluated 13 contract(s) in 0.01s.` |
| `uv run buttress --profile nonexistent check --root demo/application` | `3` | `Configuration Error [CFG_INVALID]: Requested configuration profile 'nonexistent' does not exist.` (Minor UI detail: Rich markup stripped `[profiles.nonexistent]` in `Define  in 'buttress.toml'.`) |
| `uv run buttress fix --root demo/application --undo tx_does_not_exist` | `1` | `Rollback failed: [TRANSACTION_ERROR] Transaction 'tx_does_not_exist' not found in history.` |
