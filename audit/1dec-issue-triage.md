# Buttress Independent Audit Issue Triage (`#62`–`#69`)

- **Repository:** `v3ravani/buttress`
- **Audited Baseline Commit:** `af540bef8839f6b805df33462d428d3de54c8220` (`af540be`)
- **Latest `main` Commit:** `af540bef8839f6b805df33462d428d3de54c8220` (`0` commits ahead/behind baseline)
- **Audit Reports Branch:** `audit-reports` (`34e25655f97de7e80b555bab7e771dc4433d5285` prior to this report)
- **Triage Date:** `2026-12-01`
- **Environment Used for Reproductions:** Windows (`win32`), Python `3.14.6`

---

## 1. Executive Summary

- **Total GitHub issues investigated:** `8` (`#62`–`#69`)
- **Total individual technical claims extracted:** `24`
- **Confirmed (genuinely new defects):** `13`
- **Confirmed but misstated:** `3` (`#67` metadata root walk vs `project_root` fallback; `#68` `Project` in-memory/validation bypass vs disk overwrite; `#67` `/api/v1/remediations/*` vs `/api/v1/sync/*` split into individual claims below)
- **Follow-ups to existing/closed issues:** `6` (including `1` regression of PR `#46` / Issue `#33`)
- **False positives:** `2` (`#67` `/api/v1/sync/preview` & `/api/v1/sync/apply` returning HTTP 500 on `UnresolvedModuleError`; `#68` `ContractRegistry` registering `custom`/`declarative` with `is_builtin=False`)
- **Duplicates:** `0` exact duplicates of open issues (`#4`, `#5`, `#12`, `#50`), though `6` claims are follow-ups/remainders of closed issues (`#10`, `#11`, `#17`, `#18`, `#22`, `#23`, `#26`, `#28`, `#33`)
- **Findings requiring further verification:** `0` blocked on Windows; Linux-native execution of `mypy` and POSIX symlink-swap (`O_NOFOLLOW`/`dir_fd`) was inferred from CI rather than re-run locally on Linux.

---

## 2. Detailed Finding-by-Finding Table

