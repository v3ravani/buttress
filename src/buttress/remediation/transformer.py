"""AST and Token-aware surgical source code transformation engine.

Preserves exact formatting, indentation, docstrings, comments, line endings,
and encoding declarations. Never uses naive regular expression replacements.
"""

from __future__ import annotations

import ast
import importlib.util
import io
import re
import textwrap
import tokenize
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Sequence

from buttress.domain.exceptions import SourceAnalysisError
from buttress.remediation.conflicts import ConflictDetector
from buttress.remediation.models import FileEdit, FixabilityStatus, SafetyClassification
from buttress.remediation.rules.ast_utils import extract_imported_symbol


class SourceTransformationError(SourceAnalysisError):
    """Raised when an AST source transformation cannot be safely applied or results in invalid syntax."""

    def __init__(self, message: str, file_path: Optional[str] = None, line: Optional[int] = None) -> None:
        super().__init__(message=message, error_code="TRANSFORMATION_FAILED", resource=file_path)
        self.file_path = file_path
        self.line = line


@dataclass(frozen=True)
class ImportTransformationResult:
    """Outcome of a semantic import transformation with safety and binding analysis."""

    modified_source: str
    edits: list[FileEdit]
    safety: SafetyClassification
    fixability: FixabilityStatus
    bound_name_changed: bool
    references_rewritten: int
    explanation: str
    blocked_reason: Optional[str] = None
    warnings: list[str] = field(default_factory=list)


