# Automated Remediation Engine & Rollback Architecture

Buttress goes beyond passive architecture checks by generating concrete syntax tree (`libcst`) source patches, verifying conflict-free edits, checking post-fix compliance automatically, and preserving reversible snapshot backups on disk.

## 1. End-to-End Remediation Lifecycle

```
Active Findings ---> Rule Matching (RemediationRuleRegistry)
                          |
                          v
                   In-Memory CST Diffing (SourceCodeTransformer)
                          |
                          v
                   Conflict Detection (ConflictDetector)
                          |
                          v
                   Preview / Diff Plan (CLI or UI 3-Pane Workbench)
                          |
       [User Approves]    v
                   Pre-Edit SHA-256 Guard + Sandbox Path Validation
                          |
                          v
                   Mirrored Backup Snapshot (.buttress/backups/<tx_id>/)
                          |
                          v
                   Atomic File Replacement (atomic_write)
                          |
                          v
                   Post-Fix Verification (PostFixVerifier) + Ledger Log
```

## 2. Built-in Remediation Rules

`RemediationService` (`src/buttress/remediation/service.py`) registers six built-in rules by default:

| Rule ID | Class | Applicability & Exact Behavior |
| --- | --- | --- |
| `remove_unused_forbidden_import` | `RemoveUnusedForbiddenImportRule` | Matches violating imports where AST/CST symbol reference tracking confirms the imported alias/name is never referenced in runtime or annotation expressions cleanly removing dead imports. Annotated assignment attribute/subscript targets (`mod.attr: T = v`, `mod[i]: T = v`) count as runtime references, while plain name rebindings (`mod: T = v`) do not. Only imports placed directly in the module body are fixed automatically; conditional or nested imports are `MANUAL`. |
| `wrap_type_checking_guard` | `WrapTypeCheckingGuardRule` | Moves imports used only in type annotations or quoted types into a top-level `if TYPE_CHECKING:` block. If the only available blocks are nested inside other statements, Buttress creates a new top-level block. It adds `from typing import TYPE_CHECKING` if needed. Only imports placed directly in the module body are fixed automatically; conditional or nested imports are `MANUAL`. |
| `replace_with_public_facade` | `ReplaceWithPublicFacadeRule` | Rewrites imports targeting private internal submodules to import directly from the module's public facade when a public export mapping exists. |
| `module_policy_deprecation` | `ModulePolicyDeprecationRule` | Flags deprecated dependencies configured in `[[modules]]` / global `deprecated_dependencies` and suggests or applies migration replacements when structured guidance is supplied. |
| `lazy_import_wrapper` | `LazyImportWrapperRule` | Relocates module-level violating imports into local function scopes when symbol usage is confined cleanly to function bodies, breaking module-load import cycles. |
| `remove_stale_ignore_comment` | `RemoveStaleIgnoreCommentRule` | Removes obsolete `# buttress: ignore` inline comments whose underlying violation no longer fires cleanly keeping codebases free of dead exemptions. |

## 3. Proposal Classification & Conflict Resolution

Every generated `RemediationProposal` (`src/buttress/remediation/models.py`) carries two orthogonal classifications:

- **Fixability (`FixabilityStatus`):**
  - `automatic`: Safe, unambiguous LibCST edit ready for single-click or batch application.
  - `requires_input`: Multiple candidate replacements or configuration choices exist.
  - `manual`: Architectural refactoring requires human design (for example splitting tightly coupled runtime cycles across modules).
  - `blocked`: Edit cannot proceed (syntax error, outside workspace root, missing file, or overlapping `FileEdit` spans in `ConflictDetector`).
- **Safety (`SafetyClassification`):**
  - `safe`: Strictly semantics-preserving change (such as removing unused forbidden imports or stale ignores).
  - `potential_side_effects`: Changes module import timing or lazy evaluation semantics (such as `lazy_import_wrapper`).
  - `potential_behavioral_change`: Alters bound runtime behavior or exported references.
  - `requires_attention`: Broad or non-trivial change requiring manual verification before merge.

`ConflictDetector` (`src/buttress/remediation/conflicts.py`) checks overlapping `FileEdit` spans (`start_line` through `end_line`) per file before any edit batch runs so two rules never produce mangled syntax.

## 4. Transactional Execution & Safety Guarantees (`TransactionManager`)