| Issue | Individual finding | Status | Reproduction evidence | Related issue/PR | Recommended severity | Recommended action |
| --- | --- | --- | --- | --- | --- | --- |
| **#62** | `62.1` Missing transaction-level lock across `apply_plan()` & `rollback_transaction()` | `CONFIRMED` | Live 2-thread barrier test: both `apply_plan()` calls returned `ok`; second clobbered first | New (distinct from `#33`/`#52`) | **P1** | Keep in `#62` |
| **#62** | `62.2` Rollback checks `file_hashes_after` while restoring `modified_files`; no parity check in `from_dict()` | `CONFIRMED` | Live test: removing `"a.py"` from `file_hashes_after` overwrote newer user edits without `RollbackConflictError` | New | **P1** | Keep in `#62` |
| **#63** | `63.1` Windows `mypy src/buttress` fails with 9 errors in `transaction.py` | `FOLLOW-UP TO EXISTING ISSUE` | Live `mypy src/buttress` on `win32`: exit `1`, 9 errors at lines `209, 230, 270-273, 533, 535` | Regression of PR `#46` (`#33`) | **P1** | Keep as-is; link PR `#46` & `#33` |
| **#64** | `64.1` `CustomRemediationRule._get_file_and_source()` path traversal | `CONFIRMED` | Live test: `../secret.txt` and external absolute path returned `'TOP_SECRET = 123\n'` | Distinct from `#24`, `#52` | **P1** | Split into dedicated security issue |
| **#64** | `64.2` `ConflictDetector._edits_overlap()` asymmetric for zero-width vs span edits | `CONFIRMED` | Live test: `(zero, span) -> False`, `(span, zero) -> True` | New | **P2** | Split with `64.3` |
| **#64** | `64.3` `ConflictDetector` groups unnormalized paths (`a.py` vs `sub/../a.py`) | `CONFIRMED` | Live test: `detect_conflicts([p_a, p_sub_dotdot_a]) -> []` | New | **P2** | Split with `64.2` |
| **#64** | `64.4` `SemanticImportTransformer.find_attribute_chains()` uses UTF-8 byte offsets as char offsets | `FOLLOW-UP TO EXISTING ISSUE` | Live test on `'café 🚀'`: `(2, 26, 2, 43)` sliced `'legacy.crypto.enc'` instead of `'app.legacy.crypto'` | Follow-up to `#22` | **P2** | Split or link to `#22` |
| **#65** | `65.1` `ProtectedContract` & `AcyclicSiblingsContract` leak `IgnoreRule.matched` across calls | `FOLLOW-UP TO EXISTING ISSUE` | Live test: second `evaluate()` without ignored edge returned `0` findings instead of `1` unmatched warning | Follow-up to `#17` | **P1** | Link to `#17` |
| **#65** | `65.2` `ProtectedContract` & `AcyclicSiblingsContract` short-circuit `any(...)` on ignore rules | `FOLLOW-UP TO EXISTING ISSUE` | Source inspection: `protected.py:80`, `acyclic_siblings.py:113-116` use `any(...)` | Follow-up to `#17` | **P2** | Keep with `65.1` |
| **#65** | `65.3` `ModulePolicyContract` fingerprint collision between `deprecated_dep_*` & `undeclared_dep_*` | `CONFIRMED` | Live test: both findings emitted identical SHA-256 `49a30345...` | New | **P1** | Split from `#65` |
| **#65** | `65.4` `SuppressionManager.filter_findings()` never resets `is_used = False` | `CONFIRMED` | Live test: `filter_findings([])` after `[f]` kept `s.is_used == True`, `unmatched == 0` | New | **P2** | Split or keep with `65.1` |
| **#66** | `66.1` `GitAdapter` joins repo-root paths to `repo_dir`, doubling nested subdirs | `CONFIRMED` | Live test in `repo/subproj`: returned `subproj/subproj/a.py` (`exists: False`) | Related to `#34`, `#35` | **P1** | Keep or split per subsystem |
| **#66** | `66.2` `CacheManager._recover_corrupt_cache()` fails to close SQLite before unlink on Windows | `CONFIRMED` | Live test inside `cm.session()`: `db.exists() == True` while `cm._store is None` | Related to `#14` | **P1** | Split from `#66` |
| **#66** | `66.3` `ManifestParser.parse_pyproject()` crashes with `AttributeError` on malformed `[tool.flit]` | `FOLLOW-UP TO EXISTING ISSUE` | Live test with `flit = "not-a-table"`: `AttributeError: 'str' object has no attribute 'get'` | Follow-up to `#28` | **P2** | Split & link to `#28` |
| **#67** | `67.1` `ButtressServer.start()` fails to bind IPv6 loopback `::1` | `CONFIRMED` | Live test: `OSError: Failed to bind Buttress server to ::1:0: [Errno 11001] getaddrinfo failed` | New | **P2** | Split from `#67` |
| **#67** | `67.2` `metadata.py` leaks target repo metadata/commit | `CONFIRMED BUT MISSTATED` | Source + live check: `_find_package_root()` walks `Path(__file__).parents` (not `CWD`), and line `361` falls back to `project_root` | New | **P2** | Correct description; split |
| **#67** | `67.3a` `/api/v1/remediations/{plan,preview,apply}` return HTTP `500` on `UnresolvedModuleError` | `FOLLOW-UP TO EXISTING ISSUE` | Live router dispatch with `strict_analysis=True`: all 3 returned `500` | Follow-up to `#23` | **P2** | Correct description; link `#23` |
| **#67** | `67.3b` `/api/v1/sync/{preview,apply}` return HTTP `500` on `UnresolvedModuleError` | `FALSE POSITIVE` | Live router dispatch with `strict_analysis=True`: both returned `200` | N/A | N/A | Remove from `#67` |
| **#68** | `68.1` `contracts.js:503-514` omits `audit.evaluation_errors` from UI | `FOLLOW-UP TO EXISTING ISSUE` | Source inspection: `contracts.js:503-514` renders conflicts/ineffective/stale, omits `evaluation_errors` | Follow-up to `#23`, `#26` | **P2** | Keep; link `#23`/`#26` |
| **#68** | `68.2` `help_panel.js:56` shows invalid `buttress report --format sarif -o buttress.sarif` | `CONFIRMED` | Source inspection: `report_cmd.py:22, 50` requires `module_name` and only allows `terminal`/`json` | New | **P3** | Downgrade to P3 |
| **#68** | `68.3` `Project.add_or_update_contract` & `update_settings` profile/`includes` handling | `CONFIRMED BUT MISSTATED` | Live test: TOML on disk preserves `includes`/`profiles`, but `update_settings` pre-save check & `add_or_update_contract` in-memory `self.config.contracts` skip merging them | Follow-up to `#2`, `#23` | **P2** | Correct description; split |
| **#68** | `68.4` `ContractRegistry` registers `custom`/`declarative` with `is_builtin=False` | `FALSE POSITIVE` | Source + tests: `contracts.js:167-168`, `settings.js:460-461`, `test_custom_contract_cli_api.py:73, 80` rely on this | N/A | N/A | Remove from `#68` |
| **#69** | `69.1` `sarif.py:33, 37` emits 0-based `SourceLocation.column` as 1-based `startColumn` | `FOLLOW-UP TO EXISTING ISSUE` | Live test: `column=4` emitted `"startColumn": 4` instead of `5` | Follow-up to `#18` | **P2** | Keep; link `#18` |
| **#69** | `69.2` `mermaid.py:13-15` `_sanitize_id()` collides `foo.bar` and `foo_bar` | `CONFIRMED` | Live test: both emitted `m_foo_bar` | New | **P3** | Split or keep as P3 |
| **#69** | `69.3` `.github/workflows/ci.yml` omits `tests/parity/` | `FOLLOW-UP TO EXISTING ISSUE` | Source inspection: `ci.yml` runs `tests/unit` and `tests/e2e`, omits `tests/parity/` | Follow-up to `#10`, `#11` | **P2** | Link `#10`/`#11` |
| **#69** | `69.4` `.github/workflows/ci.yml` runs `mypy` only on `ubuntu-latest` | `CONFIRMED` | Source inspection: `ci.yml:10-34` runs `lint-and-type` only on `ubuntu-latest` | Related to `#11`, `#63` | **P2** | Keep with `#63`/`#69` |

