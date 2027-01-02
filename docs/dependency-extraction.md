# Dependency Extraction Architecture

This document traces how Buttress discovers Python modules, extracts static/dynamic imports and inline suppressions, caches per-file parse metadata, and resolves imports into project, stdlib, external, or unresolved targets.

Related docs: [Dependency Graph](dependency-graph.md), [Data Flow](data-flow.md).

---

## 1. Pipeline Overview

`ProjectScanner.scan()` (`src/buttress/analysis/scanner.py`) orchestrates extraction and resolution in three stages:

```mermaid
flowchart LR
    A["Config (source_roots, exclude_patterns)"] --> B["SourceInventoryScanner.scan_project()"]
    B --> C["Project.modules + SourceFile inventory"]
    C --> D{"Cache hit? (path, hash, module, rel_path)"}
    D -- "Hit" --> E["Load CachedFileData"]
    D -- "Miss" --> F["extract_source_imports() (AST imports + tokenizer comments; optional LibCST comments)"]
    F --> G["Store in SQLite CacheManager"]
    E --> H["ImportResolver.resolve()"]
    G --> H
    H --> I["ScanResult (all_imports, external, unresolved, dynamic, suppressions)"]
```

---

## 2. Stage 1 — Module & File Discovery (`discovery.py`)

`SourceInventoryScanner` (`src/buttress/analysis/discovery.py`) walks each configured `source_root` for both `.py` and `.pyi` files:

1. **Exclusion Matching:** Compiles `exclude_patterns` using `pathspec` (gitignore-style matching) and skips matching directories/files (such as `tests/**`, `.venv/**`, `__pycache__/**`).
2. **Module Naming:** Maps `.py` and `.pyi` files relative to each `source_root` into dotted Python module identifiers:
   - `pkg/__init__.py` -> module `pkg` (`is_package = True`)
   - `pkg/__init__.pyi` -> module `pkg` (`is_package = True`)
   - `pkg/sub/mod.py` -> module `pkg.sub.mod` (`is_package = False`)
   - Directories without an `__init__.py` or `__init__.pyi` can still contribute modules; missing ancestor package modules are synthesized for namespace-package paths.
3. **Content Hashing:** `compute_file_sha256(path)` computes SHA-256 digests for cached analysis metadata. Remediation separately hashes current source text to detect stale proposals.
4. **Output:** Produces a `Project` domain object containing `modules: dict[str, Module]` and `SourceFile` entries (`path`, `relative_path`, `content_hash`).

---

## 3. Stage 2 — AST Imports & Inline Comment Extraction (`extractor.py`)

`extract_source_imports()` (`src/buttress/analysis/extractor.py`) parses each source file using Python's `ast` module via `ImportExtractorVisitor(ast.NodeVisitor)`, paired with comment extraction:

### 3.1 Import Context Classification

`ImportExtractorVisitor` tracks nesting depth across blocks to classify each `ImportStatement`:

| AST Construct | Context Flag / Behavior |
| --- | --- |
| `if TYPE_CHECKING:` / `if typing.TYPE_CHECKING:` | Sets `is_type_checking = True` (`_type_checking_depth > 0`). |
| `if sys.version_info ...:` / `if sys.platform ...:` | Sets `is_conditional = True` (`_conditional_depth > 0`). |
| Try body with a matching handler (`ImportError`, `ModuleNotFoundError`, `Exception`, `BaseException`, or a tuple containing one; bare `except` also matches), including Python 3.11+ `except*` | Marks imports in the try body `is_conditional = True`; handler, `else`, and `finally` imports do not inherit that handler's conditional context. Unknown exception aliases and unrelated exception types do not make the try body conditional. |
| Function/method body (`def` / `async def`) | Marks imports inside callables as lazy/function-scoped (`is_lazy = True`). |
| `importlib.import_module("...")` / `__import__("...")` (`visit_Call`) | Extracts string-literal targets as `is_dynamic = True` (or records dynamic call sites when non-literal). |
| Multi-line `import` / `from ... import (...)` | `_attach_import_line_spans()` uses AST statement ranges and columns to assign an enclosing `(start_line, end_line)` span to a suppression comment on the opening/closing line or a non-alias intermediate line, but only when exactly one import matches. |

### 3.2 Inline Suppressions

