from __future__ import annotations

import io
import sys

import pytest

from uagent.runtime.output_kind import current_output_kind, output_kind
from uagent.scheckgui_impl.conversation_html import (
    Style,
    reasoning_summary,
    tool_summary,
)
from uagent.scheckgui_impl.log_buffer import LogBuffer, read_segments

STYLE = Style(
    text_fonts="'Noto Sans'",
    fixed_fonts="monospace",
    text="#000000",
    muted="#666666",
    panel="#eeeeee",
    border="#cccccc",
    accent="#2f6f73",
    message="#ddeeee",
    failure="#b91c1c",
)


def test_buffer_keeps_kinds_across_partial_reads() -> None:
    buffer = LogBuffer()
    buffer.write("[INFO] start\n")
    buffer.write_kind("Hel", "answer")
    segments, position = read_segments(buffer, 0)
    assert segments == [("output", "[INFO] start\n"), ("answer", "Hel")]

    buffer.write_kind("lo\n", "answer")
    buffer.write_kind("call\n", "tool")
    segments, position = read_segments(buffer, position)
    assert segments == [("answer", "lo\n"), ("tool", "call\n")]
    assert read_segments(buffer, position) == ([], position)


def test_user_messages_stay_apart() -> None:
    buffer = LogBuffer()
    buffer.write_kind("one\n", "user")
    buffer.write_kind("two\n", "user")
    assert read_segments(buffer, 0)[0] == [("user", "one\n"), ("user", "two\n")]


def test_plain_buffer_is_ordinary_output() -> None:
    assert read_segments(io.StringIO("text"), 0) == ([("output", "text")], 4)


@pytest.fixture
def printed(monkeypatch):
    """Collect what is printed, as the GUI's stdout redirection does."""
    buffer = LogBuffer()

    class Redirect:
        def write(self, data: str) -> None:
            buffer.write_kind(data, current_output_kind())

        def flush(self) -> None:
            pass

    def start():
        # In the test itself: pytest replaces sys.stdout after the fixtures ran.
        monkeypatch.setattr(sys, "stdout", Redirect())
        return lambda: read_segments(buffer, 0)[0]

    return start


def test_core_output_is_tagged(printed, monkeypatch) -> None:
    import uagent.core  # noqa: F401  # display and core import each other
    from uagent.core_impl import display
    from uagent.llm_flow_helpers import _print_final_answer
    from uagent.tools._trace import _emit_trace_line

    monkeypatch.setenv("NO_COLOR", "1")
    segments = printed()
    display.print_reasoning_delta("thinking\n")
    display.print_stream_delta("streamed\n")
    _emit_trace_line("[TOOL] read_file")
    _print_final_answer("collected")
    print("plain")

    kinds = {kind: text for kind, text in segments()}
    assert "thinking" in kinds["reasoning"]
    assert "[TOOL] read_file" in kinds["tool"]
    assert "collected" in kinds["answer"]
    assert "plain" in kinds["output"]
    assert ("answer", "streamed\n") in segments()


def test_kind_is_restored_after_an_error() -> None:
    with pytest.raises(ValueError):
        with output_kind("answer"):
            raise ValueError
    assert current_output_kind() == "output"


def test_answer_html_uses_what_qt_understands() -> None:
    pytest.importorskip("markdown_it")
    from uagent.tools.pdf_export_html import markdown_renderer

    html = STYLE.answer(
        "# T\n\n| a |\n|--:|\n| **b** |\n\n```py\nx < 1\n```\n\n"
        "<script>x</script> ![i](http://192.0.2.1/i.png) [l](javascript:x)",
        markdown_renderer(),
    )
    assert "<h1>T</h1>" in html
    assert '<td class="cell" align="right">' in html and "<strong>b</strong>" in html
    assert "x &lt; 1</pre>" in html and "<code class" not in html
    assert "<script" not in html and "<img" not in html
    assert 'href="javascript' not in html


def test_user_and_fold_html_are_escaped() -> None:
    assert "&lt;b&gt;<br>two" in STYLE.user("<b>\ntwo\n")
    closed = STYLE.fold(3, "<call>", None, False)
    assert "uag-fold:3" in closed and "&lt;call&gt;" in closed
    assert "#b91c1c" in STYLE.fold(3, "call", "<out>", True)
    assert "&lt;out&gt;" in STYLE.fold(3, "call", "<out>", True)


def test_summaries() -> None:
    text = "[TOOL] first\n  \u2514 ok\n[TOOL] second\n\u2514 second: failed\n"
    assert tool_summary(text) == "[TOOL] second  (+1)"
    assert tool_summary("  only detail\n") == "only detail"
    assert reasoning_summary("a\nb") == "a b"
    assert reasoning_summary("x" * 500).endswith("\u2026")
