# Buttress Complete Repository Audit Report (2026-12-01)

- **Repository:** `v3ravani/buttress`
- **Branch / HEAD:** `main` @ `af540bef8839f6b805df33462d428d3de54c8220` (`af540be`)
- **Audit Scope:** Read-only synchronization, test/quality/packaging verification, demo validation, full-codebase & merged-PR audit (`#38`–`#43`, `#45`–`#48`, `#55`–`#58`, `#61`), and verified GitHub issue filing.
- **Code Modifications:** None (`0` files modified in `src/`, `tests/`, `.github/`, `docs/`).

---

## 1. Executive Summary

Buttress `0.2.2` passes its Linux CI matrix (`14/14` jobs on `af540be`), unit/integration suite (`799 passed, 1 skipped`, `72.38%` coverage), Playwright browser E2E suite (`19 passed`), competitor parity suite (`4 passed`), demo validation suites, and clean wheel/sdist packaging checks.

However, deep code inspection and live reproduction on `af540be` confirmed **8 grouped bug/security issues (`#62`–`#69`)** — **6 P1** and **2 P2** — spanning transaction concurrency & rollback hash/file parity, Windows `mypy --strict` failures, remediation path traversal & offset/conflict corruption, contract/suppression state leaks & fingerprint collisions, Git subdirectory path doubling & Windows SQLite cache recovery, IPv6/metadata/API error handling, Web UI/registry mismatches, and exporter/CI gaps.

---

## 2. Prior Hypotheses Verification (Stage 2)

| Hypothesis | Status | Summary & Evidence |
| --- | --- | --- |
| **A. Rollback history consistency** | **CONFIRMED (P1)** | `TransactionManager.rollback_transaction()` (`transaction.py:738-784`) checks hashes over `file_hashes_after` while restoring `modified_files`, and `TransactionRecord.from_dict()` (`models.py:295-307`) does not enforce key parity. Deleting `"a.py"` from `file_hashes_after` allowed rollback to overwrite subsequent user edits without `RollbackConflictError`. Filed in **#62**. |
| **B. Concurrent remediation transactions** | **CONFIRMED (P1)** | `locked_file_transaction(self.history_file)` (`atomic_write.py:108-118`) only wraps `_append_history()` (`transaction.py:916`) and `_update_history_record()` (`transaction.py:937`), not `apply_plan()` Phases 1–3 or `rollback_transaction()` Steps 1–3. Two concurrent `apply_plan()` calls on `f1.py` both returned `ok` and the second silently clobbered the first. Filed in **#62**. |
| **C. Parity tests missing from CI** | **CONFIRMED (P2)** | `.github/workflows/ci.yml` runs `tests/unit` and `tests/e2e/test_browser_audit.py`, omitting `tests/parity/`. Parity tests skip if `import-linter`/`tach`/`uvx` are unavailable. Filed in **#69**. |
| **D. Ignore-rule state reset** | **CONFIRMED (P1)** | `ProtectedContract.evaluate()` (`protected.py:50`) and `AcyclicSiblingsContract.evaluate()` (`acyclic_siblings.py:52`) never reset `rule.matched = False` (and use short-circuiting `any(...)`). Reusing either instance hides unmatched-ignore warnings. Filed in **#65**. |
| **E. Architecture / modularization** | **ALREADY TRACKED** | Tracked by existing open Issue **#12** (`handlers.py`, `project.py`, `transformer.py`). Concrete bugs in those files were filed separately. |

---

## 3. Verified New Findings & GitHub Issues Filed (Stages 5–6)

All newly filed issues were checked against open (`#4`, `#5`, `#12`, `#50`) and closed (`#1`–`#54`) issues to guarantee zero duplicates:

| Issue | Severity | Title & Verified Scope |
| --- | --- | --- |
| **[#62](https://github.com/v3ravani/buttress/issues/62)** | **P1** | `TransactionManager`: missing transaction-level locking and rollback `modified_files`/`file_hashes_after` parity validation (`transaction.py:557-784, 839, 916, 937`; `models.py:295-307`) |
| **[#63](https://github.com/v3ravani/buttress/issues/63)** | **P1** | Windows `mypy --strict` fails with 9 errors in `src/buttress/remediation/transaction.py:209, 230, 270-273, 533, 535` (PR `#46`) |
| **[#64](https://github.com/v3ravani/buttress/issues/64)** | **P1** | Remediation security & corruption: `CustomRemediationRule._get_file_and_source()` path traversal (`rules/custom.py:50-62`), asymmetric `ConflictDetector._edits_overlap()` & unnormalized path grouping (`conflicts.py:20-23, 52-55, 83-105`), and `SemanticImportTransformer` UTF-8 byte-offset slicing (`transformer.py:78-88`) |
| **[#65](https://github.com/v3ravani/buttress/issues/65)** | **P1** | Contracts & Suppressions: `ProtectedContract` / `AcyclicSiblingsContract` `IgnoreRule.matched` state leak, `ModulePolicyContract` identical SHA-256 fingerprint for `deprecated_dep_*` & `undeclared_dep_*` (`module_policy.py:158-206`), and `SuppressionManager.filter_findings()` `is_used` state leak (`suppression.py:101-125`) |
| **[#66](https://github.com/v3ravani/buttress/issues/66)** | **P1** | Analysis, Cache & VCS: `GitAdapter` subdirectory path doubling (`git_adapter.py:146-151, 197-203`), `CacheManager._recover_corrupt_cache()` failing to close SQLite before unlink on Windows (`cache/manager.py:36-46, 128-143`), and `ManifestParser.parse_pyproject()` `AttributeError` on malformed `[tool.flit]` (`manifest_parser.py:282`) |
| **[#67](https://github.com/v3ravani/buttress/issues/67)** | **P1** | Server & API: IPv6 `::1` bind failure (`server.py:200-272`), `_find_package_root()` / `_git_short_commit()` metadata leakage (`metadata.py:272-278, 344-362`), and HTTP 500 on `UnresolvedModuleError` in `/api/v1/sync/*` & `/api/v1/remediations/*` (`handlers.py:555-571, 742-833`) |
| **[#68](https://github.com/v3ravani/buttress/issues/68)** | **P2** | Web UI, Project facade & Registry: `evaluation_errors` omitted in `contracts.js:503-514`, stale SARIF flag in `help_panel.js:56`, dropped `includes`/profile in `project.py:330, 862-880`, and `custom`/`declarative` `is_builtin=False` in `ContractRegistry` |
| **[#69](https://github.com/v3ravani/buttress/issues/69)** | **P2** | Exporters & CI: SARIF 0-based column offset (`sarif.py:33, 37`), Mermaid `foo.bar` vs `foo_bar` ID collision (`mermaid.py:13-15`), and `tests/parity/` + Windows `mypy` omitted from `.github/workflows/ci.yml` |

---

## 4. Detailed Reports

- Full test & quality check matrix: `audit/1dec-test-results.md`
- Full demo functional & browser E2E results: `audit/1dec-demo-test.md`
