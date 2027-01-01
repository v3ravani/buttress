"""Regression tests for the independent local LSP diagnostic publisher."""

from __future__ import annotations

import io
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from buttress.api import Project
from buttress.domain.finding import Finding, Severity
from buttress.domain.module import SourceLocation
from buttress.integrations.lsp_diagnostics import LspDiagnosticAdapter, diagnostics_by_uri


def _finding(severity: Severity, location: SourceLocation | None, name: str) -> Finding:
    return Finding(
        id=name,
        rule_name=name,
        contract_type="forbidden",
        severity=severity,
        message=f"{name}: café",
        location=location,
    )


def _notifications(stream: io.BytesIO) -> list[dict[str, Any]]:
    data = stream.getvalue()
    messages = []
    while data:
        header, _, body = data.partition(b"\r\n\r\n")
        assert header.startswith(b"Content-Length: ")
        count = int(header.removeprefix(b"Content-Length: "))
        assert len(body) >= count
        message = json.loads(body[:count])
        assert message["jsonrpc"] == "2.0"
        assert message["method"] == "textDocument/publishDiagnostics"
        messages.append(message["params"])
        data = body[count:]
    return messages


@pytest.fixture
def configured_project(tmp_path: Path) -> Project:
    src = tmp_path / "src" / "app"
    src.mkdir(parents=True)
    (src / "__init__.py").write_text("", encoding="utf-8")
    (src / "a.py").write_text("label = '😀'; import app.b\n", encoding="utf-8")
    (src / "b.py").write_text("", encoding="utf-8")
    (src / "c.py").write_text("import app.b\n", encoding="utf-8")
    (src / "suppressed.py").write_text(
        "import app.b  # buttress: ignore[NoB]\n", encoding="utf-8"
    )
    (tmp_path / "buttress.toml").write_text(
        """
source_roots = ["src"]

[[contracts]]
name = "NoB"
type = "forbidden"
source_modules = ["app.a", "app.c", "app.suppressed"]
forbidden_modules = ["app.b"]
allow_indirect = false
""".strip(),
        encoding="utf-8",
    )
    return Project.open(tmp_path)


def test_diagnostic_mapping_encodes_file_uri_and_utf16_positions(tmp_path: Path) -> None:
    file = tmp_path / "a #é.py"
    file.write_text("😀x import a\n  import b\n", encoding="utf-8")
    findings = [
        _finding(Severity.HINT, SourceLocation(file, 2, 2), "Hint"),
        _finding(Severity.ERROR, SourceLocation(Path(file.name), 1, 6, 2, 10), "Error"),
        _finding(Severity.INFO, SourceLocation(file, 1, 6, 1, 999), "Info"),
        _finding(Severity.WARNING, SourceLocation(file, 1, 6, 1, 5), "Warning"),
    ]
    grouped = diagnostics_by_uri(tmp_path, findings)
    uri = file.as_uri()
    assert "%20%23%C3%A9" in uri
    assert list(grouped) == [uri]
    assert grouped == diagnostics_by_uri(tmp_path, reversed(findings))
    assert [item["severity"] for item in grouped[uri]] == [2, 3, 1, 4]
    assert {item["source"] for item in grouped[uri]} == {"buttress"}
    assert grouped[uri][0]["range"] == {
        "start": {"line": 0, "character": 4},
        "end": {"line": 0, "character": 4},
    }
    assert grouped[uri][1]["range"]["end"] == {"line": 0, "character": 12}
    assert grouped[uri][2]["range"]["end"] == {"line": 1, "character": 10}
    assert grouped[uri][3]["range"]["start"] == grouped[uri][3]["range"]["end"]


