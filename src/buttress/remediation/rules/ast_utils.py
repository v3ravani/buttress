"""AST utilities for analyzing symbol references, usage scopes, and type annotations."""

from __future__ import annotations

import ast
import re
from typing import Optional


def is_wildcard_import(node: ast.AST) -> bool:
    """Return True when `node` is a star import (`from pkg import *`).

    A star import binds every public name of the target package, so no single
    imported symbol can be resolved for it and no automatic edit may rewrite it.
    """
    return isinstance(node, ast.ImportFrom) and any(alias.name == "*" for alias in node.names)


class SymbolUsageVisitor(ast.NodeVisitor):
    """Inspects AST to determine where and how a symbol is referenced."""

    def __init__(self, target_symbol: str) -> None:
        self.target_symbol = target_symbol
        self.total_references = 0
        self.runtime_references = 0
        self.annotation_references = 0
        self._in_annotation = False

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if not isinstance(node.target, ast.Name):
            self.visit(node.target)
        if node.value:
            self.visit(node.value)
        self._in_annotation = True
        self.visit(node.annotation)
        self._in_annotation = False

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        # Check returns annotation
        if node.returns:
            self._in_annotation = True
            self.visit(node.returns)
            self._in_annotation = False

        # Check argument annotations
        for arg in node.args.posonlyargs + node.args.args + node.args.kwonlyargs:
            if arg.annotation:
                self._in_annotation = True
                self.visit(arg.annotation)
                self._in_annotation = False
        if node.args.vararg and node.args.vararg.annotation:
            self._in_annotation = True
            self.visit(node.args.vararg.annotation)
            self._in_annotation = False
        if node.args.kwarg and node.args.kwarg.annotation:
            self._in_annotation = True
            self.visit(node.args.kwarg.annotation)
            self._in_annotation = False

        # Type parameters (PEP 695 / Python 3.12+)
        if hasattr(node, "type_params"):
            for tp in node.type_params:
                self._in_annotation = True
                self.visit(tp)
                self._in_annotation = False

        # Default argument values evaluate at runtime definition time
        for default in node.args.defaults + [d for d in node.args.kw_defaults if d]:
            self.visit(default)

        # Visit decorators and body as runtime
        for dec in node.decorator_list:
            self.visit(dec)
        for stmt in node.body:
            self.visit(stmt)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        # Same as FunctionDef
        if node.returns:
            self._in_annotation = True
            self.visit(node.returns)
            self._in_annotation = False
        for arg in node.args.posonlyargs + node.args.args + node.args.kwonlyargs:
            if arg.annotation:
                self._in_annotation = True
                self.visit(arg.annotation)
                self._in_annotation = False
        if node.args.vararg and node.args.vararg.annotation:
            self._in_annotation = True
            self.visit(node.args.vararg.annotation)
            self._in_annotation = False
        if node.args.kwarg and node.args.kwarg.annotation:
            self._in_annotation = True
            self.visit(node.args.kwarg.annotation)
            self._in_annotation = False

        if hasattr(node, "type_params"):
            for tp in node.type_params:
                self._in_annotation = True
                self.visit(tp)
                self._in_annotation = False

        for default in node.args.defaults + [d for d in node.args.kw_defaults if d]:
            self.visit(default)

        for dec in node.decorator_list:
            self.visit(dec)
        for stmt in node.body:
            self.visit(stmt)

    def visit_Name(self, node: ast.Name) -> None:
        if node.id == self.target_symbol:
            self.total_references += 1
            if self._in_annotation:
                self.annotation_references += 1
            else:
                self.runtime_references += 1

    def visit_Attribute(self, node: ast.Attribute) -> None:
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        # Forward reference string annotations (e.g. `def foo() -> "User":`)
        if isinstance(node.value, str) and self._in_annotation:
            if re.search(r"\b" + re.escape(self.target_symbol) + r"\b", node.value):
                self.total_references += 1
                self.annotation_references += 1
        self.generic_visit(node)

    def visit_Assign(self, node: ast.Assign) -> None:
        # Detect __all__ exports which count as runtime references
        is_all = any(isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets)
        if is_all:
            self._check_all_export(node.value)
        self.generic_visit(node)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        if isinstance(node.target, ast.Name) and node.target.id == "__all__":
            self._check_all_export(node.value)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        # Detect __all__.append("Symbol") or __all__.extend(["Symbol"])
        if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) and node.func.value.id == "__all__":
            if node.func.attr in ("append", "extend"):
                for arg in node.args:
                    self._check_all_export(arg)
        self.generic_visit(node)

    def _check_all_export(self, value_node: ast.AST) -> None:
        for sub in ast.walk(value_node):
            if isinstance(sub, ast.Constant) and sub.value == self.target_symbol:
                self.total_references += 1
                self.runtime_references += 1


