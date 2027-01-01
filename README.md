<p align="center">
  <img src="https://raw.githubusercontent.com/v3ravani/buttress/main/docs/assets/buttress-logo.png" alt="Buttress Logo" width="132" />
</p>

<h1 align="center">Buttress</h1>

<p align="center">
  <strong>Offline-first Python architecture governance, dependency graph analysis, and LibCST auto-remediation.</strong>
</p>

<p align="center">
  <a href="https://github.com/v3ravani/buttress/actions/workflows/ci.yml"><img src="https://github.com/v3ravani/buttress/actions/workflows/ci.yml/badge.svg" alt="CI Status" /></a>
  <a href="https://pypi.org/project/buttress/"><img src="https://img.shields.io/pypi/v/buttress?label=pypi&color=18181b&style=flat-square&logo=pypi&logoColor=white" alt="PyPI v0.3.0" /></a>
  <a href="https://pypi.org/project/buttress/"><img src="https://img.shields.io/pypi/pyversions/buttress?style=flat-square&color=18181b&logo=python&logoColor=white" alt="Python 3.10 | 3.11 | 3.12 | 3.13 | 3.14" /></a>
  <a href="https://github.com/v3ravani/buttress/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-MIT-18181b?style=flat-square" alt="License MIT" /></a>
  <a href="https://github.com/v3ravani/buttress/blob/main/docs/testing.md"><img src="https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/v3ravani/buttress/badges/coverage.json&style=flat-square&color=18181b" alt="Test Coverage" /></a>
  <a href="https://github.com/v3ravani/buttress/blob/main/pyproject.toml"><img src="https://img.shields.io/badge/code%20quality-ruff%20%2B%20mypy%20strict-18181b?style=flat-square" alt="Ruff + mypy strict" /></a>
</p>

<p align="center">
  <a href="#quick-start">Quick Start</a> &bull;
  <a href="#contracts">Contracts</a> &bull;
  <a href="#auto-remediation">Auto-Remediation</a> &bull;
  <a href="#web-ui--cli">Web UI &amp; CLI</a> &bull;
  <a href="#documentation">Documentation</a>
</p>

---

**Buttress** enforces modular Python architecture locally with zero cloud dependencies or telemetry. It builds a module dependency graph from discovered imports, caches per-file analysis metadata in SQLite, validates structural contracts and explicit module policies, applies eligible remediation edits with per-file atomic writes and rollback recovery, tracks debt baselines, filters affected `pytest` targets from git diffs, and includes a loopback Web UI (`buttress show`).

## Table of Contents

