# CLI Command Reference

The `buttress` CLI (`src/buttress/cli/entrypoint.py`) is powered by Click and Rich. Global flags such as `--root`, `--config`, `--profile`, `--verbose`, `--no-cache`, and `--allow-plugins` are automatically reordered so they behave identically whether placed before or after subcommands:

```bash
buttress --root ./services/billing --profile ci check --json
buttress check --root ./services/billing --profile ci --json
```

## 1. Global Root Options

| Flag | Default | Description |
| --- | --- | --- |
| `-c`, `--config PATH` | Auto-discovered | Explicit path to `buttress.toml` or `pyproject.toml`. |
| `--profile NAME` | None | Activate a named `[profiles.<name>]` overlay on top of base/included configuration. |
| `-r`, `--root PATH` | Current working directory | Target project root directory. |
| `-v`, `--verbose` | Disabled | Enable detailed progress output and stack traces on failures. |
| `-q`, `--quiet` | Disabled | Suppress informational output; print only violations and errors. |
| `--no-cache` | Disabled | Bypass reading or writing `.buttress/cache` SQLite entries for this run. |
| `--cache-dir PATH` | `.buttress/cache` | Override cache directory path relative to root. |
| `--allow-plugins` | Disabled | Explicitly allow executing repository-defined `plugins = [...]` from configuration (can also be enabled with `BUTTRESS_TRUST_PLUGINS=1`). |
| `--version` | N/A | Print the installed Buttress version and exit `0`. |
| `-h`, `--help` | N/A | Show help for root command or any subcommand. |

## 2. Deterministic Exit Codes

CI/CD pipelines can rely on exact exit status semantics tested by `tests/unit/test_cli_exit_codes.py`:

| Exit Code | Category | Meaning |
| --- | --- | --- |
| `0` | Success | Command completed without active violations above failure thresholds. |
| `1` | Architectural Violation | Active contract or module boundary violations detected (filtered by `treat_warnings_as_errors` and `--baseline` if active). |
| `2` | Invalid CLI Usage | Unknown subcommands, invalid options, or missing required arguments. |
| `3` | Configuration Error | Missing config, malformed TOML syntax, unknown contract type, or Pydantic validation error (`ConfigurationError`). |
| `4` | Analysis Incomplete | Unrecoverable source syntax failure, unresolved strict import, or graph/contract evaluation failure. |
| `5` | Operational Error | IO error, Git subprocess error (`VcsError`), path traversal rejection, or remediation transaction failure. |
| `130` | User Interrupted | Clean termination upon `KeyboardInterrupt` (`Ctrl+C`). |

## 3. Discovery, Setup & Configuration Commands

### `buttress init`
Discovers Python source roots and top-level packages and writes `buttress.toml`.
```bash
buttress init --root .
buttress init --force
```

### `buttress configure`
Inspect configuration sections (`modules`, `policies`, `contracts`, `layers`, `interfaces`, `forbidden`, `dimensions`) and run section-aware interactive editing in a terminal:
- Editable interactively: `modules`/`policies`, `layers` (1D contracts; sibling groups written as `a | b`), and `interfaces`.
- Display-only (with guidance to edit directly or use dedicated commands): `contracts`, `forbidden`, and `dimensions`.
- Pass `--non-interactive` to render the section table without prompts.

### `buttress config`
Inspect, validate, export schema, or migrate configuration files:
- `buttress config show`: Display merged 5-tier configuration including active env overrides. Stdout is pure JSON, so it can be piped to tools such as `jq`; the heading goes to stderr.
- `buttress config validate`: Validate TOML syntax, directory existence, and semantic contract schemas.
- `buttress config schema`: Print the JSON Schema for `ButtressConfig`.
- `buttress config migrate --from-tach tach.toml`: Convert a legacy `tach.toml` file into `buttress.toml`.

### `buttress doctor`
Runs environment diagnostics covering Buttress version, Python runtime, config discovery, source roots, Grimp backend, cache readability, `git` binary, and `pytest` plugin visibility. Exits `1` if any diagnostic component fails.

## 4. Scanning & Contract Checking Commands

### `buttress scan`
Parses source files into the dependency graph and warms `.buttress/cache`:
```bash
buttress scan --full
buttress scan -f json
buttress scan -o scan.txt
buttress scan -q
```

### `buttress check`
Evaluates configured built-in contracts, declarative custom rules, and `[[modules]]` boundaries:
```bash
buttress check
buttress check --no-strict-analysis
buttress check --strict-analysis
buttress check -f json
buttress check -f sarif -o buttress.sarif
buttress check --no-baseline --fail-on warning
```
> **Strict analysis default:** Unresolved non-conditional internal imports fail analysis with exit code `4` whenever `strict = true` (the default in `ButtressConfig`, overridable via `BUTTRESS_STRICT` or `--strict-analysis` / `--no-strict-analysis`). Imports in a try body are exempted when a matching handler can catch import failures; imports in its `except`, `else`, or `finally` blocks are not exempted by that handler. Sibling workspace packages during `--workspace` runs are also exempted.

