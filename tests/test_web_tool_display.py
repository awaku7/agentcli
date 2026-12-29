"""Regression checks for Web tool message display.

Tool messages used to render only the one-line summary produced by
``normalizeToolMessage``: the masked trace text (action line, warnings,
argument tier) and the full result text never reached the screen. These
checks pin the frontend contract: short plain content renders in full,
longer or JSON content expands behind a <details> summary, and the raw
unmasked ``msg.tool_calls`` arguments are never rendered.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

MESSAGE_SVELTE = "frontend/src/lib/components/Message.svelte"


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _tool_branch(source: str) -> str:
    start = source.index("{:else if role === 'tool'}")
    end = source.index("{@render attachments()}", start)
    return source[start:end]


def test_tool_messages_never_render_raw_tool_calls() -> None:
    source = _read(MESSAGE_SVELTE)

    # msg.tool_calls arguments are raw and unmasked; the masked trace
    # messages are the only safe display source for arguments.
    assert "tool_calls" not in source


def test_tool_summary_still_comes_from_normalize() -> None:
    source = _read(MESSAGE_SVELTE)
    utils = _read("frontend/src/lib/utils.js")

    assert "export function normalizeToolMessage(msg)" in utils
    assert "normalizeToolMessage(msg)" in source
    assert (
        "let toolSummary = $derived(role === 'tool' ? displayContent : '');" in source
    )


def test_short_plain_tool_text_renders_in_full() -> None:
    source = _read(MESSAGE_SVELTE)
    branch = _tool_branch(source)

    assert "toolFullText.length <= 1200" in source
    assert "toolFullText.split('\\n').length <= 12" in source
    assert "!toolParsed" in source
    assert "{#if toolShowFull}" in branch
    assert "{toolFullText}" in branch


def test_long_tool_content_expands_behind_details() -> None:
    source = _read(MESSAGE_SVELTE)
    branch = _tool_branch(source)

    assert "toolFullText !== toolSummary" in source
    assert "toolFullText.length > toolSummary.length" in source
    assert "{:else if toolExpandable}" in branch
    assert "<details>" in branch
    assert "<summary" in branch
    assert "{toolSummary}" in branch
    assert "{toolFullDisplay}" in branch


def test_short_json_tool_content_is_expandable() -> None:
    source = _read(MESSAGE_SVELTE)

    # A short JSON result can be shorter than its generated summary
    # ({"error":"x"} vs "cmd_exec_json: result"); the summary-length
    # requirement must not apply to parsed JSON, or the body is lost.
    assert "!!toolParsed || toolFullText.length > toolSummary.length" in source


def test_json_tool_content_is_pretty_printed() -> None:
    source = _read(MESSAGE_SVELTE)

    assert "const parsed = JSON.parse(text);" in source
    assert "JSON.stringify(toolParsed, null, 2)" in source


def test_tool_content_is_never_rendered_as_html() -> None:
    branch = _tool_branch(_read(MESSAGE_SVELTE))

    assert "@html" not in branch


def test_shipped_bundle_contains_tool_display() -> None:
    bundle = _read("src/uagent/static/assets/index.js")

    assert "<details>" in bundle
    assert "<summary" in bundle
    assert "1200" in bundle
    assert ",null,2)" in bundle
    assert "tool_calls" not in bundle


def test_external_content_fence_is_unwrapped_for_display() -> None:
    utils = _read("frontend/src/lib/utils.js")

    # External-data results are fenced server-side; the summary path
    # must strip the fence before parsing, or the fence line itself
    # becomes the one-line summary.
    assert "export function unwrapExternalContent(text)" in utils
    assert "'---BEGIN_UAGENT_EXTERNAL_CONTENT---'" in utils
    assert "'---END_UAGENT_EXTERNAL_CONTENT---'" in utils
    assert "unwrapExternalContent(body)" in utils


def test_summary_uses_envelope_msg_field() -> None:
    utils = _read("frontend/src/lib/utils.js")

    # The standard envelope's human-readable field is "msg"; without
    # this the summary falls back to "done"/"result" even when the
    # envelope carries a real message.
    assert "typeof parsed.msg === 'string' && parsed.msg.trim()" in utils
    assert "export function isToolResultEnvelope(value)" in utils
    assert "export function toolEnvelopeBodyText(parsed)" in utils


def test_message_unwraps_fence_before_display_decisions() -> None:
    source = _read(MESSAGE_SVELTE)

    # The full-text / expandable decisions run on the unwrapped text,
    # and a standard envelope expands to its payload ("d" as text or
    # pretty JSON, else "msg") instead of the raw envelope.
    assert "unwrapExternalContent(content)" in source
    assert "isToolResultEnvelope(toolParsed)" in source
    assert "toolEnvelopeBodyText(toolParsed)" in source


def test_shipped_bundle_contains_external_unwrap() -> None:
    bundle = _read("src/uagent/static/assets/index.js")

    assert "---BEGIN_UAGENT_EXTERNAL_CONTENT---" in bundle
    assert "---END_UAGENT_EXTERNAL_CONTENT---" in bundle