def analyze_symbol_usage(tree: ast.AST, symbol: str) -> SymbolUsageVisitor:
    """Analyze references of a symbol within an AST."""
    visitor = SymbolUsageVisitor(symbol)
    for node in getattr(tree, "body", []):
        # Skip import statements themselves
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        visitor.visit(node)
    return visitor


def extract_imported_symbol(
    node: ast.AST,
    target_line: int,
    target_module: Optional[str] = None,
    target_symbol: Optional[str] = None,
    message: Optional[str] = None,
) -> Optional[str]:
    """Identify the specific imported symbol or alias at the target line."""
    if is_wildcard_import(node):
        # `from pkg import *` has no single symbol to name; callers must treat the
        # statement as manual-only rather than guess at one.
        return None

    if isinstance(node, ast.Import):
        # 1. Match explicit target_symbol
        if target_symbol:
            for alias in node.names:
                if alias.asname == target_symbol or alias.name == target_symbol:
                    return alias.asname or alias.name.split(".")[0]
        # 2. Match target_module
        if target_module:
            for alias in node.names:
                if alias.name == target_module or alias.name.endswith("." + target_module):
                    return alias.asname or alias.name.split(".")[0]
        # 3. Match message
        if message:
            for alias in node.names:
                if f"'{alias.name}'" in message or (alias.asname and f"'{alias.asname}'" in message):
                    return alias.asname or alias.name.split(".")[0]
        # 4. Fallback to first
        if node.names:
            return node.names[0].asname or node.names[0].name.split(".")[0]

    elif isinstance(node, ast.ImportFrom):
        # 1. Match explicit target_symbol
        if target_symbol:
            for alias in node.names:
                if alias.asname == target_symbol or alias.name == target_symbol:
                    return alias.asname or alias.name

        # 2. Match target_module leaf only when target_module points past node.module
        #    (e.g. target_module='pkg.utils.bad_sym' on 'from pkg.utils import good_sym, bad_sym').
        #    When target_module matches node.module itself, it is a module-level violation and must
        #    not select an alias that happens to share the module's leaf name.
        if target_module:
            leaf = target_module.split(".")[-1]
            is_module_level_match = bool(
                node.module
                and (node.module == target_module or target_module.endswith("." + node.module))
            )
            if not is_module_level_match:
                for alias in node.names:
                    if alias.asname == leaf or alias.name == leaf:
                        return alias.asname or alias.name

        # 3. Match symbol name quoted in violation message (standalone or qualified under node.module)
        if message:
            for alias in node.names:
                sym = alias.asname or alias.name
                candidates_in_msg = [f"'{sym}'", f"'{alias.name}'"]
                if node.module:
                    candidates_in_msg.extend(
                        [f"'{node.module}.{sym}'", f"'{node.module}.{alias.name}'"]
                    )
                if any(token in message for token in candidates_in_msg):
                    return sym

        # 4. Single imported symbol
        if len(node.names) == 1:
            return node.names[0].asname or node.names[0].name

        # 5. Multiple symbols without a specific target: do not guess the first alias
        return None

    return None