### `buttress check-external`
Cross-checks imported third-party modules against declared requirements in `pyproject.toml` / requirements files and supports `-o path`:
```bash
buttress check-external --include-optional
buttress check-external --manifest requirements.txt -f json -o external_deps.json
```
Undeclared dependencies fail in both modes. Uninstalled imports are reported but are non-fatal by default; `--strict` makes them fail with exit code `1`. JSON `"passed"` matches the exit code: it is `true` when the run exits `0`, including a non-strict run that only reports uninstalled imports, and `false` when the run exits `1`.
In a requirements file, `-r "base #1.txt" # shared` includes `base #1.txt`. Only the trailing
`# shared` is a comment. Single quotes and `--requirement` work the same way.

Requirements files with a word such as `dev`, `test`, `ci`, or `tox` in their name (for example
`requirements-dev.txt`, but not `requirements-latest.txt`) declare development dependencies, which
are considered with `--include-dev`.
With `--include-dev`, PEP 735 `[dependency-groups]` are included. `{ include-group = "name" }`
entries expand recursively in place, preserving order and repeated requirements. Missing groups,
include cycles, invalid group names, normalized duplicates, and malformed include entries are
reported as manifest configuration errors. Group names and include targets must use valid Python
packaging name syntax; valid names are normalized for comparison.

### `buttress contracts`
- `buttress contracts list`: Print configured contracts, types, and severity levels.
- `buttress contracts audit [-f terminal|json] [--json] [--strict]`: Detect conflicting contracts, evaluation errors (exit `4`), ineffective patterns matching zero modules, and stale `# buttress: ignore` comments (`--strict` exits `1` on warnings/stale suppressions).

## 5. Inspection, Graph & Reporting Commands

### `buttress explain`
Explains rule semantics or inspects the shortest dependency chain between two modules:
```bash
buttress explain myapp.domain myapp.web --json
```

### `buttress graph` & `buttress map`
- `buttress graph --format mermaid`: Emit dependency graph as `dot`, `mermaid`, or `json`.
- `buttress map --direction both`: Print afferent/efferent module coupling maps.

### `buttress architecture` & `buttress diff`
- `buttress architecture layers`: Render structured layer hierarchy trees (including nested sibling groups and multi-dimensional layer contracts).
- `buttress architecture diff --base HEAD~1`: Compare topology additions and removals across Git commits.
- `buttress diff --base HEAD~1`: Summarize import edge changes and net compliance deltas.

### `buttress deadcode scan` & `buttress report`
- `buttress deadcode scan [-f terminal|json] [-o path]`: Identify orphaned/unimported Python source modules and unused interface symbols. With terminal format, `-o` saves the report and prints it once; a `.json` output path saves JSON instead. With `-f json -o path`, only a save confirmation is printed.
- `buttress report <MODULE_NAME> [--dependencies] [--usages] [--external] [-f terminal|json] [-o path]`: Summarize direct/transitive dependencies, dependents, and external usage for a module.

## 6. Auto-Remediation, Boundary Sync, Baselines & Tests

### `buttress fix`
Preview, execute, audit, or undo LibCST source fixes:
```bash
buttress fix --scope project
buttress fix --list --include-stale
buttress fix --apply --scope file --file src/myapp/domain.py
buttress fix --history
buttress fix --undo tx_1700000000_abcd1234
```

### `buttress sync` & `buttress mod`
- `buttress sync [--add-missing] [--remove-unused] [--interactive] [--apply] [--dry-run]`: Align `[[modules]]` `depends_on` arrays with observed imports.
- `buttress mod <module> ...`: Manage explicit module boundary policies directly.

### `buttress baseline`
- `buttress baseline create`: Capture active findings into `buttress.baseline.json`.
- `buttress baseline inspect`: Inspect saved baseline entries.
- `buttress baseline diff`: Compare current state against saved baseline (`new`, `existing`, `resolved`).
- `buttress baseline update`: Refresh baseline snapshot cleanly.

### `buttress test` & `buttress install pre-commit`
- `buttress test --base HEAD~1`: Compute downstream impacted modules and affected `pytest` files.
- `buttress install pre-commit`: Add Buttress hook entry to `.pre-commit-config.yaml`.

### `buttress cache`
- `buttress cache status`: Report cached file entries and SQLite DB size.
- `buttress cache verify`: Verify cache schema and file hash integrity.
- `buttress cache clear [--all]`: Purge cached analysis state cleanly.

### `buttress show`
Launch the local Web UI (`http://127.0.0.1:8765`) bound strictly to loopback:
```bash
buttress show . --port 8765 --no-browser
```