class _ScopeAwareChainFinder(ast.NodeVisitor):
    """Walk an AST tracking lexical bindings that shadow a target root name."""

    def __init__(
        self,
        target_module: str,
        ignored: set[int],
        lines: Sequence[str],
        watch_spans: Optional[set[tuple[int, int, int, int]]] = None,
    ) -> None:
        self.target_module = target_module
        self.parts = target_module.split(".")
        self.root_name = self.parts[0]
        self.ignored = ignored
        self.lines = lines
        self.watch_spans = watch_spans or set()
        self.watched_span_shadowed = False
        self.matches: list[tuple[int, int, int, int]] = []
        self.module_shadowed = False
        self.enclosing_nonclass_shadowed = False
        self.current_shadowed = False
        self.in_function_scope = False
        self.in_class_scope = False

    def _is_shadowing_import(self, stmt: ast.Import | ast.ImportFrom, alias: ast.alias) -> bool:
        bound = alias.asname or alias.name.split(".")[0]
        if bound != self.root_name:
            return False
        if getattr(stmt, "lineno", None) in self.ignored:
            return False
        if isinstance(stmt, ast.Import) and not alias.asname:
            if len(self.parts) > 1 and (
                alias.name == self.root_name or alias.name.startswith(self.root_name + ".")
            ):
                return False
            if len(self.parts) == 1 and alias.name == self.root_name:
                return False
        return True

    def _scan_function_scope(self, func: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple[bool, bool, bool]:
        """Return (is_global, is_nonlocal, binds_locally) for direct bindings inside func."""
        params = [
            *getattr(func.args, "posonlyargs", []),
            *func.args.args,
            *func.args.kwonlyargs,
        ]
        if func.args.vararg:
            params.append(func.args.vararg)
        if func.args.kwarg:
            params.append(func.args.kwarg)
        if any(p.arg == self.root_name for p in params):
            return False, False, True

        is_global = False
        is_nonlocal = False
        binds_locally = False

        # Track tuple items (node, in_comprehension) cleanly so walrus bindings inside
        # comprehensions still count in the enclosing function scope while gen targets do not.
        comp_stack: list[tuple[ast.AST, bool]] = [(stmt, False) for stmt in func.body]
        while comp_stack:
            curr, from_comp = comp_stack.pop()
            if isinstance(curr, ast.Global) and self.root_name in curr.names:
                is_global = True
            elif isinstance(curr, ast.Nonlocal) and self.root_name in curr.names:
                is_nonlocal = True
            elif isinstance(curr, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if not from_comp and curr.name == self.root_name:
                    binds_locally = True
                for dec in curr.decorator_list:
                    comp_stack.append((dec, from_comp))
                for d in [*curr.args.defaults, *(d for d in curr.args.kw_defaults if d is not None)]:
                    comp_stack.append((d, from_comp))
                if curr.returns is not None:
                    comp_stack.append((curr.returns, from_comp))
                continue
            elif isinstance(curr, ast.ClassDef):
                if not from_comp and curr.name == self.root_name:
                    binds_locally = True
                for child in [*curr.decorator_list, *curr.bases, *curr.keywords]:
                    comp_stack.append((child, from_comp))
                continue
            elif isinstance(curr, ast.Lambda):
                for d in [*curr.args.defaults, *(d for d in curr.args.kw_defaults if d is not None)]:
                    comp_stack.append((d, from_comp))
                continue
            elif isinstance(curr, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
                if curr.generators:
                    comp_stack.append((curr.generators[0].iter, from_comp))
                    for gen in curr.generators:
                        for c_if in gen.ifs:
                            comp_stack.append((c_if, True))
                        if gen is not curr.generators[0]:
                            comp_stack.append((gen.iter, True))
                for attr in ("elt", "key", "value"):
                    val = getattr(curr, attr, None)
                    if val is not None:
                        comp_stack.append((val, True))
                continue
            elif not from_comp:
                if (
                    isinstance(curr, ast.Name)
                    and curr.id == self.root_name
                    and isinstance(getattr(curr, "ctx", None), (ast.Store, ast.Del))
                ):
                    binds_locally = True
                elif isinstance(curr, ast.ExceptHandler) and curr.name == self.root_name:
                    binds_locally = True
                elif isinstance(curr, (ast.Import, ast.ImportFrom)):
                    if any(self._is_shadowing_import(curr, a) for a in curr.names):
                        binds_locally = True
                elif isinstance(curr, (ast.MatchAs, ast.MatchStar)) and curr.name == self.root_name:
                    binds_locally = True
                elif isinstance(curr, ast.MatchMapping) and curr.rest == self.root_name:
                    binds_locally = True
            else:
                if isinstance(curr, ast.NamedExpr) and curr.target.id == self.root_name:
                    binds_locally = True

            for child in ast.iter_child_nodes(curr):
                comp_stack.append((child, from_comp))

        return is_global, is_nonlocal, binds_locally

    def _target_binds_root(self, target: ast.AST) -> bool:
        for sub in ast.walk(target):
            if (
                isinstance(sub, ast.Name)
                and sub.id == self.root_name
                and isinstance(getattr(sub, "ctx", None), (ast.Store, ast.Del))
            ):
                return True
        return False

    def _check_watched_span(self, node: ast.AST, fallback_len: int) -> None:
        if not self.watch_spans or not self.current_shadowed or not hasattr(node, "lineno"):
            return
        span = SemanticImportTransformer._ast_span_to_char_coords(self.lines, node, fallback_len)
        if span in self.watch_spans:
            self.watched_span_shadowed = True

    def _mark_outer_shadow(self) -> None:
        self.current_shadowed = True
        if not self.in_function_scope and not self.in_class_scope:
            self.module_shadowed = True
            self.enclosing_nonclass_shadowed = True

    def visit_Module(self, node: ast.Module) -> None:
        for stmt in node.body:
            self.visit(stmt)

    def _visit_func(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        for dec in node.decorator_list:
            self.visit(dec)
        for default in node.args.defaults:
            self.visit(default)
        for kw_default in node.args.kw_defaults:
            if kw_default is not None:
                self.visit(kw_default)
        for arg in (
            *getattr(node.args, "posonlyargs", []),
            *node.args.args,
            *node.args.kwonlyargs,
        ):
            if arg.annotation is not None:
                self.visit(arg.annotation)
        if node.args.vararg and node.args.vararg.annotation is not None:
            self.visit(node.args.vararg.annotation)
        if node.args.kwarg and node.args.kwarg.annotation is not None:
            self.visit(node.args.kwarg.annotation)
        if node.returns is not None:
            self.visit(node.returns)

        is_global, is_nonlocal, binds_locally = self._scan_function_scope(node)
        if is_global:
            body_shadowed = self.module_shadowed
        elif is_nonlocal:
            body_shadowed = self.enclosing_nonclass_shadowed
        elif binds_locally:
            body_shadowed = True
        else:
            body_shadowed = self.enclosing_nonclass_shadowed

        prev_cur = self.current_shadowed
        prev_enc = self.enclosing_nonclass_shadowed
        prev_in_fn = self.in_function_scope
        self.current_shadowed = body_shadowed
        self.enclosing_nonclass_shadowed = body_shadowed
        self.in_function_scope = True
        try:
            for stmt in node.body:
                self.visit(stmt)
        finally:
            self.current_shadowed = prev_cur
            self.enclosing_nonclass_shadowed = prev_enc
            self.in_function_scope = prev_in_fn

        if not self.in_function_scope and node.name == self.root_name:
            self._mark_outer_shadow()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_func(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_func(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        for child in [*node.decorator_list, *node.bases, *node.keywords]:
            self.visit(child)

        # Class body scopes do not leak to methods defined inside the class.
        prev_cur = self.current_shadowed
        prev_enc = self.enclosing_nonclass_shadowed
        prev_in_fn = self.in_function_scope
        prev_in_cls = self.in_class_scope
        self.current_shadowed = prev_enc
        self.in_function_scope = False
        self.in_class_scope = True
        try:
            for stmt in node.body:
                self.visit(stmt)
        finally:
            self.current_shadowed = prev_cur
            self.enclosing_nonclass_shadowed = prev_enc
            self.in_function_scope = prev_in_fn
            self.in_class_scope = prev_in_cls

        if not self.in_function_scope and node.name == self.root_name:
            self._mark_outer_shadow()

    def visit_Lambda(self, node: ast.Lambda) -> None:
        for default in node.args.defaults:
            self.visit(default)
        for kw_default in node.args.kw_defaults:
            if kw_default is not None:
                self.visit(kw_default)

        params = [
            *getattr(node.args, "posonlyargs", []),
            *node.args.args,
            *node.args.kwonlyargs,
        ]
        if node.args.vararg:
            params.append(node.args.vararg)
        if node.args.kwarg:
            params.append(node.args.kwarg)
        param_shadowed = any(p.arg == self.root_name for p in params)

        prev_cur = self.current_shadowed
        prev_enc = self.enclosing_nonclass_shadowed
        if param_shadowed:
            self.current_shadowed = True
            self.enclosing_nonclass_shadowed = True
        try:
            self.visit(node.body)
        finally:
            self.current_shadowed = prev_cur
            self.enclosing_nonclass_shadowed = prev_enc

    def _visit_comprehension(
        self,
        generators: list[ast.comprehension],
        *exprs: Optional[ast.AST],
    ) -> None:
        prev_cur = self.current_shadowed
        prev_enc = self.enclosing_nonclass_shadowed
        comp_shadowed = prev_cur
        try:
            for idx, gen in enumerate(generators):
                self.current_shadowed = prev_cur if idx == 0 else comp_shadowed
                self.visit(gen.iter)
                if self._target_binds_root(gen.target):
                    comp_shadowed = True
                self.current_shadowed = comp_shadowed
                self.enclosing_nonclass_shadowed = comp_shadowed
                for cond in gen.ifs:
                    self.visit(cond)
            self.current_shadowed = comp_shadowed
            self.enclosing_nonclass_shadowed = comp_shadowed
            for expr in exprs:
                if expr is not None:
                    self.visit(expr)
        finally:
            self.current_shadowed = prev_cur
            self.enclosing_nonclass_shadowed = prev_enc

    def visit_ListComp(self, node: ast.ListComp) -> None:
        self._visit_comprehension(node.generators, node.elt)

    def visit_SetComp(self, node: ast.SetComp) -> None:
        self._visit_comprehension(node.generators, node.elt)

    def visit_GeneratorExp(self, node: ast.GeneratorExp) -> None:
        self._visit_comprehension(node.generators, node.elt)

    def visit_DictComp(self, node: ast.DictComp) -> None:
        self._visit_comprehension(node.generators, node.key, node.value)

    def visit_Assign(self, node: ast.Assign) -> None:
        self.visit(node.value)
        for t in node.targets:
            self.visit(t)
        if not self.in_function_scope and any(self._target_binds_root(t) for t in node.targets):
            self._mark_outer_shadow()

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self.visit(node.annotation)
        if node.value is not None:
            self.visit(node.value)
        self.visit(node.target)
        if not self.in_function_scope and node.value is not None and self._target_binds_root(node.target):
            self._mark_outer_shadow()

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        self.visit(node.value)
        self.visit(node.target)
        if not self.in_function_scope and self._target_binds_root(node.target):
            self._mark_outer_shadow()

    def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
        self.visit(node.value)
        if not self.in_function_scope and node.target.id == self.root_name:
            self._mark_outer_shadow()

    def _visit_for(self, node: ast.For | ast.AsyncFor) -> None:
        self.visit(node.iter)
        if not self.in_function_scope and self._target_binds_root(node.target):
            self._mark_outer_shadow()
        for stmt in [*node.body, *node.orelse]:
            self.visit(stmt)

    def visit_For(self, node: ast.For) -> None:
        self._visit_for(node)

    def visit_AsyncFor(self, node: ast.AsyncFor) -> None:
        self._visit_for(node)

    def _visit_with(self, node: ast.With | ast.AsyncWith) -> None:
        for item in node.items:
            self.visit(item.context_expr)
            if not self.in_function_scope and item.optional_vars is not None and self._target_binds_root(item.optional_vars):
                self._mark_outer_shadow()
        for stmt in node.body:
            self.visit(stmt)

    def visit_With(self, node: ast.With) -> None:
        self._visit_with(node)

    def visit_AsyncWith(self, node: ast.AsyncWith) -> None:
        self._visit_with(node)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.type is not None:
            self.visit(node.type)
        if not self.in_function_scope and node.name == self.root_name:
            self._mark_outer_shadow()
        for stmt in node.body:
            self.visit(stmt)

    def visit_Import(self, node: ast.Import) -> None:
        if not self.in_function_scope and any(self._is_shadowing_import(node, a) for a in node.names):
            self._mark_outer_shadow()

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if not self.in_function_scope and any(self._is_shadowing_import(node, a) for a in node.names):
            self._mark_outer_shadow()

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if self.watch_spans and self.current_shadowed and hasattr(node, "lineno"):
            self._check_watched_span(node, len(self.target_module))
        if len(self.parts) > 1 and getattr(node, "lineno", None) not in self.ignored:
            curr: ast.AST = node
            node_parts: list[str] = []
            while isinstance(curr, ast.Attribute):
                node_parts.append(curr.attr)
                curr = curr.value
            if isinstance(curr, ast.Name):
                node_parts.append(curr.id)
                if list(reversed(node_parts)) == self.parts:
                    if not self.current_shadowed:
                        self.matches.append(
                            SemanticImportTransformer._ast_span_to_char_coords(
                                self.lines, node, len(self.target_module)
                            )
                        )
                    return
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> None:
        if self.watch_spans and self.current_shadowed and hasattr(node, "lineno"):
            self._check_watched_span(node, len(node.id))
        if (
            len(self.parts) == 1
            and node.id == self.target_module
            and getattr(node, "lineno", None) not in self.ignored
            and not isinstance(getattr(node, "ctx", None), ast.Store)
            and not self.current_shadowed
        ):
            self.matches.append(
                SemanticImportTransformer._ast_span_to_char_coords(
                    self.lines, node, len(self.target_module)
                )
            )


class SemanticImportTransformer:
    """Semantically-sound, AST-driven import transformation and safety verification engine."""

    @staticmethod
    def _ast_span_to_char_coords(
        lines: Sequence[str],
        node: ast.AST,
        fallback_len: int,
    ) -> tuple[int, int, int, int]:
        """Convert an AST node's UTF-8 byte column span into 1-indexed lines and 0-indexed char columns."""
        start_line = getattr(node, "lineno", 1)
        end_line = getattr(node, "end_lineno", start_line)
        if start_line < 1 or start_line > len(lines) or end_line < 1 or end_line > len(lines):
            raise SourceTransformationError(
                f"AST node line span {start_line}-{end_line} is out of bounds for source with {len(lines)} lines.",
                line=start_line,
            )
        start_col_byte = getattr(node, "col_offset", 0)
        start_col = SourceCodeTransformer._byte_col_to_char_col(lines[start_line - 1], start_col_byte)
        end_col_byte = getattr(node, "end_col_offset", None)
        end_col = (
            SourceCodeTransformer._byte_col_to_char_col(lines[end_line - 1], end_col_byte)
            if isinstance(end_col_byte, int)
            else start_col + fallback_len
        )
        return (start_line, start_col, end_line, end_col)

    @staticmethod
    def find_attribute_chains(
        tree: ast.AST,
        target_module: str,
        ignore_lines: Optional[set[int]] = None,
        *,
        source: Optional[str] = None,
        source_lines: Optional[Sequence[str]] = None,
    ) -> list[tuple[int, int, int, int]]:
        """Locate all unshadowed AST references to target_module (e.g. 'app.legacy.crypto').

        Requires ``source`` or ``source_lines`` to convert AST UTF-8 byte offsets
        into Python string character column indices.
        Returns list of (start_line, start_col, end_line, end_col).
        """
        if source_lines is not None:
            lines: Sequence[str] = source_lines
        elif source is not None:
            lines = source.replace("\r\n", "\n").split("\n")
        else:
            raise ValueError(
                "SemanticImportTransformer.find_attribute_chains() requires 'source' or "
                "'source_lines' to convert AST UTF-8 byte offsets to character columns."
            )

        finder = _ScopeAwareChainFinder(target_module, ignore_lines or set(), lines)
        finder.visit(tree)
        return finder.matches

    @staticmethod
    def _other_import_binds_name(
        tree: ast.AST,
        target_node: ast.Import | ast.ImportFrom,
        remaining_aliases: Sequence[ast.alias],
        name: str,
    ) -> bool:
        """Return True if remaining aliases on target_node or another module import bind `name`."""
        for alias in remaining_aliases:
            if (alias.asname or alias.name.split(".")[0]) == name:
                return True
        for stmt in getattr(tree, "body", []):
            if stmt is target_node:
                continue
            if isinstance(stmt, (ast.Import, ast.ImportFrom)):
                for alias in stmt.names:
                    if (alias.asname or alias.name.split(".")[0]) == name:
                        return True
        return False

    @staticmethod
    def _all_spans_covered(
        inner_spans: Sequence[tuple[int, int, int, int]],
        outer_spans: Sequence[tuple[int, int, int, int]],
    ) -> bool:
        """Return True if every inner span starts/ends within at least one outer span."""
        for il_s, ic_s, il_e, ic_e in inner_spans:
            if not any(
                (il_s, ic_s) >= (ol_s, oc_s) and (il_e, ic_e) <= (ol_e, oc_e)
                for ol_s, oc_s, ol_e, oc_e in outer_spans
            ):
                return False
        return True

    @staticmethod
    def detect_dynamic_constructs(tree: ast.AST) -> tuple[bool, bool, list[str]]:
        """Detect wildcard imports, getattr, globals(), locals(), or dynamic reflection."""
        has_wildcard = False
        has_dynamic = False
        warnings: list[str] = []

        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                if any(alias.name == "*" for alias in node.names):
                    has_wildcard = True
                    warnings.append("Module contains wildcard imports ('*'), making symbol resolution ambiguous.")
            elif isinstance(node, ast.Call):
                func_name = ""
                if isinstance(node.func, ast.Name):
                    func_name = node.func.id
                elif isinstance(node.func, ast.Attribute):
                    func_name = node.func.attr
                if func_name in ("getattr", "setattr", "eval", "exec", "globals", "locals", "__import__", "import_module"):
                    has_dynamic = True
                    warnings.append(f"Module contains dynamic reflection construct: '{func_name}'.")

        return has_wildcard, has_dynamic, warnings

    @staticmethod
    def verify_replacement(
        project_root: Optional[Path],
        new_module: str,
        symbol: Optional[str] = None,
        relative_to: Optional[Path] = None,
        strict_exists: bool = False,
    ) -> tuple[bool, Optional[str]]:
        """Statically verify whether the replacement module and symbol exist."""
        if not project_root:
            return True, None

        norm_root = Path(project_root).resolve()

        # 1. Relative import resolution
        found_path: Optional[Path] = None
        if new_module.startswith("."):
            if not relative_to:
                return True, None
            dots = len(new_module) - len(new_module.lstrip("."))
            sub_mod = new_module.lstrip(".")
            base_dir = Path(relative_to)
            for _ in range(dots - 1):
                base_dir = base_dir.parent
            file_cand = base_dir / (sub_mod.replace(".", "/") + ".py")
            init_cand = base_dir / sub_mod.replace(".", "/") / "__init__.py"
            found_path = file_cand if file_cand.is_file() else (init_cand if init_cand.is_file() else None)
        else:
            # 2. Absolute import resolution in project
            mod_path = new_module.replace(".", "/")
            candidates = [
                norm_root / (mod_path + ".py"),
                norm_root / mod_path / "__init__.py",
                norm_root / "src" / (mod_path + ".py"),
                norm_root / "src" / mod_path / "__init__.py",
            ]
            found_path = next((c for c in candidates if c.is_file()), None)

        if found_path:
            # Module exists on disk. If symbol requested, inspect its AST
            if symbol:
                try:
                    target_tree = ast.parse(found_path.read_text(encoding="utf-8"))
                    defined_symbols: set[str] = set()
                    for b_node in target_tree.body:
                        if isinstance(b_node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                            defined_symbols.add(b_node.name)
                        elif isinstance(b_node, (ast.Assign, ast.AnnAssign)):
                            # An annotation without a value does not create the name.
                            if b_node.value is None:
                                continue
                            targets = b_node.targets if isinstance(b_node, ast.Assign) else [b_node.target]
                            for t in targets:
                                if isinstance(t, ast.Name):
                                    defined_symbols.add(t.id)
                                    if t.id == "__all__" and isinstance(b_node.value, (ast.List, ast.Tuple)):
                                        for elt in b_node.value.elts:
                                            if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                                                defined_symbols.add(elt.value)
                        elif isinstance(b_node, (ast.Import, ast.ImportFrom)):
                            for a in b_node.names:
                                defined_symbols.add(a.asname or a.name)

                    if symbol not in defined_symbols:
                        return False, f"Symbol '{symbol}' not found in replacement module '{new_module}' at {found_path.as_posix()}."
                except Exception:
                    pass
            return True, None

        # 3. Standard library or environment installed package check
        try:
            first_pkg = new_module.lstrip(".").split(".")[0]
            if first_pkg:
                spec = importlib.util.find_spec(first_pkg)
                if spec is not None:
                    return True, None
        except Exception:
            pass

        if strict_exists:
            return False, f"Replacement module '{new_module}' does not exist on disk or in the Python runtime."
        return True, None

    @classmethod
    def transform(
        cls,
        file_path: Path | str,
        source: str,
        target_line: Optional[int],
        old_module: str,
        new_module: str,
        symbol: Optional[str] = None,
        new_symbol: Optional[str] = None,
        project_root: Optional[Path] = None,
        rewrite_references: bool = True,
        strict_match: bool = True,
        strict_verify: bool = False,
        comment: Optional[str] = None,
    ) -> ImportTransformationResult:
        """Execute semantically-sound AST import replacement and reference rewriting."""
        if target_line is None or target_line < 1:
            return ImportTransformationResult(
                modified_source=source,
                edits=[],
                safety=SafetyClassification.REQUIRES_ATTENTION,
                fixability=FixabilityStatus.BLOCKED,
                bound_name_changed=False,
                references_rewritten=0,
                explanation="Finding location line is missing or invalid.",
                blocked_reason="Missing line number.",
            )

        try:
            tree = ast.parse(source)
        except SyntaxError as exc:
            return ImportTransformationResult(
                modified_source=source,
                edits=[],
                safety=SafetyClassification.REQUIRES_ATTENTION,
                fixability=FixabilityStatus.BLOCKED,
                bound_name_changed=False,
                references_rewritten=0,
                explanation=f"Source file contains syntax errors: {exc.msg}",
                blocked_reason=f"SyntaxError at line {exc.lineno}",
            )

        node = SourceCodeTransformer.find_import_node_at_line(tree, target_line)
        if not node:
            return ImportTransformationResult(
                modified_source=source,
                edits=[],
                safety=SafetyClassification.REQUIRES_ATTENTION,
                fixability=FixabilityStatus.BLOCKED,
                bound_name_changed=False,
                references_rewritten=0,
                explanation=f"No import statement found at line {target_line}.",
                blocked_reason=f"Line {target_line} is not an import statement.",
            )

        lines = source.replace("\r\n", "\n").split("\n")
        start_line = node.lineno
        end_line = getattr(node, "end_lineno", node.lineno)

        if start_line > len(lines) or end_line > len(lines):
            return ImportTransformationResult(
                modified_source=source,
                edits=[],
                safety=SafetyClassification.REQUIRES_ATTENTION,
                fixability=FixabilityStatus.BLOCKED,
                bound_name_changed=False,
                references_rewritten=0,
                explanation="Target line index outside file range.",
                blocked_reason="Line number out of bounds.",
            )

        # Only a module or a dotted descendant can match, never an interior segment.
        matching_alias: Optional[ast.alias] = None
        parent_import = False
        if isinstance(node, ast.Import):
            matching_alias = next((
                a for a in node.names
                if a.name == old_module or a.name.startswith(old_module + ".")
            ), None)
            is_matching = matching_alias is not None
            matched_module = matching_alias.name if matching_alias else ""
        else:
            node_mod = "." * node.level + (node.module or "")
            matched_module = node_mod
            if node_mod == old_module or node_mod.startswith(old_module + "."):
                if symbol:
                    matching_alias = next((
                        a for a in node.names if symbol in (a.name, a.asname)
                    ), None)
                elif len(node.names) == 1:
                    matching_alias = node.names[0]
                is_matching = not symbol or matching_alias is not None
            else:
                # In "from app import legacy", the full module is app.legacy.
                prefix = node_mod + ("." if node.module else "")
                matching_alias = next((
                    a for a in node.names if prefix + a.name == old_module
                ), None)
                is_matching = matching_alias is not None and (
                    not symbol or symbol in (matching_alias.name, matching_alias.asname)
                )
                matched_module = old_module
                parent_import = not new_symbol

        if not is_matching:
            if strict_match:
                return ImportTransformationResult(
                    modified_source=source,
                    edits=[],
                    safety=SafetyClassification.REQUIRES_ATTENTION,
                    fixability=FixabilityStatus.BLOCKED,
                    bound_name_changed=False,
                    references_rewritten=0,
                    explanation=f"Import statement at line {target_line} does not match target module '{old_module}'.",
                    blocked_reason=f"Mismatched import at line {target_line}.",
                )
            else:
                return ImportTransformationResult(
                    modified_source=source,
                    edits=[],
                    safety=SafetyClassification.SAFE,
                    fixability=FixabilityStatus.MANUAL,
                    bound_name_changed=False,
                    references_rewritten=0,
                    explanation="No matching target module on specified line.",
                )

        has_wildcard, has_dynamic, dyn_warnings = cls.detect_dynamic_constructs(tree)

        eff_new_module = new_module + matched_module[len(old_module):]

        # Static target verification
        valid_target, verify_err = cls.verify_replacement(
            project_root=project_root,
            new_module=eff_new_module,
            symbol=None if parent_import else new_symbol or symbol,
            relative_to=Path(file_path).parent if project_root and file_path else None,
            strict_exists=strict_verify,
        )
        if not valid_target:
            return ImportTransformationResult(
                modified_source=source,
                edits=[],
                safety=SafetyClassification.REQUIRES_ATTENTION,
                fixability=FixabilityStatus.BLOCKED,
                bound_name_changed=False,
                references_rewritten=0,
                explanation=f"Cannot safely remediate: {verify_err}",
                blocked_reason=verify_err,
            )

        start_line, start_col, end_line, end_col = cls._ast_span_to_char_coords(
            lines, node, len(lines[end_line - 1])
        )
        first_line = lines[start_line - 1]
        last_line = lines[end_line - 1]
        prefix = first_line[:start_col]
        suffix = last_line[end_col:]
        indent_match = re.match(r"[ \t]*", first_line)
        indent = indent_match.group(0) if indent_match else ""
        shared_line = bool(prefix.strip()) or bool(re.match(r"\s*;", suffix))

        bound_name_changed = False
        references_rewritten = 0
        ref_edits: list[FileEdit] = []

        path_changed = False
        remaining = [a for a in node.names if a != matching_alias] if matching_alias else []
        retained = ""
        if remaining:
            parts = ", ".join(f"{a.name} as {a.asname}" if a.asname else a.name for a in remaining)
            original_prefix = f"from {node_mod} " if isinstance(node, ast.ImportFrom) else ""
            retained = f"{original_prefix}import {parts}"

        if isinstance(node, ast.ImportFrom):
            if parent_import and matching_alias:
                local_name = matching_alias.asname or matching_alias.name
                if eff_new_module.startswith("."):
                    parent, _, leaf = eff_new_module.rpartition(".")
                    if not parent.strip("."):
                        parent += "."
                    redirected = f"from {parent} import {leaf} as {local_name}"
                else:
                    redirected = f"import {eff_new_module} as {local_name}"
            else:
                selected = [matching_alias] if matching_alias else node.names
                ignored_stmt_lines = set(range(start_line, end_line + 1))
                sym_parts = []
                for a in selected:
                    name = new_symbol if new_symbol and a == matching_alias else a.name
                    if not a.asname and name != a.name:
                        if not cls._other_import_binds_name(
                            tree, node, remaining, a.name
                        ):
                            root_spans = cls.find_attribute_chains(
                                tree,
                                a.name,
                                ignore_lines=ignored_stmt_lines,
                                source_lines=lines,
                            )
                            if root_spans:
                                return ImportTransformationResult(
                                    modified_source=source,
                                    edits=[],
                                    safety=SafetyClassification.REQUIRES_ATTENTION,
                                    fixability=FixabilityStatus.BLOCKED,
                                    bound_name_changed=False,
                                    references_rewritten=0,
                                    explanation=(
                                        f"Cannot safely rename '{a.name}' to '{name}' because "
                                        f"unrewritten references to '{a.name}' would raise NameError."
                                    ),
                                    blocked_reason=(
                                        f"Dangling references to '{a.name}' after binding change."
                                    ),
                                )
                        bound_name_changed = True
                    sym_parts.append(f"{name} as {a.asname}" if a.asname else name)
                redirected = f"from {eff_new_module} import {', '.join(sym_parts)}"
        else:
            assert matching_alias is not None
            alias = matching_alias
            # An unaliased dotted import binds the root, even when the leaf is redirected.
            prior_binding = alias.asname or alias.name.split(".")[0]
            target_sym = new_symbol or symbol
            if symbol:
                replacement_ref = alias.asname or alias.name.split(".")[-1]
                redirected = f"from {eff_new_module} import {target_sym} as {replacement_ref}"
            else:
                replacement_ref = alias.asname or eff_new_module
                redirected = f"import {eff_new_module}"
                if alias.asname:
                    redirected += f" as {alias.asname}"
            bound_name_changed = prior_binding != replacement_ref.split(".")[0]
            path_changed = not alias.asname and alias.name != replacement_ref
            ignored_stmt_lines = set(range(start_line, end_line + 1))

            # If converting `import ...` to `from ... import sym as ref`, downstream `.sym`
            # attribute accesses on the imported reference would become `ref.sym` (wrong semantics).
            if symbol and target_sym:
                current_ref = alias.asname or alias.name
                attr_sym_spans = cls.find_attribute_chains(
                    tree,
                    f"{current_ref}.{target_sym}",
                    ignore_lines=ignored_stmt_lines,
                    source_lines=lines,
                )
                if attr_sym_spans:
                    return ImportTransformationResult(
                        modified_source=source,
                        edits=[],
                        safety=SafetyClassification.REQUIRES_ATTENTION,
                        fixability=FixabilityStatus.BLOCKED,
                        bound_name_changed=False,
                        references_rewritten=0,
                        explanation=(
                            f"Cannot automatically rewrite 'import {alias.name}' to symbol "
                            f"'{target_sym}' because downstream code accesses '.{target_sym}' "
                            f"on '{current_ref}'."
                        ),
                        blocked_reason=f"Attribute access '.{target_sym}' incompatible with direct symbol import.",
                    )

            ref_spans: list[tuple[int, int, int, int]] = []
            if path_changed and rewrite_references:
                ref_spans = cls.find_attribute_chains(
                    tree,
                    alias.name,
                    ignore_lines=ignored_stmt_lines,
                    source_lines=lines,
                )
                # Block if rewriting to replacement_ref would be captured by a shadowed local name.
                new_root = replacement_ref.split(".")[0]
                if new_root != prior_binding and ref_spans:
                    shadow_probe = _ScopeAwareChainFinder(
                        new_root,
                        ignored_stmt_lines,
                        lines,
                        watch_spans=set(ref_spans),
                    )
                    shadow_probe.visit(tree)
                    if shadow_probe.watched_span_shadowed:
                        return ImportTransformationResult(
                            modified_source=source,
                            edits=[],
                            safety=SafetyClassification.REQUIRES_ATTENTION,
                            fixability=FixabilityStatus.BLOCKED,
                            bound_name_changed=False,
                            references_rewritten=0,
                            explanation=(
                                f"Cannot safely rewrite '{alias.name}' to '{replacement_ref}' "
                                f"because '{new_root}' is shadowed in a referencing scope."
                            ),
                            blocked_reason=f"Target binding '{new_root}' shadowed at reference site.",
                        )

            # Verify removing prior_binding does not leave dangling unrewritten NameError references.
            if bound_name_changed and not cls._other_import_binds_name(
                tree, node, remaining, prior_binding
            ):
                root_spans = cls.find_attribute_chains(
                    tree,
                    prior_binding,
                    ignore_lines=ignored_stmt_lines,
                    source_lines=lines,
                )
                if root_spans and not cls._all_spans_covered(root_spans, ref_spans):
                    return ImportTransformationResult(
                        modified_source=source,
                        edits=[],
                        safety=SafetyClassification.REQUIRES_ATTENTION,
                        fixability=FixabilityStatus.BLOCKED,
                        bound_name_changed=False,
                        references_rewritten=0,
                        explanation=(
                            f"Cannot safely replace 'import {alias.name}' because unrewritten "
                            f"references to '{prior_binding}' would raise NameError."
                        ),
                        blocked_reason=f"Dangling references to '{prior_binding}' after binding change.",
                    )

            for r_line_s, r_col_s, r_line_e, r_col_e in ref_spans:
                orig_ref = (
                    lines[r_line_s - 1][r_col_s:r_col_e]
                    if r_line_s == r_line_e
                    else "\n".join(
                        [
                            lines[r_line_s - 1][r_col_s:],
                            *lines[r_line_s : r_line_e - 1],
                            lines[r_line_e - 1][:r_col_e],
                        ]
                    )
                )
                ref_edits.append(
                    FileEdit(
                        file_path=Path(file_path),
                        start_line=r_line_s,
                        start_col=r_col_s,
                        end_line=r_line_e,
                        end_col=r_col_e,
                        replacement=replacement_ref,
                        original_text=orig_ref,
                    )
                )
            references_rewritten = len(ref_edits)

        # Safety classification
        if has_wildcard or has_dynamic:
            safety = SafetyClassification.REQUIRES_ATTENTION
        elif bound_name_changed or path_changed:
            safety = SafetyClassification.POTENTIAL_BEHAVIORAL_CHANGE
        else:
            safety = SafetyClassification.SAFE

        if comment and shared_line:
            return ImportTransformationResult(
                modified_source=source,
                edits=[],
                safety=SafetyClassification.REQUIRES_ATTENTION,
                fixability=FixabilityStatus.BLOCKED,
                bound_name_changed=False,
                references_rewritten=0,
                explanation="Cannot safely insert a comment before an import sharing a line with other statements.",
                blocked_reason="Multi-statement line with comment insertion requires manual remediation.",
            )

        generated = [stmt for stmt in (retained, redirected) if stmt]
        if shared_line:
            replacement = "; ".join(generated)
        else:
            replacement = ("\n" + indent).join(generated)
        if comment:
            replacement = f"{comment}\n{indent}{replacement}"

        orig_stmt = (
            first_line[start_col:end_col]
            if start_line == end_line
            else "\n".join(
                [first_line[start_col:], *lines[start_line:end_line - 1], last_line[:end_col]]
            )
        )
        import_edit = FileEdit(
            file_path=Path(file_path),
            start_line=start_line,
            start_col=start_col,
            end_line=end_line,
            end_col=end_col,
            replacement=replacement,
            original_text=orig_stmt,
        )

        all_edits = [import_edit] + ref_edits

        try:
            modified_source = SourceCodeTransformer.apply_edits(source, all_edits)
        except Exception as exc:
            return ImportTransformationResult(
                modified_source=source,
                edits=[],
                safety=SafetyClassification.REQUIRES_ATTENTION,
                fixability=FixabilityStatus.BLOCKED,
                bound_name_changed=bound_name_changed,
                references_rewritten=references_rewritten,
                explanation=f"Transformation failed during edit application: {exc}",
                blocked_reason=str(exc),
            )

        explanation = f"Rewrote import of '{old_module}' to '{new_module}'."
        if references_rewritten > 0:
            explanation += f" Updated {references_rewritten} downstream reference(s)."
        elif bound_name_changed or path_changed:
            explanation += " (0 downstream references found; potential module import side-effects)."

        return ImportTransformationResult(
            modified_source=modified_source,
            edits=all_edits,
            safety=safety,
            fixability=FixabilityStatus.AUTOMATIC,
            bound_name_changed=bound_name_changed,
            references_rewritten=references_rewritten,
            explanation=explanation,
            warnings=dyn_warnings,
        )


class SourceCodeTransformer:
    """Surgically edits Python source code using AST node coordinates."""

    @staticmethod
    def detect_line_ending(content: str) -> str:
        """Detect whether source uses Windows CRLF or POSIX LF line endings."""
        return "\r\n" if "\r\n" in content else "\n"

    @staticmethod
    def apply_edits(source: str, edits: Sequence[FileEdit]) -> str:
        """Apply a sequence of non-conflicting FileEdits in reverse order to preserve offsets."""
        if not edits:
            return source

        line_ending = SourceCodeTransformer.detect_line_ending(source)
        # Normalize to LF for manipulation, convert back at the end
        normalized = source.replace("\r\n", "\n")
        lines = normalized.split("\n")

        ordered_edits = ConflictDetector.order_file_edits(edits)

        for edit in ordered_edits:
            # 1-indexed to 0-indexed
            s_line = edit.start_line - 1
            e_line = edit.end_line - 1

            if s_line < 0 or s_line >= len(lines):
                raise SourceTransformationError(
                    f"Start line {edit.start_line} out of range (total lines: {len(lines)})",
                    file_path=str(edit.file_path),
                    line=edit.start_line,
                )
            if e_line < 0 or e_line >= len(lines):
                raise SourceTransformationError(
                    f"End line {edit.end_line} out of range (total lines: {len(lines)})",
                    file_path=str(edit.file_path),
                    line=edit.end_line,
                )

            # Extract line prefixes and suffixes
            before = lines[s_line][:edit.start_col]
            after = lines[e_line][edit.end_col:]

            replacement_text = edit.replacement.replace("\r\n", "\n")
            replacement_lines = replacement_text.split("\n")

            if len(replacement_lines) == 1:
                # Single line replacement
                new_line = before + replacement_lines[0] + after
                lines[s_line:e_line + 1] = [new_line]
            else:
                # Multi-line replacement
                first = before + replacement_lines[0]
                last = replacement_lines[-1] + after
                middle = replacement_lines[1:-1]
                lines[s_line:e_line + 1] = [first] + middle + [last]

        result = "\n".join(lines)

        if line_ending == "\r\n":
            result = result.replace("\n", "\r\n")

        # Syntax verification: Validate that the resulting source parses as valid Python AST
        try:
            ast.parse(result)
        except SyntaxError as exc:
            raise SourceTransformationError(
                f"Transformation produced invalid Python syntax: {exc.msg} at line {exc.lineno}",
                file_path=str(edits[0].file_path) if edits else None,
                line=exc.lineno,
            ) from exc

        return result

    @staticmethod
    def _byte_col_to_char_col(line: str, byte_col: Optional[int]) -> int:
        """Convert an AST UTF-8 byte column offset into a Python str character index."""
        if byte_col is None or byte_col <= 0:
            return 0
        encoded = line.encode("utf-8")
        clamped = min(byte_col, len(encoded))
        return len(encoded[:clamped].decode("utf-8", errors="ignore"))

    @staticmethod
    def _find_matching_alias(
        node: ast.Import | ast.ImportFrom,
        symbol: Optional[str],
        target_module: Optional[str] = None,
        message: Optional[str] = None,
    ) -> Optional[ast.alias]:
        """Match the target alias within an Import or ImportFrom AST node."""

        def _pick_alias(matches: list[ast.alias]) -> ast.alias:
            if symbol and len(matches) > 1:
                for alias in matches:
                    if alias.asname == symbol or alias.name == symbol:
                        return alias
            return matches[0]

        # 1. Prefer exact dotted/qualified module match before suffix match.
        if target_module:
            if isinstance(node, ast.Import):
                exact = [a for a in node.names if a.name == target_module]
                if exact:
                    return _pick_alias(exact)
                suffix = [
                    a for a in node.names if a.name.endswith("." + target_module)
                ]
                if suffix:
                    return _pick_alias(suffix)
            elif isinstance(node, ast.ImportFrom) and node.module:
                exact = [
                    a
                    for a in node.names
                    if f"{node.module}.{a.name}" == target_module
                ]
                if exact:
                    return _pick_alias(exact)
                if node.level > 0:
                    suffix = [
                        a
                        for a in node.names
                        if target_module.endswith(f".{node.module}.{a.name}")
                    ]
                    if suffix:
                        return _pick_alias(suffix)

        # 2. Prefer exact symbol/alias match before message or root-package fallback.
        if symbol:
            exact_sym = next(
                (a for a in node.names if a.asname == symbol or a.name == symbol),
                None,
            )
            if exact_sym is not None:
                return exact_sym

        # 3. Match exact quoted alias names from the finding message before root fallback.
        if message:
            msg_matches = [
                a
                for a in node.names
                if f"'{a.name}'" in message or (a.asname and f"'{a.asname}'" in message)
            ]
            if msg_matches:
                return _pick_alias(msg_matches)

        # 4. Preserve root-package fallback for dotted `import pkg.sub` statements.
        if not symbol or isinstance(node, ast.ImportFrom):
            return None

        return next(
            (
                a
                for a in node.names
                if not a.asname and a.name.split(".")[0] == symbol
            ),
            None,
        )

    @staticmethod
    def find_import_candidates_at_line(
        tree: ast.AST,
        target_line: int,
    ) -> list[ast.Import | ast.ImportFrom]:
        """Return all Import or ImportFrom AST nodes covering target_line in source order."""
        candidates: list[ast.Import | ast.ImportFrom] = []
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                end_lineno = getattr(node, "end_lineno", node.lineno)
                if node.lineno <= target_line <= end_lineno:
                    candidates.append(node)
        candidates.sort(key=lambda n: (n.lineno, n.col_offset))
        return candidates

    @staticmethod
    def _match_import_candidate_tiers(
        node: ast.Import | ast.ImportFrom,
        *,
        target_module: Optional[str] = None,
        target_symbol: Optional[str] = None,
        message: Optional[str] = None,
    ) -> tuple[int, list[str]] | None:
        """Return `(priority_tier, matched_local_symbols)` for a candidate import node.

        Lower tier numbers indicate higher specificity (1=explicit symbol,
        2=exact module/imported-path match, 3=message quote match, 4=module prefix/owner match).
        """
        t1: list[str] = []
        t2: list[str] = []
        t3: list[str] = []
        t4: list[str] = []

        if isinstance(node, ast.Import):
            for alias in node.names:
                bound = alias.asname or alias.name.split(".")[0]
                if target_symbol and (alias.asname == target_symbol or alias.name == target_symbol):
                    t1.append(bound)
                elif target_module and (
                    alias.name == target_module or alias.name.endswith("." + target_module)
                ):
                    t2.append(bound)
                elif message and (
                    f"'{alias.name}'" in message or (alias.asname and f"'{alias.asname}'" in message)
                ):
                    t3.append(bound)
                elif target_module and (
                    target_module.startswith(alias.name + ".")
                    or alias.name.startswith(target_module + ".")
                ):
                    t4.append(bound)
        else:
            leaf = target_module.split(".")[-1] if target_module else None
            for alias in node.names:
                bound = alias.asname or alias.name
                full_name = f"{node.module}.{alias.name}" if node.module else None
                if target_symbol and (alias.asname == target_symbol or alias.name == target_symbol):
                    t1.append(bound)
                elif target_module and (
                    (full_name is not None and full_name == target_module)
                    or (
                        full_name is not None
                        and node.level > 0
                        and target_module.endswith("." + full_name)
                    )
                    or (
                        node.module is None
                        and leaf is not None
                        and alias.name == leaf
                    )
                ):
                    t2.append(bound)
                elif message and (f"'{bound}'" in message or f"'{alias.name}'" in message):
                    t3.append(bound)
            if (
                not t1
                and not t2
                and not t3
                and target_module
                and node.module
                and (node.module == target_module or target_module.endswith("." + node.module))
                and len(node.names) == 1
            ):
                alias = node.names[0]
                t4.append(alias.asname or alias.name)

        for tier, syms in ((1, t1), (2, t2), (3, t3), (4, t4)):
            if syms:
                return tier, syms
        return None

    @staticmethod
    def _is_import_from_compatible_with_target(
        node: ast.ImportFrom,
        target_module: str,
    ) -> bool:
        """Return True if an ImportFrom node's module path is compatible with `target_module`."""
        if node.module is None:
            # `from . import db` names no package, so compare the imported name
            # with the last part of a qualified target such as `myapp.services.db`.
            if "." not in target_module:
                return True
            leaf = target_module.rsplit(".", 1)[-1]
            return any(a.name == leaf for a in node.names)
        if node.module == target_module:
            return True
        if any(f"{node.module}.{a.name}" == target_module for a in node.names):
            return True
        if node.level > 0 and (
            target_module.endswith("." + node.module)
            or any(target_module.endswith(f".{node.module}.{a.name}") for a in node.names)
        ):
            return True
        return False

    @staticmethod
    def resolve_import_target(
        tree: ast.AST,
        target_line: int,
        target_module: Optional[str] = None,
        target_symbol: Optional[str] = None,
        message: Optional[str] = None,
    ) -> tuple[Optional[ast.Import | ast.ImportFrom], Optional[str]]:
        """Resolve the unique `(import_node, local_symbol)` matching a finding on `target_line`.

        When a single import node exists on `target_line`, validates `ImportFrom` package paths
        against qualified `target_module` values before preserving `extract_imported_symbol()`
        resolution. When multiple import statements share `target_line` (e.g. semicolon-separated),
        selects the node and symbol only if they uniquely match the target; returns `(None, None)`
        when no candidate matches or when the match is ambiguous.
        """
        candidates = SourceCodeTransformer.find_import_candidates_at_line(tree, target_line)
        if not candidates:
            return None, None
        if len(candidates) == 1:
            node = candidates[0]
            if (
                isinstance(node, ast.ImportFrom)
                and target_module
                and not SourceCodeTransformer._is_import_from_compatible_with_target(
                    node, target_module
                )
            ):
                return None, None
            sym = extract_imported_symbol(
                node,
                target_line,
                target_module=target_module,
                target_symbol=target_symbol,
                message=message,
            )
            return node, sym

        best_tier: Optional[int] = None
        best_matches: list[tuple[ast.Import | ast.ImportFrom, str]] = []
        for cand in candidates:
            matched = SourceCodeTransformer._match_import_candidate_tiers(
                cand,
                target_module=target_module,
                target_symbol=target_symbol,
                message=message,
            )
            if matched is None:
                continue
            tier, syms = matched
            if best_tier is None or tier < best_tier:
                best_tier = tier
                best_matches = [(cand, s) for s in syms]
            elif tier == best_tier:
                best_matches.extend((cand, s) for s in syms)

        if len(best_matches) == 1:
            return best_matches[0]
        return None, None

    @staticmethod
    def find_import_node_at_line(
        tree: ast.AST,
        target_line: int,
        symbol: Optional[str] = None,
    ) -> Optional[ast.Import | ast.ImportFrom]:
        """Find the Import or ImportFrom AST node covering the specified line."""
        candidates = SourceCodeTransformer.find_import_candidates_at_line(tree, target_line)
        if not candidates:
            return None
        if symbol and len(candidates) > 1:
            for cand in candidates:
                if SourceCodeTransformer._find_matching_alias(cand, symbol) is not None:
                    return cand
        return candidates[0]

    @staticmethod
    def build_import_extraction_edit(
        lines: list[str],
        node: ast.Import | ast.ImportFrom,
        file_path: Path,
        symbol: Optional[str] = None,
        target_module: Optional[str] = None,
        message: Optional[str] = None,
    ) -> tuple[FileEdit, str, bool]:
        """Compute the edit to remove/split an import node and extract its standalone statement.

        Returns `(edit, extracted_stmt, is_full_line_delete)`.
        """
        start_line = node.lineno
        end_line = getattr(node, "end_lineno", start_line)
        first_line = lines[start_line - 1]
        last_line = lines[end_line - 1]
        start_col = SourceCodeTransformer._byte_col_to_char_col(
            first_line, node.col_offset
        )
        end_col_byte = getattr(node, "end_col_offset", None)
        end_col = (
            SourceCodeTransformer._byte_col_to_char_col(last_line, end_col_byte)
            if end_col_byte is not None
            else len(last_line)
        )

        # Case 1: Multi-alias split (ast.Import or ast.ImportFrom) removing/moving one symbol
        matching_alias = SourceCodeTransformer._find_matching_alias(
            node,
            symbol,
            target_module=target_module,
            message=message,
        )

        if matching_alias is not None and len(node.names) > 1:
            remaining_names = [
                (f"{a.name} as {a.asname}" if a.asname else a.name)
                for a in node.names
                if a != matching_alias
            ]
            sym_part = (
                f"{matching_alias.name} as {matching_alias.asname}"
                if matching_alias.asname
                else matching_alias.name
            )

            if isinstance(node, ast.ImportFrom):
                mod_str = ("." * (node.level or 0)) + (node.module or "")
                new_top_stmt = f"from {mod_str} import {', '.join(remaining_names)}"
                extracted_stmt = f"from {mod_str} import {sym_part}"
            else:
                new_top_stmt = f"import {', '.join(remaining_names)}"
                extracted_stmt = f"import {sym_part}"

            if start_line == end_line:
                orig_node_text = first_line[start_col:end_col]
            else:
                middle = lines[start_line : end_line - 1]
                orig_node_text = "\n".join(
                    [first_line[start_col:], *middle, last_line[:end_col]]
                )

            edit = FileEdit(
                file_path=file_path,
                start_line=start_line,
                start_col=start_col,
                end_line=end_line,
                end_col=end_col,
                replacement=new_top_stmt,
                original_text=orig_node_text,
            )
            return edit, extracted_stmt, False

        # Extract standalone import statement text cleanly (excluding semicolon siblings)
        if start_line == end_line:
            raw_node_text = first_line[start_col:end_col].strip()
        else:
            middle = lines[start_line : end_line - 1]
            combined = "\n".join(
                [(" " * start_col) + first_line[start_col:], *middle, last_line[:end_col]]
            )
            raw_node_text = textwrap.dedent(combined).strip()

        # Case 2: Semicolon-separated statements on start_line/end_line
        before = first_line[:start_col]
        after = last_line[end_col:]

        semi_after = re.match(r"\s*;\s*", after)
        has_stmt_after = False

        if semi_after:
            rest_after = after[semi_after.end() :].strip()
            has_stmt_after = bool(rest_after) and not rest_after.startswith("#")

        has_stmt_before = bool(before.strip())

        if has_stmt_before or has_stmt_after:
            del_start_col = start_col
            del_end_col = end_col

            if has_stmt_after and semi_after:
                # Consume the trailing '; ' so `import bad; x = 1`
                # or `a = 1; import bad; x = 2` cleans cleanly.
                del_end_col += semi_after.end()
            else:
                # No statement after: drop lone trailing ';' (preserving any '# comment')
                # and leading '; '
                if semi_after:
                    after_semi = after[semi_after.start() :]
                    lone_semi = re.match(r"\s*;", after_semi)
                    if lone_semi:
                        del_end_col += lone_semi.end()

                leading_semi = re.search(r"\s*;\s*$", before)
                if leading_semi:
                    del_start_col = leading_semi.start()

            orig_slice = (
                first_line[del_start_col:del_end_col]
                if start_line == end_line
                else "\n".join(
                    [
                        first_line[del_start_col:],
                        *lines[start_line : end_line - 1],
                        last_line[:del_end_col],
                    ]
                )
            )

            edit = FileEdit(
                file_path=file_path,
                start_line=start_line,
                start_col=del_start_col,
                end_line=end_line,
                end_col=del_end_col,
                replacement="",
                original_text=orig_slice,
            )
            return edit, raw_node_text, False

        # Case 3: Standalone import statement occupying full line(s)
        orig_text = "\n".join(lines[start_line - 1 : end_line])
        del_end_line = end_line + 1 if end_line < len(lines) else end_line
        del_end_col = 0 if end_line < len(lines) else len(last_line)

        edit = FileEdit(
            file_path=file_path,
            start_line=start_line,
            start_col=0,
            end_line=del_end_line,
            end_col=del_end_col,
            replacement="",
            original_text=orig_text,
        )
        return edit, raw_node_text, True

    @staticmethod
    def remove_import(
        file_path: Path,
        source: str,
        target_line: int,
        symbol: Optional[str] = None,
        *,
        target_module: Optional[str] = None,
        message: Optional[str] = None,
    ) -> tuple[str, list[FileEdit]]:
        """Remove an import statement or a specific imported symbol from an import statement."""
        tree = ast.parse(source)
        if target_module is not None or message is not None:
            node, resolved_sym = SourceCodeTransformer.resolve_import_target(
                tree,
                target_line,
                target_module=target_module,
                target_symbol=symbol,
                message=message,
            )
            symbol = resolved_sym or symbol
        else:
            node = SourceCodeTransformer.find_import_node_at_line(tree, target_line, symbol=symbol)
        if not node:
            raise SourceTransformationError(
                f"No matching import statement found at line {target_line}",
                file_path=str(file_path),
                line=target_line,
            )

        lines = source.replace("\r\n", "\n").split("\n")
        edit, _, _ = SourceCodeTransformer.build_import_extraction_edit(
            lines=lines,
            node=node,
            file_path=file_path,
            symbol=symbol,
            target_module=target_module,
            message=message,
        )
        modified = SourceCodeTransformer.apply_edits(source, [edit])
        return modified, [edit]

    @staticmethod
    def wrap_in_type_checking(
        file_path: Path,
        source: str,
        target_line: int,
        symbol: Optional[str] = None,
        *,
        target_module: Optional[str] = None,
        message: Optional[str] = None,
    ) -> tuple[str, list[FileEdit]]:
        """Wrap an import statement into an `if TYPE_CHECKING:` guard block."""
        tree = ast.parse(source)

        if target_module is not None or message is not None:
            node, resolved_sym = SourceCodeTransformer.resolve_import_target(
                tree,
                target_line,
                target_module=target_module,
                target_symbol=symbol,
                message=message,
            )
            symbol = resolved_sym or symbol
        else:
            node = SourceCodeTransformer.find_import_node_at_line(
                tree, target_line, symbol=symbol
            )

        if not node:
            raise SourceTransformationError(
                f"No matching import statement found at line {target_line}",
                file_path=str(file_path),
                line=target_line,
            )

        lines = source.replace("\r\n", "\n").split("\n")
        end_line = getattr(node, "end_lineno", node.lineno)
        module_body = tree.body

        # Identify the module docstring, if present.
        module_docstring_end: Optional[int] = None

        if (
            module_body
            and isinstance(module_body[0], ast.Expr)
            and isinstance(module_body[0].value, ast.Constant)
            and isinstance(module_body[0].value.value, str)
        ):
            module_docstring_end = getattr(
                module_body[0], "end_lineno", module_body[0].lineno
            )

        # Only direct module-level imports count as available bindings.
        top_level_imports = [
            statement
            for statement in module_body
            if isinstance(statement, (ast.Import, ast.ImportFrom))
        ]

        has_type_checking_import = False
        has_future_annotations = False
        existing_type_checking_if: Optional[ast.If] = None
        existing_tc_body_indent = "    "

        # Check only direct module statements so moved imports don't inherit
        # the control flow surrounding a nested TYPE_CHECKING guard.
        for statement in module_body:
            if (
                isinstance(statement, ast.ImportFrom)
                and statement.module == "__future__"
            ):
                if any(
                    alias.name == "annotations"
                    for alias in statement.names
                ):
                    has_future_annotations = True

            elif (
                isinstance(statement, ast.ImportFrom)
                and statement.module == "typing"
            ):
                if any(
                    alias.name == "TYPE_CHECKING"
                    and alias.asname in (None, "TYPE_CHECKING")
                    for alias in statement.names
                ):
                    has_type_checking_import = True

            elif isinstance(statement, ast.If):
                is_tc = (
                    isinstance(statement.test, ast.Name)
                    and statement.test.id == "TYPE_CHECKING"
                ) or (
                    isinstance(statement.test, ast.Attribute)
                    and statement.test.attr == "TYPE_CHECKING"
                )

                if is_tc and statement.body:
                    first_body = statement.body[0]
                    first_prefix = lines[first_body.lineno - 1][
                        :first_body.col_offset
                    ]

                    # Skip inline suites.
                    if (
                        first_body.lineno != statement.lineno
                        and not first_prefix.strip()
                    ):
                        existing_type_checking_if = statement
                        existing_tc_body_indent = first_prefix

        # 1. Compute removal / split edit for the target import.
        primary_edit, extracted_stmt, is_full_delete = (
            SourceCodeTransformer.build_import_extraction_edit(
                lines=lines,
                node=node,
                file_path=file_path,
                symbol=symbol,
                target_module=target_module,
                message=message,
            )
        )

        edits: list[FileEdit] = [primary_edit]

        # Determine where a missing __future__ import belongs.
        insert_at = 1

        if not has_future_annotations:
            if module_docstring_end is not None:
                insert_at = module_docstring_end + 1
            else:
                while insert_at <= len(lines) and (
                    lines[insert_at - 1].startswith("#")
                    or not lines[insert_at - 1].strip()
                ):
                    insert_at += 1

        # 2. Build the extracted import statement.
        stmt_lines = extracted_stmt.splitlines() or [extracted_stmt]

        indented_import = "\n".join(
            "    " + line if line.strip() else ""
            for line in stmt_lines
        )

        if existing_type_checking_if:
            last_body_node = existing_type_checking_if.body[-1]
            insert_line = getattr(
                last_body_node, "end_lineno", last_body_node.lineno
            )

            # Preserve the exact existing indentation.
            body_import = "\n".join(
                existing_tc_body_indent + line if line.strip() else ""
                for line in stmt_lines
            )

            edits.append(
                FileEdit(
                    file_path=file_path,
                    start_line=insert_line,
                    start_col=len(lines[insert_line - 1]),
                    end_line=insert_line,
                    end_col=len(lines[insert_line - 1]),
                    replacement="\n" + body_import,
                    original_text="",
                )
            )

        else:
            tc_block = ""

            if not has_type_checking_import:
                tc_block += "from typing import TYPE_CHECKING\n\n"

            tc_block += f"if TYPE_CHECKING:\n{indented_import}\n"

            if not top_level_imports:
                # No top-level imports exist. Insert after the module
                # docstring/header, keeping __future__ before typing.
                module_block = tc_block

                if not has_future_annotations:
                    module_block = (
                        "from __future__ import annotations\n\n"
                        + module_block
                    )
                    has_future_annotations = True

                edits.append(
                    FileEdit(
                        file_path=file_path,
                        start_line=insert_at,
                        start_col=0,
                        end_line=insert_at,
                        end_col=0,
                        replacement=module_block,
                        original_text="",
                    )
                )

            else:
                last_import_line = max(
                    getattr(statement, "end_lineno", statement.lineno)
                    for statement in top_level_imports
                )

                if is_full_delete and last_import_line <= end_line:
                    # Replace the deleted final import with the new block.
                    at_eof = end_line >= len(lines)
                    prefix_future = ""

                    if (
                        not has_future_annotations
                        and node.lineno == insert_at
                    ):
                        prefix_future = (
                            "from __future__ import annotations\n\n"
                        )
                        has_future_annotations = True

                    elif node.lineno > insert_at:
                        prefix_future = "\n"

                    full_block = prefix_future + tc_block

                    edits[0] = FileEdit(
                        file_path=file_path,
                        start_line=primary_edit.start_line,
                        start_col=primary_edit.start_col,
                        end_line=primary_edit.end_line,
                        end_col=primary_edit.end_col,
                        replacement=(
                            full_block.rstrip("\n")
                            if at_eof
                            else full_block
                        ),
                        original_text=primary_edit.original_text,
                    )

                else:
                    # Append after the existing module-level imports.
                    edits.append(
                        FileEdit(
                            file_path=file_path,
                            start_line=last_import_line,
                            start_col=len(lines[last_import_line - 1]),
                            end_line=last_import_line,
                            end_col=len(lines[last_import_line - 1]),
                            replacement="\n\n" + tc_block.rstrip("\n"),
                            original_text="",
                        )
                    )

        # 3. Inject __future__ annotations if still missing.
        if not has_future_annotations and insert_at <= len(lines):
            future_prefix = (
                "from __future__ import annotations\n\n"
            )

            e0 = edits[0]

            e0_touches_insert = (
                e0.start_line <= insert_at <= e0.end_line
                and not (
                    e0.end_line == insert_at
                    and e0.end_col == 0
                )
            )

            if (
                e0_touches_insert
                and e0.start_line == insert_at
                and e0.start_col == 0
            ):
                if is_full_delete:
                    edits[0] = FileEdit(
                        file_path=e0.file_path,
                        start_line=e0.start_line,
                        start_col=0,
                        end_line=e0.end_line,
                        end_col=e0.end_col,
                        replacement=(
                            "from __future__ import annotations\n"
                        ),
                        original_text=e0.original_text,
                    )
                else:
                    edits[0] = FileEdit(
                        file_path=e0.file_path,
                        start_line=e0.start_line,
                        start_col=0,
                        end_line=e0.end_line,
                        end_col=e0.end_col,
                        replacement=future_prefix + e0.replacement,
                        original_text=e0.original_text,
                    )

            else:
                edits.append(
                    FileEdit(
                        file_path=file_path,
                        start_line=insert_at,
                        start_col=0,
                        end_line=insert_at,
                        end_col=0,
                        replacement=future_prefix,
                        original_text="",
                    )
                )

        modified = SourceCodeTransformer.apply_edits(source, edits)
        return modified, edits

    @staticmethod
    def verify_module_replacement_symbols(
        *,
        source: str,
        target_line: int,
        new_module: str,
        project_root: Optional[Path],
    ) -> Optional[str]:
        """Verify every symbol imported by a `from` statement exists in `new_module` when present on disk."""
        if not project_root:
            return None
        try:
            tree = ast.parse(source)
        except SyntaxError:
            return None
        node = SourceCodeTransformer.find_import_node_at_line(tree, target_line)
        if not isinstance(node, ast.ImportFrom):
            return None
        for alias in node.names:
            if alias.name == "*":
                continue
            ok, err = SemanticImportTransformer.verify_replacement(
                project_root=project_root,
                new_module=new_module,
                symbol=alias.name,
            )
            if not ok:
                return err or f"Symbol '{alias.name}' not found in replacement module '{new_module}'."
        return None

    @staticmethod
    def replace_module_target(
        file_path: Path,
        source: str,
        target_line: int,
        old_module: str,
        new_module: str,
        project_root: Optional[Path] = None,
        symbol: Optional[str] = None,
    ) -> tuple[str, list[FileEdit]]:
        """Replace the imported module name with a designated alternative module."""
        result = SemanticImportTransformer.transform(
            file_path=file_path,
            source=source,
            target_line=target_line,
            old_module=old_module,
            new_module=new_module,
            symbol=symbol,
            project_root=project_root,
            strict_match=False,
        )
        if result.fixability == FixabilityStatus.BLOCKED:
            raise SourceTransformationError(
                result.explanation,
                file_path=str(file_path),
                line=target_line,
            )
        return result.modified_source, result.edits

    @staticmethod
    def transform_import_semantically(
        file_path: Path,
        source: str,
        target_line: int,
        old_module: str,
        new_module: str,
        symbol: Optional[str] = None,
        new_symbol: Optional[str] = None,
        project_root: Optional[Path] = None,
        rewrite_references: bool = True,
    ) -> ImportTransformationResult:
        """Surgically and semantically transform an import at exact location with AST reference analysis."""
        return SemanticImportTransformer.transform(
            file_path=file_path,
            source=source,
            target_line=target_line,
            old_module=old_module,
            new_module=new_module,
            symbol=symbol,
            new_symbol=new_symbol,
            project_root=project_root,
            rewrite_references=rewrite_references,
            strict_match=True,
        )

    @staticmethod
    def remove_ignore_comment(
        file_path: Path,
        source: str,
        target_line: int,
    ) -> tuple[str, list[FileEdit]]:
        """Remove a stale or unmatched '# buttress: ignore' comment from the line."""
        lines = source.replace("\r\n", "\n").split("\n")
        if target_line < 1 or target_line > len(lines):
            raise SourceTransformationError(
                f"Line {target_line} out of range (total lines: {len(lines)})",
                file_path=str(file_path),
                line=target_line,
            )

        line_text = lines[target_line - 1]
        # Tokenize from the start so multiline strings retain their context.
        try:
            for token in tokenize.generate_tokens(io.StringIO(source).readline):
                if token.start[0] > target_line:
                    return source, []
                if token.start[0] == target_line and token.type == tokenize.COMMENT:
                    break
            else:
                return source, []
        except (tokenize.TokenError, IndentationError):
            return source, []

        match = re.search(r"#\s*buttress:\s*ignore\b(?:\[[^\]]*\])?", token.string)
        if not match:
            return source, []

        # Keep subsequent tool directives, but consume issue references such as #123.
        suffix = re.search(
            r"(?<!\S)#\s*(?:noqa\b|nosec\b|[a-z][\w-]*\s*:)",
            token.string[match.end():],
            re.IGNORECASE,
        )
        directive_col = token.start[1] + match.start()
        start_col = len(line_text[:directive_col].rstrip())

        if start_col == 0 and suffix is None:
            edit = FileEdit(
                file_path=file_path,
                start_line=target_line,
                start_col=0,
                end_line=target_line + 1 if target_line < len(lines) else target_line,
                end_col=0 if target_line < len(lines) else len(line_text),
                replacement="",
                original_text=line_text,
            )
        else:
            end_col = len(line_text)
            replacement = ""
            if suffix is not None:
                end_col = token.start[1] + match.end() + suffix.start()
                if start_col == 0:
                    start_col = directive_col  # Keep indentation on a comment-only line.
                else:
                    replacement = "  "

            edit = FileEdit(
                file_path=file_path,
                start_line=target_line,
                start_col=start_col,
                end_line=target_line,
                end_col=end_col,
                replacement=replacement,
                original_text=line_text[start_col:end_col],
            )

        modified = SourceCodeTransformer.apply_edits(source, [edit])
        return modified, [edit]