*(Note: Splitting `#67` claim `67.3` into `67.3a` and `67.3b` and `#68` into 4 claims yields `26` granular rows above corresponding to the `24` claims extracted from `#62`–`#69`.)*

---

## 3. Detailed Investigation

### Issue #62 — Transaction Integrity
- **Claim `62.1` — Missing transaction-level locking (`CONFIRMED`, P1)**
  - **Source:** `TransactionManager.apply_plan()` (`src/buttress/remediation/transaction.py:557-714`), `rollback_transaction()` (`736-825`), `_append_history()` (`916`), `_update_history_record()` (`937`), `locked_file_transaction()` (`src/buttress/utils/atomic_write.py:108-118`).
  - **Observed vs Expected:** Only history file updates acquire `locked_file_transaction(self.history_file)`. Two concurrent `apply_plan()` threads on `f1.py` both succeeded and the second clobbered the first. Note: `interprocess_file_lock` opens a new file descriptor per call, so nesting it without a re-entrant guard would self-deadlock.
  - **Existing tests:** `tests/unit/test_remediation_transaction_safety.py` tests single-threaded fault injection, not concurrent `apply_plan()`/`rollback_transaction()`.
- **Claim `62.2` — Rollback `modified_files` vs `file_hashes_after` parity (`CONFIRMED`, P1)**
  - **Source:** `TransactionManager.rollback_transaction()` (`transaction.py:738-784`), `_revert_rollback_paths()` (`839`), `TransactionRecord.from_dict()` (`src/buttress/remediation/models.py:295-307`).
  - **Observed vs Expected:** Step 1 hashes `record.file_hashes_after.items()` while Step 2 restores `record.modified_files`. Removing `"a.py"` from `file_hashes_after` allowed `rollback_transaction()` to overwrite `# user new work!\n` without raising `RollbackConflictError`.

