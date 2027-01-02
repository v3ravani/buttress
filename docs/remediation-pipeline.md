# Auto-Remediation Pipeline

This document traces the end-to-end auto-remediation pipeline in Buttress, from architectural violation detection and rule matching through conflict detection, LibCST code transformation, transactional application, and post-fix verification.

Related docs: [Transaction & Rollback Architecture](transaction-rollback.md), [Remediation Guide](remediation.md).

---

## 1. End-to-End Workflow

```mermaid
sequenceDiagram
    participant Caller as CLI / Web UI / SDK
    participant Svc as RemediationService
    participant Reg as RemediationRuleRegistry
    participant Rule as BaseRemediationRule
    participant Conf as ConflictDetector
    participant Tx as TransactionManager
    participant Xform as SourceCodeTransformer
    participant Ver as PostFixVerifier

    Caller->>Svc: create_plan(findings, project, filters)
    Svc->>Reg: find_candidates(finding, project)
    Reg-->>Svc: Candidate rules
    loop Each candidate rule
        Svc->>Rule: evaluate(finding, project)
        Rule-->>Svc: RemediationProposal (FileEdits + SHA-256)
    end
    Svc->>Conf: detect_conflicts(deduped_proposals)
    Conf-->>Svc: Conflict records
    Svc->>Conf: find_conflicting_proposals(deduped_proposals)
    Conf-->>Svc: Conflicting proposal IDs
    Svc-->>Caller: RemediationPlan (eligible vs blocked)
    Caller->>Svc: apply_plan(plan, project, selected_ids)
    Svc->>Tx: apply_plan(plan, selected_ids)
    Tx->>Xform: apply_edits(current_content, edits)
    Tx-->>Svc: TransactionRecord (backups + history)
    Svc->>Ver: verify(project, target_findings, modified_files)
    Ver-->>Svc: VerificationResult
    Svc->>Tx: _update_history_record(record with verification)
    Svc-->>Caller: (TransactionRecord, VerificationResult)
```

---

## 2. Stage 1 — Proposal Generation (`RemediationService.create_plan`)

1. **Filtering:** `RemediationService.create_plan()` (`src/buttress/remediation/service.py`) filters incoming `Finding` objects by `file_filter`, `contract_filter`, and `rule_filter`.
2. **Rule Matching (`RemediationRuleRegistry`):**
   `find_candidates()` (`src/buttress/remediation/rules/registry.py`) returns matching rules from the registry. The service evaluates those candidates to produce proposals. It registers these 6 built-in rules unless a registered rule already uses the same ID:
   - `remove_unused_forbidden_import`
   - `wrap_type_checking_guard`
   - `lazy_import_wrapper`
   - `replace_with_public_facade`
   - `module_policy_deprecation`
   - `remove_stale_ignore_comment`

   `RemediationRuleRegistry` can also discover plugin rules from the `buttress.remediations` entry-point group. Plugins share the registry and a plugin with a matching ID takes precedence over that built-in.
   When no candidate rule matches, `RemediationService.evaluate_finding()` emits a `MANUAL` guidance proposal (`manual_architectural_redesign`).
3. **Deduplication:** Removes duplicate proposals for the same `finding_id` and converges identical `AUTOMATIC` edit signatures (`(ConflictDetector.normalize_path(file), edits)`) produced when multiple contracts flag the same offending import, even across equivalent path spellings.

---

## 3. Stage 2 — Conflict Detection (`ConflictDetector`)

`ConflictDetector` (`src/buttress/remediation/conflicts.py`) inspects all `FileEdit` spans (`start_line`, `start_col`, `end_line`, `end_col`) grouped by lexically normalized file path:

