# Buttress Audit Issue Cleanup & Backlog Correction Report (2026-12-01)

- **Repository:** `v3ravani/buttress`
- **Audited `main` Baseline:** `af540bef8839f6b805df33462d428d3de54c8220` (`af540be`)
- **Audit Reports Branch:** `audit-reports`
- **Scope:** Independent verification and backlog cleanup of GitHub issues `#62`–`#69` using `audit/1dec-audit.md`, `audit/1dec-demo-test.md`, `audit/1dec-test-results.md`, and `audit/1dec-issue-triage.md`.
- **Implementation Changes:** None (`0` source, test, or config files modified; `0` issues closed or reopened; `main` untouched).

---

## 1. Executive Summary

- **Overall Cleanup Outcome:** Produced a clean, non-duplicated, single-concern implementation backlog of **18 confirmed open bug issues** (`#62`–`#79`) with exact source locations, reproduction evidence, acceptance criteria, and historical cross-references.
- **Original Issues Reviewed:** `8` (`#62`–`#69`)
- **Original Issues Edited:** `8` (`#62`–`#69`)
- **New Split Issues Created:** `10` (`#70`–`#79`)
- **False-Positive Claims Removed:** `2`
  1. `#67`: `/api/v1/sync/preview` and `/api/v1/sync/apply` returning HTTP `500` on `UnresolvedModuleError` (verified returning HTTP `200`).
  2. `#68`: `ContractRegistry` registering `custom`/`declarative` with `is_builtin=False` (verified as intentional design).
- **Inaccurate Technical Descriptions Corrected:** `2`
  1. `#67` -> `#77`: `metadata.py` walks `Path(__file__).resolve().parents` (not `CWD`) and line `361` falls back to `project_root`.
  2. `#68` -> `#78`: `Project` preserves `includes`/`[profiles.*]` on disk; the bug is bypassing `includes`/profile merging in `update_settings()` pre-save validation and `add_or_update_contract()` in-memory refresh.
- **Confirmed Findings Retained:** `22` verified defects across `18` cleanly scoped issues (`#62`–`#79`).
- **Findings Deferred Due to Insufficient Evidence:** `0` among `#62`–`#69` (remaining environmental/audit gaps are documented in Section 6).

---

## 2. Issue-by-Issue Review (`#62`–`#69`)

