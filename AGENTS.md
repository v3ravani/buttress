# AI Coding Agent Guide (`AGENTS.md`)

This document provides repository structure, architectural boundaries, coding conventions, verification gates, and operational guidelines for AI coding agents working on **Buttress**.

For high-level architecture and contributor setup, see [System Architecture](docs/system-architecture.md) and [Contributing Guide](CONTRIBUTING.md).

---

## 1. Repository Layout

```text
buttress/
├── .github/workflows/ci.yml      # CI matrix (Ruff, strict Mypy, pytest + 68% cov gate, Playwright E2E, PyPI publish)
├── docs/                         # Technical documentation (CLI, API, contracts, remediation, testing, security)
├── pyproject.toml                # Package metadata, Ruff config, strict Mypy config, pytest config
├── src/buttress/
│   ├── analysis/                 # Discovery, AST/LibCST extraction, import resolution, external manifests
│   ├── api/                      # Public Python SDK (`Project`, `scan_project`, `check_project`)
│   ├── application/              # Use-case services (`AnalysisService`, `BaselineService`, `SyncService`, `TestImpactService`)
│   ├── cli/                      # Click CLI entrypoint (`entrypoint.py`), command modules, Rich formatters
│   ├── configuration/            # Config loading, profile/env/CLI precedence, Pydantic models, TOML/JSON schema
│   ├── contracts/                # Contract registry & 9 contract evaluators
│   ├── domain/                   # Core domain models (`DependencyGraph`, `ImportStatement`, `Finding`, `Contract`, `Suppression`)
│   ├── infrastructure/           # SQLite cache (`cache/`), exporters (`exporters/`), Git VCS (`vcs/`), Grimp adapter
│   ├── integrations/             # Pytest plugin, pre-commit hook generator, GitHub Actions helper
│   ├── plugins/                  # Entry-point plugin loader & isolation manager
│   ├── remediation/              # Planning, conflict detection, LibCST transformers, 6 built-in rules, transactions
│   ├── server/                   # Loopback HTTP server, router, security guards, REST handlers, vanilla JS Web UI
│   └── utils/                    # Atomic file writes, file locking, path containment helpers
└── tests/
    ├── unit/                     # Unit & integration tests (CI coverage target)
    ├── e2e/                      # Playwright Chromium browser audit tests
    └── parity/                   # Differential parity suite against real `import-linter` and `tach`
```

---

## 2. Architectural Boundaries & Design Rules

Buttress enforces its own modular boundaries (verified by `tests/unit/test_internal_architecture.py`):

1. **Layered Dependency Direction:**
   - `cli` / `server` / `api` -> `application` / `remediation` / `contracts` -> `analysis` / `configuration` / `infrastructure` -> `domain` / `utils`.
   - `domain/` must remain independent of `cli/`, `server/`, and `infrastructure/`.
2. **State & Coordinator:**
   - `Project` (`src/buttress/api/project.py`) is the stateful coordinator shared across the CLI, Python SDK, and HTTP server.
3. **Security & Sandboxing:**
   - Project file reads, writes, and remediation backups resolve strictly inside `project_root` or `tx_backup_dir` (`SecurityTraversalError` on escapes).
   - Web UI static asset deliveries in `ButtressRequestHandler._serve_static_file()` resolve strictly inside `static_dir` (`src/buttress/server/static/` by default).
   - Server binds strictly to loopback (`127.0.0.1`, `localhost`, `::1`); no external network calls or telemetry exist in runtime code.
4. **Offline-First & Deterministic:**
   - Analysis, contract evaluation, and remediation must work 100% offline with deterministic output ordering.

---

## 3. Coding Conventions

- **Python Compatibility:** `requires-python = ">=3.10"`. Use `from __future__ import annotations` and Python 3.10-safe stdlib/typing constructs (for example, `tomli` fallback when `tomllib` is unavailable, `Any` typing for `ast.TryStar` introduced in Python 3.11).
- **Strict Typing:** `mypy src/buttress` runs with `strict = true` (`pyproject.toml`). All functions, methods, and attributes in `src/buttress/` must be fully typed.
- **Linting & Style:** `ruff check src tests` enforces rules `E`, `F`, `W`, `B`, `I` (`line-length = 100`, ignore `E501`).
- **No Silent Failures:** Never swallow persistence, manifest parsing, plugin loading, or contract evaluation errors. Raise explicit typed `ButtressError` subclasses (`ConfigurationError`, `RemediationTransactionError`, `PluginLoadError`, `SecurityTraversalError`).
- **Atomic Disk Writes:** Always use `atomic_write`, `atomic_write_bytes`, and `locked_file_transaction` from `src/buttress/utils/atomic_write.py` for persistent state (`buttress.toml`, `remediation_history.json`, baselines).
- **Avoid Logic Duplication:** Reuse shared helpers (e.g., `AnalysisService.enforce_strict_analysis()`, `TransactionManager._restore_written_files()`, `SourceCodeTransformer`).

---

## 4. Development & Verification Workflow

Run all required checks before committing or releasing:

```bash
# 1. Lint & import sorting
ruff check src tests

# 2. Strict static type checking
mypy src/buttress

# 3. Unit & integration suite with CI coverage threshold (68%)
pytest tests/unit --cov=buttress --cov-report=term-missing --cov-fail-under=68 -q

# 4. Headless Chromium browser E2E suite
pytest tests/e2e/test_browser_audit.py -q

# 5. Optional differential parity suite (requires import-linter & tach or uvx)
pytest tests/parity -v
```

---

## 5. Rules for AI Coding Agents

1. **Inspect Before Editing:** Read the target module and its callers/tests before changing code. Do not assume behavior from filenames or memory.
2. **Preserve Public APIs & Backward Compatibility:** Keep `buttress.api`, CLI subcommands/flags/exit codes (`0`–`5`, `130`), and TOML configuration schemas backward compatible.
3. **Add Regression Tests:** Every bug fix must include targeted regression tests (including fault-injection tests for error paths) without weakening assertions or lowering quality gates.
4. **Keep Local Artifacts Out of Git:** Never stage or commit local `demo/`, `audit/`, `dist/`, `build/`, or temporary scratch files. Always stage explicit file paths (`git add <paths>`).
5. **Documentation Consistency:** Keep `pyproject.toml`, `src/buttress/version.py`, `README.md`, `CHANGELOG.md`, `AGENTS.md`, and `docs/*.md` consistent with verified code and test results.
