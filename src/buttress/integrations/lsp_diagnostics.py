"""Local LSP diagnostic publisher; transport and document lifecycle belong to the host."""

from __future__ import annotations

import json
from pathlib import Path
from threading import Lock
from typing import BinaryIO, Iterable, TypedDict

from buttress.api import Project
from buttress.domain.exceptions import SecurityTraversalError
from buttress.domain.finding import Finding, Severity
from buttress.domain.module import SourceLocation
from buttress.utils.path_utils import validate_safe_path


class Position(TypedDict):
    line: int
    character: int


class Range(TypedDict):
    start: Position
    end: Position


class Diagnostic(TypedDict):
    range: Range
    severity: int
    code: str
    source: str
    message: str


_SEVERITIES: dict[Severity, int] = {
    Severity.ERROR: 1,
    Severity.WARNING: 2,
    Severity.INFO: 3,
    Severity.HINT: 4,
}


def _position(lines: list[str], line: int, column: int) -> Position:
    # AST import locations use UTF-8 byte columns. LSP defaults to UTF-16
    # code units; clamp to a valid character boundary if the source changed.
    prefix = lines[line - 1].encode("utf-8")[:max(0, column)]
    character = len(prefix.decode("utf-8", errors="ignore").encode("utf-16-le")) // 2
    return {"line": line - 1, "character": character}


def _range(location: SourceLocation, lines: list[str]) -> Range | None:
    if not 1 <= location.line <= len(lines):
        return None
    start = _position(lines, location.line, location.column)
    end = start
    if (
        location.end_line is not None
        and location.end_column is not None
        and location.line <= location.end_line <= len(lines)
    ):
        candidate = _position(lines, location.end_line, location.end_column)
        if (candidate["line"], candidate["character"]) >= (start["line"], start["character"]):
            end = candidate
    return {"start": start, "end": end}


def _diagnostic_order(item: Diagnostic) -> tuple[int, int, int, int, int, str, str]:
    start, end = item["range"]["start"], item["range"]["end"]
    return (
        start["line"], start["character"], end["line"], end["character"],
        item["severity"], item["code"], item["message"],
    )


def diagnostics_by_uri(project_root: Path, findings: Iterable[Finding]) -> dict[str, list[Diagnostic]]:
    """Map source-backed findings to ordered, default UTF-16 LSP diagnostics.

    Only existing files inside the resolved project root are eligible. A
    finding without a valid source file/line cannot identify an editor range.
    """
    source_lines: dict[Path, list[str] | None] = {}
    grouped: dict[str, list[Diagnostic]] = {}
    for finding in findings:
        location = finding.location
        if location is None:
            continue
        try:
            path = validate_safe_path(project_root / location.file_path, project_root)
        except SecurityTraversalError:
            continue
        if path not in source_lines:
            if not path.is_file():
                source_lines[path] = None
            else:
                try:
                    source_lines[path] = path.read_text(encoding="utf-8").split("\n")
                except (OSError, UnicodeDecodeError):
                    # An editor may delete a file between scan and publication,
                    # or a source file may not be valid UTF-8.
                    source_lines[path] = None
        lines = source_lines[path]
        if lines is None:
            continue
        span = _range(location, lines)
        if span is None:
            continue
        grouped.setdefault(path.as_uri(), []).append({
            "range": span,
            "severity": _SEVERITIES[finding.severity],
            "source": "buttress",
            "code": finding.rule_name,
            "message": finding.message,
        })
    return {uri: sorted(grouped[uri], key=_diagnostic_order) for uri in sorted(grouped)}


def _write_diagnostics(stream: BinaryIO, uri: str, diagnostics: list[Diagnostic]) -> None:
    message = {
        "jsonrpc": "2.0",
        "method": "textDocument/publishDiagnostics",
        "params": {"uri": uri, "diagnostics": diagnostics},
    }
    payload = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    frame = f"Content-Length: {len(payload)}\r\n\r\n".encode("ascii") + payload
    if stream.write(frame) != len(frame):
        raise OSError("Incomplete LSP diagnostic frame write")
    stream.flush()


class LspDiagnosticAdapter:
    """Publish a project's saved-file diagnostics to an injected binary stream.

    This independent adapter does not start a language server or own stdio.
    The host owns JSON-RPC input, scheduling, and the lifetime of the stream.
    Use a dedicated Project for this adapter; no editor buffer overlays are read.
    """

    def __init__(self, project: Project, stream: BinaryIO) -> None:
        self._project = project
        self._stream = stream
        self._state_lock = Lock()
        self._analysis_lock = Lock()
        self._generation = 0
        self._closed = False
        self._published_uris: set[str] = set()

    def refresh(self) -> bool:
        """Scan/check current disk state, publish active diagnostics, clear stale URIs.

        A newer refresh, cancellation, or shutdown invalidates an older refresh.
        A failed scan/check/stream write propagates, rather than presenting an
        empty diagnostic set as successful analysis.
        """
        with self._state_lock:
            if self._closed:
                return False
            self._generation += 1
            generation = self._generation
        with self._analysis_lock:
            if not self._is_current(generation):
                return False
            self._project.scan(force=True)
            if not self._is_current(generation):
                return False
            findings, _, _ = self._project.check()
            if not self._is_current(generation):
                return False
            active = self._project.compare_baseline(findings).new_findings
            grouped = diagnostics_by_uri(self._project.root, active)
            with self._state_lock:
                if self._closed or generation != self._generation:
                    return False
                self._publish(grouped)
        return True

    def _is_current(self, generation: int) -> bool:
        with self._state_lock:
            return not self._closed and generation == self._generation

    def _publish(self, grouped: dict[str, list[Diagnostic]]) -> None:
        # Called under the state lock. Track successful notifications so a
        # failed write cannot silently lose the set of URIs requiring clears.
        for uri in sorted(self._published_uris | grouped.keys()):
            diagnostics = grouped.get(uri, [])
            _write_diagnostics(self._stream, uri, diagnostics)
            if diagnostics:
                self._published_uris.add(uri)
            else:
                self._published_uris.discard(uri)

    def cancel(self) -> None:
        """Invalidate in-flight work without clearing the last successful results."""
        with self._state_lock:
            self._generation += 1

    def close(self) -> None:
        """Invalidate in-flight work and clear every previously published URI."""
        with self._state_lock:
            self._generation += 1
            self._closed = True
            self._publish({})
