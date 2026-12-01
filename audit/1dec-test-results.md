# Buttress Test & Quality Validation Results (2026-12-01)

- **Repository:** `v3ravani/buttress`
- **Commit:** `af540bef8839f6b805df33462d428d3de54c8220` (`af540be`)
- **Platform:** Windows (`win32`), Python `3.14.6`
- **Note:** Read-only audit; no source files were modified.

---

## 1. Summary Matrix

| Check / Suite | Command | Exit Code | Result | Notes |
| --- | --- | --- | --- | --- |
| Ruff lint | `ruff check src tests` | `0` | **PASS** | `All checks passed!` |
| Ruff format check | `ruff format --check src tests` | `1` | **FAIL (Non-CI)** | `189 files would be reformatted, 18 files already formatted` (not enforced in `ci.yml`) |
| Mypy strict (Windows) | `mypy src/buttress` | `1` | **FAIL** | `Found 9 errors in 1 file (checked 136 source files)` in `src/buttress/remediation/transaction.py` (GitHub Issue #63) |
| Dependency consistency | `uv pip check` | `0` | **PASS** | `Checked 18 packages in 15ms — All installed packages are compatible` |
| Unit & integration suite | `pytest tests/unit --cov=buttress --cov-report=term-missing --cov-fail-under=68 -q` | `0` | **PASS** | `799 passed, 1 skipped in 237.50s`, total coverage **`72.38%`** (`12295` stmts, `3396` missed) |
| Browser E2E suite | `pytest tests/e2e/test_browser_audit.py -v` | `0` | **PASS** | `19 passed in 78.70s` |
| Competitor parity suite | `pytest tests/parity -v` | `0` | **PASS** | `4 passed in 94.46s` (against `import-linter 2.17` & `tach 0.35.3` via `uvx`; omitted from CI) |
| Package build (`uv build`) | `uv build --out-dir <temp>\dist` | `0` | **PASS** | Built `buttress-0.2.2-py3-none-any.whl` (`387,294` B) and `buttress-0.2.2.tar.gz` (`310,507` B) |
| Clean venv install (`.whl`) | `uv pip install` + `import buttress` | `0` | **PASS** | `buttress.__version__ == '0.2.2'`, `buttress/server/static/index.html` present |
| Clean venv install (`.tar.gz`) | `uv pip install` + `import buttress` | `0` | **PASS** | `buttress.__version__ == '0.2.2'`, `buttress/server/static/index.html` present |
| CLI version flag | `uv run buttress --version` | `0` | **PASS** | `buttress version 0.2.2` (note `buttress version` is not a subcommand; `--version` is the option) |

---

## 2. Detailed Failures & Skips

### 2.1 `mypy src/buttress` on Windows (Exit `1`)
- `src/buttress/remediation/transaction.py:209`: `Module has no attribute "O_DIRECTORY" [attr-defined]`
- `src/buttress/remediation/transaction.py:209`: `Module has no attribute "O_NOFOLLOW" [attr-defined]`
- `src/buttress/remediation/transaction.py:230`: `Module has no attribute "O_NOFOLLOW" [attr-defined]`
- `src/buttress/remediation/transaction.py:270-273, 533, 535`: `Unused "type: ignore" comment [unused-ignore]` (6 occurrences)
- **Root Cause:** POSIX-only `os.O_DIRECTORY`/`os.O_NOFOLLOW` attributes and Windows-specific `type: ignore` comments introduced in PR `#46`, masked in CI because `lint-and-type` only runs on `ubuntu-latest`. Tracked in GitHub Issue `#63`.

### 2.2 Skipped Unit Test (`1 skipped`)
- `test_rollback_rejects_backup_symlink_swapped_at_open` skipped on `win32` (`Deterministic openat symlink-swap test requires POSIX O_NOFOLLOW and dir_fd`), while the 2 Windows reparse-point symlink tests passed.

### 2.3 GitHub Actions CI Status on `af540be`
- Run `46644794175`: `14/14` jobs succeeded (`Lint & Typecheck` on Ubuntu, Python `3.10`–`3.14` on Ubuntu & Windows, `Browser E2E`, `Update Coverage Badge`, `Publish to PyPI`).
- **Gap:** `tests/parity/` is not executed in `.github/workflows/ci.yml`, and `mypy src/buttress` is not executed on Windows. Tracked in GitHub Issue `#69`.
