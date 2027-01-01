"""AST and Tokenizer-based Python import extraction engine.

Extracts direct, from, relative, dynamic, lazy, TYPE_CHECKING, and conditional imports,
along with inline `# buttress: ignore` comments.
"""

from __future__ import annotations

import ast
import io
import re
import tokenize
from pathlib import Path
from typing import Any, Optional

from buttress.domain.exceptions import PythonSyntaxAnalysisError
from buttress.domain.import_statement import ImportKind, ImportStatement
from buttress.domain.module import SourceLocation
from buttress.domain.suppression import Suppression, SuppressionKind


class ImportExtractorVisitor(ast.NodeVisitor):
    """AST visitor extracting import statements and structural metadata."""

    def __init__(self, source_module: str, file_path: Path, raw_lines: list[str]) -> None:
        self.source_module = source_module
        self.file_path = file_path
        self.raw_lines = raw_lines
        self.imports: list[ImportStatement] = []
        self._type_checking_depth = 0
        self._conditional_depth = 0

    def visit_If(self, node: ast.If) -> None:
        """Track entry into TYPE_CHECKING or conditional blocks."""
        is_type_checking = self._is_type_checking_test(node.test)
        is_conditional = self._is_conditional_test(node.test)

        self.visit(node.test)

        if is_type_checking:
            self._type_checking_depth += 1
        elif is_conditional:
            self._conditional_depth += 1

        for stmt in node.body:
            self.visit(stmt)

        if is_type_checking:
            self._type_checking_depth -= 1

        for stmt in node.orelse:
            self.visit(stmt)

        if not is_type_checking and is_conditional:
            self._conditional_depth -= 1

    @classmethod
    def _is_import_exception_type(cls, expr: Optional[ast.expr]) -> bool:
        """Return True when an except handler can catch an import failure."""
        import_exception_names = {
            "ImportError",
            "ModuleNotFoundError",
            "Exception",
            "BaseException",
        }
        if expr is None:
            return True
        if isinstance(expr, ast.Name):
            return expr.id in import_exception_names
        if isinstance(expr, ast.Attribute):
            return (
                expr.attr in import_exception_names
                and isinstance(expr.value, ast.Name)
                and expr.value.id == "builtins"
            )
        if isinstance(expr, ast.Tuple):
            return any(cls._is_import_exception_type(elt) for elt in expr.elts)
        return False

    def _visit_try_block(self, node: Any) -> None:
        """Classify try-body imports protected by handlers without marking sibling blocks."""
        handlers = getattr(node, "handlers", ())
        has_import_handler = any(self._is_import_exception_type(getattr(h, "type", None)) for h in handlers)
        if has_import_handler:
            self._conditional_depth += 1
        try:
            for stmt in getattr(node, "body", ()):
                self.visit(stmt)
        finally:
            if has_import_handler:
                self._conditional_depth -= 1
        for handler in handlers:
            self.visit(handler)
        for stmt in getattr(node, "orelse", ()):
            self.visit(stmt)
        for stmt in getattr(node, "finalbody", ()):
            self.visit(stmt)

    def visit_Try(self, node: ast.Try) -> None:
        """Track entry into try/except blocks (especially ImportError/ModuleNotFoundError fallbacks)."""
        self._visit_try_block(node)

    def visit_TryStar(self, node: Any) -> None:
        """Track entry into Python 3.11+ try/except* exception-group blocks."""
        self._visit_try_block(node)

    def _is_type_checking_test(self, test_node: ast.AST) -> bool:
        """Check if test node is `TYPE_CHECKING` or `typing.TYPE_CHECKING`."""
        if isinstance(test_node, ast.Name) and test_node.id == "TYPE_CHECKING":
            return True
        if isinstance(test_node, ast.Attribute) and test_node.attr == "TYPE_CHECKING":
            return True
        return False

    def _is_conditional_test(self, test_node: ast.AST) -> bool:
        """Check for environment guards like sys.version_info or sys.platform."""
        code_str = ast.unparse(test_node) if hasattr(ast, "unparse") else ""
        return "sys.version_info" in code_str or "sys.platform" in code_str

    def visit_Import(self, node: ast.Import) -> None:
        """Handle: import a, b as c."""
        for alias in node.names:
            loc = SourceLocation(
                file_path=self.file_path,
                line=node.lineno,
                column=node.col_offset,
                end_line=getattr(node, "end_lineno", node.lineno),
                end_column=getattr(node, "end_col_offset", None),
            )
            raw = self._get_raw_line(node.lineno)
            stmt = ImportStatement(
                source_module=self.source_module,
                target_module=alias.name,
                location=loc,
                kind=ImportKind.TYPE_CHECKING if self._type_checking_depth > 0 else ImportKind.DIRECT,
                imported_symbol=None,
                alias=alias.asname,
                is_type_checking=self._type_checking_depth > 0,
                is_conditional=self._conditional_depth > 0,
                raw_statement=raw,
            )
            self.imports.append(stmt)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        """Handle: from mod import a, b as c or relative imports from . import x."""
        is_rel = (node.level or 0) > 0
        base_mod = node.module or ""
        # Store relative prefix dots if relative
        if is_rel:
            raw_target = ("." * (node.level or 0)) + base_mod
            kind = ImportKind.RELATIVE
        else:
            raw_target = base_mod
            kind = ImportKind.TYPE_CHECKING if self._type_checking_depth > 0 else ImportKind.FROM

        for alias in node.names:
            loc = SourceLocation(
                file_path=self.file_path,
                line=getattr(alias, "lineno", node.lineno),
                column=getattr(alias, "col_offset", node.col_offset),
                end_line=getattr(alias, "end_lineno", getattr(node, "end_lineno", node.lineno)),
                end_column=getattr(alias, "end_col_offset", getattr(node, "end_col_offset", None)),
            )
            raw = self._get_raw_line(loc.line)
            stmt = ImportStatement(
                source_module=self.source_module,
                target_module=raw_target,
                location=loc,
                kind=kind,
                imported_symbol=alias.name,
                alias=alias.asname,
                is_type_checking=self._type_checking_depth > 0,
                is_conditional=self._conditional_depth > 0,
                raw_statement=raw,
            )
            self.imports.append(stmt)

    def visit_Call(self, node: ast.Call) -> None:
        """Detect dynamic imports: importlib.import_module('foo') or __import__('foo')."""
        is_dynamic_import_call = False
        is_import_module_call = False
        if isinstance(node.func, ast.Name) and node.func.id in ("import_module", "__import__"):
            is_dynamic_import_call = True
            is_import_module_call = node.func.id == "import_module"
        elif isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
            if (node.func.value.id == "importlib" and node.func.attr == "import_module") or (
                node.func.value.id == "builtins" and node.func.attr == "__import__"
            ):
                is_dynamic_import_call = True
                is_import_module_call = node.func.attr == "import_module"

        if is_dynamic_import_call:
            first_arg = None
            if node.args:
                first_arg = node.args[0]
            elif node.keywords:
                first_arg = next((kw.value for kw in node.keywords if kw.arg in ("name", "module")), None)

            if first_arg is not None:
                loc = SourceLocation(
                    file_path=self.file_path,
                    line=node.lineno,
                    column=node.col_offset,
                    end_line=getattr(node, "end_lineno", node.lineno),
                    end_column=getattr(node, "end_col_offset", None),
                )
                raw = self._get_raw_line(node.lineno)

                if isinstance(first_arg, ast.Constant) and isinstance(first_arg.value, str):
                    target_name = first_arg.value
                else:
                    target_name = "<dynamic>"

                dynamic_package = None
                if not is_import_module_call and target_name != "<dynamic>":
                    # __import__ uses level alone for relativity. A leading dot
                    # in the name must never become an extra package traversal.
                    has_starred_args = any(isinstance(arg, ast.Starred) for arg in node.args[:5])
                    has_var_kwargs = any(kw.arg is None for kw in node.keywords)
                    level_kw = next((kw.value for kw in node.keywords if kw.arg == "level"), None)
                    level_arg = (
                        node.args[4] if len(node.args) > 4 and not has_starred_args
                        else level_kw
                    )
                    if level_arg is None and not has_starred_args and not has_var_kwargs:
                        level: Any = 0
                    else:
                        level = level_arg.value if isinstance(level_arg, ast.Constant) else None
                    # Bound dot expansion by the deepest possible package anchor.
                    if (
                        target_name.startswith(".")
                        or isinstance(level, bool)
                        or not isinstance(level, int)
                        or not 0 <= level <= self.source_module.count(".") + 1
                    ):
                        target_name = "<dynamic>"
                    else:
                        target_name = "." * level + target_name
                elif is_import_module_call and target_name.startswith("."):
                    package_arg = (
                        node.args[1] if len(node.args) > 1
                        else next((kw.value for kw in node.keywords if kw.arg == "package"), None)
                    )
                    if (
                        isinstance(package_arg, ast.Constant)
                        and isinstance(package_arg.value, str)
                        and all(part.isidentifier() for part in package_arg.value.split("."))
                    ):
                        dynamic_package = package_arg.value
                    else:
                        # A relative import_module call needs an explicit package;
                        # never infer it from the caller when the value is unknown.
                        target_name = "<dynamic>"

                stmt = ImportStatement(
                    source_module=self.source_module,
                    target_module=target_name,
                    location=loc,
                    kind=ImportKind.DYNAMIC,
                    is_dynamic=True,
                    dynamic_package=dynamic_package,
                    is_type_checking=self._type_checking_depth > 0,
                    is_conditional=self._conditional_depth > 0,
                    raw_statement=raw,
                )
                self.imports.append(stmt)

        self.generic_visit(node)

    def _get_raw_line(self, lineno: int) -> str:
        if 1 <= lineno <= len(self.raw_lines):
            return self.raw_lines[lineno - 1].strip()
        return ""