### Issue #63 — Windows Strict Mypy
- **Claim `63.1` — 9 `mypy` errors on Windows (`FOLLOW-UP TO EXISTING ISSUE` / Regression of PR `#46`, P1)**
  - **Source:** `src/buttress/remediation/transaction.py:209, 230, 270-273, 533, 535`.
  - **Reproduction:** `mypy src/buttress` on `win32` exited `1` with 3 `[attr-defined]` (`os.O_DIRECTORY`, `os.O_NOFOLLOW`) and 6 `[unused-ignore]` errors.
  - **Why:** PR `#46` (fix for `#33`) introduced POSIX-only `os` constants and Windows `type: ignore` comments without platform-safe typing guards, and `.github/workflows/ci.yml:10-34` runs `mypy` only on `ubuntu-latest`.

### Issue #64 — Remediation Safety & Transformers
- **Claim `64.1` — `CustomRemediationRule._get_file_and_source()` path traversal (`CONFIRMED`, P1)**
  - **Source:** `src/buttress/remediation/rules/custom.py:50-62`.
  - **Reproduction:** `DummyRule()._get_file_and_source(...)` with `../secret.txt` and an external absolute path both returned `(WindowsPath('.../secret.txt'), 'TOP_SECRET = 123\n')` because `validate_safe_path(..., root)` is never called.
- **Claim `64.2` — `ConflictDetector._edits_overlap()` asymmetry (`CONFIRMED`, P2)**
  - **Source:** `src/buttress/remediation/conflicts.py:83-105`.
  - **Reproduction:** Zero-width `(1,0)->(1,0)` vs span `(1,0)->(2,0)` returned `False` in `_edits_overlap(zero, span)` and `True` in `_edits_overlap(span, zero)`.
- **Claim `64.3` — `ConflictDetector` unnormalized path grouping (`CONFIRMED`, P2)**
  - **Source:** `src/buttress/remediation/conflicts.py:20-23, 52-55`.
  - **Reproduction:** `ConflictDetector.detect_conflicts([p_a, p_sub_dotdot_a])` returned `[]` because only `\` -> `/` replacement is performed.
- **Claim `64.4` — `SemanticImportTransformer.find_attribute_chains()` UTF-8 byte offsets (`FOLLOW-UP TO EXISTING ISSUE` `#22`, P2)**
  - **Source:** `src/buttress/remediation/transformer.py:78-88`.
  - **Reproduction:** On `'label = "café 🚀"; x = app.legacy.crypto.encrypt(label)\n'`, `find_attribute_chains()` returned `(2, 26, 2, 43)` (UTF-8 byte offsets), slicing `'legacy.crypto.enc'` instead of `'app.legacy.crypto'`.

### Issue #65 — Contracts & Suppressions State
- **Claims `65.1` & `65.2` — `ProtectedContract` / `AcyclicSiblingsContract` `IgnoreRule.matched` leak & `any(...)` (`FOLLOW-UP TO EXISTING ISSUE` `#17`, P1/P2)**
  - **Source:** `src/buttress/contracts/protected.py:50, 80`; `src/buttress/contracts/acyclic_siblings.py:52, 113-116`.
  - **Observed vs Expected:** Neither contract resets `rule.matched = False` in `evaluate()`, and both short-circuit with `any(...)`. Reusing a contract instance on a graph without the ignored import suppressed unmatched-ignore warnings.
