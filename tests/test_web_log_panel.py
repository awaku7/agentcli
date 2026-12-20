"""Regression checks for the Web live log panel.

The server broadcasts every worker stdout/stderr line as a ``log``
WebSocket message, but the frontend used to keep it only in an
unrendered state field, so execution logs never reached the screen.
The log panel renders the accumulated lines; these checks pin the
wiring from the WS handler to the panel.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_store_accumulates_log_lines_with_a_bound() -> None:
    source = _read("frontend/src/lib/stores.svelte.js")

    assert "logLines: []" in source
    assert "const LOG_LINE_LIMIT = 500;" in source
    assert "export function appendLogLine(line)" in source
    assert "appendLogLine(data.content || '');" in source
    assert "export function toggleLogPanel()" in source
    assert "export function clearLogLines()" in source


def test_log_panel_renders_accumulated_lines() -> None:
    source = _read("frontend/src/lib/components/LogPanel.svelte")

    assert "getLogLines()" in source
    assert "getLogOpen()" in source
    assert "{#each lines as line}" in source
    assert "onscroll={handleLogScroll}" in source
    assert "const bottomThreshold = 80;" in source
    assert "followLatest = distance <= bottomThreshold;" in source
    assert "clearLogLines" in source


def test_header_and_app_wire_the_panel() -> None:
    header = _read("frontend/src/lib/components/Header.svelte")
    app = _read("frontend/src/App.svelte")

    assert "onclick={toggleLogPanel}" in header
    assert "import LogPanel from './lib/components/LogPanel.svelte';" in app
    assert "<LogPanel />" in app


def test_shipped_bundle_contains_log_panel() -> None:
    bundle = _read("src/uagent/static/assets/index.js")

    assert "logLines" in bundle
    assert "log-panel" in bundle
    assert "log-line" in bundle