_INLINE_SUPPRESSION_PATTERN = re.compile(r"#\s*buttress:\s*ignore\b(?:\[([^\]]*)\])?(?!\[)")


def extract_inline_suppressions(
    code_text: str,
    file_path: Path,
    source_module: str,
) -> list[Suppression]:
    """Scan tokens for `# buttress: ignore` or `# buttress: ignore[RuleName]` comments."""
    suppressions: list[Suppression] = []
    try:
        tokens = tokenize.generate_tokens(io.StringIO(code_text).readline)
        for tok in tokens:
            if tok.type == tokenize.COMMENT:
                comment = tok.string.strip()
                match = _INLINE_SUPPRESSION_PATTERN.search(comment)
                if match is not None:
                    raw_rule = match.group(1)
                    rule_name = raw_rule.strip() or None if raw_rule is not None else None

                    line_num, col_num = tok.start
                    loc = SourceLocation(file_path, line_num, col_num)
                    supp = Suppression(
                        kind=SuppressionKind.INLINE_COMMENT,
                        source_module=source_module,
                        rule_name=rule_name,
                        location=loc,
                        reason=comment,
                    )
                    suppressions.append(supp)
    except tokenize.TokenError:
        pass
    return suppressions


def extract_inline_suppressions_libcst(
    code_text: str,
    file_path: Path,
    source_module: str,
) -> list[Suppression]:
    """Extract `# buttress: ignore` comments with precision source coordinates using LibCST."""
    import libcst as cst
    from libcst.metadata import MetadataWrapper, PositionProvider

    class _LibCSTCommentCollector(cst.CSTVisitor):
        METADATA_DEPENDENCIES = (PositionProvider,)

        def __init__(self) -> None:
            self.suppressions: list[Suppression] = []

        def visit_Comment(self, node: cst.Comment) -> None:
            comment = node.value.strip()
            match = _INLINE_SUPPRESSION_PATTERN.search(comment)
            if match is not None:
                raw_rule = match.group(1)
                rule_name = raw_rule.strip() or None if raw_rule is not None else None

                pos = self.get_metadata(PositionProvider, node)
                loc = SourceLocation(
                    file_path=file_path,
                    line=pos.start.line,
                    column=pos.start.column,
                    end_line=pos.end.line,
                    end_column=pos.end.column,
                )
                self.suppressions.append(
                    Suppression(
                        kind=SuppressionKind.INLINE_COMMENT,
                        source_module=source_module,
                        rule_name=rule_name,
                        location=loc,
                        reason=comment,
                    )
                )

    try:
        mod = cst.parse_module(code_text)
        wrapper = MetadataWrapper(mod)
        collector = _LibCSTCommentCollector()
        wrapper.visit(collector)
        return collector.suppressions
    except Exception:
        # Fallback to standard tokenizer if LibCST encounters syntax peculiarities
        return extract_inline_suppressions(code_text, file_path, source_module)