- **Claim `65.3` — `ModulePolicyContract` fingerprint collision (`CONFIRMED`, P1)**
  - **Source:** `src/buttress/contracts/module_policy.py:158-206`.
  - **Reproduction:** Evaluating `a -> b` when `b` is both deprecated and undeclared emitted `deprecated_dep_a_b` and `undeclared_dep_a_b` with the identical SHA-256 fingerprint `49a303451f3af0322149f86d630d230c7caa655aa56619f6c2d9e36d59284163`.
- **Claim `65.4` — `SuppressionManager.filter_findings()` state leak (`CONFIRMED`, P2)**
  - **Source:** `src/buttress/domain/suppression.py:101-125`.
  - **Reproduction:** Calling `sm.filter_findings([])` after `sm.filter_findings([f])` kept `s.is_used == True` and `len(sm.get_unmatched_suppressions()) == 0`.

### Issue #66 — VCS, Cache & Manifest Parsing
- **Claim `66.1` — `GitAdapter` nested subdirectory path doubling (`CONFIRMED`, P1)**
  - **Source:** `src/buttress/infrastructure/vcs/git_adapter.py:146-151, 197-203`.
  - **Reproduction:** `GitAdapter().get_uncommitted_changes(repo / "subproj")` returned `[WindowsPath('.../subproj/subproj/a.py')]` with `exists: [False]`.
- **Claim `66.2` — `CacheManager._recover_corrupt_cache()` Windows open-handle unlink failure (`CONFIRMED`, P1)**
  - **Source:** `src/buttress/infrastructure/cache/manager.py:36-46, 128-143`.
  - **Reproduction:** Calling `_recover_corrupt_cache()` inside `with cm.session():` on Windows left `metadata.sqlite3` on disk (`db.exists() == True`) while setting `cm._store = None`.
- **Claim `66.3` — `ManifestParser.parse_pyproject()` `[tool.flit]` crash (`FOLLOW-UP TO EXISTING ISSUE` `#28`, P2)**
  - **Source:** `src/buttress/analysis/manifest_parser.py:282`.
  - **Reproduction:** `ManifestParser().parse_pyproject(...)` with `[tool]\nflit = "not-a-table"` raised `AttributeError: 'str' object has no attribute 'get'`.

### Issue #67 — Server & API
- **Claim `67.1` — IPv6 `::1` bind failure (`CONFIRMED`, P2)**
  - **Source:** `src/buttress/server/server.py:200-272`.
  - **Reproduction:** `ButtressServer(p, host="::1", port=0).start()` raised `OSError: Failed to bind Buttress server to ::1:0: [Errno 11001] getaddrinfo failed`.
- **Claim `67.2` — `metadata.py` leaks target repo metadata/commit (`CONFIRMED BUT MISSTATED`, P2)**
  - **Source:** `src/buttress/server/api/metadata.py:272-278, 361`.
  - **Actual Behavior:** `_find_package_root()` walks `Path(__file__).resolve().parents` (NOT `CWD`). When `buttress` is installed from a wheel outside the repo (`pkg_root is None`), line `361` evaluates `_git_short_commit(pkg_root or project_root)`, running `git rev-parse --short HEAD` on the **target** `project_root`. When installed inside `<target_repo>/.venv`, `_find_package_root()` walks up out of `.venv` and hits `<target_repo>/pyproject.toml`.
- **Claim `67.3a` — `/api/v1/remediations/{plan,preview,apply}` return HTTP `500` on `UnresolvedModuleError` (`FOLLOW-UP TO EXISTING ISSUE` `#23`, P2)**
  - **Source:** `src/buttress/server/api/handlers.py:742-833`.
  - **Reproduction:** With `strict_analysis = true` and an unresolved import, `GET /api/v1/remediations/plan`, `GET /api/v1/remediations/preview/x`, and `POST /api/v1/remediations/apply` all returned `500` (whereas `POST /api/v1/check` returned `422`).
