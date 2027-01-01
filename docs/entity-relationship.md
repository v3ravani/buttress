# Domain Entities and State Relationships

This reference documents the domain entities, configuration schemas, graph structures, compliance artifacts, and transactional remediation records used across Buttress.

## 1. Entity Relationship Diagram

```mermaid
erDiagram
    PROJECT ||--|| BUTTRESS_CONFIG : "governed by"
    PROJECT ||--o| BASELINE : "tracks regressions via"
    PROJECT ||--o{ TRANSACTION_RECORD : "persists rollback history"

    BUTTRESS_CONFIG ||--o{ CONTRACT_DEFINITION : "declares"
    BUTTRESS_CONFIG ||--o{ MODULE_CONFIG : "defines module policies"
    BUTTRESS_CONFIG ||--o{ WORKSPACE_CONFIG : "groups monorepo slices"

    SCAN_RESULT ||--|| DEPENDENCY_GRAPH : "produces"
    DEPENDENCY_GRAPH ||--o{ MODULE_NODE : "contains"
    DEPENDENCY_GRAPH ||--o{ DEPENDENCY_EDGE : "connects"
    DEPENDENCY_EDGE ||--o{ IMPORT_STATEMENT : "backed by CST locations"

    EVALUATION_SUMMARY ||--o{ FINDING : "aggregates"
    CONTRACT_DEFINITION ||--o{ FINDING : "emits violations"
    FINDING ||--o{ INLINE_SUPPRESSION : "exempted by"
    FINDING ||--o| REMEDIATION_PROPOSAL : "remediated by"

    REMEDIATION_PLAN ||--o{ REMEDIATION_PROPOSAL : "groups"
    REMEDIATION_PROPOSAL ||--o{ FILE_EDIT : "specifies source edits"
    TRANSACTION_RECORD ||--o| VERIFICATION_RESULT : "recorded with"
```

## 2. Configuration Entities (`src/buttress/configuration/models.py`)

### `ButtressConfig`
Validated root Pydantic v2 configuration schema (`extra="ignore"`):
- **Discovery & Exclusions:** `source_roots: list[str]`, `project_packages: list[str]`, `exclude_patterns: list[str]`, `workspaces: list[WorkspaceConfig]`.
- **Analysis Flags:** `strict: bool`, `include_type_checking: bool`, `include_external: bool`, `treat_warnings_as_errors: bool`, `cache_dir: Optional[str]`.
- **Rules & Extensibility:** `contracts: list[dict[str, Any]]`, `modules: list[ModuleConfig]`, `plugins: list[str]`, `includes: list[str]`, `deprecated_dependencies: list[dict[str, Any]]`, `profiles: dict[str, dict[str, Any]]`.
- **Baselines:** `baseline_file: Optional[str]`, `baseline: Optional[dict[str, Any]]`.

### `ModuleConfig` & `WorkspaceConfig`
- **`ModuleConfig`:** `path`, `depends_on`, `cannot_depend_on`, `visibility`, `is_utility`, `is_unchecked`, `public_interface`, `exclusive_interface`, `domain`, `deprecated_dependencies`.
- **`WorkspaceConfig`:** `name`, `path`, `packages`, `source_roots`.

## 3. Graph & Source Entities (`src/buttress/domain/module.py`, `graph.py`, `import_statement.py`)

- **`ModuleId`:** Canonical dotted module path (`ecommerce.domain.orders`).
- **`SourceLocation`:** Exact AST coordinate (`file_path: Path`, `line: int`, `column: int`, optional `end_line` / `end_column`).
- **`ImportStatement`:** Single parsed import statement capturing `source_module`, `target_module`, `imported_names`, `kind` (`import` or `from_import`), `is_type_checking`, `is_dynamic`, and `location`.
- **`DependencyGraph`:** Stores directed module adjacency lists, cached file mappings, public `__all__` interfaces, Strongly Connected Components (cycles), and computes afferent (`Ca`), efferent (`Ce`), and instability `I = Ce / (Ca + Ce)` metrics.

## 4. Findings, Suppressions & Baselines (`finding.py`, `suppression.py`, `baseline.py`)

- **`Finding`:** Deterministic compliance violation containing:
  - `id` identifies the finding. A separate `fingerprint` field stores the stable SHA-256 value used for baseline comparisons.
  - `rule_name`, `contract_type`, `severity` (`error`, `warning`, `info`, `hint`), `message`, `location`, `import_chain`, `guidance`, `rationale`, `team_owner`, and structured `details` dict.
- **`InlineSuppression`:** Parsed `# buttress: ignore[Rule]` comment anchored by file path and line number.
- **`Baseline` & `BaselineComparisonResult`:** Serialized JSON state in `buttress.baseline.json` classifying findings across runs into `new_findings`, `retained_findings`, and `resolved_entries`.

## 5. Remediation Transaction Entities (`src/buttress/remediation/models.py`)

- **`FileEdit`:** Contiguous replacement specification (`file_path`, `start_line`, `start_col`, `end_line`, `end_col`, `replacement`, `original_text`).
- **`RemediationProposal`:** Candidate fix linking `finding_id` and `rule_id` with `fixability` (`automatic`, `requires_input`, `manual`, `blocked`), `safety` (`safe`, `potential_side_effects`, `potential_behavioral_change`, `requires_attention`), `RemediationDiff`, `source_hash_before`, and `blocked_reason`.
- **`VerificationResult`:** Post-apply re-check outcome (`status`, `passed`, `target_violations_resolved`, `target_violations_remaining`, `new_violations`, `message`).
- **`TransactionRecord`:** Durable entry in `.buttress/remediation_history.json` storing `tx_id`, `timestamp`, `scope`, `applied_proposals`, `modified_files`, `file_hashes_before`, `file_hashes_after`, `backup_path`, `rolled_back`, and `verification`.
