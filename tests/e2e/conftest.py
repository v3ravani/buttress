"""Playwright failure artifact capture fixtures for E2E browser tests.

On test failure, preserves under `.buttress/playwright-artifacts/`:
- `screenshots/`: Full-page PNG screenshots of open browser pages.
- `traces/`: Playwright trace archives (screenshots, DOM snapshots, sources).
- `logs/`: Console error and uncaught page error logs collected during the test.

On passing tests, temporary traces are discarded and no failure artifacts are written.
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest

ARTIFACT_ROOT = Path(os.environ.get("BUTTRESS_PLAYWRIGHT_ARTIFACTS", ".buttress/playwright-artifacts"))
_UNSAFE_CHARS_RE = re.compile(r"[^A-Za-z0-9_.-]+")


def _safe_name(nodeid: str) -> str:
    return _UNSAFE_CHARS_RE.sub("_", nodeid).strip("_")[:120] or "test"


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[Any]) -> Generator[None, Any, None]:
    outcome = yield
    rep = outcome.get_result()
    setattr(item, f"_e2e_rep_{rep.when}", rep)


@pytest.fixture(autouse=True)
def _capture_playwright_failure_artifacts(request: pytest.FixtureRequest) -> Generator[None, None, None]:
    """Attach tracing, console logging, and failure screenshot capture to `browser` contexts."""
    if "browser" not in request.fixturenames:
        yield
        return

    browser: Any = request.getfixturevalue("browser")
    original_new_context = browser.new_context
    test_slug = _safe_name(request.node.nodeid)
    tmp_dir = Path(tempfile.mkdtemp(prefix="buttress-pw-trace-"))
    tracked_contexts: list[dict[str, Any]] = []
    log_entries: list[str] = []

    def _wrapped_new_context(*args: Any, **kwargs: Any) -> Any:
        context = original_new_context(*args, **kwargs)
        ctx_idx = len(tracked_contexts) + 1
        trace_tmp = tmp_dir / f"{test_slug}_ctx{ctx_idx}.zip"
        state: dict[str, Any] = {
            "context": context,
            "idx": ctx_idx,
            "trace_tmp": trace_tmp,
            "closed": False,
            "tracing_started": False,
            "saved_trace": False,
        }
        tracked_contexts.append(state)

        try:
            context.tracing.start(screenshots=True, snapshots=True, sources=True)
            state["tracing_started"] = True
        except Exception as exc:  # pragma: no cover - defensive browser error guard
            log_entries.append(f"[artifact-warning] tracing.start failed for ctx{ctx_idx}: {exc}")

        def _attach_page_listeners(page: Any) -> None:
            def _on_console(msg: Any) -> None:
                try:
                    if msg.type in ("error", "warning"):
                        log_entries.append(f"[console.{msg.type}] ctx{ctx_idx} {msg.text}")
                except Exception:
                    pass

            def _on_pageerror(err: Any) -> None:
                log_entries.append(f"[pageerror] ctx{ctx_idx} {err}")

            page.on("console", _on_console)
            page.on("pageerror", _on_pageerror)

        for existing_page in list(getattr(context, "pages", ())):
            _attach_page_listeners(existing_page)
        context.on("page", _attach_page_listeners)

        original_close = context.close

        def _wrapped_close(*close_args: Any, **close_kwargs: Any) -> Any:
            if not state["closed"]:
                state["closed"] = True
                if state["tracing_started"]:
                    try:
                        context.tracing.stop(path=str(trace_tmp))
                        state["saved_trace"] = trace_tmp.exists()
                    except Exception as exc:
                        log_entries.append(f"[artifact-warning] tracing.stop failed for ctx{ctx_idx}: {exc}")
            return original_close(*close_args, **close_kwargs)

        context.close = _wrapped_close
        return context

    browser.new_context = _wrapped_new_context
    try:
        yield
    finally:
        browser.new_context = original_new_context
        rep_call = getattr(request.node, "_e2e_rep_call", None)
        rep_setup = getattr(request.node, "_e2e_rep_setup", None)
        failed = bool((rep_setup and rep_setup.failed) or (rep_call and rep_call.failed))

        if failed:
            screenshots_dir = ARTIFACT_ROOT / "screenshots"
            traces_dir = ARTIFACT_ROOT / "traces"
            logs_dir = ARTIFACT_ROOT / "logs"
            screenshots_dir.mkdir(parents=True, exist_ok=True)
            traces_dir.mkdir(parents=True, exist_ok=True)
            logs_dir.mkdir(parents=True, exist_ok=True)

            for state in tracked_contexts:
                ctx = state["context"]
                idx = state["idx"]
                if not state["closed"]:
                    for page_idx, page in enumerate(list(getattr(ctx, "pages", ())), start=1):
                        try:
                            if not page.is_closed():
                                shot_path = screenshots_dir / f"{test_slug}_ctx{idx}_page{page_idx}.png"
                                page.screenshot(path=str(shot_path), full_page=True)
                        except Exception as exc:
                            log_entries.append(
                                f"[artifact-warning] screenshot failed for ctx{idx}_page{page_idx}: {exc}"
                            )
                    if state["tracing_started"]:
                        state["tracing_started"] = False
                        try:
                            dest_trace = traces_dir / f"{test_slug}_ctx{idx}.zip"
                            ctx.tracing.stop(path=str(dest_trace))
                            state["saved_trace"] = False
                        except Exception as exc:
                            log_entries.append(f"[artifact-warning] tracing.stop failed for ctx{idx}: {exc}")
                    state["closed"] = True
                    try:
                        ctx.close()
                    except Exception:
                        pass
                elif state["saved_trace"] and state["trace_tmp"].exists():
                    dest_trace = traces_dir / f"{test_slug}_ctx{idx}.zip"
                    shutil.copy2(state["trace_tmp"], dest_trace)

            if log_entries:
                log_path = logs_dir / f"{test_slug}.log"
                log_path.write_text("\n".join(log_entries) + "\n", encoding="utf-8")
        else:
            for state in tracked_contexts:
                if not state["closed"] and state["tracing_started"]:
                    try:
                        state["context"].tracing.stop()
                    except Exception:
                        pass

        shutil.rmtree(tmp_dir, ignore_errors=True)