- `normalize_path()` and `_group_proposals_by_file()` normalize separators (`\` -> `/`) and collapse `.` and `..` segments lexically without filesystem access (distinguishing Windows drive-rooted/UNC paths from POSIX relative paths containing colons, while preserving case), so equivalent path spellings (e.g., `a.py` and `sub/../a.py`) are deduplicated cleanly in `RemediationService.create_plan()` and grouped together in `detect_conflicts()` and `find_conflicting_proposals()`.
- `_edits_overlap()` evaluates half-open `[start, end)` ranges and zero-width insertions symmetrically (`_edits_overlap(a, b) == _edits_overlap(b, a)`): zero-width insertions collide at the same point or when `start <= pos < end` inside a non-empty edit, while remaining disjoint at the exclusive `end` boundary.
- Conflicting proposals are marked `FixabilityStatus.BLOCKED` with `blocked_reason` so `TransactionManager` never applies colliding AST edits in the same transaction or treats overlapping/equivalent-path edits as independent.

---

## 4. Stage 3 — CST/AST Code Transformation (`SourceCodeTransformer`)

`SourceCodeTransformer` and `SemanticImportTransformer` (`src/buttress/remediation/transformer.py`) generate and apply syntax-preserving edits:

- **LibCST Helpers:** `build_import_extraction_edit()`, `remove_import()`, `wrap_in_type_checking()`, `replace_module_target()`, `transform_import_semantically()`, and `remove_ignore_comment()`.
- **Safety Guards:**
  - Respects `from __future__ import ...` placement when inserting `if TYPE_CHECKING:` blocks.
  - Handles multi-alias `import a, b` splits, semicolon-separated statements, and multiline `def` indentation.
  - Converts UTF-8 byte offsets from LibCST/AST to character columns (`_byte_col_to_char_col()`) in both `SourceCodeTransformer.build_import_extraction_edit()` and `SemanticImportTransformer.find_attribute_chains()` / `transform()` before constructing `FileEdit` spans.
  - When a project root is available, `verify_replacement()` attempts to check whether the proposed replacement module and optional symbol exist; it does not validate the transformed source syntax.
- **Edit Ordering:** `SourceCodeTransformer.apply_edits()` sorts non-overlapping `FileEdit` spans in reverse source order (bottom-up) so earlier offsets remain valid.
- **Syntax Validation:** When edits are present, `apply_edits()` parses the transformed text with `ast.parse()` before it is returned to the transaction manager, which writes only after all target files have been transformed. `PostFixVerifier.verify()` parses modified files again after the writes.

---

## 5. Stage 4 — Transactional Application & Post-Fix Verification

1. `TransactionManager.apply_plan()` validates `source_hash_before` (raising `StaleFileError` on drift), writes mirrored `.bak` snapshots, applies edits atomically, and records history (see [Transaction & Rollback Architecture](transaction-rollback.md)).
2. `PostFixVerifier.verify()` (`src/buttress/remediation/verifier.py`):
   - **Syntax Check:** Parses every modified file after writing with `ast.parse()` (`VerificationStatus.PARSE_FAILURE` on syntax errors); transformed text is also parsed in memory by `SourceCodeTransformer.apply_edits()` before writes.
   - **Re-Analysis:** Runs `project.scan(force=True)` and `project.check()` (plus `project.audit_contracts()` when targeting stale suppressions).
   - **Outcome Classification:** Compares target and prior finding fingerprints to populate `target_violations_resolved`, `target_violations_remaining`, and `new_violations`, with outcomes `SUCCESS`, `PARTIAL`, `VIOLATION_REMAINS`, `REGRESSION_INTRODUCED`, `FAILED`, or `PARSE_FAILURE`. After verification returns, `RemediationService.apply_plan()` stores `record.verification` using `TransactionManager._update_history_record(record)`.

---

## 6. Known Limitations

- Proposals with overlapping spans in the same file are blocked rather than merged sequentially; apply one proposal first, rescan, and generate a fresh plan for the remaining finding.
- Files containing dynamic constructs (`exec`, `eval`, star-import re-exports) flagged by `SemanticImportTransformer.detect_dynamic_constructs()` fall back to manual remediation guidance to avoid unsafe behavioral changes.
