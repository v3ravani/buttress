"""Remediation rule to defer top-level imports into local function scopes to resolve circular cycles."""

from __future__ import annotations

import ast
import hashlib
from typing import Any, Optional

from buttress.domain.finding import Finding
from buttress.remediation.diff import DiffGenerator
from buttress.remediation.models import (
    FileEdit,
    FixabilityStatus,
    RemediationProposal,
    SafetyClassification,
)
from buttress.remediation.rules.base import BaseRemediationRule
from buttress.remediation.transformer import SourceCodeTransformer


class FunctionUsageFinder(ast.NodeVisitor):
    """Finds all top-level functions or methods where a symbol is referenced."""

    def __init__(self, target_symbol: str) -> None:
        self.target_symbol = target_symbol
        self.current_function: Optional[ast.FunctionDef | ast.AsyncFunctionDef] = None
        self.functions_using_symbol: set[ast.FunctionDef | ast.AsyncFunctionDef] = set()
        self.used_outside_functions = False

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        # Decorators, default arguments, and annotations execute at definition time (module import time)
        for dec in node.decorator_list:
            self.visit(dec)
        for default in node.args.defaults + [d for d in node.args.kw_defaults if d]:
            self.visit(default)
        if node.returns:
            self.visit(node.returns)
        args = node.args.posonlyargs + node.args.args + node.args.kwonlyargs
        if node.args.vararg is not None:
            args.append(node.args.vararg)
        if node.args.kwarg is not None:
            args.append(node.args.kwarg)

        for arg in args:
            if arg.annotation:
                self.visit(arg.annotation)

        prev = self.current_function
        self.current_function = node
        for stmt in node.body:
            self.visit(stmt)
        self.current_function = prev

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        for dec in node.decorator_list:
            self.visit(dec)
        for default in node.args.defaults + [d for d in node.args.kw_defaults if d]:
            self.visit(default)
        if node.returns:
            self.visit(node.returns)
        args = node.args.posonlyargs + node.args.args + node.args.kwonlyargs
        if node.args.vararg is not None:
            args.append(node.args.vararg)
        if node.args.kwarg is not None:
            args.append(node.args.kwarg)

        for arg in args:
            if arg.annotation:
                self.visit(arg.annotation)

        prev = self.current_function
        self.current_function = node
        for stmt in node.body:
            self.visit(stmt)
        self.current_function = prev

    def visit_Name(self, node: ast.Name) -> None:
        if node.id == self.target_symbol:
            if self.current_function:
                self.functions_using_symbol.add(self.current_function)
            else:
                self.used_outside_functions = True

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if isinstance(node.value, ast.Name) and node.value.id == self.target_symbol:
            if self.current_function:
                self.functions_using_symbol.add(self.current_function)
            else:
                self.used_outside_functions = True
        self.generic_visit(node)