- **Claim `67.3b` — `/api/v1/sync/{preview,apply}` return HTTP `500` on `UnresolvedModuleError` (`FALSE POSITIVE`)**
  - **Reproduction:** Both `GET /api/v1/sync/preview` and `POST /api/v1/sync/apply` returned `200` on the same `strict_analysis = true` project because `Project.sync()` does not call `enforce_strict_analysis()`.

### Issue #68 — Web UI, Project Facade & Registry
- **Claim `68.1` — `contracts.js:503-514` omits `audit.evaluation_errors` (`FOLLOW-UP TO EXISTING ISSUE` `#23`/`#26`, P2)**
  - **Source:** `src/buttress/server/static/js/views/contracts.js:503-514` renders `conflicts`, `ineffective`, and `stale_suppressions`, omitting `evaluation_errors`.
- **Claim `68.2` — `help_panel.js:56` invalid SARIF command (`CONFIRMED`, P3)**
  - **Source:** `src/buttress/server/static/js/views/help_panel.js:56` displays `buttress report --format sarif -o buttress.sarif`; `report_cmd.py:22, 50` requires `module_name` and only supports `terminal`/`json`.
- **Claim `68.3` — `Project.add_or_update_contract` / `update_settings` profile & `includes` handling (`CONFIRMED BUT MISSTATED`, P2)**
  - **Source:** `src/buttress/api/project.py:327-331, 862-886`.
  - **Actual Behavior:** Live test confirmed `buttress.toml` on disk **retains** `includes` and `[profiles.*]`. However, `update_settings()` lines `864-869` call `load_raw_toml(inc_p)` without merging it into `merged_sim` (and omit profile merging) during pre-save validation, and `add_or_update_contract()` line `330` sets `self.config.contracts = list(target_dict.get("contracts", []))` in memory without re-resolving `includes` or `self._profile`.
- **Claim `68.4` — `ContractRegistry` `is_builtin=False` on `custom`/`declarative` (`FALSE POSITIVE`)**
  - **Source & Tests:** `contracts.js:167-168`, `settings.js:460-461`, and `tests/unit/test_custom_contract_cli_api.py:73, 80` explicitly rely on `is_builtin=False` to separate the 7 canonical built-in contracts from declarative/custom builders.

### Issue #69 — Exporters & CI
- **Claim `69.1` — `sarif.py:33, 37` 0-based column offset (`FOLLOW-UP TO EXISTING ISSUE` `#18`, P2)**
  - **Reproduction:** `SourceLocation(line=2, column=4, end_line=2, end_column=12)` emitted `{'startLine': 2, 'startColumn': 4, 'endLine': 2, 'endColumn': 12}` instead of 1-based SARIF columns.
- **Claim `69.2` — `mermaid.py:13-15` node ID collision (`CONFIRMED`, P3)**
  - **Reproduction:** `extra_nodes={"foo.bar", "foo_bar"}` emitted two identical IDs `m_foo_bar`.
- **Claim `69.3` — `tests/parity/` omitted from CI (`FOLLOW-UP TO EXISTING ISSUE` `#10`/`#11`, P2)**
  - **Source:** `.github/workflows/ci.yml` runs `tests/unit` and `tests/e2e/test_browser_audit.py` only.
- **Claim `69.4` — Windows `mypy` omitted from CI (`CONFIRMED`, P2)**
  - **Source:** `.github/workflows/ci.yml:10-34` runs `lint-and-type` only on `ubuntu-latest`.

---

## 4. Issue-by-Issue Recommendations

