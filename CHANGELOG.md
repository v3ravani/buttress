# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]
- Reject a configured `cache_dir` that resolves outside the project root, or onto the project root itself, before any cache command creates, probes or clears it (#342).
- Recover from malformed or non-object JSON in the SQLite file cache during scans and direct reads (#310).
- Keep unrelated root-level contracts in `pyproject.toml` intact when deleting a Buttress contract (#246).
- Prevent unsafe lazy import remediation when a function docstring
  shares a line with another statement.
- Account for variadic parameter annotations in synchronous and
  asynchronous functions during lazy import analysis.

### Added
- **Local LSP diagnostic adapter foundation (#5)**: Reuse project analysis for local, UTF-16 LSP diagnostic notifications, stale URI clearing and cancellation. This independent integration does not add a watch mode or full language server command. See [adapter documentation](docs/lsp-diagnostics.md).

### Fixed
- **Parity Dependency Python 3.10 Compatibility (#184)**: Added the `; python_version >= '3.11'` marker to `import-linter==2.17` in `[project.optional-dependencies].parity` in `pyproject.toml` so `uv run` and `uv sync` resolve cleanly while preserving `requires-python = ">=3.10"`.
- **Show Remediation Conflicts & Validate `--scope` Flags in `buttress fix` (#306)**: Updated `fix_cmd()` in `src/buttress/cli/commands/fix_cmd.py` to print `plan.conflicts` even when zero proposals remain eligible, normalize `--scope` to lowercase, strip `--file`/`--contract`, and exit `2` when `--scope file` or `--scope contract` is missing its required target flag. Added regression tests in `tests/unit/test_remediation_api_and_cli.py`.
- **Scope-Aware Shadowing Checks and `ast.Import` + `symbol` Safety (#322)**: Replaced naive `ast.walk` in `SemanticImportTransformer.find_attribute_chains()` (`src/buttress/remediation/transformer.py`) with `_ScopeAwareChainFinder` so shadowed local parameters, variables, comprehension targets, lambdas, closures, class attributes, and local imports are not rewritten as module attribute chains, and added guards in `SemanticImportTransformer.transform()` so `ast.Import` + `symbol` rewrites block cleanly instead of emitting broken `.symbol` attribute calls, shadowed target captures, or dangling `NameError` references. Added regression tests in `tests/unit/test_semantic_remediation_transformer.py`.
- **Conditional and Nested Import Remediation (#313)**: `RemoveUnusedForbiddenImportRule` and `WrapTypeCheckingGuardRule` now act only on imports placed directly in the module body. Imports inside `try`, `if`, `with`, function or class blocks are reported as `MANUAL` instead of being removed or moved. The check is shared with `LazyImportWrapperRule`. Added regression tests in `tests/unit/test_remediation_rules.py`.
- **Manifest Parsing Outside the Workspace, `-r` Sources & UTF-8 BOM (#316)**: `ManifestParser.parse_all(target_dir=...)` now validates requirements files and their includes against `target_dir` instead of the workspace root, files included with `-r` are listed once in `manifest_sources`, and `requirements*.txt` and `setup.cfg` files saved with a UTF-8 BOM are read correctly. Added regression tests in `tests/unit/test_external_manifest_validation.py`.
- **Deduplicate Policy Conflicts & Detect Sibling/Dimension Layer Conflicts (#318)**: Updated `ContractAnalyzer.detect_conflicts()` in `src/buttress/contracts/analyzer.py` to deduplicate conflict messages (preserving order) and added `_layer_order_conflicts()` to inspect individual modules in `layer_defs` sibling groups and every `dimension_defs` plane. Added regression tests in `tests/unit/test_deprecation_and_conflicts.py`.
- **PEP 695 `type_params` Now Counted as Definition-Time Usage (#312)**: Updated `FunctionUsageFinder._visit_function()` in `src/buttress/remediation/rules/builtin/lazy_import_wrapper.py` to visit `node.type_params` (guarded for Python < 3.12 compatibility) before pushing function scope, preventing `LazyImportWrapperRule` from moving type-bound imports inside functions. Added regression test in `tests/unit/test_remediation_rules.py`.
- **Escape Dynamic Rich Markup in 8 CLI Command Modules (#309)**: Wrapped dynamic paths, module/workspace/rule names, and exception text with `rich.markup.escape()` across `baseline_cmd`, `cache_cmd`, `check_external_cmd`, `config_cmd`, `contracts_cmd`, `doctor_cmd`, `init_cmd`, and `report_cmd` (keeping plain `click.confirm()` prompts unescaped). Added regression tests in `tests/unit/test_cli_commands.py`.
- **Resolve Relative `--root` Paths and Preserve Windows Backslashes in `--pytest-args` (#307)**: Updated `init_cmd` (`--config-path`) and `baseline create` (`-o`/`--output`) to resolve relative paths against `ctx.project_root`, and added `_split_pytest_args()` in `src/buttress/cli/commands/test_cmd.py` to preserve Windows backslashes and handle quoted values (including `--option="path with spaces"`) when splitting `--pytest-args`. Added unit tests in `tests/unit/test_cli_commands.py`.
- **Focus Cancel on Dangerous Confirmations & Restore Focus (#296)**: Updated `openConfirmModal()` in `src/buttress/server/static/js/core/dom.js` to focus `#confirm-modal-cancel` when `dangerous` is true (keeping `#confirm-modal-accept` focused for non-dangerous dialogs) and restore focus to the previously focused element on close. Styled `.btn-danger-outline` with `var(--sem-err-border)` in `src/buttress/server/static/css/components.css` and extended Playwright focus assertions in `tests/e2e/test_browser_audit.py`.
- **Detect Ineffective `ProtectedContract` References (#300)**: Added a `ProtectedContract` branch to `ContractAnalyzer.detect_ineffective_contracts()` in `src/buttress/contracts/analyzer.py` so unmatched `packages` and `allowed_importers` entries emit warnings while skipping `"*"` and `"**"` wildcards. Added regression tests in `tests/unit/test_deprecation_and_conflicts.py`.
- **Migrate `allow_indirect_imports` in Import Linter INI Files (#295)**: Updated `migrate_import_linter_ini()` in `src/buttress/configuration/migration.py` to read Import Linter's `allow_indirect_imports` option for `forbidden` contracts while keeping fallback support for the legacy `allow_indirect` spelling. Added regression tests in `tests/unit/test_migration_and_domains.py`.
- **Honor Explicit Empty `declared_dependencies` List (#297)**: Updated `check_external_dependencies()` in `src/buttress/api/analysis.py` to check `declared_dependencies is not None` instead of truthiness, so passing `[]` no longer falls back to workspace manifest auto-discovery. Added a regression test in `tests/unit/test_public_api.py`.
- **CLI Reference Metadata No Longer Leaks `Sentinel.UNSET` (#317)**: Updated `_serialize_param()` in `src/buttress/server/api/metadata.py` to treat Click 8.2+ `UNSET` sentinels as `None` (with a fallback for Click < 8.2). Added regression coverage in `tests/unit/test_settings_help_about_api.py`.
- **Reject Malformed Suppression Expiration Dates (#304)**: `Suppression.is_expired()` in `src/buttress/domain/suppression.py` now enforces strict `YYYY-MM-DD` ISO dates consistently across Python 3.10–3.14 and raises `ValueError` instead of silently returning `False` for malformed values. Added regression tests in `tests/unit/test_domain_models.py`.
- Reuse only top-level `TYPE_CHECKING` blocks so moved imports do not inherit an unrelated condition or exception handler (#314).
- **Web UI Async Race Guards & Search Gaps (#320)**: Ignore late or failed older responses in Settings tabs and saves, Baselines loads, Contracts audits, and global search. The Baselines Drift & Resolved filter now matches targets and messages, and selecting a contract in global search opens the Contracts view filtered to it. Added Playwright E2E coverage in `tests/e2e/test_browser_audit.py`.
- **Remediation Web UI Safety Warning (#254)**: Updated **Apply Selected Fix** in `src/buttress/server/static/js/views/remediation.js` to capture the selected proposal, display a warning with the safety classification (`proposal.safety`, or `unknown` if missing), and apply dangerous confirmation styling when `proposal.safety !== "safe"`. Updated `docs/remediation.md` and added Playwright E2E regression tests covering all four `SafetyClassification` values in `tests/e2e/test_browser_audit.py`.
- **TOML Writer Corrupted Untouched Multiline Values and Duplicated Whitespace-Padded Headers (#245)**: Updated `patch_toml_keys_preserving_comments()` in `src/buttress/configuration/writer.py` to skip untouched multiline values (including dotted and quoted key assignments) as whole spans, and normalized whitespace around table header brackets and dotted separators in `_locate_target_span()` so `[ tool.buttress ]` and `[ buttress ]` update in place. Added regression tests in `tests/unit/test_configuration.py`.
- **CLI Consistency and Output Bugs (#263)**: Escaped dynamic Rich markup in `fix_cmd` so bracketed status tags, explanations, finding IDs and file paths render literally. `configure` now honors `--profile`, edits grouped `[contracts.*]` layer contracts without rejecting them, marks optional sibling layers in the layers table, and preserves an explicit `public_interface = []` when Enter is pressed. `mod --list` honors `--profile`, malformed `[tool]` and `[tool.buttress]` tables raise a configuration error instead of an attribute error, and dependency conflicts exit `3`. `config show` prints its banner to stderr so stdout is pure JSON, and `check-external -f json` reports `passed` in line with its exit code, so non-strict uninstalled imports pass with exit `0`. Added regression tests in `tests/unit/test_cli_commands.py`, `tests/unit/test_configure_renderers.py`, and `tests/unit/test_remediation_api_and_cli.py`.
- **Web UI Polish Fixes (#266)**: Allow `.tab-bar` wrapping on narrow viewports, preserve Violations rule filter on Re-run Check, reflect Undo verification status in toast and guard `loadHistory()`, expose and render dynamic `config_file` and `baseline_file` labels (including `/api/v1/baseline` and `/api/v1/sync/*` payloads), refresh Settings view-local panels on Save/Rescan, and use `dependency_chain` in `overview.js`. Added Playwright E2E coverage in `tests/e2e/test_browser_audit.py`.
- **Nested Exhaustive Containers, Mermaid Escaping, Cache Notes & LSP Non-UTF-8 (#268)**: Run exhaustive checks after populating all containers in `LayersContract`, escape `#` and newlines in Mermaid node labels, preserve teardown recovery errors via `add_note()`/logging in `CacheManager`, and skip unreadable/non-UTF-8 files in `diagnostics_by_uri()`. Added regression tests across unit suites.
- **SQLite Cache Corruption Recovery on Reads (#257)**: `SqliteCacheStore.get_file()` and `get_graph()` now raise `CacheCorruptionError` when a cache read hits a missing/corrupt table or undecodable JSON, instead of silently returning `None`, so `CacheManager` rebuilds the damaged cache. Added regression tests in `tests/unit/test_caching.py`.
- **Violation-Scoped `ignore_imports` & Case-Sensitive Globs (#260)**: `LayersContract` and `DeclarativeContract._eval_ownership()` now evaluate `matches_any_ignore_rule()` only for actual violations, and `src/buttress/contracts/` now uses `fnmatch.fnmatchcase()`. Added regression tests in `tests/unit/test_layers_multidimensional_and_closed.py` and `tests/unit/test_contracts.py`.
- **Exclusive Public Interface Submodule Enforcement (#261)**: `PublicInterfaceContract` and `ModulePolicyContract` now check `exclusive` / `exclusive_interface` independently of `imported_symbol`, rejecting public-symbol imports from internal submodules unless the submodule is explicitly exposed. Added regression tests in `tests/unit/test_contracts.py`.
- **Wildcard Forbidden Import Guard (#247)**: `RemoveUnusedForbiddenImportRule` now rejects `target_sym == "*"` and marks wildcard imports as `MANUAL` instead of proposing auto-removal. Added regression tests in `tests/unit/test_remediation_rules.py`.
- **Optional Sibling Groups and Every Ancestor in INI Migration (#255)**: `migrate_import_linter_ini()` now parses optional sibling groups such as `(app.api | app.worker)` into clean names recorded in `optional_layers`, and expands several `acyclic_siblings` ancestors into one deduplicated, independent contract per ancestor instead of dropping all but the first. Added regression tests in `tests/unit/test_migration_and_domains.py`.
- **Package Instability Calculation (#265)**: Fixed `GET /api/v1/health` to exclude intra-package dependencies when calculating afferent and efferent coupling. Added regression tests for isolated packages and mixed internal and cross-package dependencies.
- **Sync Preserves `domain.toml` Ownership, Transactional Writes & `[tool]` Guards (#250)**: Updated `SyncService.apply_sync()` in `src/buttress/application/sync_service.py` to skip modules owned by decentralized `domain.toml` / `buttress.domain.toml` configs (using `project_root` when passed from `Project.sync()`, `synchronize_dependencies()`, and `buttress sync` so `--config` files outside the repo root are handled properly), wrap writes in `update_toml_transaction(..., skip_if_unchanged=True)`, and validate `[tool]` / `[tool.buttress]` as TOML tables without creating empty tables when unchanged. Added regression tests in `tests/unit/test_application_services.py` and `tests/unit/test_tach_parity_features.py`.
- **Contract Builder `ownership_map`, Optional Fields & Legacy Aliases (#253)**: Updated `src/buttress/server/static/js/views/contracts.js` to split `ownership_map` lines on the first colon only (`indexOf(":")`), delete cleared optional `naming_convention` and custom plugin fields from the saved payload, and remove superseded `source_pattern`, `forbidden_pattern`, and `module_patterns` keys when saving normalized fields. Added Playwright E2E coverage in `tests/e2e/test_browser_audit.py`.
- **Remediation API Scope Filters & Exact Path Matching (#252)**: Updated `get_remediation_plan()` and `post_remediation_apply()` in `src/buttress/server/api/handlers.py` to require non-empty `file`/`contract` for `file`/`contract` scopes, strip filter inputs, and forward `rule_filter`, and updated `RemediationService.create_plan()` in `src/buttress/remediation/service.py` to compare normalized paths via `ConflictDetector.normalize_path()` instead of substring containment. Added regression tests in `tests/unit/test_server.py` and `tests/unit/test_remediation_service_and_verifier.py`.
- **GitHub Actions Annotation Columns (#270)**: Convert GitHub Actions annotation columns from zero-based source coordinates to one-based coordinates, including zero-width end columns.
- **Facade and Deprecation Rewrites Now Verify Their Target (#249)**: `ReplaceWithPublicFacadeRule` and `ModulePolicyDeprecationRule` now pass `project_root` through `SourceCodeTransformer.replace_module_target()` and verify every symbol imported by `from ... import ...` statements via `SourceCodeTransformer.verify_module_replacement_symbols()` in both `can_remediate()` and `evaluate()`, so `SemanticImportTransformer.verify_replacement()` actually runs instead of short-circuiting, and `ReplaceWithPublicFacadeRule.evaluate()` applies the same private-name and public-interface checks as `can_remediate()`. An unverifiable target now comes back as manual or blocked instead of an automatic rewrite. Added regression tests in `tests/unit/test_remediation_rules.py`.
- **Plugin Loader Failure Cleanup and Error Propagation (#267)**: Keep plugin module execution and contract extraction within the same cleanup boundary, restoring previous `sys.modules` and `_loaded_modules` entries when loading fails. Narrow the `load_target()` fallback to missing dotted module targets (`ModuleNotFoundError.name == specifier`) and propagate its `PluginLoadError` instead of swallowing it or masking submodule failures. Added regression tests in `tests/unit/test_plugin_loader.py`.
- **Shadowed Names in Lazy Import Remediation (#248)**: `FunctionUsageFinder` in `src/buttress/remediation/rules/builtin/lazy_import_wrapper.py` now records the names each function scope binds (positional, `*args`, keyword-only and `**kwargs` parameters, local assignments, local imports, `except ... as` names and nested definitions) and skips a reference to the imported symbol when it is shadowed, so `LazyImportWrapperRule` no longer proposes an automatic fix that would overwrite a caller's argument at runtime. Added regression tests in `tests/unit/test_remediation_rules.py`.
- Honor positional and keyword `level` arguments in `__import__()` and leave leading-dot names unresolved at the default level of zero (#256).
- **Multi-Symbol Import Partial Remediation (#262)**: Updated `extract_imported_symbol()` in `src/buttress/remediation/rules/ast_utils.py` to return `None` for multi-symbol `from ... import ...` statements when no specific symbol is targeted (including when a symbol shares the module leaf name in a module-level violation), so `RemoveUnusedForbiddenImportRule` and `WrapTypeCheckingGuardRule` fall back to `MANUAL` instead of partially editing one alias. Added regression tests in `tests/unit/test_remediation_rules.py`.
- **Segment-Aware `ModuleId.matches_pattern()` Glob Matching (#259)**: Unified wildcard matching across patterns with and without `**` using case-sensitive segment-level matching (`*` matches within a single segment, `**` matches zero or more whole segments including leading `**.`, `.**.`, trailing `.**`, and consecutive `**.**`). Added parametrized regression tests in `tests/unit/test_domain_models.py`.
- **Contract `PUT` Creates Missing Contracts (#251)**: Added atomic `Project.update_contract()` (sharing `Project._upsert_contract()` with `add_or_update_contract()`) so `PUT /api/v1/contracts/{name}` verifies contract existence inside the project lock and TOML transaction before writing, returning `404 NOT_FOUND` without creating or rewriting the config file when the target is missing (including after concurrent external deletion). Previously, it created the contract and returned `200`. Added regression tests in `tests/unit/test_server.py`.
- **Documentation & Help Panel Schema/Precedence Alignment (#269)**: Corrected `ModuleConfig`, `Finding`, `BaselineComparisonResult`, `FileEdit`, and `RemediationProposal` fields and enums in `docs/entity-relationship.md`, updated the request handler class name in `AGENTS.md`, corrected the non-loopback exception name to `SecurityTraversalError` in `docs/security.md`, and aligned configuration precedence in `README.md` and the Web UI Help panel (`src/buttress/server/static/js/views/help_panel.js`).
- **CLI Remediation Safety Gate Bypass (#188)**: Updated `fix_cmd()` in `src/buttress/cli/commands/fix_cmd.py` to enforce the safety gate for both `--apply` and `--all`, preventing non-SAFE proposals from being applied without explicit approval. Added a regression test in `tests/unit/test_remediation_api_and_cli.py`.
- **Section-Aware Interactive `buttress configure --section` (#50)**: Updated `src/buttress/cli/commands/configure_cmd.py` to dispatch interactive editing by selected section (`modules`/`policies`, 1D `layers` with `a | b` sibling preservation, and `interfaces`), validate changes and merge them into locked TOML entries without clobbering unrelated fields or concurrent updates, reject non-list `modules`/`contracts` tables cleanly, escape Rich markup in dynamic error/status output, and print explicit display-only guidance for `contracts`, `forbidden`, and `dimensions`. Updated `docs/cli.md` and added regression tests in `tests/unit/test_configure_renderers.py`.
- **Remediation UI File and Contract Scope Filters (#202)**: Added file (`#sel-rem-file`) and contract (`#sel-rem-contract`) target dropdowns to the Web UI Remediation view (`src/buttress/server/static/js/views/remediation.js`), blocking unfiltered fetches and apply actions when no target is selected, guarding against stale/out-of-order responses, forwarding `file`/`contract` filters in both `GET /api/v1/remediations/plan` and `POST /api/v1/remediations/apply`, validating and forwarding `file`/`contract` in `post_remediation_apply()` (`src/buttress/server/api/handlers.py`), and adding unit and Playwright E2E regression tests.
- **SDK Warnings-as-Errors and `fix --list --all` (#203)**: `Project.check()` and `check_project()` now forward `treat_warnings_as_errors` to `ContractService.evaluate_all()` so warning-severity contracts fail when configured, and `buttress fix --list --all` now proceeds to apply instead of exiting after printing the inventory. Added regression tests in `tests/unit/test_public_api.py` and `tests/unit/test_remediation_api_and_cli.py`.
- **Import Linter INI Migration with Percent Signs and Layer Syntax (#199)**: `migrate_import_linter_ini()` now reads the INI with interpolation disabled, so a bare `%` in a contract name or value no longer raises `InterpolationSyntaxError`. `layers` entries translate sibling groups (`a | b`) into a nested list, merge `(opt)` entries with explicit `optional_layers`, and map `closed` across; `acyclic_siblings` reads `ancestors` (keeping the full list when there are several) and maps `depth` to `max_depth`. Added regression tests in `tests/unit/test_migration_and_domains.py`.
- **Relative dynamic imports (#194)**: Resolve literal positional and keyword `package` arguments to `importlib.import_module()` relative to that package, keep unknown or malformed package expressions unresolved, and invalidate cached extraction metadata (`SCHEMA_VERSION = "3"`).
- **Mobile Violations Workbench Layout (#200)**: Replaced the inline `grid-template-columns` style in `src/buttress/server/static/js/views/violations.js` with `.split-workbench.violations-workbench` in `src/buttress/server/static/css/components.css` so the violations table and Diagnostic Detail panel stack vertically at `<= 900px` viewports instead of collapsing the table container on mobile. Added Playwright regression test in `tests/e2e/test_browser_audit.py`.
- **Clean Up Failed Plugin Module Imports (#122)**: Updated `PluginLoader.load_file()` to remove newly registered `_buttress_plugin_*` entries from `sys.modules` (or restore the previous module on reload) when `exec_module()` raises any `BaseException`, preventing partially initialized module leaks. Added regression tests in `tests/unit/test_plugin_loader.py`.
- **Preserve Existing `pyproject.toml` Tables in `init` and `config migrate` (#143)**: Updated `buttress init --config-path pyproject.toml` and `buttress config migrate -o pyproject.toml` to merge settings transactionally under `[tool.buttress]` via `update_pyproject_buttress_config()`, preserving `[project]` and unrelated `[tool.*]` tables, failing with `ConfigurationError` (exit code 3) on non-table `[tool]`/`[tool.buttress]` or unparseable TOML without modifying the file, and escaping Rich markup in error output. Added regression tests in `tests/unit/test_cli_commands.py`.
- **Most-Specific Source Dependency Policy (#191)**: Apply `depends_on` and `cannot_depend_on` from the most specific matching source policy, using wildcard fallback only for unconfigured sources. Preserve aggregation of distinct deprecated-dependency directives from matching policies, including global wildcard directives, without duplicate reports.
- **SQLite Cache Session Safety (#189)**: Cache sessions propagate caller exceptions without destructive recovery, roll back failed work, and reuse thread-local connections for graph operations, cache clearing, statistics, and integrity verification.
- **Scoped Ignore Matching in `filter_ignored_edges()` (#193)**: Added an optional `edge_in_scope` predicate to `filter_ignored_edges()` in `src/buttress/contracts/base.py` (with `reachable_nodes()` for path-based contracts) and updated `ForbiddenContract`, `IndependenceContract`, `ModulePolicyContract`, `PublicInterfaceContract`, and `DeclarativeContract` so unrelated out-of-scope edges and self-loops no longer mark `ignore_imports` rules as matched and hide stale `unmatched_ignore` findings. Added regression tests in `tests/unit/test_contracts.py`.
- **All-Chains Cycle Discovery and Deterministic Ordering (#205)**: Updated `DependencyGraph.find_all_chains()` to discover simple cycles when the source equals the target and traverse dependencies in sorted order for deterministic results. Added regression tests for cycle closure, self-loops, depth boundaries, and cross-hash-seed ordering.
- **TOML Writer Multiline String and Nested Array Corruption (#183)**: Updated `patch_toml_keys_preserving_comments()` in `src/buttress/configuration/writer.py` to track TOML bracket depth and multiline string state across lines, so table headers inside triple-quoted strings and nested array item lines are not treated as sections and keys following triple-quoted array items are preserved. Added regression tests in `tests/unit/test_configuration.py`.
- **Case-Sensitive Module, Policy, and Suppression Pattern Matching (#195)**: Replaced `fnmatch.fnmatch()` with `fnmatch.fnmatchcase()` in `src/buttress/domain/module.py`, `src/buttress/domain/policy.py`, and `src/buttress/domain/suppression.py` so glob matching is case-sensitive on Windows as well as Linux/macOS, with regression tests in `tests/unit/test_domain_models.py`.
- **Package-Relative Imports and Annotated Symbols in Remediation (#207)**: `resolve_import_target()` now matches `from . import db` to a qualified target such as `myapp.services.db` by the imported name, and `SemanticImportTransformer.verify_replacement()` recognizes top-level annotated assignments (`TIMEOUT: int = 30`), including an annotated `__all__`. Added regression tests in `tests/unit/test_remediation_transformer.py` and `tests/unit/test_semantic_remediation_transformer.py`.
- **Contract Persistence in `pyproject.toml` (#144)**: Fixed `Project.add_or_update_contract()` and `Project.save_contracts()` to create missing `[tool.buttress]` tables and persist contracts under the correct TOML section.
- **Dashboard filters and test impact (#209)**: Added Info and Hint filters, cleared hidden selections, corrected filtered graph counts and pluralization, and clarified full-suite fallback outside Git repositories.
- **Semantic Import Transformer Semicolon Handling (#185)**: Updated `SemanticImportTransformer.transform()` to replace only the target import's exact AST span, preserving leading and trailing semicolon-separated statements without duplication or deletion, keeping inline suites valid, and blocking comment insertion on shared lines. Added regression tests in `tests/unit/test_semantic_remediation_transformer.py`.
- **Contract Documentation Mismatches (#210)**: Corrected `docs/contracts.md` to use `target` in `deprecated_dependencies`, `rationale` instead of `description`, the `recursive` default of `true`, and `source_modules` / `source_pattern` for `allowed_dependencies`; clarified `closed` layer behavior, removed the unsupported `strict` module field, and updated the contract type count in `README.md`.
- **Filtered JSON Report Severity Counts (#204)**: `export_report_json()` now derives `findings_by_severity` from the findings included in the export, so filtered reports no longer mix a filtered `total_findings` with unfiltered severity counts. Added regression tests for empty, single-severity, and partially filtered findings in `tests/unit/test_exporters.py`.
- **CLI Error Output Loses Bracketed Text (#198)**: `_handle_buttress_error()` and `_handle_unexpected_error()` in `src/buttress/cli/entrypoint.py` now pass exception text through `rich.markup.escape()`, so a message containing `[tool.buttress]` keeps the brackets and one containing `[/foo]` exits with the mapped code instead of raising `rich.errors.MarkupError`. The same escaping covers the dynamic values printed by `show_cmd`, `contracts_cmd` and `fix_cmd`, with regression tests in `tests/unit/test_cli_exit_codes.py`.
- **Dead-Code Report Output (#119)**: `buttress deadcode scan -o` writes the report to the requested file and prints the terminal report only once.
- `public_interface` and `module_policy` now honor `ignore_imports` and `unmatched_ignore_severity`, including overlapping ignore rules (#115).
- **`report --external` Changed Internal Dependency Counts (#149)**: `buttress report --external` no longer enables `include_external` on the scan, so standard-library and third-party modules are no longer added to the direct and transitive dependency lists and totals. Third-party imports are still reported under `external_dependencies`, with a regression test in `tests/unit/test_cli_commands.py`.
- **No-Op Module Delete Preserves TOML Files (#121)**: Updated `mod_cmd` (`src/buttress/cli/commands/mod_cmd.py`) to avoid creating missing `[tool]`/`[tool.buttress]` tables, only assign `modules` when a boundary is actually removed, and pass `skip_if_unchanged=True` to `update_toml_transaction()` so `buttress mod delete <missing>` leaves `buttress.toml` and `pyproject.toml` byte-for-byte unchanged while still raising `ConfigurationError` on malformed `[tool]` or `[tool.buttress]` tables (aligned with #140), with regression tests in `tests/unit/test_cli_commands.py`.
- **GitHub Actions HINT Severity Annotation (#150)**: Map `Severity.HINT` findings to `::notice` instead of the default `::error` in `format_github_annotation()`, preserving existing ERROR, WARNING, and INFO behavior. Added regression tests for INFO and HINT severities.
- **Interactive Sync Honors `--dry-run` (#148)**: Updated `sync_cmd` (`src/buttress/cli/commands/sync_cmd.py`) to pass `--dry-run` through to `apply_sync()` in `--interactive` mode instead of a hardcoded `dry_run=False`, so accepted proposals are previewed without modifying the configuration file, with a regression test in `tests/unit/test_tach_parity_features.py`.
- **Grimp Dependency Edge Direction (#142)**: Corrected `GrimpAdapter._convert_grimp_graph()` to preserve direct, forward import relationships and accurate import-site metadata instead of generating reversed, transitive edges.
- **Multi-Alias Dotted Import Remediation (#145)**: Corrected alias selection to prioritize exact dotted module matches when multiple imports share a root package, ensuring import removal, TYPE_CHECKING wrapping, and lazy import deferral modify only the intended alias. Added regression tests for all three operations.
- **Requirements File Parsing (#196)**: `ManifestParser` (`src/buttress/analysis/manifest_parser.py`) now detects development files by whole words in the file name, so `requirements-scientific.txt` or `requirements-latest.txt` count as production dependencies. It also accepts per-requirement options such as `--hash`, tab-separated inline comments, and backslash line continuations as written by `pip-compile`, `uv export`, and `poetry export`, with regression tests in `tests/unit/test_external_manifest_validation.py`.
- **TYPE_CHECKING Remediation Scope and Docstring Preservation (#147)**: Updated `SourceCodeTransformer.wrap_in_type_checking()` to recognize only module-level `TYPE_CHECKING` imports that bind the expected name, avoid treating conditional imports as module-level bindings, and prevent function/class-local guards from being reused. Preserved module-level guards nested within control-flow blocks and ensured generated imports are inserted after module docstrings. Added regression tests for aliased imports, conditional imports, nested guards, and multiline module docstring preservation.
- Fixed closed layers with absent optional tiers, overlapping package matches, cross-container checks and finding order in `LayersContract` (#192).
- **Graph Exporter Escaping and UNC Path Preservation (#208)**: Updated `export_graphviz_dot()` to quote graph names and correctly escape backslashes and quotes in node and edge identifiers. Updated `export_mermaid()` to encode double quotes in labels using `#quot;`. Fixed `to_posix_path()` to preserve leading double slashes on UNC paths while normalizing redundant separators. Added regression tests covering all three fixes.

## [0.3.0] - 2026-12-27

### Added
- **Contract Builder Advanced Layers Controls (#4, #135)**: Added collapsible Advanced / Multi-Dimensional controls to the Web UI Contract Builder (`src/buttress/server/static/js/views/contracts.js`) for `layers.dimensions` (editable dimension groups with per-dimension containers, optional layers, exhaustive ignores, closed, and exhaustive options, preserving mapping or list form), contract-level `optional_layers` and `exhaustive_ignores`, and `ignore_imports` with `unmatched_ignore_severity` on supported contract types. Saving omits cleared optional fields, preserves nested sibling layers, does not inject default `layers` into dimensions-only contracts, preserves shared ignore settings across contract type switches while dropping incompatible old-type fields, prevents stale `optional_layers` persistence on rename/removal, and validates names, layer counts, duplicates, and blank entries inline. Added `DimensionOptionsConfig` dict-of-dicts support in `src/buttress/configuration/models.py`, normalized duplicate and missing-name validation in `src/buttress/configuration/validator.py`, and `"unmatched_ignore_severity"` in `declarative_opts` (`src/buttress/contracts/registry.py`).

### Fixed
- **Dynamic Contract Builder Save Label & Unmatched-Ignore Table Diagnostics**: Exposed `config_file` and `config_path` on `GET /api/v1/project` and `GET /api/v1/contracts` (`src/buttress/server/api/handlers.py`) so the Contract Builder button, subtitle, create toast, and delete confirmation dynamically reflect the active configuration file (`Save to buttress.toml`, `Save to pyproject.toml`, etc.). Updated the Violations view (`src/buttress/server/static/js/views/violations.js`) to display diagnostic messages and `Config rule` (or `No source location`) fallbacks for findings without import chains or source locations without fabricating file paths or line numbers.
- **Annotated Assignment Target Symbol Usage (#110, #134)**: Updated `SymbolUsageVisitor.visit_AnnAssign()` in `src/buttress/remediation/rules/ast_utils.py` to visit non-`ast.Name` targets (attribute and subscript targets such as `forbidden_mod.attr: int = 1` and `forbidden_mod[0]: int = 1`) as runtime references while skipping plain `ast.Name` rebindings (`forbidden_mod: int = 1`), so `RemoveUnusedForbiddenImportRule` does not remove imports that are still used at runtime, with regression tests in `tests/unit/test_remediation_rules.py`.
- **Stale SQLite Cache on `cache_dir` Change (#108)**: Updated `AnalysisService.scan_project()` (`src/buttress/application/analysis_service.py`) to instantiate a fresh `CacheManager` whenever `context.cache_dir` changes (preserving active sessions and existing databases on the previous `CacheManager`, while keeping same-directory scans cached in place), and updated `CacheManager.store` (`src/buttress/infrastructure/cache/manager.py`) to re-open `SqliteCacheStore` if `cache_dir` no longer matches `self._store.db_path`, with directory-switching and active-session regression tests in `tests/unit/test_caching.py`.
- **Project Thread Safety & Runtime Refresh on `scan(force=True)` (#107)**: Synchronized `Project` configuration mutations, snapshot reads, and service/cache accesses (`sync()`, `add_or_update_contract()`, `delete_contract()`, `save_contracts()`, `check()`, `audit_contracts()`, `get_settings_payload()`, `analyze_test_impact()`, `check_external_dependencies()`, remediation operations, and configuration/scan properties) under `self._lock`, and extracted `_apply_reloaded_config()` in `src/buttress/api/project.py` so `scan(force=True)` and `update_settings()` refresh `ContractService` / `RemediationService` when `plugins` change and reset `scanner.cache_manager` when `cache_dir` changes without unnecessary recreation when unchanged, with concurrency, plugin-refresh, and cache-refresh regression tests in `tests/unit/test_public_api.py`.
- **Nested File Transaction Self-Deadlock (#106)**: Updated `update_toml_transaction()` in `src/buttress/utils/atomic_write.py` to acquire locking via `locked_file_transaction(target, timeout=timeout)` and reuse the active thread-local TOML buffer (`_get_thread_toml_buffers()`) when nested inside an outer `update_toml_transaction()` on the same canonical path, so nested transactions reuse the active OS-level interprocess lock without self-deadlocking and preserve both inner and outer updates atomically, with regression tests in `tests/unit/test_remediation_transaction_safety.py`.
- **Fail-Closed Path Containment in `path_utils` (#105)**: Added internal strict path resolution helpers (`_resolve_strict()`, `_resolve_contained_paths()`) in `src/buttress/utils/path_utils.py` so `is_safe_subpath()` returns `False` and `validate_safe_path()` raises `SecurityTraversalError` whenever `Path.resolve()` fails with `OSError` or `RuntimeError` on either `target_path` or `base_dir` (preventing un-normalized `..` traversal bypasses while preserving `normalize_path()` behavior for valid paths and non-containment callers), with regression tests in `tests/unit/test_migration_and_domains.py`.
- **Remediation Import Selection on Semicolon-Separated Lines (#109)**: Added `SourceCodeTransformer.find_import_candidates_at_line()` and `SourceCodeTransformer.resolve_import_target()` (`src/buttress/remediation/transformer.py`) and updated `SourceCodeTransformer.remove_import()`, `SourceCodeTransformer.wrap_in_type_checking()`, `RemoveUnusedForbiddenImportRule`, `WrapTypeCheckingGuardRule`, and `LazyImportWrapperRule` so `can_remediate()` and `evaluate()` select the import node and local symbol matching the finding's `target_module` and `message` (handling aliases, `from ... import ...`, and semicolon-separated lines, and failing safely to `MANUAL` on ambiguous or unmatched targets instead of acting on an unrelated import), with regression tests in `tests/unit/test_remediation_rules.py`.
- **Strict HTTP `Host` Header Authority Validation (#104)**: Replaced `urllib.parse.urlparse()`-based `Host` parsing in `validate_host()` (`src/buttress/server/security.py`) with strict authority validation that rejects userinfo (`@`), paths, queries, fragments, authority parameters, whitespace/control characters, invalid RFC 1123 hostnames, malformed IPv4/IPv6 literals (including zone IDs and invalid brackets), and invalid or out-of-range ports while preserving valid loopback IPv4, `localhost`/`localhost.localdomain`, and bracketed IPv6 (`[::1]`) authorities, with unit and live HTTP regression tests in `tests/unit/test_security_hardening.py`.
- **Windows SQLite Cache Recovery with Active Sessions (#74)**: Added synchronized outer-session tracking, atomic `reserve_session()` acquisition, and drain callbacks in `SqliteCacheStore` (`src/buttress/infrastructure/cache/sqlite_store.py`) and deferred corruption recovery in `CacheManager` (`src/buttress/infrastructure/cache/manager.py`) so session entry and recovery are serialized under `CacheManager._lock`, mid-session recovery marks the store corrupted, rolls back unwinding sessions, keeps `clear()` as a no-op and `get_stats()` returning empty-cache metrics without touching the draining store, falls back to uncached mode while concurrent sessions remain open, and unlinks `metadata.sqlite3` and `-wal`/`-shm`/`-journal` sidecars only after the last active SQLite connection closes (raising `CacheError` instead of swallowing `OSError` if deletion still fails), with Windows and concurrency regression tests in `tests/unit/test_caching.py`.
- **Transactional Active-Profile Collision Check (#101)**: Moved active-profile contract collision detection inside the `update_toml_transaction()` modifier in `Project.add_or_update_contract()` (`src/buttress/api/project.py`), resolving `includes` against the locked `raw` TOML state via `_load_merged_toml_dict(..., raw_override=raw)` so concurrent writers cannot introduce a shadowing profile contract between check and persistence, with deterministic concurrency regression tests in `tests/unit/test_public_api.py`.
- **Project Mutation Includes & Profile Resolution (#78)**: Updated `load_config()` (`src/buttress/configuration/loader.py`) with `raw_override` / `validate_semantics` support, added `skip_if_unchanged` to `update_toml_transaction()` (`src/buttress/utils/atomic_write.py`), and updated `Project.update_settings()`, `Project.add_or_update_contract()`, and `Project.delete_contract()` (`src/buttress/api/project.py`) to validate and reload effective configuration across `includes` and `self._profile`, reject root contract mutations colliding with active-profile contracts, and avoid rewriting root TOML on no-op deletions of inherited contracts, with regression tests in `tests/unit/test_public_api.py`.
- **About API & Local Docs Package-Root Isolation (#77)**: Updated `_find_package_root()`, `get_about_metadata()`, and `read_local_doc()` in `src/buttress/server/api/metadata.py` so About metadata, Git commit info, and local documentation are resolved exclusively from a verified Buttress source checkout (`[project].name == "buttress"` owning the imported package, stopping at `site-packages`/`dist-packages` boundaries) and never fall back to the analyzed target repository's `pyproject.toml`, `.git`, or `docs/`, with Windows/POSIX venv regression tests in `tests/unit/test_settings_help_about_api.py`.
- **SemanticImportTransformer UTF-8 Byte-Offset Conversion (#71)**: Updated `SemanticImportTransformer.find_attribute_chains()` and `SemanticImportTransformer.transform()` (`src/buttress/remediation/transformer.py`) to convert AST UTF-8 byte `col_offset` and `end_col_offset` coordinates to Unicode character columns via `SourceCodeTransformer._byte_col_to_char_col()`, fixing reference-rewriting and indentation corruption on lines containing multi-byte UTF-8 characters.
- **Remediation Conflict Detection (#70)**: Fixed asymmetric overlap detection for zero-width edits in `ConflictDetector._edits_overlap()` and added platform-independent lexical path normalization (`ConflictDetector.normalize_path()`, distinguishing Windows drive-rooted/UNC paths from POSIX colon-containing paths) across both `ConflictDetector` grouping APIs and `RemediationService.create_plan()` automatic-edit deduplication, preventing missed conflicts or false duplicates across equivalent path spellings.
- **Contracts Audit Evaluation Error Visibility (#68)**: Updated the Contracts Audit UI (`src/buttress/server/static/js/views/contracts.js`) to render `audit.evaluation_errors` with each failing contract's name, type, and HTML-escaped exception details instead of showing `"Attention Needed"` without error context, while preserving existing audit sections and adding Playwright E2E regression coverage (`test_13_contract_audit_displays_evaluation_errors` in `tests/e2e/test_browser_audit.py`).
- **Remediation REST Endpoints HTTP 422 Mapping (#67)**: Corrected HTTP `500` responses in `get_remediation_plan()` (`GET /api/v1/remediations/plan`), `get_remediation_preview()` (`GET /api/v1/remediations/preview/{finding_id}`), and `post_remediation_apply()` (`POST /api/v1/remediations/apply`) by explicitly mapping `UnresolvedModuleError` to HTTP `422` with error code `ANALYSIS_INCOMPLETE` (`Analysis incomplete: ...`), with regression tests covering plan, preview, and both apply paths (full plan and single `finding_id`).
- **Cross-Platform Strict Mypy Typing in `TransactionManager` (#63)**: Replaced platform-dependent `# type: ignore` comments and direct `os.O_NOFOLLOW`/`os.O_DIRECTORY` accesses in `src/buttress/remediation/transaction.py` (`_read_backup_file()`, `_read_backup_file_windows()`) with validated `getattr()` lookups and fail-closed `SecurityTraversalError` checks, so `mypy src/buttress` passes cleanly on both `win32` and `linux` without weakening backup symlink/reparse-point protections.
- **TransactionManager Concurrency & Rollback Integrity (#62)**: Made `locked_file_transaction()` re-entrant per thread and canonical path (reusing the active OS-level interprocess lock instead of self-deadlocking on nested history writes) with POSIX `os.register_at_fork()` cleanup (clearing inherited lock state and closing inherited lock descriptors in forked children without releasing parent locks), and serialized the full execution of `TransactionManager.apply_plan()` and `TransactionManager.rollback_transaction()` around `self.history_file`. Enforced `set(modified_files) == set(file_hashes_after)` parity (with type validation) in `TransactionRecord.from_dict()` and defensively in `rollback_transaction()`, and updated `_revert_rollback_paths()` to report missing pre-rollback snapshots as recovery failures rather than silently skipping them.
- **GitAdapter Nested Repository Path Resolution (#66)**: Resolved the Git repository top-level directory via `git rev-parse --show-toplevel` (`GitAdapter._resolve_git_root()`) in `get_changed_file_changes()` and `get_uncommitted_file_changes()` before joining Git's repo-root-relative paths, preventing doubled subdirectory prefixes when `repo_dir` is a nested subdirectory (e.g. a monorepo package).
- **IPv6 Loopback Server Binding (#76)**: Configured `ButtressThreadingServer` instance `address_family` (`socket.AF_INET6` for IPv6 literals via `ipaddress.ip_address()`) before socket initialization and bracketed IPv6 hosts in `ButtressServer.start()` URLs (e.g., `http://[::1]:8765/`), preserving IPv4 and hostname behavior.
- **Protected & AcyclicSiblings Ignore-Rule State Reset (#65)**: Reset `IgnoreRule.matched = False` at the start of `ProtectedContract.evaluate()` and `AcyclicSiblingsContract.evaluate()`, and evaluate all ignore rules (both concrete and collapsed sibling edges) without `any()` short-circuiting so stale/unmatched ignore warnings and overlapping ignore rules are tracked accurately across repeated evaluations.
- **SARIF 1-Based Column Coordinates (#79)**: Converted 0-based `SourceLocation.column` and `end_column` values in `export_sarif()` (`_build_physical_location()`) to 1-based OASIS SARIF 2.1.0 `startColumn` and `endColumn` coordinates while omitting absent optional end columns.
- **ModulePolicyContract Fingerprint Disambiguation (#72)**: Added an optional `violation_kind` discriminator to `compute_finding_fingerprint()` and passed explicit violation categories (`cannot_depend`, `deprecated_dep`, `undeclared_dep`, `visibility_breach`, `public_interface`, `exclusive_interface`, `private_symbol`) from `ModulePolicyContract` so distinct violations on the same edge no longer collide. Existing `ModulePolicyContract` baseline fingerprints in `buttress.baseline.json` are invalidated by this change and users may need to regenerate their baselines (`buttress baseline create`), while legacy fingerprints for unrelated contract types remain unchanged.
- **Malformed Dependency Requirements (#54)**: Reject invalid PEP 508 entries instead of extracting a valid-looking distribution-name prefix, report the manifest and offending entry, and fail closed to bare names and extras when `packaging` is unavailable.
- **Non-Strict External Dependency Output (#49)**: Replace the misleading full-success message when uninstalled imports are found in non-strict mode, while preserving JSON `passed` semantics and existing exit codes.
- **Configured Baseline Path Containment (#51)**: Resolve configured baseline paths against the canonical project root and reject external destinations, including symlink escapes, while preserving valid in-project paths and explicit CLI `--output` behavior.
- **PEP 735 Dependency-Group Name Validation (#44)**: Validate declared dependency-group names and include-group targets against PEP 735 naming requirements before normalization, rejecting invalid names with clear configuration errors while preserving valid normalized-name matching.
- **PEP 735 Dependency-Group Includes (`#37`)**: Expanded nested `include-group` entries in place for `check-external --include-dev`, preserving order and duplicates while reporting malformed groups, missing references, normalized-name collisions, and include cycles.
- **Rollback Compensating Recovery (`src/buttress/remediation/transaction.py`)**: Extracted `_revert_rollback_paths()` so compensating recovery failures during `rollback_transaction()` are never silently swallowed, backups remain preserved, and `RemediationTransactionError` reports exact reverted and failed file paths while keeping `rolled_back = False`.
- **Documentation Accuracy & Root Agent Guide**: Moved `docs/AGENTS.md` to root `AGENTS.md` (with verified `line-length = 100` and `static_dir` asset sandboxing); corrected graph, extraction, remediation, and rollback behavior in `docs/DEPENDENCY_GRAPH.md`, `docs/DEPENDENCY_EXTRACTION.md`, `docs/REMEDIATION_PIPELINE.md`, and `docs/TRANSACTION_ROLLBACK.md`; and corrected README cache/transaction wording and Python badge metadata against the implementation and Python 3.14 CI matrix.
- **Remediation stale previews on shared targets (#186)**: Validate every selected proposal's supplied source hash for its canonical file before creating backups or modifying sources, so a current preview cannot hide an older one. Added transaction safety regressions for both orders and multi-file rejection.

### Changed
- **Manual CI Trigger (`.github/workflows/ci.yml`)**: Added `workflow_dispatch` so the CI verification workflow can be triggered manually through GitHub Actions while keeping `publish-pypi` and `coverage-badge` restricted to `push` events on `main`.
- **Differential Parity and Windows Mypy CI Gates (#69)**: Added a dedicated Windows Python 3.12 strict Mypy check (`mypy-windows`) and a differential parity CI job (`parity`) using a pinned `parity` optional extra (`import-linter==2.17`, `tach==0.35.3`) in `pyproject.toml`. Added an explicit competitor-tool preflight to prevent parity tests from silently skipping when required executables are missing, and made both checks prerequisites for `publish-pypi` and `coverage-badge` in `.github/workflows/ci.yml`.
- **CI & Dynamic Coverage Badge (`.github/workflows/ci.yml`, `README.md`)**: Added Python `3.14` to the Ubuntu/Windows CI test matrix and added a `coverage-badge` job publishing `coverage.json` to the `badges` branch for the dynamic `README.md` coverage badge.

## [0.2.2] - 2026-11-30

### Fixed
- **Remediation Transaction Atomicity & History Integrity (`src/buttress/remediation/transaction.py`)**:
  - Rolled back modified source files cleanly whenever `_append_history()` fails in `apply_plan()`, preventing unrecorded source mutations.
  - Preserved `.buttress/backups/<tx_id>/` intact whenever write recovery fails instead of deleting recoverable `.bak` snapshots.
  - Raised explicit `RemediationTransactionError` in `list_history()` / `_read_history_records_raw()` when `remediation_history.json` is unreadable or corrupt instead of returning `[]`.
  - Prevented `_append_history()` from overwriting corrupt existing history with an empty list.
  - Propagated `_update_history_record()` persistence failures in `rollback_transaction()` (and reverted restored files on failure) instead of logging and returning success.

### Added
- **Real Competitor Differential Parity Suite (`#10`)**: Added `tests/parity/test_competitor_differential.py` executing real `lint-imports` (`import-linter`) and `tach` (`tach check`) against shared fixture projects, upgraded `test_utility_module_exemption` in `tests/unit/test_competitor_parity.py` to evaluate graph behavior, and documented intentional semantic differences in `docs/testing.md`.
- **Backward Compatibility & Critical-Path Regression Tests**: Added `tests/unit/test_backward_compatibility_and_critical_paths.py` and 5 fault-injection tests in `tests/unit/test_remediation_transaction_safety.py`.

### Changed
- **Documentation Consistency Audit**: Aligned `pyproject.toml`, `src/buttress/version.py`, `README.md`, `CHANGELOG.md`, `docs/requirements.md`, `docs/testing.md`, and `docs/remediation.md` with `0.2.2` and verified codebase behavior.

## [0.2.1] - 2026-11-30

### Fixed
- **Analysis, Cache & Resolver Correctness (`#13`, `#14`, `#15`, `#27`, `#28`)**:
  - Excluded unverified descendants of local packages from `ImportResolver.is_project_module()` (`#13`) and excluded local/stdlib modules from `ScanResult.external_imports` for editable-installed packages (`#15`).
  - Attached enclosing multi-line import `line_span` bounds to statement-level `# buttress: ignore` suppressions (`#15`) and isolated SQLite cache entries (`SCHEMA_VERSION = "2"`) by `(file_path, source_module, relative_path)` (`#14`).
  - Replaced non-deterministic cyclic `dependency_depth()` traversal with bottom-up Tarjan SCC decomposition (`#27`).
  - Added `ManifestParseError(ConfigurationError)` and surfaced malformed, unreadable, or missing manifest/nested `-r` errors across `ManifestParser`, `Project`, CLI, and REST API (`#28`).
- **Contract Engine, Plugins & Remediation (`#16`, `#17`, `#22`, `#25`, `#26`)**:
  - Separated source-side and target-side checks in `ModulePolicyContract.evaluate()` so unconfigured callers cannot bypass visibility/interface rules and wildcard `*` policies do not duplicate or flag internal imports (`#16`).
  - Fixed multi-level exhaustive `LayersContract` collapse onto shared parent namespaces and filtered `ignore_imports` edges prior to transitive shortest-path searches in `ForbiddenContract`, `IndependenceContract`, and `DeclarativeContract` (`#17`).
  - Fixed `CustomRemediationRule` edit offsets, multiline `def` indentation in `LazyImportWrapperRule`, `__future__` ordering in `wrap_in_type_checking()`, multi-alias `ast.Import` splits, and semicolon statement cleanup (`#22`).
  - Surfaced `PluginLoader` remediation rule instantiation/registration/hook failures as `PluginLoadError` (`#25`) and recorded `evaluation_errors` with `healthy=False` in `Project.audit_contracts()` (`#26`).
- **CLI, REST API, Web UI & SARIF Exporter (`#18`, `#19`, `#20`, `#21`, `#23`, `#24`)**:
  - Confined nested `-r`/`--requirement` includes to `workspace_root` (`#24`).
  - Preserved `--manifest` flags & `setup.cfg` parsing, workspace-scoped `sync`, `*_test.py` discovery, `Baseline` schema validation, `check_project()` config parity, and `Project` profile retention (`#21`).
  - Kept `buttress mod --list`/`--delete` read-only without auto-creating `buttress.toml`, preserved unpassed `[[modules]]` fields, and aligned CLI exit codes (`#20`).
  - Made `_reorder_global_args()` grammar-aware via Click option metadata, implemented `-q`/`--quiet`, and enabled `buttress scan -o` in terminal mode (`#19`).
  - Validated contracts before Web UI persistence, honored `treat_warnings_as_errors` in `POST /api/v1/check`, added `422`/`403`/`400` error mappings, fixed Web UI async races/timers/selects (`#23`), and emitted OASIS SARIF 2.1.0 compliant `threadFlowLocation` objects in `export_sarif()` (`#18`).
- **CI Quality Gates (`#11`)**:
  - Enforced `ruff check src tests`, `mypy src/buttress`, `pytest tests/unit --cov=buttress --cov-fail-under=68`, and headless Chromium Playwright E2E checks (`tests/e2e/test_browser_audit.py`) in `.github/workflows/ci.yml` gating `publish-pypi`.
- **MIT License Metadata Consistency (`#9`)**: Standardized all package, documentation, server API, and UI license declarations to `MIT` matching `LICENSE` (`pyproject.toml`, `README.md`, `docs/contributing.md`, `src/buttress/server/api/metadata.py`, `src/buttress/server/static/js/views/about_panel.js`).
- **CLI `--json` Shorthand & `public_interface` Remediation Guidance**: Added `--json` flag support to `buttress explain` and `buttress check` matching CLI documentation (`src/buttress/cli/commands/explain_cmd.py`, `src/buttress/cli/commands/check_cmd.py`), and aligned `PublicInterfaceContract` exclusive breach guidance with `replace_with_public_facade` auto-remediation (`src/buttress/contracts/public_interface.py`).
- **Python 3.11+ `except*` (`ast.TryStar`) Conditional Import Classification (`#8`)**: Extracted shared `_visit_try_block()` logic across `ImportExtractorVisitor.visit_Try` and `visit_TryStar` with Python 3.10-safe `Any` typing and `try/finally` conditional-depth restoration so `try/except* ImportError` exception-group blocks classify fallback imports accurately (`src/buttress/analysis/extractor.py`).
- **Transaction Backup Containment & Canonical Path Keys (`#6`)**: Hardened `TransactionManager._get_backup_file_path()` and rollback restoration against absolute/relative path-joining escapes, enforced cross-platform path normalization (`_normalize_transaction_path()` rejecting foreign Windows drive/UNC paths on POSIX while normalizing relative backslash separators on Linux/Windows), enforced `tx_backup_dir` and `backup_dir` containment plus symlink checks, and deduplicated multi-proposal edits cleanly per canonical project-relative path while preserving plugin absolute path compatibility in `TransactionRecord.modified_files` (`src/buttress/remediation/transaction.py`).
- **Unified Strict Analysis Configuration (`#3`)**: Aligned `ButtressConfig.strict` (`default=True`), `BUTTRESS_STRICT`, `ApplicationContext.strict`, CLI `--strict-analysis`/`--no-strict-analysis`, Python SDK (`Project.check`, `check_project`), and REST `POST /api/v1/check` (`HTTP 422`) around shared `AnalysisService.enforce_strict_analysis()`, exempting `try/except ImportError` conditional imports and sibling monorepo workspace packages (`src/buttress/application/analysis_service.py`, `src/buttress/cli/commands/check_cmd.py`, `src/buttress/api/project.py`, `src/buttress/api/contracts.py`, `src/buttress/server/api/handlers.py`).
- **Plugin Discovery Error Diagnostics & Isolation (`#7`)**: Added structured entry-point load diagnostics (`ContractRegistry.entry_point_errors`, `PluginManager.discovery_errors`), warning logs, class/abstract validation, and per-plugin fault isolation across `ContractRegistry._discover_entry_points()` and `PluginManager.discover_entry_points(strict=False)` so broken plugins never block subsequent healthy plugins (`src/buttress/contracts/registry.py`, `src/buttress/plugins/manager.py`).

### Added
- **CLI Global Configuration Profile Selection (`--profile NAME`, `#2`)**: Added `--profile NAME` to root CLI options and global argument reordering (`buttress --profile ci check` / `buttress check --profile ci`), threaded `ApplicationContext.profile` through `resolve_project_configuration()` and direct CLI loaders (`config validate`, `contracts list/audit`, `doctor`, `fix`, `show`), preserved `CLI flags > env vars > [profiles.*] > root/includes > defaults` precedence, and surfaced explicit `ConfigurationError` (exit `3`) when `--profile` is empty, missing, invalid, or invoked without a config file (`src/buttress/cli/entrypoint.py`, `src/buttress/application/context.py`, `src/buttress/configuration/precedence.py`, `src/buttress/configuration/loader.py`).
- **Automated PyPI Release Workflow (`.github/workflows/ci.yml`)**: Added `publish-pypi` CI job running after `test` on pushes to `main`, automatically building and publishing new versions via `PYPI_API_TOKEN` whenever the `pyproject.toml` version is not yet on PyPI.

## [0.2.0] - 2026-11-30

### Changed & Fixed
- **Pre-PyPI Codebase Audit, Contract, Remediation, CLI & UI Fixes**:
  - **Configuration & Discovery**: Applied `BUTTRESS_*` environment overrides even without a config file (`precedence.py`), surfaced malformed `pyproject.toml` and `domain.toml` syntax errors as `ConfigurationError`, validated merged domain policies semantically, scoped domain hidden-dir exclusions to paths relative to `project_root` (`domain.py`), fixed recursive `includes` + keyed `contracts`/`modules` deduplication in `deep_merge_dicts` (`loader.py`), added duplicate-layer checks inside multi-dimensional `layers` (`validator.py`), mapped `unmatched_ignore_imports_alerting` -> `unmatched_ignore_severity` + orphan Tach interfaces (`migration.py`), and generated portable relative `source_roots` in `buttress init`.
  - **Contracts, Plugins & Analyzer**: Made `ProtectedContract` internal exemptions glob-aware per pattern, preserved empty `public_interface = []` and dict `deprecated_dependencies` on `ModulePolicyContract`, evaluated global `[[deprecated_dependencies]]` across unconfigured modules when `[[modules]]` is non-empty, fixed `_find_matching_policy` wildcard matching, scoped `LayersContract` exhaustive dedup cleanly and skipped non-container exhaustive omission, skipped intra-package/internal false positives + resolved longest ownership patterns in `DeclarativeContract`, forwarded `unmatched_ignore_severity` across `ContractRegistry.create_contract()`, resolved built-in entry-point collisions cleanly between `pyproject.toml`, `ContractRegistry`, and `PluginManager`, stopped duplicate relative resolution on resolved imports in `ImportResolver`, and added per-alias line numbers + conditional dynamic import tracking in `extractor.py`.
  - **Remediation, Transactions & Exporters**: Flagged identical zero-width insertions in `ConflictDetector`, exposed `safe_eligible_proposals_count` + `safe_only` filtering so Web UI `Apply All Safe` never applies `POTENTIAL_BEHAVIORAL_CHANGE` edits implicitly, preserved submodule suffixes on prefix matches and matched exact `TYPE_CHECKING` AST tests in `transformer.py`, prevented `type_checking_guard` double-wrapping and `lazy_import_wrapper` single-line function syntax corruption, mapped empty-edit outcomes to `MANUAL`, preserved CRLF line endings + custom `backup_dir` validation in `TransactionManager`, preserved existing POSIX file permissions in `atomic_write_bytes`, enforced 1-based SARIF & GitHub Actions columns, and deselects unrelated pytest items when zero tests are impacted.
  - **CLI, Server & Web UI**: Honored `config.treat_warnings_as_errors` and valid empty JSON/SARIF output on 0 contracts (`check`), enforced exit `1` in JSON mode + `-o` terminal writes (`check-external`, `deadcode scan`), supported nested sibling layers & `dimensions` (`architecture layers`), fixed `cache status` file counting + explicit `cache clear` errors + configured `cache_dir` resolution across CLI commands, routed missing explicit `-c`/`--config` paths through `MissingConfigurationError` (exit `3`) and reordered `-c` after subcommands (`entrypoint.py`), enforced `ModulePolicy.is_utility` (`module_policy.py`), exited `1` on `doctor` failures, preserved existing module fields on `buttress mod`, fixed `buttress-baseline-check` in `.pre-commit-hooks.yaml` to run `buttress baseline diff`, moved unused `networkx` to optional `test`/`dev` extras + modernized PEP 639 license metadata in `pyproject.toml`, added exact package prefix boundaries & `changed` sync status in REST handlers, registered CLI root cleanly without `server->cli` cycles, suppressed client disconnect tracebacks (`server.py`), and fixed External Dependencies, Baselines `relative_path`, Contracts field preservation, Violations re-run error handling, Reports view async preview race condition (`reports.js`), and Help CLI flags/examples in the Web UI.
  - **Repository & Packaging Docs**: Updated `README.md` and `docs/setup.md` for `pip install buttress` with a PyPI version badge, and added `.github/pull_request_template.md` plus `CONTRIBUTING.md` with AI-assisted contribution rules.

### Added
- **Buttress UI 2.0 Frontend & Interactive Platform** (`00df646`, `85ce598`, `fc179a2`, `e49f2e6`, `a6c58b1`):
  - Rebuilt the Web UI with a monochrome-minimal desktop, tablet, and mobile responsive workspace (`Overview`, `Architecture`, `Dependency Explorer`, `Module Inspector`, `Contracts`, `Violations`, `Remediation`, `Test Impact`, `Baselines & Drift`, `Reports`, `Settings`).
  - Added clustered multi-container architecture grouping views (`Auto Subpackages`, flat, or grouped scopes) with vertically scrollable module detail drawers (`f45ff25`).
  - Added interactive Settings persistence (`buttress.toml` / `pyproject.toml`), live Click CLI Reference (`GET /api/v1/help/cli`), troubleshooting & 13-doc GitHub catalog (`docs/*.md`), and simplified borderless branding/footer/README polish (`b06d840`, `af540b5`, `eaa058f`, `c1e8c9d`).
- **Stale Inline Ignore Auto-Remediation & Dotted-Path Naming**:
  - Added opt-in stale suppression remediation (`Project.get_stale_suppression_findings()`, `include_stale_suppressions` in `evaluate_remediations`/`apply_remediations`, CLI `buttress fix --include-stale`, API `/api/v1/remediations/plan?include_stale=true`, Web UI `#chk-rem-include-stale`, and stale-suppression verification in `PostFixVerifier`).
  - Added `match_target` (`"leaf"` | `"full_path"`) and `match_full_path` support to declarative `naming_convention` contracts across engine, registry, and Web UI Contract Builder, plus `details.targets` metadata on `max_dependency_limit`.
  - Added `-f / --format [terminal|json]` and `--strict` flags on `buttress contracts audit` and exposed stale inline suppression file/line entries in the Web UI Contract Audit panel.

### Changed & Fixed
- **SQLite Batch Session Caching & Cache Recovery** (`7e618b8`, `f8a3dff`):
  - Batched SQLite file-cache preloads per scan session, skipped redundant schema DDL writes on warm caches, fixed `Project.scan(force=True)` to preserve `[project].source_roots` and write updated entries via `force_refresh`, and hardened `SqliteCacheStore.initialize()` / `CacheManager.session()` to self-recover cleanly if `.buttress/` is cleared while the server runs.
- **Deterministic Graph Cycle Traversal & Multi-Cycle SCC Detection** (`f8a3dff`):
  - Sorted adjacency and SCC node iteration across `DependencyGraph` and `AcyclicSiblingsContract` so baseline cycle fingerprints remain identical across runs, and enabled `all_scc_cycles=True` so distinct elementary cycles inside a merged SCC are all surfaced cleanly.
- **CLI, Security & Remediation Stability** (`dd0668c`, `e7c5a0f`, `e37b80c`, `f8a3dff`):
  - Normalized relative `--root` / `--config` paths in CLI entrypoint and precedence resolution, escaped Rich square-bracket markup in terminal findings, indexed sibling `tests/` directories for `src/`-layout test impact analysis, attached source locations (`line=1`) on zero-import module findings, guarded `ReplaceWithPublicFacadeRule` against private/unexported or forbidden symbols, collapsed convergent identical-edit proposals before conflict checks, restricted `LazyImportWrapperRule` to top-level imports, and refined Violations/Overview/Remediation UI layouts.
- **One-Click Architecture Auto-Remediation Engine (`buttress fix`)**:
  - Implemented an end-to-end 15-stage auto-remediation transaction lifecycle in `buttress.remediation` (`service.py`, `transaction.py`, `models.py`, `diff.py`):
    - Finding discovery, rule applicability matching, and proposal synthesis.
    - LibCST-based concrete syntax tree (CST) transformations preserving file formatting, indentation, and inline comments.
    - Multi-proposal conflict detection matrix (`ConflictDetector` in `conflicts.py`) detecting overlapping file edits across proposals.
    - Reverse-order byte-offset edit applicator (`apply_edits`) eliminating position drift when replacing source code regions.
    - Atomic disk persistence with pre-transaction backups stored in `.buttress/remediations/transactions/<tx_id>.json` and snapshot directory.
    - Post-fix contract re-evaluation verifier (`PostFixVerifier` in `verifier.py`) guaranteeing fixes eliminate target violations without introducing regressions.
    - Deterministic transaction rollback engine (`rollback()`) restoring exact file states with SHA-256 pre/post state hash verification and stale-file conflict protection (`StaleFileError`).
  - Implemented 6 core built-in remediation rules in `buttress.remediation.rules.builtin`:
    - `LazyImportWrapperRule`: Transforms top-level forbidden imports into function-local or property-level lazy imports.
    - `ModulePolicyDeprecationRule`: Automatically replaces deprecated imports with approved replacements per migration directives.
    - `RemoveStaleIgnoreCommentRule`: Removes unnecessary `# buttress: ignore` comments that no longer suppress active violations.
    - `RemoveUnusedForbiddenImportRule`: Detects and removes unreferenced forbidden import statements from source files.
    - `ReplaceWithPublicFacadeRule`: Rewrites direct internal module imports to reference package public facades (`__init__.py` / `__all__`).
    - `TypeCheckingGuardRule`: Automatically wraps type-only dependencies inside `if TYPE_CHECKING:` blocks with runtime `from typing import TYPE_CHECKING` injection.
  - Added `buttress fix` CLI command with interactive terminal review and subcommands:
    - `--plan`: Evaluate findings and generate remediation proposals with conflict matrix.
    - `--preview <finding_id>`: Display unified diff previews with colored additions and deletions.
    - `--apply`: Interactively or non-interactively execute approved remediation transactions.
    - `--undo <tx_id>`: Safely roll back applied transactions to their exact prior state.
    - `--history`: Inspect persistent audit history of applied remediation transactions.
    - `--fix-all`: Batch apply all proposals classified as `SAFE`.
  - Added REST API endpoints in `buttress.server.api.handlers`:
    - `GET /api/v1/remediations/rules`: Enumerates available remediation rules with safety metadata.
    - `GET /api/v1/remediations/plan`: Generates remediation proposals, conflict matrices, and safety classifications.
    - `GET /api/v1/remediations/preview/{finding_id}`: Returns unified diffs and metadata for a specific finding fix.
    - `POST /api/v1/remediations/apply`: Atomically executes single or batched remediation proposals with post-fix verification.
    - `GET /api/v1/remediations/history`: Lists persistent remediation transaction history.
    - `POST /api/v1/remediations/undo`: Rolls back committed transactions with hash validation.
  - Added interactive Remediation View in Web UI (`server/static/js/views/remediation.js`) featuring proposals list, unified diff viewer, conflict indicators, single-click apply, undo history table, and Fix All trigger.
- **Custom Remediation Plugin Architecture**:
  - Implemented an extensible interface for custom auto-remediation rules in `buttress.remediation.rules.base` (`BaseRemediationRule`) allowing developers to create custom transformation plugins.
  - Implemented central `RemediationRuleRegistry` (`remediation/rules/registry.py`) providing dynamic rule registration, deduplication, and lookup by supported contract type.
  - Supported rule discovery via `buttress.remediation_rules` packaging entry points and local file paths declared under `plugins = [...]` in `buttress.toml`.
  - Implemented `CustomRemediationRuleAdapter` (`remediation/rules/custom.py`) bridging custom plugin implementations to the engine's CST diffing and verification pipeline.
  - Enforced rule metadata declarations: `rule_id`, `name`, `description`, `supported_contract_types`, and `safety` rating (`SafetyClassification.SAFE`, `NEEDS_REVIEW`, `UNSAFE`).
  - Added reference custom remediation plugin in `examples/plugins/custom_import_remediation.py`.
- **Generic Declarative Custom Contract Builder**:
  - Implemented `DeclarativeContract` evaluator and `DeclarativeCapability` enumeration in `buttress.contracts.declarative` supporting 6 configurable architectural capabilities without requiring Python code:
    - `forbidden_dependencies`: Blocks directional imports between source patterns and forbidden target patterns.
    - `allowed_dependencies`: Restricts source modules to import only specified allowed targets (whitelisting).
    - `module_ownership`: Maps module patterns to designated team owners and flags cross-boundary coupling.
    - `restricted_imports`: Restricts sensitive modules or subpackages so only approved importers may access them.
    - `naming_convention`: Enforces architectural module naming rules, matching regex patterns or allowed prefixes.
    - `max_dependency_limit`: Restricts the efferent coupling (fan-out) of matched modules to a maximum threshold.
  - Integrated declarative contracts into `ButtressConfig` (`configuration/models.py`), supporting unified TOML schemas (`[[contracts]]` and `[[contracts.<type>]]`) with source pattern aliases (`source_pattern` / `source_modules`) and forbidden pattern aliases (`forbidden_pattern` / `forbidden_modules`).
  - Built interactive Custom Contract Builder modal in the Web UI (`contracts.js`) with dynamic capability-driven form inputs, parameter help, live validation, and immediate persistence.
  - Connected declarative contracts to the CLI, public Python SDK, and REST API.
- **Custom Contract Plugin System (Milestones M1–M11)**:
  - Defined public abstract base class `ContractBase` in `buttress.contracts.base` for third-party Python contract plugins.
  - Implemented `ContractRegistry` with metadata introspection (`ContractMetadata`), duplicate protection, and contract factory dispatching.
  - Implemented `PluginLoader` (`buttress.plugins.loader`) with safe module loading from local file paths, package modules, or packaging entry points (`buttress.contracts`).
  - Added `buttress contracts` CLI command group (`buttress contracts list`, `buttress contracts audit`).
  - Added REST API endpoints `GET /api/v1/contracts/types` and `GET /api/v1/contracts/audit`.
  - Added custom contract type catalog table in Web UI visual platform (`contracts.js`).
  - Provided developer documentation and example plugins in `examples/plugins/`.
- **Contract Audit & External Dependency Inspection Integration**:
  - Added `Project.audit_contracts()` to the public Python SDK (`buttress.api.Project`), evaluating all configured contracts and module policies for contradictions and dead/ineffective rules.
  - Added `Project.check_external_dependencies()` to the public Python SDK for programmatic validation of imported third-party modules against project manifests.
  - Added `GET /api/v1/contracts/audit` REST API endpoint returning contract conflicts, dead contract warnings, and project health status.
  - Added `GET /api/v1/dependencies/external` REST API endpoint exposing third-party package usage and undeclared import detection.
  - Added `buttress contracts audit` CLI subcommand with Rich terminal output and structured JSON formatting (`--json`).
  - Added `API.auditContracts()` and `API.checkExternalDependencies()` client methods in `server/static/js/api.js`.
- **Concurrency, File Locking & Durability**:
  - Implemented inter-process file locking in `buttress.utils.atomic_write` (`update_toml_transaction`) using `portalocker` with Windows/POSIX fallbacks, ensuring safe concurrent configuration file modifications across simultaneous CLI and Web UI transactions.
- **Comprehensive Technical Reference Documentation**:
  - Authored comprehensive reference document `preui2.md` documenting architecture, contract schemas, remediation workflows, REST APIs, CLI commands, and extension mechanisms prior to the UI 2.0 redesign.
- **Expanded Test Suite (518 Passing Tests)**:
  - Added exhaustive integration, concurrent capabilities, semantic transformation, mutation matrix, and security test suites, growing coverage from 344 to **518 passing tests** with a 100% pass rate.
- **Manifest Parser & External Dependency Checking (`buttress check-external`)**:
  - Discovers and parses `pyproject.toml` (PEP 621 `[project.dependencies]`, Poetry `[tool.poetry.dependencies]`, Flit), setup.cfg, and recursive `requirements*.txt` files.
  - Implemented `ManifestParser` (`src/buttress/analysis/manifest_parser.py`) with PEP 503 package normalization and distribution-to-import mapping.
  - Eliminates false-positive undeclared dependency findings.
- **Multi-Generational Recursive Acyclic Siblings (`AcyclicSiblingsContract`)**:
  - Implemented recursive quotient graph cycle detection across arbitrary hierarchy depths with `recursive: bool = True` and configurable `max_depth`.
- **Multi-Dimensional & Closed Layers (`LayersContract`)**:
  - Added orthogonal multi-dimensional layer validation (`dimensions`) enforcing downward rules across multiple independent architectural planes.
  - Implemented strict adjacent downward enforcement with `closed: bool = True` to prevent skipping intermediate architectural layers.
- **Monorepo Workspace Scoping (`--workspace`)**:
  - Plumbed `--workspace` option from CLI (`buttress check`, `buttress scan`, `buttress check-external`) down through `AnalysisService.scan_project()`, scoping scan roots and package boundaries.
- **CLI `configure` Sub-Section Rich Renderers**:
  - Implemented structured Rich table renderers in `buttress configure` for `--section modules`, `--section contracts`, `--section layers`, `--section interfaces`, `--section forbidden`, `--section policies`, and `--section dimensions`.
- **Atomic Contract Persistence & Dynamic UI Modal**:
  - Dynamic rule configuration inputs for all contract types in web UI (`contracts.js`).
  - Added `project.save_contracts()` with atomic TOML serialization using `tomli_w` and backup safety.
  - Real-time contract editing and deletion via `POST` and `DELETE /api/v1/contracts`.
- **Interactive Baseline Records Table in Web UI**:
  - Built searchable, filterable baseline records table in `baselines.js` with rule, module, and fingerprint inspection.
- **Import Linter Parity**:
  - Added `as_packages: bool = True` parameter to `ForbiddenContract` and `ForbiddenContractConfig` with full wildcard expansion.
  - Added custom contract plugin discovery via `buttress.contracts` Python entry points in `ContractRegistry`.
- **Tach Parity**:
  - Implemented `buttress mod` CLI command group (`declare`, `list`, `delete`) for declarative module boundaries.
  - Implemented `buttress sync --interactive` with interactive terminal prompts (`[y/n/a/q]`).
  - Implemented public interface symbol enforcement and private symbol (`_`) boundary violation checks in `ModulePolicyContract`.
- **Synthetic 16-Package Monorepo Fixture**:
  - Synthetic 16-package monorepo fixture in `tests/unit/test_synthetic_monorepo.py`.

### Changed
- **Semantic AST Import Transformation Semantics**:
  - Rewrote LibCST import transformation pipeline (`remediation/transformer.py`) to accurately handle `import module`, `import module as alias`, `from module import symbol`, and `from module import symbol as alias`.
  - Implemented `find_attribute_chains()` to trace and rewrite downstream attribute accesses in code while preserving existing explicit aliases and local variable bindings.
  - Implemented `detect_dynamic_constructs()` to detect dynamic Python constructs (`getattr`, `setattr`, `globals()`, `locals()`, `__import__`, `eval`, `exec`) that reference targeted modules or symbols, automatically reclassifying affected proposals to `UNSAFE` or `NEEDS_REVIEW`.
- **Strict Fix All Safety Gatekeeper**:
  - Enforced safety classification filtering in both CLI (`buttress fix --fix-all`) and Web UI: only proposals classified as `SafetyClassification.SAFE` are eligible for automatic one-click application. Proposals marked `NEEDS_REVIEW` or `UNSAFE` require explicit individual review.
- **Cross-Platform Path Collation**:
  - Normalized path comparisons across the remediation conflict detector and scan caching layer, resolving differences between Windows backslashes and POSIX forward slashes.
- **Configuration Schema Resilience**:
  - Updated Pydantic validators on `ButtressConfig` to normalize contract declarations from either list or table-array TOML representations.

### Fixed
- **HTTP Server JSON Payload Type Validation**:
  - Fixed an unhandled 500 error (`AttributeError: 'list' object has no attribute 'get'`) on `POST /api/v1/remediations/apply` and `POST /api/v1/remediations/undo` when clients submitted non-dictionary JSON payloads (such as arrays or scalar numbers); the server now strictly returns `400 Bad Request`.
- **TOML Table-Array Contract Parsing**:
  - Fixed configuration parsing crashes when contracts were defined as TOML table-arrays (`[[contracts.forbidden]]`), ensuring `Project.add_or_update_contract()` and `Project.delete_contract()` handle both table-arrays and standard array lists reliably.
- **Remediation Conflict Detector Path Collision on Windows**:
  - Fixed false-negative collision detection in `ConflictDetector` on Windows caused by mixed forward slash and backslash path strings.
- **Incremental Scan Cache Hash Calculation**:
  - Resolved cache invalidation edge case in `CacheManager` where multi-root projects produced disparate hash keys for relative paths.
- **Contract Conflict & Ineffectiveness Detection Scope**:
  - Expanded `ContractAnalyzer` contradiction and dead-contract checks to evaluate all 6 declarative contract capabilities alongside built-in contracts and module policies.
- **CLI Root Option Reordering**:
  - Fixed CLI argument parser defect ensuring global flags (`--root`, `--config`, `-v`, `-q`) function identically whether placed before or after subcommands.
- **DependencyGraph Method Call in Deadcode Command**:
  - Resolved incorrect method reference in `buttress deadcode` CLI command.
- **Baseline Serialization**:
  - Fixed baseline entry dictionary value serialization in `POST /api/v1/baseline`.
- **Web UI Modal Zero-Badge Styling**:
  - Resolved zero-badge policy and form reset references in web UI contract modal.

### Security
- **Strict Loopback Network Binding**:
  - Enforced that `ButtressServer` binds exclusively to loopback addresses (`127.0.0.1`, `localhost`, `::1`), rejecting attempts to bind to public or external network adapters.
- **CSRF & Origin Verification**:
  - Enforced strict origin and referer validation in `validate_origin()` against configured host and port, blocking cross-origin requests from external malicious web pages.
- **Directory Traversal Boundary Enforcement**:
  - Hardened `resolve_safe_path()` to ensure all file reads, static asset delivery, and source code previews are confined strictly within the project sandbox, preventing directory traversal escapes (`../`).
- **HTTP Request Body Size Limits**:
  - Enforced strict 10MB payload size limits on incoming HTTP requests, immediately returning `413 Payload Too Large` to prevent denial-of-service memory exhaustion.
- **Diagnostic Traceback Isolation & Error Sanitization**:
  - Sanitized finding messages and API error responses during contract execution crashes, preventing internal file paths or stack trace leaks to clients.
- **Rollback File Modification Guard**:
  - Added SHA-256 state comparison to `rollback()`, aborting rollbacks with `409 Stale File Conflict` if a file was modified externally after the transaction was applied.

## [0.2.0a1] - 2026-11-16

### Added
- Completed Stage 2: Premium Desktop Visual Architecture Platform (Milestones M14–M20):
  - Local HTTP server architecture in `buttress.server.server.ButtressServer` using `ThreadingHTTPServer` with automatic port probing (`8765-8800`), daemon thread background execution, and graceful shutdown.
  - REST route dispatcher in `buttress.server.router.Router` supporting dynamic parameter regex extraction (`{module_id}`), HTTP method filtering, CORS headers, and standard JSON/error envelopes.
  - Strict security controls in `buttress.server.security`: 127.0.0.1/localhost loopback binding verification (`is_loopback_host`), CSRF `Origin`/`Referer` validation (`validate_origin`), and directory traversal prevention (`verify_sandbox_path`).
  - New Click command `buttress show [PROJECT_PATH]` in `buttress.cli.commands.show_cmd` with automatic default desktop browser launch.
  - Complete REST API endpoints under `/api/v1/*` in `buttress.server.api.handlers`:
    - `GET /api/v1/project`: Project metadata, discovered packages, total counts, and cycle metrics.
    - `POST /api/v1/scan`: Live static analysis trigger backed directly by Stage 1 `AnalysisService`.
    - `GET /api/v1/graph`: Dependency graph nodes and edges with afferent (Ca), efferent (Ce), instability, and symbol annotations.
    - `GET /api/v1/modules/{module_id}`: Deep module inspector metrics and dependency relations.
    - `GET /api/v1/cycles`: Tarjan SCC circular dependency enumeration.
    - `GET /api/v1/contracts`: Configured contract listing with types and severities.
    - `POST /api/v1/check`: Real-time contract verification backed by `ContractService.evaluate_all`.
    - `GET /api/v1/health`: Martin architecture metrics (Instability, Abstractness, Cycle density).
    - `GET /api/v1/reports/export`: Streaming multi-format architecture reports (JSON, SARIF, DOT, Mermaid, Plain text).
  - High-performance, zero-dependency vanilla JS frontend single-page application in `src/buttress/server/static/`:
    - Pure light theme adhering strictly to `#FFFFFF` background, neutral borders, restrained blue `#2563EB`, and **strictly zero badges anywhere**.
    - Interactive SVG canvas with pan, zoom, fit-to-view, transform reset, and collision-aware layout.
    - Contextual module inspector drawer, circular dependency edge visualizer, and accessible screen-reader textual alternative tables.
    - Contract management, violation diagnostics, baseline drift comparison, test impact analysis, and guided architecture remediation wizard.
  - Wheel and sdist package data inclusion: updated `pyproject.toml` to bundle `server/static/**/*`.
  - Added comprehensive server and E2E scenario test suites in `tests/unit/test_server.py` (19 tests) and `tests/unit/test_stage_2_e2e_scenarios.py` (10 real-world end-to-end integration scenarios), verifying clean projects, layer violations, 1,000-module monorepos, invalid configs, drift detection, and test-impact analysis (211 total project tests passing).
  - Hardened Tarjan's Strongly Connected Components algorithm (`find_cycles` in `buttress.domain.graph`) using an explicit iterative call stack, completely eliminating `RecursionError` on deep 1,000+ module monorepo graphs.
  - Enabled ephemeral OS port binding (`port=0`) in `ButtressServer.start` and `allow_reuse_address = True` on `ButtressThreadingServer`, preventing Windows socket port collision issues.

### Fixed
- Fixed GitHub Actions CI test failures on Python 3.10 runners ([#1](https://github.com/v3ravani/buttress/issues/1)):
  - Added conditional fallback to `tomli` for Python < 3.11 in `buttress.configuration.domain` and `buttress.cli.commands.config_cmd`.
  - Resolved `importlib.metadata.packages_distributions` flaw (bpo-46382) on Python 3.10 by augmenting `buttress.analysis.external.get_distribution_map` to discover packages from distribution files and metadata when `top_level.txt` is absent.
  - Verified 100% passing status across all 8 matrix jobs on GitHub Actions run `43811542386` (Python 3.10, 3.11, 3.12, 3.13 on Ubuntu and Windows).

### Verified
- Completed Stage 1 Independent Verification & Release Readiness Audit (`docs/STAGE_1_INDEPENDENT_AUDIT.md`):
  - Verified clean PEP 517 distribution wheel packaging and isolated virtual environment installation.
  - Re-verified all 182 tests across unit, integration, competitor parity, and performance benchmark suites.
  - Formally approved Stage 2 entry gate for UI and frontend visualization.

## [0.1.0a1] - 2026-11-16

### Added
- Completed Milestone 13: Performance, Security Hardening & Competitor Parity Signoff:
  - Implemented comprehensive competitor parity test suite in `tests/unit/test_competitor_parity.py` demonstrating complete feature parity with Import Linter 2.16 and Tach 0.35.3.
  - Implemented large-scale monorepo performance benchmark in `tests/unit/test_large_repo_benchmark.py` validating sub-second BFS shortest path queries, sub-100ms Tarjan SCC cycle detection, and sub-2.0s full contract evaluation across a synthetic 1,000-module graph.
  - Implemented path traversal security verification preventing directory escape vulnerabilities (`SecurityTraversalError`).
  - Achieved 100% verification of all Stage 1 product requirements with 182 automated tests passing.
- Completed Milestone 12: Extensibility & Ecosystem Integrations:
  - Implemented custom contract plugin architecture in `buttress.plugins.manager.PluginManager` discovering third-party contracts advertised through `buttress.contracts` packaging entry points and supporting string-based dynamic class loading.
  - Implemented Pre-commit hook configuration in `.pre-commit-hooks.yaml` and automated installer in `buttress.integrations.pre_commit.install_pre_commit_hook`.
  - Added `buttress install pre-commit` CLI command for one-command `.pre-commit-config.yaml` setup.
  - Implemented GitHub Actions workflow commands and step annotation formatter in `buttress.integrations.github_actions` supporting `::error`, `::warning`, and `::notice` with strict property character escaping.
  - Enabled `--format github` on `buttress check` and in `ReportService` for native CI/CD annotation generation.
  - Implemented configuration migration engine in `buttress.configuration.migration` supporting legacy Import Linter `.importlinter` INI and Tach `tach.toml` conversion to canonical `buttress.toml`.
  - Added `buttress config migrate` CLI command.
  - Implemented decentralized domain configuration engine in `buttress.configuration.domain.DomainConfigDiscovery` supporting `domain.toml` discovery, `module_prefix` namespace translation, and cross-domain policy merging.
  - Implemented console layer hierarchy tree visualizer in `buttress.cli.formatters.console` and added `buttress architecture layers` CLI command.
  - Implemented cross-platform path normalizer and validator in `buttress.utils.path_utils`.
  - Implemented precision LibCST comment extraction with exact column coordinates (`extract_inline_suppressions_libcst`).
  - Implemented dependency deprecation directives (`DeprecatedDependency`) with warnings and removal deadline escalations in `ModulePolicyContract`.
  - Implemented contract conflict detection (`ContractAnalyzer.detect_conflicts`) and dead/ineffective contract analysis (`ContractAnalyzer.detect_ineffective_contracts`).
  - Added unit test suites in `tests/unit/test_plugins_and_integrations.py`, `tests/unit/test_deprecation_and_conflicts.py`, and `tests/unit/test_migration_and_domains.py`.
- Completed Milestone 11: Baseline Drift, VCS Adapter & Test Impact Analysis:
  - Implemented `buttress.infrastructure.vcs.git_adapter.GitAdapter` providing subprocess-backed Git working tree inspection, commit SHA resolution, changed file discovery between revisions, and file-to-module mapping.
  - Implemented `buttress.application.test_impact_service.TestImpactService` computing impacted test suites via transitive dependent reachability on the unified dependency graph.
  - Implemented conservative test selection fallback in `TestImpactService` guaranteeing that changes to project configurations (`buttress.toml`, `pyproject.toml`), fixtures (`conftest.py`), or non-Git environments safely execute all tests.
  - Implemented Pytest integration plugin in `buttress.integrations.pytest_plugin` supporting `--buttress-impact` and `--buttress-base` with dynamic test item filtering via `pytest_collection_modifyitems`.
  - Enhanced `buttress test` and `buttress diff` CLI commands with Git diff inspection and impact diagnostics.
  - Added test suite in `tests/unit/test_vcs_and_test_impact.py` expanding test coverage to 142 passing tests.
- Completed Milestone 10: Caching and Incremental Analysis:
  - Implemented SQLite metadata caching backend in `buttress.infrastructure.cache.sqlite_store.SqliteCacheStore` with WAL mode, parameterized statements, and automatic schema migration.
  - Implemented `buttress.infrastructure.cache.models.CachedFileAnalysis` encapsulating file content hashes, import statement ASTs, public interface symbols, and inline suppressions.
  - Implemented high-level `buttress.infrastructure.cache.manager.CacheManager` coordinating cache hits and invalidations across project analysis passes.
  - Integrated incremental caching into `buttress.analysis.scanner.ProjectScanner` allowing unchanged files to bypass AST parsing and file I/O completely.
  - Connected `buttress cache status`, `buttress cache clear`, and `buttress cache verify` to `CacheManager` inspection primitives.
  - Added unit test suite in `tests/unit/test_caching.py` bringing the automated test suite to 133 passing tests.
- Completed Milestone 9: CLI Commands Surface & Public Python API:
  - Implemented the full suite of 17 Click-based commands under `buttress.cli.commands`:
    - `buttress init`: Project initialization, automated source root and package detection, configuration templates (`default`, `layered`, `empty`).
    - `buttress configure`: Interactive and non-interactive module boundary inspection and configuration.
    - `buttress scan`: Source discovery, import parsing, graph construction metrics and JSON output.
    - `buttress check`: Architectural enforcement engine across all contracts and module policies, baseline filtering, multi-format output (terminal, text, json, sarif), and failure thresholds.
    - `buttress explain`: Precise BFS import chain diagnostics with exact file/line coordinates and incoming/outgoing relationship queries.
    - `buttress report`: Detailed per-module dependency and usage reports with transitive closures.
    - `buttress map`: Machine-readable structured JSON dependency maps with directional filtering (`dependencies`, `dependents`, `both`).
    - `buttress graph`: Visual architecture diagram exports in Graphviz DOT (`--format dot`), Mermaid (`--format mermaid`), and JSON (`--format json`).
    - `buttress sync`: Automated dependency synchronization with dry-run diff preview and atomic configuration file updates.
    - `buttress check-external`: Third-party external package validation against declared project dependencies.
    - `buttress baseline`: Existing violation management with `create`, `update`, `diff`, and `inspect` subcommands.
    - `buttress test`: Test impact analysis identifying affected pytest test files with conservative dependency closures.
    - `buttress deadcode`: Unreferenced module and dead-code candidate discovery (`deadcode scan`).
    - `buttress config`: Configuration utilities with `validate`, `show`, and `schema` subcommands.
    - `buttress diff` & `buttress architecture diff`: Cross-revision architectural drift analysis.
    - `buttress cache`: Metadata cache management with `status`, `clear`, and `verify` subcommands.
    - `buttress doctor`: Comprehensive environment diagnostics verifying Python version, runtime, Grimp backend, configuration, Git, Pytest, and cache permissions.
  - Implemented full Public Python API facade under `buttress.api`:
    - `Project`: Object-oriented project handle supporting `.open()`, `.scan()`, `.check()`, and `.sync()`.
    - High-level standalone functions: `check_project()`, `scan_project()`, `build_dependency_graph()`, `evaluate_contracts()`, `generate_baseline()`, `compare_baseline()`, `synchronize_dependencies()`, `check_external_dependencies()`.
    - Re-exported domain models, contract entities, and exception hierarchy.
  - Standardized deterministic exit codes conforming to CLI.md Section 23 (0: pass, 1: violations, 2: usage error, 3: config error, 4: analysis error, 5: operational error).
  - Expanded automated unit and functional test suite to 127 passing tests across `tests/unit/`.
- Completed Milestone 7 & 8: Application Services, Synchronization & Multi-Format Diagnostics:
  - Implemented `buttress.application.analysis_service.AnalysisService` orchestrating source scanning, module graph building, and third-party external package verification (`check_external_dependencies`).
  - Implemented `buttress.application.contract_service.ContractService` orchestrating contract generation from configuration declarations, module policy contract integration, and suppression-aware evaluation (`evaluate_all`).
  - Implemented `buttress.application.baseline_service.BaselineService` managing baseline snapshot loading, atomic JSON persistence, and baseline drift comparison (`compare_findings`).
  - Implemented `buttress.application.sync_service.SyncService` computing actual source code dependencies per module and atomically updating `buttress.toml` or `pyproject.toml` via `tomli_w`.
  - Implemented `buttress.application.report_service.ReportService` rendering Rich terminal reports with remediation guidance, grep/flake8-compatible plain text, SARIF 2.1.0, JSON reports, DOT diagrams, Mermaid flowcharts, dependency maps (`buttress map`), and relationship explanations (`buttress explain`).
  - Expanded automated unit test suite to 97 passing tests across `tests/unit/`.
- Completed Milestone 5: Import Linter Contract Parity:
  - Implemented `buttress.contracts.forbidden.ForbiddenContract` supporting direct and indirect reachability checks, `allow_indirect` option, pattern-based ignore rules (`ignore_imports`), and unmatched ignore detection.
  - Implemented `buttress.contracts.protected.ProtectedContract` safeguarding internal packages from unauthorized external consumers while allowing internal package cohesion and authorized importers.
  - Implemented `buttress.contracts.layers.LayersContract` enforcing downward-only architectural dependency flow with support for package containers, optional layers, exhaustive layer validation, composite sibling layers, upward import violations, and sibling import violations.
  - Implemented `buttress.contracts.independence.IndependenceContract` ensuring zero direct or indirect coupling between pairwise distinct modules or module groups.
  - Implemented `buttress.contracts.acyclic_siblings.AcyclicSiblingsContract` detecting circular dependencies between direct subpackages of a parent package using collapsed Tarjan SCC cycle detection.
  - Implemented shared contract evaluator base infrastructure and ignore rule matching in `buttress.contracts.base` (`IgnoreRule`, `expand_module_patterns`, `create_unmatched_ignore_findings`).
- Completed Milestone 6: Tach Module and Policy Parity:
  - Implemented `buttress.contracts.module_policy.ModulePolicyContract` enforcing explicit module boundary declarations (`depends_on`), explicitly prohibited dependencies (`cannot_depend_on`), prohibition precedence, module visibility rules (`visibility`), and utility / unchecked module semantics.
  - Implemented `buttress.contracts.public_interface.PublicInterfaceContract` enforcing encapsulation boundaries and restricting external consumers to declared public interface symbols and package roots (`exclusive` interfaces).
  - Implemented central contract evaluator registry and dynamic factory in `buttress.contracts.registry.ContractRegistry`.
  - Expanded automated unit test suite to 83 passing tests across `tests/unit/`.
- Completed Milestone 3: Import Discovery and Analysis Engine:
  - Implemented Python source file inventory discovery in `buttress.analysis.discovery.SourceInventoryScanner` with gitignore pathspec filtering, `.py` and `.pyi` detection, and chunked SHA-256 file hashing.
  - Implemented multi-pass AST-based import extractor in `buttress.analysis.extractor.ImportExtractorVisitor` capturing direct imports, from-imports, relative imports, aliases, `if TYPE_CHECKING:` guards, dynamic imports (`importlib.import_module`, `__import__`), and conditional environment guards.
  - Implemented tokenizer-based inline comment extractor capturing `# buttress: ignore` and `# buttress: ignore[RuleName]` directives with exact line and column coordinates.
  - Implemented public interface and symbol exposure analysis in `buttress.analysis.interfaces.extract_public_interface` extracting `__all__` lists and public non-underscore symbols.
  - Implemented Python standard library classifier in `buttress.analysis.stdlib.is_stdlib_module` backed by `sys.stdlib_module_names`.
  - Implemented external third-party dependency resolver in `buttress.analysis.external.ExternalDependencyResolver` mapping imported package roots to PyPI distribution names via `importlib.metadata`.
  - Implemented relative import resolution with out-of-bounds traversal validation (`InvalidRelativeImportError`) and submodule symbol elevation in `buttress.analysis.resolver.ImportResolver`.
  - Implemented high-level project scanner orchestrator in `buttress.analysis.scanner.ProjectScanner` producing `ScanResult`.
  - Implemented Grimp infrastructure adapter in `buttress.infrastructure.grimp_adapter.GrimpAdapter` wrapping Grimp 3.20 import graph construction.
- Completed Milestone 4: Unified Dependency Graph Engine & Exporters:
  - Implemented immutable `DependencyGraph` with forward and reverse adjacency indices, direct dependency/dependent queries, transitive closure queries, BFS shortest-path import chain finding, depth-bounded all-chains finding, and Tarjan's Strongly Connected Components (SCC) elementary cycle detection.
  - Implemented Graphviz DOT format exporter in `buttress.infrastructure.exporters.dot.export_graphviz_dot`.
  - Implemented Mermaid flowchart diagram exporter in `buttress.infrastructure.exporters.mermaid.export_mermaid`.
  - Implemented machine-readable JSON graph and finding report exporter in `buttress.infrastructure.exporters.json_export`.
  - Implemented OASIS SARIF 2.1.0 static analysis report exporter in `buttress.infrastructure.exporters.sarif.export_sarif` with code flow import chains and rule metadata.
  - Expanded automated unit test suite to 70 passing tests across `tests/unit/`.
- Completed Milestone 2: Configuration and Project Discovery:
  - Implemented standalone `buttress.toml` and `pyproject.toml` (`[tool.buttress]`) configuration loading in `buttress.configuration.loader`.
  - Implemented configuration discovery upward walker (`buttress.configuration.discovery.find_config_file`) and project root / source root auto-discovery (`discover_source_roots` supporting `src/` and flat package layouts).
  - Implemented automatic top-level package discovery (`discover_project_packages`).
  - Implemented strongly typed Pydantic V2 configuration models in `buttress.configuration.models`: `ButtressConfig`, `ModuleConfig`, `ForbiddenContractConfig`, `ProtectedContractConfig`, `LayersContractConfig`, `IndependenceContractConfig`, `AcyclicSiblingsContractConfig`.
  - Implemented deep semantic configuration validator (`buttress.configuration.validator.validate_configuration_semantics`), preventing duplicate contract names, unknown contract types, insufficient layer counts (<2), duplicate layer names, and conflicting `depends_on` vs `cannot_depend_on` definitions.
  - Implemented recursive configuration includes (`includes = [...]`) and environment profile overrides (`[profiles.<name>]`).
  - Implemented 5-tier configuration precedence resolver in `buttress.configuration.precedence.resolve_project_configuration`.
  - Implemented official JSON Schema generation and export in `buttress.configuration.schema` for IDE autocomplete.
  - Added 18 unit tests in `tests/unit/test_configuration.py` bringing the test suite to 53 passing tests.
- Completed Milestone 1: Repository and Application Foundation:
  - Configured modern PEP 517/518/621 packaging via `pyproject.toml` with setuptools backend, defining core dependencies (`click`, `rich`, `pydantic`, `grimp`, `libcst`, `tomli-w`, `pathspec`, `networkx`) and development dependencies.
  - Established clean hexagonal package layout under `src/buttress/` (`py.typed`, `version.py`, `__main__.py`, `__init__.py`).
  - Implemented domain exception hierarchy in `buttress.domain.exceptions` categorized by error codes (`CFG_xxx`, `SRC_xxx`, `RES_xxx`, `GRP_xxx`, `CTR_xxx`, `INF_xxx`) with resource context and actionable remediation advice.
  - Implemented core domain models in `buttress.domain.module`: `SourceLocation`, `ModuleId` (with parent/root navigation, subpackage checking, and glob/wildcard pattern matching), `SourceFile`, `Module`, `SourceRoot`, `WorkspaceId`, and `Project`.
  - Implemented import extraction domain representations in `buttress.domain.import_statement`: `ImportKind` (DIRECT, FROM, RELATIVE, DYNAMIC, TYPE_CHECKING, LAZY, CONDITIONAL) and `ImportStatement`.
  - Implemented normalized finding and deterministic SHA-256 fingerprinting in `buttress.domain.finding`: `Severity` and `Finding`.
  - Implemented contract and modular policy domain abstractions: `BaseContract`, `ContractResult`, `EvaluationSummary` in `buttress.domain.contract`, and `ModulePolicy` (Tach `depends_on`, `cannot_depend_on`, and `visibility`) in `buttress.domain.policy`.
  - Implemented suppression and baseline models in `buttress.domain.suppression` (`SuppressionManager`, `Suppression`) and `buttress.domain.baseline` (`Baseline`, `BaselineEntry`, `BaselineComparisonResult` for gradual adoption and drift detection).
  - Implemented pure in-memory unified dependency graph engine in `buttress.domain.graph`: `DependencyGraph`, `DependencyEdge`, `ImportSite` supporting bidirectional adjacency, transitive closures, BFS shortest-path import chains, and Tarjan's Strongly Connected Components (SCC) elementary cycle detection.
  - Implemented application execution context in `buttress.application.context` (`ApplicationContext`).
  - Implemented root Click CLI entrypoint in `buttress.cli.entrypoint` with global options (`--config`, `--root`, `--verbose`, `--quiet`, `--no-cache`, `--cache-dir`, `--version`) and structured console error formatting.
  - Implemented initial Pytest integration plugin in `buttress.integrations.pytest_plugin` registering `--buttress-impact`.
  - Created GitHub Actions CI matrix workflow in `.github/workflows/ci.yml` testing against Python 3.10–3.13 on Linux and Windows.
  - Created 35 unit tests across `tests/unit/` verifying all models, graph algorithms, exception formatting, CLI flags, and internal architectural boundary decoupling.
- Completed comprehensive architectural and product documentation review covering 13 specifications in `docs/`:
  - Product rules and engineering discipline (`docs/RULES.MD`).
  - High-level system overview and two-stage roadmap (`docs/OVERVIEW.md`).
  - Complete feature specification across 27 sections (`docs/FEATURES.md`).
  - Detailed competitor parity analysis covering Import Linter 2.16 and Tach 0.35.3 (`docs/COMPETITOR_FEATURE_PARITY.md`).
  - Six-layer hexagonal architecture specification (`docs/ARCHITECTURE.md`).
  - Import discovery and source resolution algorithms (`docs/IMPORT_DISCOVERY.md`).
  - Contract semantics for Forbidden, Protected, Layers, Independence, Acyclic Siblings, and Tach module policies (`docs/CONTRACTS.md`).
  - Configuration schema, precedence, parsing, and migration rules (`docs/CONFIGURATION.md`).
  - CLI specification with 17 commands, options, and exit codes (`docs/CLI.md`).
  - Public Python API design (`docs/API.md`).
  - Pytest, pre-commit, and CI/CD integration designs (`docs/INTEGRATIONS.md`).
  - Testing strategy, test pyramid, and quality standards (`docs/TESTING_&_QUALITY.md`).
  - Development roadmap from Milestone 0 through Milestone 13 and Stage 2 (`docs/ROADMAP_&_RELEASES.md`).
- Authored master engineering execution plan (`docs/IMPLEMENTATION_PLAN.md`) with 23 mandatory sections including architectural decision records (ADRs), risk register, and milestone acceptance criteria.
- Authored live implementation and feature tracking inventory (`docs/IMPLEMENTATION_STATUS.md`) cataloging 140+ discrete capabilities across Import Linter parity, Tach parity, community requests, Buttress extensions, and Stage 2 features.
- Initialized changelog adhering strictly to Keep a Changelog and Semantic Versioning standards.

### Changed
- Verified Git remote connection to `https://github.com/v3ravani/buttress.git` on branch `main` with authenticated credentials.
