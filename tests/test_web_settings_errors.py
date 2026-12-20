"""Regression checks for Web settings error reporting.

The settings tab used to fail silently: the tools-sending toggle fired
both a REST POST and a ``:tools`` chat command (which disagree while
busy, since only the REST endpoint refuses), the REST result was
swallowed, and a failed modes send left the <select> showing a value
the server never applied. These checks pin the frontend contract:
results are returned, checked, and surfaced as an error line.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _function_body(source: str, signature: str, closing: str = "\n}") -> str:
    start = source.index(signature)
    end = source.index(closing, start)
    return source[start:end]


def test_set_tools_enabled_returns_checked_result() -> None:
    source = _read("frontend/src/lib/stores.svelte.js")
    body = _function_body(source, "export async function setToolsEnabled(enabled)")

    assert "resp.ok" in body
    assert "return { ok: true, enabled: data.enabled };" in body
    assert "return { ok: false, error: data.error" in body
    assert "return { ok: false, error: String(err) };" in body


def test_fetch_tools_enabled_returns_undefined_on_failure() -> None:
    source = _read("frontend/src/lib/stores.svelte.js")
    body = _function_body(source, "export async function fetchToolsEnabled()")

    assert "catch (_) { return undefined; }" in body
    assert "return true" not in body


def test_send_set_modes_returns_boolean() -> None:
    source = _read("frontend/src/lib/stores.svelte.js")
    body = _function_body(source, "export function sendSetModes(reasoning, verbosity)")

    assert "return false;" in body
    assert "return true;" in body


def test_display_reasoning_toggle_returns_command_result() -> None:
    source = _read("frontend/src/lib/stores.svelte.js")
    body = _function_body(source, "export function sendDisplayReasoningToggle()")

    assert "return sendCommand(':r');" in body


def test_tools_toggle_uses_rest_only() -> None:
    source = _read("frontend/src/lib/components/UnifiedPanel.svelte")
    body = _function_body(source, "async function doToolsToggle()", closing="\n  }")

    assert "setToolsEnabled(!toolsEnabled)" in body
    assert "sendCommand" not in body
    assert ":tools on" not in body
    assert ":tools off" not in body
    # A refused toggle re-syncs the displayed state from the server.
    assert "fetchToolsEnabled()" in body


def test_settings_tab_surfaces_errors() -> None:
    source = _read("frontend/src/lib/components/UnifiedPanel.svelte")

    assert "let settingsError = $state('');" in source
    assert "{#if settingsError}" in source
    assert "{t('error')}: {settingsError}" in source
    # Failed mode sends snap the select back to the applied value.
    assert "e.target.value = modes.reasoning;" in source
    assert "e.target.value = modes.verbosity;" in source
    assert "onclick={onDisplayReasoningToggle}" in source


def test_shipped_bundle_contains_settings_error_wiring() -> None:
    bundle = _read("src/uagent/static/assets/index.js")

    # The fallback error text from setToolsEnabled survives compilation;
    # the removed double-apply chat command does not.
    assert "Request failed (" in bundle
    assert "/api/tools-enabled" in bundle
    assert ":tools on" not in bundle
    assert ":tools off" not in bundle