| Issue | Original Scope | Verified & Retained | Removed / Corrected / Split | Severity Change | Related Older Issues / PRs | GitHub Changes Made |
| --- | --- | --- | --- | --- | --- | --- |
| **#62** | `TransactionManager` locking & rollback `modified_files`/`file_hashes_after` parity | Both claims verified and retained together | Clarified `_revert_rollback_paths` (`839`) & `interprocess_file_lock` self-deadlock hazard; added Acceptance Criteria | **P1** (unchanged) | Distinct from `#33`/PR `#46`, `#52`/PR `#58` | Edited title/body (`bug` label retained) |
| **#63** | Windows `mypy --strict` 9 errors in `transaction.py` | All 9 errors verified on `win32`; verified via `git blame` (`e82ba37`, `8e737dd`) in PR `#46` | Reassessed impact: runtime passes `799` tests on Windows; typing-only failure | **P1 -> P2** | Regression of PR `#46` (`#33`); CI gap in `#69` | Edited title/body to `[Bug][P2]` with `git blame` evidence & Acceptance Criteria |
| **#64** | `CustomRemediationRule` path traversal, `ConflictDetector` overlap/paths, `SemanticImportTransformer` UTF-8 offsets | `CustomRemediationRule._get_file_and_source()` path traversal retained in `#64` | Split `ConflictDetector` -> **#70** (P2); split `SemanticImportTransformer` -> **#71** (P2) | **P1** retained for `#64`; splits at **P2** | `#71` follow-up to `#22`; `#64` distinct from `#24`, `#52` | Re-scoped `#64` to path traversal only; linked `#70`, `#71` |
| **#65** | `ProtectedContract`/`AcyclicSiblingsContract` `IgnoreRule.matched` leak + `any(...)`, `ModulePolicyContract` fingerprint collision, `SuppressionManager` leak | `ProtectedContract` & `AcyclicSiblingsContract` `IgnoreRule.matched` leak + `any(...)` retained in `#65` | Split `ModulePolicyContract` fingerprint collision -> **#72** (P1); split `SuppressionManager` leak -> **#73** (P2) | **P1** retained for `#65` & `#72`; `#73` at **P2** | `#65` follow-up to `#17` (which fixed `LayersContract`/`ignore_imports` reset) | Re-scoped `#65` to `ProtectedContract`/`AcyclicSiblingsContract`; linked `#72`, `#73`, `#17` |
| **#66** | `GitAdapter` subdir path doubling, `CacheManager` Windows corrupt DB cleanup, `ManifestParser` `[tool.flit]` crash | `GitAdapter` subdir path doubling retained in `#66` | Split `CacheManager` Windows handle cleanup -> **#74** (P1); split `ManifestParser` `[tool.flit]` -> **#75** (P2) | **P1** retained for `#66` & `#74`; `#75` at **P2** | `#66` distinct from `#34`/`#35`; `#74` distinct from `#14`; `#75` follow-up to `#28`/PR `#61` | Re-scoped `#66` to `GitAdapter`; linked `#74`, `#75` |
| **#67** | IPv6 `::1` bind failure, `metadata.py` target repo leak, `/api/v1/sync/*` & `/api/v1/remediations/*` HTTP 500s | `/api/v1/remediations/{plan,preview,apply}` HTTP `500` on `UnresolvedModuleError` retained in `#67` | **Removed** false-positive `/api/v1/sync/*` HTTP 500 claims (return `200`); split IPv6 -> **#76** (P2); split corrected `metadata.py` -> **#77** (P2) | **P1 -> P2** | `#67` follow-up to `#23` | Re-scoped `#67` to remediation 500s; removed sync false positives; linked `#76`, `#77` |
| **#68** | `contracts.js` missing `evaluation_errors`, `help_panel.js` SARIF command, `Project` profile/`includes`, `ContractRegistry` `is_builtin=False` | `contracts.js:503-514` (`P2`) & `help_panel.js:56` (`P3`) retained in `#68` | **Removed** false-positive `is_builtin=False` claim (intentional design); corrected & split `Project` `includes`/profile bypass -> **#78** (P2) | **P2** (`help_panel.js` noted **P3**) | `#68` follow-up to `#23`/`#26`; `#78` follow-up to `#2`/`#23` | Re-scoped `#68` to Web UI; removed `is_builtin=False`; linked `#78` |
| **#69** | SARIF 0-based columns, Mermaid ID collision, `tests/parity/` & Windows `mypy` omitted from CI | `tests/parity/` & Windows `mypy` CI gaps retained in `#69` | Split `sarif.py` (P2) & `mermaid.py` (P3) exporters -> **#79** (P2) | **P2** (unchanged) | `#69` follow-up to `#10`, `#11`, related to `#63`; `#79` follow-up to `#18` | Re-scoped `#69` to CI workflow gaps; linked `#79` |

---

## 3. New Issues Created (`#70`–`#79`)

