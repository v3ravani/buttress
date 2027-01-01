"""Comment-preserving surgical TOML configuration writer for Buttress.

Updates individual keys inside standalone `buttress.toml` or `[tool.buttress]`
inside `pyproject.toml` while preserving comments, blank lines, formatting of
untouched keys, and unrelated tables (`[[contracts]]`, `[[modules]]`, `[project]`, etc.).
"""

from __future__ import annotations

import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import tomli_w

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

from buttress.domain.exceptions import ConfigurationError
from buttress.utils.atomic_write import (
    atomic_write_bytes,
    locked_file_transaction,
    update_toml_transaction,
)

_HEADER_RE = re.compile(r"^\s*(\[\[?[^\]]+\]?\]?)\s*(?:#.*)?$")
_HEADER_WHITESPACE_RE = re.compile(r"\s*([.\[\]])\s*")
_KEY_ASSIGN_RE = re.compile(r"^\s*([A-Za-z0-9_-]+)\s*=\s*(.*)$")


def _normalize_header(header: str) -> str:
    """Remove optional whitespace around table header brackets and dotted separators."""
    return _HEADER_WHITESPACE_RE.sub(r"\1", header)


def _format_toml_key(key: str) -> str:
    """Format a TOML mapping key using tomli_w so special keys are properly quoted."""
    return tomli_w.dumps({key: 0}).rsplit("=", 1)[0].strip()


def _format_toml_inline_value(value: Any) -> str:
    """Format a TOML value strictly inline (no table headers, single-line inline tables)."""
    if isinstance(value, dict):
        if not value:
            return "{}"
        items = ", ".join(
            f"{_format_toml_key(str(k))} = {_format_toml_inline_value(v)}"
            for k, v in value.items()
        )
        return f"{{ {items} }}"
    if isinstance(value, (list, tuple)):
        if not value:
            return "[]"
        items = ", ".join(_format_toml_inline_value(item) for item in value)
        return f"[{items}]"
    return tomli_w.dumps({"_k": value}).removeprefix("_k = ").strip()


def _format_toml_assignment(key: str, value: Any) -> str:
    """Format a single key = value assignment as valid TOML."""
    if isinstance(value, dict):
        return f"{_format_toml_key(key)} = {_format_toml_inline_value(value)}"
    return tomli_w.dumps({key: value}).rstrip("\n")


def _scan_toml_line(
    line: str,
    bracket_depth: int,
    multiline_delimiter: str | None,
) -> tuple[int, str | None]:
    """Advance bracket depth and multiline-string state across one TOML line."""
    i = 0
    length = len(line)
    quote = multiline_delimiter
    while i < length:
        ch = line[i]
        if quote == '"""':
            if ch == "\\":
                i += 2
                continue
            if line.startswith('"""', i):
                while i < length and line[i] == '"':
                    i += 1
                quote = None
                continue
            i += 1
            continue
        if quote == "'''":
            if line.startswith("'''", i):
                while i < length and line[i] == "'":
                    i += 1
                quote = None
                continue
            i += 1
            continue
        if quote == '"':
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                quote = None
            i += 1
            continue
        if quote == "'":
            if ch == "'":
                quote = None
            i += 1
            continue

        if ch == "#":
            break
        if ch == '"':
            if line.startswith('"""', i):
                quote = '"""'
                i += 3
            else:
                quote = '"'
                i += 1
            continue
        if ch == "'":
            if line.startswith("'''", i):
                quote = "'''"
                i += 3
            else:
                quote = "'"
                i += 1
            continue
        if ch in "[{":
            bracket_depth += 1
        elif ch in "]}":
            bracket_depth -= 1
        i += 1

    return bracket_depth, quote if quote in ('"""', "'''") else None


def _find_value_end_line(lines: list[str], start_idx: int, initial_rhs: str) -> int:
    """Find the inclusive end line index of a possibly multiline TOML value."""
    bracket_depth, multiline_delimiter = _scan_toml_line(initial_rhs, 0, None)
    idx = start_idx
    while (
        bracket_depth > 0 or multiline_delimiter is not None
    ) and idx + 1 < len(lines):
        idx += 1
        bracket_depth, multiline_delimiter = _scan_toml_line(
            lines[idx], bracket_depth, multiline_delimiter
        )
    return idx


def _extract_inline_comment(line: str) -> str:
    """Extract trailing `# comment` outside quotes on a single-line assignment."""
    in_single = False
    in_double = False
    escaped = False
    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_double:
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            return "  " + line[idx:].strip()
    return ""


def _locate_target_span(lines: list[str], is_pyproject: bool) -> tuple[int, int, bool]:
    """Locate `[start, end)` line slice representing Buttress root config table.

    Returns (start_idx, end_idx, header_exists).
    For `buttress.toml`, targets either `[buttress]` if present or root lines
    before the first table header `[section]` / `[[array]]`.
    For `pyproject.toml`, targets `[tool.buttress]` until the next table header.
    """
    section_names: list[tuple[int, str]] = []
    bracket_depth = 0
    multiline_delimiter: str | None = None
    for idx, line in enumerate(lines):
        if multiline_delimiter is None and bracket_depth == 0:
            m = _HEADER_RE.match(line)
            if m:
                section_names.append((idx, _normalize_header(m.group(1).strip())))
        bracket_depth, multiline_delimiter = _scan_toml_line(
            line, bracket_depth, multiline_delimiter
        )

    if is_pyproject:
        for i, (line_idx, hdr) in enumerate(section_names):
            if hdr == "[tool.buttress]":
                end_idx = section_names[i + 1][0] if i + 1 < len(section_names) else len(lines)
                return line_idx + 1, end_idx, True
        return len(lines), len(lines), False

    for i, (line_idx, hdr) in enumerate(section_names):
        if hdr == "[buttress]":
            end_idx = section_names[i + 1][0] if i + 1 < len(section_names) else len(lines)
            return line_idx + 1, end_idx, True

    # Standard standalone buttress.toml puts root scalar/list keys before first table header
    end_idx = section_names[0][0] if section_names else len(lines)
    return 0, end_idx, True