- **#62:** **Keep as-is.** Both claims are confirmed P1 transaction-integrity defects.
- **#63:** **Keep as-is; link to PR `#46` / Issue `#33`.** Confirmed P1 Windows `mypy` regression.
- **#64:** **Split issue.** Separate `CustomRemediationRule` path traversal (`P1` security) from `ConflictDetector` (`P2`) and `SemanticImportTransformer` UTF-8 byte offsets (`P2`, link to `#22`).
- **#65:** **Split & link to `#17`.** Separate `ModulePolicyContract` fingerprint collision (`P1`) from `ProtectedContract`/`AcyclicSiblingsContract` (`P1`/`P2`, follow-up to `#17`) and `SuppressionManager` (`P2`).
- **#66:** **Split & link to `#28`.** Separate `GitAdapter` (`P1`), `CacheManager` (`P1`), and `ManifestParser` `[tool.flit]` (`P2`, follow-up to `#28`).
- **#67:** **Correct description, split, & reconsider severity (`P1 -> P2`).** Remove the false-positive `/api/v1/sync/*` claim, correct the `metadata.py` description (`Path(__file__).parents` + `project_root` fallback, not `CWD`), link remediation HTTP 500s to `#23`, and split IPv6 `::1`, `metadata.py`, and `handlers.py` into P2 issues.
- **#68:** **Correct description & split.** Remove the false-positive `is_builtin=False` claim, correct the `project.py` description (in-memory/validation bypass rather than disk overwrite), downgrade `help_panel.js` to **P3**, and keep `contracts.js` (`P2`, link `#23`/`#26`).
- **#69:** **Link to `#10`/`#11`/`#18` & split P3 Mermaid.** Keep SARIF (`P2`, link `#18`) and CI gaps (`P2`, link `#10`/`#11`), and optionally split Mermaid ID collision as **P3**.

---

## 5. Final Recommended Implementation Order

1. **#63 (P1):** Fix Windows `mypy --strict` errors in `transaction.py` + add Windows `mypy` to CI (`#69`) so CI catches cross-platform typing immediately.
2. **#62 (P1):** Add re-entrant transaction-level locking and `modified_files`/`file_hashes_after` parity validation in `TransactionManager` & `TransactionRecord`.
3. **#64 (`64.1`, P1):** Enforce `validate_safe_path` in `CustomRemediationRule._get_file_and_source()`.
4. **#65 (`65.1`, `65.3`, P1):** Reset `IgnoreRule.matched` in `ProtectedContract`/`AcyclicSiblingsContract` and disambiguate `ModulePolicyContract` fingerprints.
5. **#66 (`66.1`, `66.2`, P1):** Fix `GitAdapter` `--show-toplevel` path resolution and close SQLite handles in `CacheManager._recover_corrupt_cache()`.
6. **#64 (`64.2`–`64.4`, P2) & #65 (`65.4`, P2):** Fix `ConflictDetector` overlap/normalization, UTF-8 byte-to-char offsets in `SemanticImportTransformer`, and `SuppressionManager` reset.
7. **#67 (P2) & #68 (`68.1`, `68.3`, P2) & #66 (`66.3`, P2):** Fix IPv6 `::1` bind, `metadata.py` `project_root` fallback, remediation `UnresolvedModuleError` 422s, `contracts.js` `evaluation_errors`, `project.py` `includes`/profile merging, and `[tool.flit]` validation.
8. **#69 (`69.1`, `69.3`, P2) & P3 polish (`68.2`, `69.2`):** Fix SARIF 1-based columns, wire `tests/parity/` into CI, and fix `help_panel.js:56` & `mermaid.py` ID collisions.

---

## 6. Remaining Audit Gaps

- **Dependency vulnerability scanning:** Not executed (`pip-audit` / CVE check was not run in either audit).
- **Local Linux verification:** `mypy`, `pytest tests/unit`, and POSIX `O_NOFOLLOW`/`dir_fd` symlink tests were only run on Windows locally; Linux results were taken from GitHub Actions CI run `46644794175`.
- **Under-audited modules:** `src/buttress/integrations/` (pytest plugin, pre-commit hook generator, GitHub Actions helper) and `deadcode`/`map` CLI commands were covered by unit tests but not deeply audited line-by-line in `1dec-audit.md`.