class LazyImportWrapperRule(BaseRemediationRule):
    """Defers top-level import statements into function scopes to resolve circular dependencies."""

    rule_id = "lazy_import_wrapper"
    name = "Convert to Lazy Function Import"
    description = "Moves top-level import inside calling functions to break import-time circular dependency cycles."
    supported_contract_types = ("acyclic_siblings", "forbidden", "custom")
    supported_capabilities = ("forbidden_dependencies", "allowed_dependencies", "restricted_imports", "module_ownership")
    safety = SafetyClassification.POTENTIAL_SIDE_EFFECTS

    @staticmethod
    def _is_top_level_import(tree: ast.Module, import_node: ast.stmt) -> bool:
        """Return True only when import_node sits directly in module top-level body."""
        return import_node in tree.body

    def can_remediate(self, finding: Finding, context: Any = None) -> bool:
        full_path, source = self._get_file_and_source(finding, context)
        if not full_path or not source or not finding.location:
            return False

        try:
            tree = ast.parse(source)
        except SyntaxError:
            return False

        node, target_sym = SourceCodeTransformer.resolve_import_target(
            tree,
            finding.location.line,
            target_module=finding.target_module,
            message=finding.message,
        )
        if not node or not target_sym or not self._is_top_level_import(tree, node):
            return False

        finder = FunctionUsageFinder(target_sym)
        for n in tree.body:
            if isinstance(n, (ast.Import, ast.ImportFrom)):
                continue
            finder.visit(n)

        # Can automatically fix if used ONLY inside exactly one function and not at module level
        return not finder.used_outside_functions and len(finder.functions_using_symbol) == 1

    def evaluate(self, finding: Finding, context: Any = None) -> RemediationProposal:
        full_path, source = self._get_file_and_source(finding, context)
        if not full_path or not source or not finding.location:
            return RemediationProposal(
                proposal_id=f"prop_{finding.id}",
                finding_id=finding.id,
                rule_id=self.rule_id,
                rule_name=self.name,
                fixability=FixabilityStatus.BLOCKED,
                explanation="Source location for finding is missing or inaccessible.",
                blocked_reason="Source file not found on disk.",
            )

        try:
            tree = ast.parse(source)
        except SyntaxError as exc:
            return RemediationProposal(
                proposal_id=f"prop_{finding.id}",
                finding_id=finding.id,
                rule_id=self.rule_id,
                rule_name=self.name,
                fixability=FixabilityStatus.BLOCKED,
                explanation=f"Source file contains syntax errors: {exc.msg}",
                blocked_reason=f"Python syntax error on line {exc.lineno}",
            )

        if not SourceCodeTransformer.find_import_candidates_at_line(tree, finding.location.line):
            return RemediationProposal(
                proposal_id=f"prop_{finding.id}",
                finding_id=finding.id,
                rule_id=self.rule_id,
                rule_name=self.name,
                fixability=FixabilityStatus.BLOCKED,
                explanation=f"No import statement found at line {finding.location.line}.",
                blocked_reason="AST node missing at coordinates.",
            )

        node, target_sym = SourceCodeTransformer.resolve_import_target(
            tree,
            finding.location.line,
            target_module=finding.target_module,
            message=finding.message,
        )
        if not node or not target_sym:
            return RemediationProposal(
                proposal_id=f"prop_{finding.id}",
                finding_id=finding.id,
                rule_id=self.rule_id,
                rule_name=self.name,
                fixability=FixabilityStatus.MANUAL,
                explanation="Cannot safely determine imported symbol to defer.",
            )
        if not self._is_top_level_import(tree, node):
            return RemediationProposal(
                proposal_id=f"prop_{finding.id}",
                finding_id=finding.id,
                rule_id=self.rule_id,
                rule_name=self.name,
                fixability=FixabilityStatus.MANUAL,
                explanation="Import is already deferred inside a local scope; lazy wrapping cannot resolve this boundary.",
            )

        finder = FunctionUsageFinder(target_sym)
        for n in tree.body:
            if isinstance(n, (ast.Import, ast.ImportFrom)):
                continue
            finder.visit(n)

        if finder.used_outside_functions:
            return RemediationProposal(
                proposal_id=f"prop_{finding.id}",
                finding_id=finding.id,
                rule_id=self.rule_id,
                rule_name=self.name,
                fixability=FixabilityStatus.MANUAL,
                explanation=(
                    f"Symbol '{target_sym}' is referenced at module-level scope. "
                    "Cannot be lazily deferred into a function without causing NameError at import time."
                ),
            )

        if len(finder.functions_using_symbol) != 1:
            return RemediationProposal(
                proposal_id=f"prop_{finding.id}",
                finding_id=finding.id,
                rule_id=self.rule_id,
                rule_name=self.name,
                fixability=FixabilityStatus.MANUAL,
                explanation=(
                    f"Symbol '{target_sym}' is used across {len(finder.functions_using_symbol)} functions. "
                    "Deferring to individual functions requires manual architectural extraction."
                ),
            )

        target_func_node = next(iter(finder.functions_using_symbol))
        target_func_name = target_func_node.name

        # Build lazy transformation
        lines = source.replace("\r\n", "\n").split("\n")
        first_stmt = target_func_node.body[0] if target_func_node.body else None
        if first_stmt:
            first_stmt_line = lines[first_stmt.lineno - 1]
            before_first_stmt = first_stmt_line[: SourceCodeTransformer._byte_col_to_char_col(first_stmt_line, first_stmt.col_offset)]
            if first_stmt.lineno == target_func_node.lineno or bool(before_first_stmt.strip()):
                return RemediationProposal(
                    proposal_id=f"prop_{finding.id}",
                    finding_id=finding.id,
                    rule_id=self.rule_id,
                    rule_name=self.name,
                    fixability=FixabilityStatus.MANUAL,
                    explanation=f"Function '{target_func_name}' uses a single-line body; convert it to a multi-line block before wrapping imports lazily.",
                )
            # Detect actual indentation from the function body's first statement (handles 2-space, 4-space, tabs)
            inner_indent = before_first_stmt
        else:
            func_first_line = lines[target_func_node.lineno - 1]
            base_indent = len(func_first_line) - len(func_first_line.lstrip(" \t"))
            inner_indent = func_first_line[:base_indent] + "    "

        rel_path = finding.location.file_path
        edits: list[FileEdit] = []

        # Remove or split the top-level import cleanly via shared transformer helper
        primary_edit, extracted_stmt, _ = SourceCodeTransformer.build_import_extraction_edit(
            lines=lines,
            node=node,
            file_path=rel_path,
            symbol=target_sym,
            target_module=finding.target_module,
            message=finding.message,
        )
        edits.append(primary_edit)

        stmt_lines = extracted_stmt.splitlines() or [extracted_stmt]
        indented_stmt = "\n".join(f"{inner_indent}{ln}" if ln.strip() else "" for ln in stmt_lines) + "\n"

        # Insert as first executable statement in function body (after docstring if present, else right before body[0])
        is_docstring = bool(
            first_stmt
            and isinstance(first_stmt, ast.Expr)
            and isinstance(first_stmt.value, ast.Constant)
            and isinstance(first_stmt.value.value, str)
        )
        if first_stmt and is_docstring:
            doc_end = first_stmt.end_lineno or first_stmt.lineno

            if (
                len(target_func_node.body) > 1
                and target_func_node.body[1].lineno == doc_end
            ):
                return RemediationProposal(
                    proposal_id=f"prop_{finding.id}",
                    finding_id=finding.id,
                    rule_id=self.rule_id,
                    rule_name=self.name,
                    fixability=FixabilityStatus.MANUAL,
                    explanation=(
                        f"Function '{target_func_name}' has a docstring "
                        "sharing a line with another statement. "
                        "Separate them before wrapping imports lazily."
                    ),
                )
            edits.append(
                FileEdit(
                    file_path=rel_path,
                    start_line=doc_end,
                    start_col=len(lines[doc_end - 1]),
                    end_line=doc_end,
                    end_col=len(lines[doc_end - 1]),
                    replacement="\n" + indented_stmt.rstrip("\n"),
                    original_text="",
                )
            )
        elif first_stmt:
            edits.append(
                FileEdit(
                    file_path=rel_path,
                    start_line=first_stmt.lineno,
                    start_col=0,
                    end_line=first_stmt.lineno,
                    end_col=0,
                    replacement=indented_stmt,
                    original_text="",
                )
            )
        else:
            insert_line = target_func_node.lineno
            edits.append(
                FileEdit(
                    file_path=rel_path,
                    start_line=insert_line,
                    start_col=len(lines[insert_line - 1]),
                    end_line=insert_line,
                    end_col=len(lines[insert_line - 1]),
                    replacement="\n" + indented_stmt.rstrip("\n"),
                    original_text="",
                )
            )

        mod_content = SourceCodeTransformer.apply_edits(source, edits)
        diff = DiffGenerator.compute_diff(
            file_path=rel_path.as_posix(),
            original_content=source,
            modified_content=mod_content,
        )
        source_hash = hashlib.sha256(source.encode("utf-8")).hexdigest()

        return RemediationProposal(
            proposal_id=f"prop_{finding.id}_{self.rule_id}",
            finding_id=finding.id,
            rule_id=self.rule_id,
            rule_name=self.name,
            fixability=FixabilityStatus.AUTOMATIC,
            explanation=f"Moved top-level import '{target_sym}' lazily into '{target_func_name}()' to eliminate circular cycle.",
            safety=self.safety,
            potential_side_effects=("Import timing changes from module import to first function execution.",),
            file_path=rel_path.as_posix(),
            source_hash_before=source_hash,
            edits=tuple(edits),
            diff=diff,
        )