def test_diagnostic_mapping_omits_non_source_and_outside_locations(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside.py"
    outside.write_text("import a\n", encoding="utf-8")
    good = root / "good.py"
    good.write_text("import a\n", encoding="utf-8")
    findings = [
        _finding(Severity.ERROR, None, "unlocated"),
        _finding(Severity.ERROR, SourceLocation(outside, 1, 0), "outside"),
        _finding(Severity.ERROR, SourceLocation(Path("../outside.py"), 1, 0), "traversal"),
        _finding(Severity.ERROR, SourceLocation(root, 1, 0), "directory"),
        _finding(Severity.ERROR, SourceLocation(Path("absent.py"), 1, 0), "missing"),
        _finding(Severity.ERROR, SourceLocation(good, 9, 0), "out-of-range"),
        _finding(Severity.ERROR, SourceLocation(good, 1, 0), "good"),
    ]
    grouped = diagnostics_by_uri(root, findings)
    assert list(grouped) == [good.as_uri()]
    assert [diagnostic["code"] for diagnostic in grouped[good.as_uri()]] == ["good"]


def test_diagnostic_mapping_does_not_follow_symlinks_outside(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside.py"
    outside.write_text("import a\n", encoding="utf-8")
    link = root / "link.py"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("Platform cannot create file symlinks")
    assert diagnostics_by_uri(
        root, [_finding(Severity.ERROR, SourceLocation(link, 1, 0), "link")]
    ) == {}


@pytest.mark.parametrize("exc", [RuntimeError("symlink loop"), OSError("permission denied")])
def test_diagnostic_mapping_fails_closed_on_unresolvable_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exc: Exception,
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    good = root / "good.py"
    good.write_text("import a\n", encoding="utf-8")
    unresolvable = root / "loop.py"
    orig_resolve = Path.resolve

    def _resolve(self: Path, *args: Any, **kwargs: Any) -> Path:
        if self.name == "loop.py":
            raise exc
        return orig_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", _resolve)
    grouped = diagnostics_by_uri(
        root,
        [
            _finding(Severity.ERROR, SourceLocation(unresolvable, 1, 0), "loop"),
            _finding(Severity.ERROR, SourceLocation(good, 1, 0), "good"),
        ],
    )
    assert list(grouped) == [good.as_uri()]
    assert [diagnostic["code"] for diagnostic in grouped[good.as_uri()]] == ["good"]


def test_refresh_uses_real_coordinator_replaces_and_clears_saved_files(
    configured_project: Project,
) -> None:
    p = configured_project
    stream = io.BytesIO()
    adapter = LspDiagnosticAdapter(p, stream)
    a = p.root / "src" / "app" / "a.py"
    c = p.root / "src" / "app" / "c.py"
    assert adapter.refresh()
    first = _notifications(stream)
    assert [item["uri"] for item in first] == [a.as_uri(), c.as_uri()]
    assert first[0]["diagnostics"][0]["range"]["start"] == {"line": 0, "character": 14}

    a.write_text("# Removed violation\n", encoding="utf-8")
    c.write_text("\nimport app.b\n", encoding="utf-8")
    assert adapter.refresh()
    second = _notifications(stream)[2:]
    assert second[0] == {"uri": a.as_uri(), "diagnostics": []}
    assert second[1]["uri"] == c.as_uri()
    assert second[1]["diagnostics"][0]["code"] == "NoB"
    assert second[1]["diagnostics"][0]["range"]["start"]["line"] == 1

    c.unlink()
    assert adapter.refresh()
    assert _notifications(stream)[-1] == {"uri": c.as_uri(), "diagnostics": []}
    before = stream.getvalue()
    adapter.close()
    assert stream.getvalue() == before
    assert not adapter.refresh()


def test_baseline_and_shutdown_clear_existing_diagnostics(configured_project: Project) -> None:
    stream = io.BytesIO()
    adapter = LspDiagnosticAdapter(configured_project, stream)
    assert adapter.refresh()
    initially = _notifications(stream)
    assert len(initially) == 2
    configured_project.create_baseline()
    assert adapter.refresh()
    assert _notifications(stream)[2:] == [
        {"uri": item["uri"], "diagnostics": []} for item in initially
    ]
    configured_project.baseline_path.unlink()
    assert adapter.refresh()
    adapter.close()
    assert _notifications(stream)[-2:] == [
        {"uri": item["uri"], "diagnostics": []} for item in initially
    ]
    before = stream.getvalue()
    adapter.close()
    assert stream.getvalue() == before


@pytest.mark.parametrize("method", ["cancel", "close"])
def test_cancel_or_close_during_refresh_does_not_publish(
    configured_project: Project, monkeypatch: pytest.MonkeyPatch, method: str,
) -> None:
    original_scan = configured_project.scan
    original_check = configured_project.check
    check_calls = []
    entered = threading.Event()
    release = threading.Event()

    def blocked_scan(force: bool = False) -> Any:
        if force:
            entered.set()
            assert release.wait(10)
        return original_scan(force)

    def tracked_check() -> Any:
        check_calls.append(True)
        return original_check()

    monkeypatch.setattr(configured_project, "scan", blocked_scan)
    monkeypatch.setattr(configured_project, "check", tracked_check)
    stream = io.BytesIO()
    adapter = LspDiagnosticAdapter(configured_project, stream)
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(adapter.refresh)
        try:
            assert entered.wait(10)
            getattr(adapter, method)()
        finally:
            release.set()
        assert not future.result(timeout=10)
    assert not stream.getvalue()
    assert not check_calls
    if method == "cancel":
        assert adapter.refresh()
        assert check_calls == [True]
        assert len(_notifications(stream)) == 2
    else:
        assert not adapter.refresh()


def test_refresh_failure_propagates_without_false_clear(
    configured_project: Project, monkeypatch: pytest.MonkeyPatch,
) -> None:
    stream = io.BytesIO()
    adapter = LspDiagnosticAdapter(configured_project, stream)
    assert adapter.refresh()
    before = stream.getvalue()

    def fail_scan(force: bool = False) -> Any:
        raise RuntimeError("analysis failed")

    monkeypatch.setattr(configured_project, "scan", fail_scan)
    with pytest.raises(RuntimeError, match="analysis failed"):
        adapter.refresh()
    assert stream.getvalue() == before


def test_unicode_notification_content_length_matches_utf8_bytes(
    configured_project: Project, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from buttress.domain.contract import EvaluationSummary

    root = configured_project.root
    path = root / "src" / "app" / "a.py"
    finding = _finding(Severity.HINT, SourceLocation(path, 1, 0), "Café 😀")

    def check() -> tuple[list[Finding], list[Finding], EvaluationSummary]:
        return [finding], [], EvaluationSummary()

    monkeypatch.setattr(configured_project, "check", check)
    stream = io.BytesIO()
    adapter = LspDiagnosticAdapter(configured_project, stream)
    assert adapter.refresh()
    messages = _notifications(stream)
    assert messages[0]["diagnostics"][0]["message"] == "Café 😀: café"
    adapter.close()
    assert _notifications(stream)[-1] == {"uri": path.as_uri(), "diagnostics": []}


def test_short_frame_write_propagates(configured_project: Project) -> None:
    class ShortStream(io.BytesIO):
        def write(self, data: bytes) -> int:
            return 0

    adapter = LspDiagnosticAdapter(configured_project, ShortStream())
    with pytest.raises(OSError, match="Incomplete LSP diagnostic"):
        adapter.refresh()


def test_diagnostics_by_uri_skips_non_utf8_file(configured_project: Project) -> None:
    bad_file = configured_project.root / "src" / "bad.py"
    bad_file.parent.mkdir(parents=True, exist_ok=True)
    bad_file.write_bytes(b"\xff\xfe\x00invalid")

    good_file = configured_project.root / "src" / "good.py"
    good_file.write_text("import os\n", encoding="utf-8")

    bad_finding = Finding(
        id="bad",
        rule_name="rule",
        contract_type="layers",
        severity=Severity.ERROR,
        message="bad encoding",
        location=SourceLocation(file_path=Path("src/bad.py"), line=1, column=0),
    )
    good_finding = Finding(
        id="good",
        rule_name="rule",
        contract_type="layers",
        severity=Severity.ERROR,
        message="good file",
        location=SourceLocation(file_path=Path("src/good.py"), line=1, column=0),
    )

    grouped = diagnostics_by_uri(configured_project.root, [bad_finding, good_finding])
    assert bad_file.as_uri() not in grouped
    assert good_file.as_uri() in grouped