- [Features](#features)
- [Installation](#installation)
- [Quick Start](#quick-start)
- [Configuration](#configuration)
- [Contracts](#contracts)
- [Auto-Remediation](#auto-remediation)
- [Web UI & CLI](#web-ui--cli)
- [Python SDK & CI](#python-sdk--ci)
- [Documentation](#documentation)

---

## Features

- **9 Built-in Contract Types:** Enforce `layers`, `forbidden`, `protected`, `independence`, `acyclic_siblings`, `module_policy` (`[[modules]]`), `public_interface`, and `custom` / `declarative` (alias) governance rules.
- **Dependency Graph & Cache:** Incremental SQLite AST parsing with `Ca`, `Ce`, Instability (`I`), cycle detection, shortest-path traces, and external manifest verification (`buttress check-external`).
- **LibCST Auto-Remediation:** Automatically fix unused forbidden imports, `if TYPE_CHECKING:` guards, public facade rewrites, lazy imports, and stale inline ignores with SHA-256 verification and `--undo` rollback.
- **Baselines & Test Impact:** Adopt incrementally with fingerprinted `buttress.baseline.json` regression checks and run only diff-impacted tests via `buttress test` or `pytest --buttress-impact`.
- **Local Web UI & Reporting:** Inspect graphs, contracts, violations, diffs, and settings in `buttress show` (`127.0.0.1`), or export `JSON`, `SARIF 2.1.0`, `DOT`, and `Mermaid`.

---

## Installation

Requires **Python `>= 3.10`**.

```bash
# Install from PyPI
pip install buttress

# Or isolate globally as a CLI tool with uv
uv tool install buttress

# Optional extras
pip install "buttress[test]"   # pytest + coverage + networkx test helpers
pip install "buttress[e2e]"    # playwright browser automation
pip install "buttress[dev]"    # full contributor toolchain (test, e2e, mypy, ruff)
```

Or install from source for local development:

```bash
git clone https://github.com/v3ravani/buttress.git
cd buttress
uv sync --extra dev
uv run buttress doctor
```

---

## Quick Start

```bash
buttress init      # Discover source roots and create buttress.toml
buttress scan      # Build dependency graph & warm SQLite cache
buttress check     # Evaluate all contracts and module policies
buttress show      # Open the local Web UI (http://127.0.0.1:8765)
```

---

## Configuration

From highest to lowest priority, settings come from CLI flags, `BUTTRESS_*` environment variables, the selected `[profiles.<name>]` profile, the project configuration merged over its includes, and built-in defaults.

```toml
source_roots = ["src"]
project_packages = ["ecommerce"]
strict = true
include_type_checking = true

[[contracts]]
name = "Clean Layers"
type = "layers"
containers = ["ecommerce"]
layers = ["web", "services", "domain", "models"]

[[contracts]]
name = "No Domain Web Imports"
type = "forbidden"
source_modules = ["ecommerce.domain"]
forbidden_modules = ["ecommerce.web"]

[[modules]]
path = "ecommerce.models"
depends_on = []
cannot_depend_on = ["ecommerce.web"]
```

---

## Contracts

| Type | Purpose | Key Fields |
| --- | --- | --- |
| `forbidden` | Block direct or indirect imports to forbidden targets | `source_modules`, `forbidden_modules` |
| `protected` | Restrict package imports to approved callers | `packages`, `allowed_importers` |
| `layers` | Enforce top-down dependency tiers | `layers`, `containers`, `closed` |
| `independence` | Enforce mutual isolation among peer slices | `modules` |
| `acyclic_siblings` | Prohibit dependency cycles under a parent package | `parent_package`, `recursive` |
| `module_policy` | Per-module `depends_on`, `cannot_depend_on`, `visibility` | Declared via `[[modules]]` |
| `public_interface` | Restrict imports to `__all__` / declared exports | `module_path`, `public_interface` |
| `custom` / `declarative` | Max fan-out, naming conventions, ownership, allowed/restricted imports | `capability` + rule fields |

Suppress a specific line temporarily with `# buttress: ignore[Contract Name]`, and audit rules for conflicts or stale ignores with `buttress contracts audit`. See [docs/contracts.md](https://github.com/v3ravani/buttress/blob/main/docs/contracts.md) for all schemas.

---

## Auto-Remediation

Preview proposed source edits, apply eligible automatic fixes with per-file atomic writes and mirrored `.bak` snapshots in `.buttress/backups/`, or roll back a recorded transaction:

```bash
buttress fix                  # Preview unified CST diffs without modifying disk
buttress fix --apply          # Apply eligible automatic fixes + verify post-fix
buttress fix --history        # List remediation transaction ledger
buttress fix --undo <tx_id>   # Restore pre-fix file states atomically
```

Read [docs/remediation.md](https://github.com/v3ravani/buttress/blob/main/docs/remediation.md) for all 6 built-in fixers and SHA-256 conflict guards.

---

## Web UI & CLI

Launch the local monochrome dashboard (`127.0.0.1` loopback with strict `Host`, `Origin`, and `CSP` checks):

```bash
buttress show --port 8765
```

Common daily CLI workflows:

| Command | Action |
| --- | --- |
| `buttress check` | Enforce contracts & auto-apply `buttress.baseline.json` (`--no-baseline` to inspect all) |
| `buttress sync --apply` | Sync `[[modules]]` `depends_on` lists cleanly with real imports |
| `buttress check-external` | Audit third-party imports against `pyproject.toml` / requirements files |
| `buttress test --base HEAD~1` | Compute impacted downstream `pytest` files from git diff |
| `buttress check -f sarif -o buttress.sarif` | Export findings as `sarif`, `json`, `text`, `github`, or `terminal` |

Full command options and exit codes (`0` to `130`) are documented in [docs/cli.md](https://github.com/v3ravani/buttress/blob/main/docs/cli.md).

---

## Python SDK & CI

```python
from pathlib import Path
from buttress.api import Project

project = Project.open(Path("."))
scan = project.scan()
active, suppressed, summary = project.check()
diff = project.compare_baseline(active)
```

In GitHub Actions, run `buttress check` and export SARIF via `buttress check -f sarif -o buttress.sarif`. For pre-commit, run `buttress install pre-commit`. For `pytest` test filtering, run `pytest --buttress-impact`.

---

## Documentation

| Guide | Coverage |
| --- | --- |
| [Setup & Installation](https://github.com/v3ravani/buttress/blob/main/docs/setup.md) | `uv` / `pip` setup, monorepos, initialization, and Web UI launch |
| [Requirements](https://github.com/v3ravani/buttress/blob/main/docs/requirements.md) | Python versions, dependencies, OS support, and runtime constraints |
| [Contracts Specification](https://github.com/v3ravani/buttress/blob/main/docs/contracts.md) | All 9 contract types, `[[modules]]`, custom capabilities, and audits |
| [Auto-Remediation](https://github.com/v3ravani/buttress/blob/main/docs/remediation.md) | LibCST transform pipeline, built-in fixers, safety, and rollback |
| [CLI Reference](https://github.com/v3ravani/buttress/blob/main/docs/cli.md) | Complete CLI commands, global flags, and exit codes |
| [SDK & REST API Reference](https://github.com/v3ravani/buttress/blob/main/docs/api-reference.md) | Python `buttress.api` SDK and `/api/v1/*` server endpoints |
| [System Architecture](https://github.com/v3ravani/buttress/blob/main/docs/system-architecture.md) | Package layers, concurrency locking, and atomic persistence |
| [Data Flow](https://github.com/v3ravani/buttress/blob/main/docs/data-flow.md) | Scan caching, contract evaluation, and remediation pipelines |
| [Entity Relationships](https://github.com/v3ravani/buttress/blob/main/docs/entity-relationship.md) | Domain models, graph entities, baseline, and transaction records |
| [Testing Guide](https://github.com/v3ravani/buttress/blob/main/docs/testing.md) | Unit tests, `mypy --strict`, `ruff`, benchmarks, and Playwright E2E |
| [Security Model](https://github.com/v3ravani/buttress/blob/main/docs/security.md) | Loopback isolation, Host/Origin/CSP checks, sandboxing, and VCS safety |
| [Troubleshooting](https://github.com/v3ravani/buttress/blob/main/docs/troubleshooting.md) | Error codes (`CFG_*`, `RES_*`, `SEC_*`, `VCS_*`, `REM_*`) and fixes |
| [Contributing Guide](https://github.com/v3ravani/buttress/blob/main/CONTRIBUTING.md) | Development workflow, verification checklist, and AI contribution rules |

---

<p align="center">
  Licensed under the <strong>MIT License</strong><br />
  Built by <a href="https://www.virajravani.in">Viraj Ravani</a>
</p>