| New Issue | Title | Origin | Why Split | Primary Source Locations |
| --- | --- | --- | --- | --- |
| **[#70](https://github.com/v3ravani/buttress/issues/70)** | `[Bug][P2] ConflictDetector: asymmetric zero-width edit overlap and unnormalized path grouping` | `#64` | Separate module & unit test suite from `CustomRemediationRule` security traversal | `src/buttress/remediation/conflicts.py:20-23, 52-55, 83-105` |
| **[#71](https://github.com/v3ravani/buttress/issues/71)** | `[Bug][P2] SemanticImportTransformer: UTF-8 byte offsets used as character offsets on non-ASCII lines` | `#64` | Separate CST/AST transformer fix (follow-up to `#22`) | `src/buttress/remediation/transformer.py:78-88` |
| **[#72](https://github.com/v3ravani/buttress/issues/72)** | `[Bug][P1] ModulePolicyContract: identical SHA-256 fingerprints across distinct violation types on the same edge` | `#65` | Independent baseline/fingerprint collision bug in `ModulePolicyContract` | `src/buttress/contracts/module_policy.py:158-206` |
| **[#73](https://github.com/v3ravani/buttress/issues/73)** | `[Bug][P2] SuppressionManager.filter_findings(): leaks is_used=True across repeated evaluations` | `#65` | Independent domain suppression-tracking bug | `src/buttress/domain/suppression.py:101-125` |
| **[#74](https://github.com/v3ravani/buttress/issues/74)** | `[Bug][P1] CacheManager._recover_corrupt_cache(): fails to close SQLite handle before unlink on Windows` | `#66` | Independent SQLite cache subsystem (`infrastructure/cache/`) | `src/buttress/infrastructure/cache/manager.py:36-46, 128-143` |
| **[#75](https://github.com/v3ravani/buttress/issues/75)** | `[Bug][P2] ManifestParser.parse_pyproject(): raises AttributeError on malformed [tool.flit]` | `#66` | Independent manifest parser fix (follow-up to `#28`) | `src/buttress/analysis/manifest_parser.py:282` |
| **[#76](https://github.com/v3ravani/buttress/issues/76)** | `[Bug][P2] ButtressServer: IPv6 loopback ::1 bind fails with getaddrinfo error` | `#67` | Independent socket/server binding fix | `src/buttress/server/server.py:200-272` |
| **[#77](https://github.com/v3ravani/buttress/issues/77)** | `[Bug][P2] server/api/metadata.py: /api/v1/about leaks target repo git commit and pyproject/docs in wheel/.venv installs` | `#67` | Independent metadata resolution fix (with corrected mechanism) | `src/buttress/server/api/metadata.py:272-278, 361` |
| **[#78](https://github.com/v3ravani/buttress/issues/78)** | `[Bug][P2] Project: update_settings() validation and contract CRUD bypass includes and active profile merging` | `#68` | Independent `Project` facade fix (with corrected description) | `src/buttress/api/project.py:327-331, 862-886` |
| **[#79](https://github.com/v3ravani/buttress/issues/79)** | `[Bug][P2] Exporters: SARIF 0-based column coordinates and Mermaid node ID collisions` | `#69` | Independent exporter module fixes (`sarif.py` follow-up to `#18` + `mermaid.py`) | `src/buttress/infrastructure/exporters/sarif.py:33, 37`; `mermaid.py:13-15` |

---

## 4. Duplicate and Historical Overlap Analysis

- **`#10` & `#11` (Parity suite & CI hardening):** Closed after adding `tests/parity/` and CI jobs, but `.github/workflows/ci.yml` never wired `tests/parity/` into CI and runs `mypy` only on `ubuntu-latest`. Classified as **follow-up** in **#69**.
- **`#12` (Modularization of `handlers.py`, `project.py`, `transformer.py`):** Open architectural enhancement; not duplicated by any bug issue (`#67`, `#71`, `#78` address concrete behavioral defects).
- **`#14` (`SqliteCacheStore` cache key):** Closed; **#74** (`CacheManager._recover_corrupt_cache()` failing to close SQLite handles on Windows) is a **distinct new defect** in the same subsystem.
- **`#17` (`LayersContract` & `ignore_imports` reset):** Closed; **#65** (`ProtectedContract` & `AcyclicSiblingsContract` missing `IgnoreRule.matched = False` reset) is a **follow-up** in sibling contract classes.
- **`#18` (SARIF `codeFlows` schema validity):** Closed; **#79** (`sarif.py` emitting 0-based `SourceLocation.column` as 1-based `startColumn`) is a **follow-up** defect in `sarif.py`.
- **`#22` (Remediation CST/AST transformers & `CustomRemediationRule.build_proposal`):** Closed; **#71** (`SemanticImportTransformer.find_attribute_chains()` UTF-8 byte-offset slicing) is a **follow-up** in the same transformer module, whereas **#64** (`CustomRemediationRule._get_file_and_source()` path traversal) is a **new security defect**.
- **`#23` & `#26` (Server/API error handling & `audit_contracts`):** Closed; **#67** (remediation endpoints returning HTTP `500` on `UnresolvedModuleError`) and **#68** (`contracts.js` omitting `audit.evaluation_errors`) are **follow-ups** on remaining handlers/UI panels.
- **`#24` & `#52` (Path traversal in `ManifestParser` & `FileEdit`):** Closed; **#64** (`CustomRemediationRule._get_file_and_source()`) is a **new defect** in an unguarded rule helper.
- **`#28` & `#54`/PR `#61` (`ManifestParser` malformed manifests):** Closed; **#75** (`[tool.flit]` `AttributeError`) is a **follow-up** gap in `parse_pyproject()`.
- **`#33` / PR `#46` (Backup symlink validation):** Closed; **#63** (9 Windows `mypy` errors on `O_DIRECTORY`/`O_NOFOLLOW` and `type: ignore` comments) was introduced by PR `#46` commits `e82ba37` and `8e737dd` (**regression**).
- **`#34` & `#35` (Git diff error propagation & deleted/renamed modules):** Closed; **#66** (`GitAdapter` joining repo-root-relative paths to `repo_dir` instead of `--show-toplevel`) is a **distinct new defect**.
- **`#50` (`configure --section`):** Open enhancement; unrelated to `#62`–`#79`.

---

## 5. Final Implementation Backlog (Recommended Order)

| Order | Issue | Title | Priority | Technical Area | Reason & Dependencies |
| --- | --- | --- | --- | --- | --- |
| 1 | **#62** | `TransactionManager`: missing transaction-level locking and rollback parity validation | **P1** | Remediation | Highest data-integrity risk (silent clobbering / overwriting newer edits). |
| 2 | **#64** | `CustomRemediationRule._get_file_and_source()` lacks path containment | **P1** | Security / Remediation | Arbitrary file read outside `project_root` via `../` or absolute paths. |
| 3 | **#65** | `ProtectedContract` & `AcyclicSiblingsContract`: `IgnoreRule.matched` state leak | **P1** | Contracts | Silent false-clean ignore audits on reused contract instances. |
| 4 | **#72** | `ModulePolicyContract`: identical SHA-256 fingerprints on same edge | **P1** | Contracts / Baselines | Baselining one violation silently hides another on the same edge. |
| 5 | **#66** | `GitAdapter`: doubles nested subdirectory paths when `repo_dir != toplevel` | **P1** | VCS / Test Impact | Breaks test-impact & diff mapping in monorepo subdirectories. |
| 6 | **#74** | `CacheManager._recover_corrupt_cache()`: fails to close SQLite before unlink on Windows | **P1** | Cache / Windows | Corrupt cache remains on disk and breaks recovery on Windows. |
| 7 | **#63** | Windows `mypy --strict` fails with 9 errors in `transaction.py` | **P2** | Typing / Windows | Fixes `mypy --strict` on Windows; prerequisite for `#69` Windows `mypy` CI check. |
| 8 | **#69** | CI: `tests/parity` and Windows `mypy --strict` omitted from GitHub Actions | **P2** | CI | Prevents parity & Windows typing regressions; depends on `#63` for Windows `mypy`. |
| 9 | **#70** | `ConflictDetector`: asymmetric zero-width overlap & unnormalized paths | **P2** | Remediation | Ensures safe conflict detection in Fix All plans. |
| 10 | **#71** | `SemanticImportTransformer`: UTF-8 byte offsets used as character offsets | **P2** | Remediation | Prevents source corruption on lines with non-ASCII characters. |
| 11 | **#73** | `SuppressionManager.filter_findings()`: leaks `is_used=True` across calls | **P2** | Suppressions | Ensures accurate unmatched-suppression reporting on reuse. |
| 12 | **#75** | `ManifestParser.parse_pyproject()`: `AttributeError` on malformed `[tool.flit]` | **P2** | Analysis / Config | Prevents unhandled crashes on invalid Flit metadata. |
| 13 | **#67** | Server API: remediation endpoints return HTTP `500` on `UnresolvedModuleError` | **P2** | Server / API | Consistent `422` strict-analysis error contract across REST endpoints. |
| 14 | **#76** | `ButtressServer`: IPv6 loopback `::1` bind fails | **P2** | Server | Enables IPv6 loopback serving. |
| 15 | **#77** | `server/api/metadata.py`: leaks target repo commit & `pyproject`/`docs` | **P2** | Server / Metadata | Ensures `/api/v1/about` reports Buttress's own metadata only. |
| 16 | **#78** | `Project`: `update_settings()` & contract CRUD bypass `includes`/profile merging | **P2** | SDK / Config | Keeps in-memory config and pre-save validation aligned with `includes`/profiles. |
| 17 | **#68** | Web UI: Contracts audit hides `evaluation_errors` & Help panel stale SARIF cmd | **P2** (`help_panel` **P3**) | Web UI | Surfaces evaluation errors in Contracts UI and fixes Help panel CLI snippet. |
| 18 | **#79** | Exporters: SARIF 0-based column coordinates & Mermaid ID collisions | **P2** (Mermaid **P3**) | Exporters | Fixes SARIF `startColumn`/`endColumn` accuracy and Mermaid node uniqueness. |

---

## 6. Deferred and Uncertain Findings

- **Dependency vulnerability scanning (`pip-audit` / CVE check):** Not executed; should be run before next release.
- **Native Linux execution:** `mypy` and POSIX `O_NOFOLLOW`/`dir_fd` symlink tests were not executed locally on Linux (verified only via GitHub Actions CI run `46644794175` on `af540be`).
- **Under-audited areas:** `src/buttress/integrations/` and `deadcode`/`map` CLI commands were covered by existing unit/demo suites rather than dedicated line-by-line manual audits.

---

## 7. Integrity Verification

- **Original Issues Edited (`8`):** `#62`, `#63`, `#64`, `#65`, `#66`, `#67`, `#68`, `#69` (all remain **OPEN**).
- **New Issues Created (`10`):** `#70`, `#71`, `#72`, `#73`, `#74`, `#75`, `#76`, `#77`, `#78`, `#79` (all **OPEN**, labeled `bug`).
- **Closed / Reopened Issues:** `0` (no issue was closed or reopened).
- **Source / Test / Config Modifications:** `0` (`git diff origin/main..HEAD` touches only `audit/`).
- **`main` Branch:** Unchanged at `af540bef8839f6b805df33462d428d3de54c8220`.

---

# Second-Pass Cleanup Review (2026-12-01 — Pass 2)

> **Note:** The first-pass report above is preserved verbatim for historical traceability. This second pass documents the additional splits (`#80`, `#81`), severity reassessments (`#65`, `#74`), and final `20`-issue backlog (`#62`–`#81`) verified on `2026-12-01`.

## 8. Issues Re-Examined

- **#68** (Contracts Audit UI `evaluation_errors` vs Help Panel SARIF command)
- **#79** (SARIF 0-based `startColumn`/`endColumn` vs Mermaid `_sanitize_id()` collisions)
- **#65** (`ProtectedContract` & `AcyclicSiblingsContract` `IgnoreRule.matched` state leak & `any(...)`)
- **#74** (`CacheManager._recover_corrupt_cache()` Windows open-handle unlink behavior)
- **#62–#81** (Full backlog duplication, grouping, cross-link, label, and acceptance-criteria check)

---

## 9. Corrections Made to #68 and #79 & New Issues Created

### 9.1 Issue #68 Split -> New Issue #80
- **Change to #68:** Re-scoped **#68** (`[Bug][P2] Web UI Contracts Audit: hides audit.evaluation_errors in audit panel`) solely to `src/buttress/server/static/js/views/contracts.js:503-514`.
- **New Issue [#80](https://github.com/v3ravani/buttress/issues/80):** `[Bug][P3] Web UI Help Panel: displays invalid 'buttress report --format sarif' CLI command` (`bug` label).
- **Rationale:** `contracts.js` (`evaluation_errors` rendering) and `help_panel.js:56` (`buttress report --format sarif -o buttress.sarif` vs `report_cmd.py:22, 50`) touch unrelated views, fixes, and Playwright test cases.

### 9.2 Issue #79 Split -> New Issue #81
- **Change to #79:** Re-scoped **#79** (`[Bug][P2] SARIF exporter: emits 0-based SourceLocation column coordinates as 1-based startColumn/endColumn`) solely to `src/buttress/infrastructure/exporters/sarif.py:33, 37` (follow-up to `#18`).
- **New Issue [#81](https://github.com/v3ravani/buttress/issues/81):** `[Bug][P3] Mermaid exporter: _sanitize_id() collides dotted and underscore module names` (`bug` label).
- **Rationale:** `sarif.py` and `mermaid.py` have independent implementations, outputs, and unit tests.

---

## 10. Severity Reassessment Decisions (#65 and #74)

### 10.1 Issue #65 — Reassessed `P1 -> P2`
- **Reasoning:** Direct inspection of `ProtectedContract.evaluate()` (`src/buttress/contracts/protected.py:70-125`) and `AcyclicSiblingsContract.evaluate()` (`src/buttress/contracts/acyclic_siblings.py:105-187`) plus live reproduction confirmed that `IgnoreRule.matches_edge()` still evaluates accurately on every edge. Real architecture violations are **never hidden or incorrectly suppressed** (`('protected_client.bad_secret.impl', 'error')` was still emitted on Run 2). Only `unmatched_ignore` stale-rule warnings are lost on reused contract instances (and `any(...)` short-circuiting only affects overlapping ignore rules' `matched` flag). Thus **P2** accurately reflects the impact.

### 10.2 Issue #74 — Reassessed `P1 -> P2`
- **Reasoning:** Live Windows (`win32`) reproduction showed that:
  1. Pre-session header corruption (`metadata.sqlite3` overwritten with invalid bytes before `with cm.session():`) **is** recovered cleanly on Windows (`verify() == True`).
  2. `CacheManager.session()` (`src/buttress/infrastructure/cache/manager.py:136-137`) falls back cleanly to an uncached `ExitStack()`, preserving analysis correctness and preventing data corruption.
  3. The failure occurs specifically when `_recover_corrupt_cache()` runs **mid-session** while `self._store` holds an open SQLite handle on Windows, causing `db_path.unlink(missing_ok=True)` to fail with `PermissionError` (`WinError 32`) and silently swallow `OSError`, leaving the corrupt file on disk and degrading cache persistence/performance. Thus **P2** accurately reflects the impact.

---

## 11. Source Files, Reproduction Evidence & Unverified Items

- **Source Files & Functions Inspected (Pass 2):**
  - `src/buttress/contracts/protected.py:70-126` (`ProtectedContract.evaluate`)
  - `src/buttress/contracts/acyclic_siblings.py:105-187` (`AcyclicSiblingsContract.evaluate`)
  - `src/buttress/infrastructure/cache/manager.py:36-46, 121-144` (`CacheManager._recover_corrupt_cache`, `session`)
  - `src/buttress/server/static/js/views/contracts.js:495-525`
  - `src/buttress/server/static/js/views/help_panel.js:45-68`
  - `src/buttress/cli/commands/report_cmd.py:1-85`
  - `src/buttress/infrastructure/exporters/sarif.py:29-43`
  - `src/buttress/infrastructure/exporters/mermaid.py:13-48`
- **Reproduction Evidence (Pass 2):**
  - `#65` live test: Run 1 & Run 2 both emitted `('protected_client.bad_secret.impl', 'error')`; Run 2 omitted `unmatched_ignore`.
  - `#74` live Windows test: pre-session corrupt DB recovered (`b'SQLite format 3...'`, `verify() == True`), whereas mid-session `_recover_corrupt_cache()` left `db.exists() == True`.
- **Could Not Be Verified Locally:** Native Linux execution of `mypy` and POSIX `O_NOFOLLOW`/`dir_fd` symlink tests (Linux CI status taken from GitHub Actions run `46644794175`).

---

## 12. Final Issue Count & Open Backlog (`20` Open Issues: `#62`–`#81`)

- **Breakdown:** `4` **P1**, `14` **P2**, `2` **P3** (`0` duplicates, `0` closed/reopened, all labeled `bug`).

| Order | Issue | Priority | Area | Summary |
| --- | --- | --- | --- | --- |
| 1 | **#62** | **P1** | Remediation | `TransactionManager` transaction-level locking & rollback parity validation |
| 2 | **#64** | **P1** | Security | `CustomRemediationRule._get_file_and_source()` path containment |
| 3 | **#72** | **P1** | Contracts | `ModulePolicyContract` identical SHA-256 fingerprints on same edge |
| 4 | **#66** | **P1** | VCS | `GitAdapter` doubles nested subdirectory paths when `repo_dir != toplevel` |
| 5 | **#63** | **P2** | Typing | Windows `mypy --strict` 9 errors in `transaction.py` (prerequisite for `#69` Windows CI) |
| 6 | **#69** | **P2** | CI | `tests/parity` and Windows `mypy --strict` omitted from GitHub Actions |
| 7 | **#65** | **P2** | Contracts | `ProtectedContract` & `AcyclicSiblingsContract` `IgnoreRule.matched` state leak |
| 8 | **#74** | **P2** | Cache | `CacheManager._recover_corrupt_cache()` mid-session Windows handle unlink |
| 9 | **#70** | **P2** | Remediation | `ConflictDetector` asymmetric zero-width overlap & unnormalized paths |
| 10 | **#71** | **P2** | Remediation | `SemanticImportTransformer` UTF-8 byte offsets used as character offsets |
| 11 | **#73** | **P2** | Suppressions | `SuppressionManager.filter_findings()` `is_used=True` state leak |
| 12 | **#75** | **P2** | Analysis | `ManifestParser.parse_pyproject()` `AttributeError` on malformed `[tool.flit]` |
| 13 | **#67** | **P2** | Server/API | Remediation endpoints return HTTP `500` on `UnresolvedModuleError` |
| 14 | **#76** | **P2** | Server | `ButtressServer` IPv6 loopback `::1` bind failure |
| 15 | **#77** | **P2** | Server | `metadata.py` leaks target repo commit & `pyproject`/`docs` in wheel/`.venv` |
| 16 | **#78** | **P2** | SDK/Config | `Project` `update_settings()` & contract CRUD bypass `includes`/profile merging |
| 17 | **#68** | **P2** | Web UI | Contracts Audit UI omits `audit.evaluation_errors` |
| 18 | **#79** | **P2** | Exporters | `sarif.py` 0-based `SourceLocation` columns emitted as 1-based `startColumn`/`endColumn` |
| 19 | **#80** | **P3** | Web UI | Help panel displays invalid `buttress report --format sarif` CLI command |
| 20 | **#81** | **P3** | Exporters | `mermaid.py` `_sanitize_id()` collides dotted & underscore module names |

---

## 13. Pass-2 Integrity Verification

- **Issues Created in Pass 2:** `#80`, `#81`
- **Issues Edited in Pass 2:** `#65`, `#68`, `#74`, `#79`
- **Closed / Reopened Issues:** `0`
- **Source / Test / Config Files Modified:** `0`
- **`main` Branch:** Unchanged at `af540bef8839f6b805df33462d428d3de54c8220`
- **Other Audit Reports Modified:** `0` (only `audit/1dec-issue-cleanup.md` updated on `audit-reports`)