def _attach_import_line_spans(
    tree: ast.AST,
    suppressions: list[Suppression],
    source_lines: list[str],
) -> None:
    """Attach enclosing multi-line import spans to statement-level inline suppressions."""
    if not suppressions:
        return

    import_spans: list[tuple[int, int, int, Optional[int], set[int]]] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            start = node.lineno
            end_raw = getattr(node, "end_lineno", None)
            end = int(end_raw) if isinstance(end_raw, int) else start
            if end > start:
                alias_lines: set[int] = set()
                for alias in node.names:
                    alias_line = getattr(alias, "lineno", None)
                    if isinstance(alias_line, int) and start < alias_line < end:
                        alias_lines.add(alias_line)
                end_col_raw = getattr(node, "end_col_offset", None)
                end_col = int(end_col_raw) if isinstance(end_col_raw, int) else None
                import_spans.append((start, end, node.col_offset, end_col, alias_lines))

    if not import_spans:
        return

    for supp in suppressions:
        if supp.location is not None and supp.line_span is None:
            line = supp.location.line
            if not 1 <= line <= len(source_lines):
                continue
            source_line = source_lines[line - 1]
            location_byte_column = len(source_line[: supp.location.column].encode("utf-8"))
            line_bytes = source_line.encode("utf-8")
            candidates: list[tuple[int, int]] = []
            for start, end, start_col, end_col, alias_lines in import_spans:
                if not start <= line <= end:
                    continue
                if start < line < end and line in alias_lines:
                    continue
                if line == start and location_byte_column < start_col:
                    continue
                if line == end:
                    if end_col is None or location_byte_column < end_col:
                        continue
                    if line_bytes[end_col:location_byte_column].strip():
                        continue
                candidates.append((start, end))

            if len(candidates) == 1:
                supp.line_span = candidates[0]


def extract_source_imports(
    code_text: str,
    file_path: Path,
    source_module: str,
    use_libcst: bool = False,
) -> tuple[list[ImportStatement], list[Suppression]]:
    """Parse Python source and extract all import statements and inline suppressions."""
    raw_lines = code_text.splitlines()

    try:
        tree = ast.parse(code_text, filename=str(file_path))
    except SyntaxError as exc:
        raise PythonSyntaxAnalysisError(
            file_path=str(file_path),
            line=exc.lineno or 1,
            column=exc.offset or 0,
            syntax_error_message=exc.msg or "Syntax error",
        ) from exc

    visitor = ImportExtractorVisitor(
        source_module=source_module,
        file_path=file_path,
        raw_lines=raw_lines,
    )
    visitor.visit(tree)

    if use_libcst:
        suppressions = extract_inline_suppressions_libcst(
            code_text=code_text,
            file_path=file_path,
            source_module=source_module,
        )
    else:
        suppressions = extract_inline_suppressions(
            code_text=code_text,
            file_path=file_path,
            source_module=source_module,
        )

    _attach_import_line_spans(tree, suppressions, raw_lines)
    return visitor.imports, suppressions