`TransactionManager` (`src/buttress/remediation/transaction.py`) enforces strict transactional safety around every disk mutation:

1. **Project-Root Sandboxing:** `_resolve_safe_path` resolves target source paths strictly relative to `project_root` (raising `SecurityTraversalError` on escape attempts).
2. **Stale Preview Rejection:** Before editing any file, current SHA-256 content hashes are compared against `proposal.source_hash_before`. If an editor or git checkout changed the file after preview planning, execution aborts with `StaleFileError`.
3. **Mirrored Backups:** Original source files are saved to `.buttress/backups/<tx_id>/<relative_path>.bak` mirroring directory hierarchy so identical filenames in different packages (`a/views.py` and `b/views.py`) never overwrite one another.
4. **Atomic Writes:** Transformed file contents are written to temporary files and swapped into place using `atomic_write`.
5. **Post-Fix Verification (`PostFixVerifier`):** Re-parses modified files and re-evaluates contracts immediately, reporting `target_violations_resolved`, `target_violations_remaining`, and any unintended `new_violations`.
6. **File-Locked History Ledger & Fail-Safe Recovery:** Appends `TransactionRecord` atomically under `locked_file_transaction` into `.buttress/remediation_history.json`. Unreadable or corrupt history raises `RemediationTransactionError` without overwriting prior records; failed history persistence rolls back modified source files; and failed write recovery preserves `.buttress/backups/<tx_id>/` intact.

## 5. CLI & Web UI Workflows

### Terminal CLI (`buttress fix`)

For an unused import such as `import acme.shipping as ship`, the removal proposal names
`acme.shipping`. The rule still checks for references to the local name `ship` before proposing removal.

```bash
# Preview proposals across the entire repository (including stale inline ignores)
buttress fix
buttress fix --list --include-stale

# Narrow scope to one file, contract, or rule
buttress fix --scope file --file src/ecommerce/domain.py
buttress fix --rule remove_unused_forbidden_import

# Apply eligible automatic fixes with interactive review
buttress fix --apply

# Apply only SAFE eligible fixes without interactive approval
buttress fix --apply -y
buttress fix --all -y

# Inspect ledger and roll back a specific transaction
buttress fix --history
buttress fix --undo tx_1700000000_ab12cd34
```
The CLI safety gate applies to both `--apply` and `--all`.
Non-SAFE proposals require explicit interactive approval.
When `-y` or `--yes` is supplied, only eligible proposals
classified as `safe` are applied.

### Web UI Workbench (`buttress show` -> Auto-Remediation)

- **AST Fixes Tab:** Browse proposals sorted with auto-fixable patches first, filter by scope (`project`, `file`, `contract`), toggle **Include stale ignores**, inspect syntax-highlighted unified CST diffs, view added/removed line counts, and click **Apply Selected Fix** or **Apply All Safe**. For non-safe fixes, **Apply Selected Fix** displays a warning with the safety classification and highlights the confirmation button. Review the diff before proceeding.
- **Safety & Conflict Protections:** Identical-edit proposals from overlapping contracts are deduplicated before conflict detection, nested imports are skipped by `lazy_import_wrapper`, and `replace_with_public_facade` skips private symbols or forbidden target packages unless explicitly exported.
- **Boundary Sync Tab:** Compute and apply `[[modules]]` `depends_on` additions/removals directly into `buttress.toml`.
- **History & Undo Tab:** Inspect chronological `TransactionRecord` snapshots and trigger one-click verified rollback.

### Rollback Conflict Safeguards

During `rollback_transaction(tx_id)`:
- `record.backup_path` is sandbox-checked against `project_root` (`SecurityTraversalError` if tampered).
- Every modified file's current hash is compared against `record.file_hashes_after`. If the user modified the file manually after remediation, rollback refuses cleanly with `RollbackConflictError` rather than destroying newer code.
- If restoring multiple files encounters an unexpected IO error partway through, restored files are reverted back to their pre-rollback state automatically.

## 6. Authoring Custom Remediation Rules

Extend `CustomRemediationRule` (`src/buttress/remediation/rules/custom.py`) and register via `[project.entry-points."buttress.remediations"]` to automatically resolve organization-specific custom contract findings cleanly through the exact same diff, transaction, and undo pipeline.
