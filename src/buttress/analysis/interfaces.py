"""Public interface and symbol exposure analysis (__all__ and public exports)."""

from __future__ import annotations

import ast
from pathlib import Path


def extract_public_interface(code_text: str, file_path: Path) -> list[str]:
    """Extract public symbols from a Python module.

    If __all__ is explicitly defined, returns its contents.
    Otherwise, returns all top-level symbols not starting with an underscore.
    """
    try:
        tree = ast.parse(code_text, filename=str(file_path))
    except SyntaxError:
        return []

    # First pass: search for __all__ assignment
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "__all__":
                    return _extract_strings_from_sequence(node.value)
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "__all__"
            and node.value is not None
        ):
            return _extract_strings_from_sequence(node.value)

    # Second pass: fallback to non-underscore top-level definitions
    public_symbols: list[str] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if not node.name.startswith("_"):
                public_symbols.append(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and not target.id.startswith("_"):
                    public_symbols.append(target.id)

    return sorted(set(public_symbols))


def _extract_strings_from_sequence(value_node: ast.AST) -> list[str]:
    """Helper to extract string literals from list or tuple AST nodes."""
    symbols: list[str] = []
    if isinstance(value_node, (ast.List, ast.Tuple, ast.Set)):
        for elt in value_node.elts:
            if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                symbols.append(elt.value)
    return sorted(set(symbols))