- `extract_source_imports()` extracts imports with AST and, by default, extracts comments with `extract_inline_suppressions()` using Python's tokenizer. Its optional `use_libcst=True` path uses `extract_inline_suppressions_libcst()` and LibCST source positions; that extractor falls back to the tokenizer if LibCST parsing fails. Both comment paths use the same AST-based span attachment.
- Inline comments match `# buttress: ignore`, optionally scoped to an exact rule name such as `# buttress: ignore[LayersContract]`. The resulting `Suppression` stores the trimmed raw comment in `reason`, the rule name, source location, and source module. Although `Suppression` has an `expires` field, inline comment extraction does not parse or populate expiry metadata.
- A qualifying multiline-import comment receives `line_span` on the `Suppression`, not on an `ImportStatement`. Comments on imported-alias lines do not receive the broader statement span; their matching follows the extracted import location. Comments that fall outside an import's AST range, or match more than one import, are left without an attached span.
- `Suppression.matches()` requires the same file for inline suppressions and enforces `rule_name` when present. It matches a finding on the comment line, within an attached `line_span`, or when the comment lies within that finding's source-location range; it does not use a line-distance heuristic.

---

## 4. Stage 3 — SQLite Parse Cache (`scanner.py` & `infrastructure/cache/`)

When `CacheManager` is enabled:

- Cache entries are stored in `.buttress/cache/metadata.sqlite3` (`SCHEMA_VERSION = "3"`).
- A file-cache lookup requires matching `file_path`, `source_module`, `relative_path`, and `content_hash`. The SQLite primary key is `(file_path, source_module, relative_path)`; a new write replaces that identity's prior content-hash entry. This isolates identical files scanned under different module or source-root contexts.
- A schema-version mismatch recreates the per-file cache table. For database-level corruption, `CacheManager` coordinates session acquisition and recovery atomically under `CacheManager._lock` (`SqliteCacheStore.reserve_session()` reserves an outer session slot before entering `session()`): if no session holds a connection, it immediately unlinks `metadata.sqlite3` and its `-wal`, `-shm`, and `-journal` sidecars and resets the store; if one or more sessions are active (including concurrent threads), recovery is deferred, the active store is marked corrupted so unwinding sessions roll back, `clear()` becomes a safe no-op, `get_stats()` returns empty-cache metrics (`file_count = 0`, `graph_snapshot_count = 0`, `db_size_bytes = 0`, preserving `enabled` and `db_path`), and further cache operations fall back to uncached mode until the last active session closes its SQLite connection and physical cleanup runs. If file deletion still fails after all active sessions have closed, `CacheError` is raised rather than silently leaving a corrupt database behind; failed cache reads outside recovery continue to be treated as misses so scanning can proceed uncached.
- Invalid cached JSON rows are treated as cache misses. The cache uses SQLite WAL mode; cache data is persisted in the database, while the cache remains rebuildable from source files.

---

## 5. Stage 4 — Import Resolution (`resolver.py`)

`ImportResolver.resolve(statement)` (`src/buttress/analysis/resolver.py`) classifies every extracted `ImportStatement`:

1. **Relative Imports (`_resolve_relative_import`):**
   - Counts leading dots in `statement.target_module` and computes the anchor from `source_module` and whether that module is a package (including `__init__.py` / `__init__.pyi` modules).
   - Relative `importlib.import_module()` calls use their literal `package` argument as the anchor, not the caller. Missing or non-literal package arguments are recorded as unresolved dynamic sites.
   - If the relative-import level would escape past the top-level package boundary, `_resolve_relative_import()` raises `InvalidRelativeImportError`; it does not return an unresolved target for that case.
2. **Absolute Imports (`_resolve_absolute_import`):**
   - Checks `is_project_module()` against discovered module names and their synthesized ancestor package names; it does not infer arbitrary undiscovered descendants.
   - Checks `is_stdlib()` via `stdlib.py` (`sys.stdlib_module_names` on Python 3.10+).
   - Checks `is_external()` via `ExternalDependencyResolver` (installed distributions / third-party packages, excluding editable-installed local project packages from `ScanResult.external_imports`).
3. **Strict Unresolved Handling:**
   - Unresolved internal imports are collected in `ScanResult.unresolved_imports`.
   - Under `strict = true` (the `ButtressConfig` default), `buttress check` blocks non-conditional unresolved imports through `AnalysisService.find_blocking_unresolved_imports()` and exits with code `4`. In a `--workspace` check, unresolved imports rooted in sibling workspace packages are also exempted.
   - The Python API calls `AnalysisService.enforce_strict_analysis()` for checks; REST handlers (including `/api/v1/check`, `/api/v1/violations/{finding_id}`, `/api/v1/baseline*`, and `/api/v1/remediations/{plan,preview,apply}`) map `UnresolvedModuleError` to HTTP `422` (`ANALYSIS_INCOMPLETE`).

---

## 6. Known Limitations

- Dynamic imports with non-literal expressions (`importlib.import_module(var_name)`) are flagged as `dynamic` sites rather than resolved to concrete graph edges.
- Star imports (`from pkg import *`) create a module-level dependency edge to `pkg` without statically expanding every re-exported symbol name.