def patch_toml_keys_preserving_comments(
    original_text: str,
    updates: dict[str, Any],
    *,
    is_pyproject: bool = False,
) -> str:
    """Surgically update specified keys in TOML text while preserving comments & unrelated tables."""
    normalized_text = original_text.replace("\r\n", "\n")
    lines = normalized_text.split("\n") if normalized_text else []
    if lines and lines[-1] == "":
        lines.pop()

    start_idx, end_idx, header_exists = _locate_target_span(lines, is_pyproject=is_pyproject)
    if is_pyproject and not header_exists:
        if lines and lines[-1].strip() != "":
            lines.append("")
        lines.append("[tool.buttress]")
        start_idx = len(lines)
        end_idx = len(lines)

    prefix = lines[:start_idx]
    section_lines = lines[start_idx:end_idx]
    suffix = lines[end_idx:]

    handled: set[str] = set()
    new_section: list[str] = []
    bracket_depth = 0
    multiline_delimiter: str | None = None
    i = 0
    while i < len(section_lines):
        line = section_lines[i]
        m = (
            _KEY_ASSIGN_RE.match(line)
            if multiline_delimiter is None and bracket_depth == 0
            else None
        )
        if m:
            key = m.group(1)
            rhs = m.group(2)
            span_end = _find_value_end_line(section_lines, i, rhs)
            if key in updates:
                handled.add(key)
                val = updates[key]
                if val is None:
                    i = span_end + 1
                    continue
                inline_comment = _extract_inline_comment(line) if span_end == i else ""
                formatted = _format_toml_assignment(key, val)
                if inline_comment and "\n" not in formatted:
                    formatted = f"{formatted}{inline_comment}"
                new_section.extend(formatted.split("\n"))
                i = span_end + 1
                continue
            new_section.extend(section_lines[i : span_end + 1])
            i = span_end + 1
            continue
        new_section.append(line)
        bracket_depth, multiline_delimiter = _scan_toml_line(
            line, bracket_depth, multiline_delimiter
        )
        i += 1

    # Append new keys at the end of the target span (before trailing blank lines in that span)
    insert_pos = len(new_section)
    while insert_pos > 0 and new_section[insert_pos - 1].strip() == "":
        insert_pos -= 1

    additions: list[str] = []
    for key, val in updates.items():
        if key not in handled and val is not None:
            additions.extend(_format_toml_assignment(key, val).split("\n"))

    if additions:
        new_section = new_section[:insert_pos] + additions + new_section[insert_pos:]

    combined = prefix + new_section + suffix
    result = "\n".join(combined) + "\n" if combined else ""
    # Verify syntactic validity before returning
    tomllib.loads(result)
    return result


def atomic_update_toml_preserving_comments(
    config_path: Path,
    updates: dict[str, Any],
    *,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """Update top-level / [tool.buttress] settings keys atomically preserving comments."""
    target = config_path.resolve()
    is_pyproject = target.name == "pyproject.toml"

    with locked_file_transaction(target, timeout=timeout):
        original = target.read_text(encoding="utf-8") if target.is_file() else ""
        patched = patch_toml_keys_preserving_comments(
            original,
            updates,
            is_pyproject=is_pyproject,
        )
        parsed = tomllib.loads(patched) if patched.strip() else {}

        def _verify(raw: bytes) -> None:
            tomllib.loads(raw.decode("utf-8"))

        atomic_write_bytes(target, patched.encode("utf-8"), validate_func=_verify)
        return dict(parsed)


def update_pyproject_buttress_config(
    target_path: Path,
    config_dict: Mapping[str, Any],
    *,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """Merge Buttress settings into [tool.buttress] inside pyproject.toml transactionally.

    Preserves unrelated tables such as [project] and [tool.ruff], validates that [tool]
    and [tool.buttress] are TOML tables, and raises ConfigurationError if the existing
    file cannot be parsed safely.
    """

    def _modify(raw: dict[str, Any]) -> None:
        tool_section = raw.setdefault("tool", {})
        if not isinstance(tool_section, dict):
            raise ConfigurationError(
                f"[tool] in '{target_path}' must be a TOML table.",
                resource=str(target_path),
            )
        buttress_section = tool_section.setdefault("buttress", {})
        if not isinstance(buttress_section, dict):
            raise ConfigurationError(
                f"[tool.buttress] in '{target_path}' must be a TOML table.",
                resource=str(target_path),
            )
        buttress_section.update(config_dict)

    try:
        return update_toml_transaction(target_path, _modify, timeout=timeout)
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ConfigurationError(
            f"Failed to parse existing pyproject.toml '{target_path}': {exc}",
            resource=str(target_path),
            remediation="Fix the TOML syntax or encoding error before writing Buttress settings.",
        ) from exc
