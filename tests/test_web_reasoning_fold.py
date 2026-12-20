"""Regression checks for the Web reasoning fold.

Reasoning used to render fully expanded everywhere: saved messages
showed the whole ``reasoning_content`` and the live stream showed
every line as it arrived. The CLI shows only the last 8 lines while
generating and collapses the finished reasoning to a one-line
summary with the line count. These checks pin the Web mirroring of
that display behavior (display only; the full text is untouched).
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_message_folds_reasoning_behind_details() -> None:
    source = _read("frontend/src/lib/components/Message.svelte")

    assert "let reasoningLineCount = $derived.by(() => {" in source
    # One trailing empty line does not count.
    assert "if (lines.length && lines[lines.length - 1] === '') lines.pop();" in source
    assert '<details class="mb-2">' in source
    assert "{t('reasoning')} ({reasoningLineCount})" in source
    # The full text is still rendered, inside the fold.
    assert ">{reasoningContent}</pre>" in source


def test_chat_shows_only_last_eight_streaming_reasoning_lines() -> None:
    source = _read("frontend/src/lib/components/Chat.svelte")

    assert "let streamReasoningTail = $derived(" in source
    assert "streamState.reasoning.split('\\n').slice(-8).join('\\n')" in source
    assert ">{streamReasoningTail}</pre>" in source


def test_shipped_bundle_contains_reasoning_fold() -> None:
    bundle = _read("src/uagent/static/assets/index.js")

    assert "slice(-8)" in bundle
    assert "<details" in bundle
    assert "<summary" in bundle
