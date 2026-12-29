from __future__ import annotations

import io
import sys
from dataclasses import replace

import pytest

from uagent.runtime.output_kind import current_output_kind, output_kind
from uagent.scheckgui_impl.conversation_html import (
    LIGHT,
    Style,
    reasoning_summary,
    tool_status,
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
    colors=LIGHT,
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
    closed = STYLE.fold(3, "<call>", None, None)
    assert "uag-fold:3" in closed and "&lt;call&gt;" in closed
    assert LIGHT["removed"] in STYLE.fold(3, "call", None, "removed")


def test_summaries() -> None:
    text = "[TOOL] first\n  \u2514 ok\n[TOOL] second\n\u2514 second: failed\n"
    assert tool_summary(text) == "[TOOL] second  (+1)"
    assert tool_summary("  only detail\n") == "only detail"
    assert reasoning_summary("a\nb") == "a b"
    assert reasoning_summary("x" * 500).endswith("\u2026")


def test_tool_lines_are_coloured_by_kind() -> None:
    html = STYLE.trace(
        [
            ("tool", "[TOOL] edit <a>\n"),
            ("tool_diff_del", "- old\n"),
            ("tool_diff_add", "+ new\n"),
        ]
    )
    assert "edit &lt;a&gt;" in html
    assert f'color: {LIGHT["removed"]};">- old' in html
    assert f'color: {LIGHT["added"]};">+ new' in html


def test_removed_diff_lines_are_not_a_failure() -> None:
    assert tool_status(["tool", "tool_diff_del", "tool_success"]) == "added"
    assert tool_status(["tool_success", "tool_failure"]) == "removed"
    assert tool_status(["tool"]) is None


def test_code_is_coloured_and_keeps_its_text() -> None:
    pytest.importorskip("pygments")
    import re
    from html import unescape

    from uagent.scheckgui_impl.code_color import highlight

    code = "\n  def f(x):\n    return x < 1  # why\n"
    html = highlight(code, "py", LIGHT)
    assert html is not None
    assert unescape(re.sub(r"<[^>]+>", "", html)) == code
    assert LIGHT["keyword"] in html and LIGHT["comment"] in html
    assert highlight(code, "no-such-language", LIGHT) is None
    assert highlight(code, "", LIGHT) is None


def test_answer_code_uses_the_highlighter() -> None:
    pytest.importorskip("markdown_it")
    pytest.importorskip("pygments")
    from uagent.scheckgui_impl.code_color import highlight
    from uagent.tools.pdf_export_html import markdown_renderer

    html = STYLE.answer(
        "```py\nreturn '<b>'\n```\n\n```\nplain <b>\n```\n",
        markdown_renderer(),
        highlight,
    )
    assert f'color: {LIGHT["keyword"]};">return</span>' in html
    assert "plain &lt;b&gt;" in html and "<b>" not in html


def test_answer_renders_mermaid_fence_inline() -> None:
    pytest.importorskip("markdown_it")
    from uagent.tools.pdf_export_html import markdown_renderer

    seen: list[tuple[str, str, tuple[str, str] | None]] = []

    def render(source: str, theme: str, contrast: tuple[str, str] | None) -> str:
        seen.append((source, theme, contrast))
        return "data:image/png;base64,ZmFrZQ=="

    html = STYLE.answer(
        "```mermaid\nflowchart TD\n  A[Start] --> B[Done]\n```",
        markdown_renderer(),
        render_mermaid=render,
    )

    assert seen == [("flowchart TD\n  A[Start] --> B[Done]", "default", None)]
    assert '<img src="data:image/png;base64,ZmFrZQ==" alt="Mermaid diagram">' in html
    assert "<pre" not in html


def test_mermaid_fence_falls_back_to_code_if_renderer_fails() -> None:
    pytest.importorskip("markdown_it")
    from uagent.tools.pdf_export_html import markdown_renderer

    def fail(_source: str, _theme: str, _contrast: tuple[str, str] | None) -> str:
        raise RuntimeError("render failed")

    html = STYLE.answer(
        "```mermaid\nflowchart TD\n  A --> B\n```",
        markdown_renderer(),
        render_mermaid=fail,
    )

    assert "flowchart TD" in html and "A --&gt; B" in html
    assert "<img" not in html


def test_answer_passes_high_contrast_palette_to_mermaid_renderer() -> None:
    pytest.importorskip("markdown_it")
    from uagent.tools.pdf_export_html import markdown_renderer

    style = replace(
        STYLE,
        mermaid_theme="high-contrast",
        mermaid_contrast_colors=("#000000", "#ffff00"),
    )
    seen: list[tuple[str, str, tuple[str, str] | None]] = []

    def render(source: str, theme: str, contrast: tuple[str, str] | None) -> str:
        seen.append((source, theme, contrast))
        return "data:image/png;base64,ZmFrZQ=="

    style.answer(
        "```mermaid\nflowchart TD\n A --> B\n```",
        markdown_renderer(),
        render_mermaid=render,
    )

    assert seen == [("flowchart TD\n A --> B", "high-contrast", ("#000000", "#ffff00"))]


def test_high_contrast_mermaid_overrides_hard_coded_node_colors() -> None:
    from xml.etree import ElementTree as ET

    from uagent.scheckgui_impl.mermaid_inline import _high_contrast_svg

    source = (
        '<svg xmlns="http://www.w3.org/2000/svg" '
        'xmlns:html="http://www.w3.org/1999/xhtml" viewBox="0 0 100 80">'
        '<g class="node"><rect style="fill:#eeeeee !important;stroke:#aaaaaa !important"/>'
        '<foreignObject><html:div style="color:#222222 !important">'
        '<html:span style="color:#333333 !important">Label</html:span>'
        "</html:div></foreignObject></g>"
        '<g class="edgePath"><path style="fill:none;stroke:#cccccc !important"/></g>'
        '<defs><marker id="arrow"><path class="arrowheadPath" '
        'style="fill:#cccccc;stroke:#aaaaaa"/></marker></defs>'
        "</svg>"
    )
    result = _high_contrast_svg(source, "#000000", "#ffff00")
    root = ET.fromstring(result)
    rect = root.find(".//{http://www.w3.org/2000/svg}rect")
    path = root.find(".//{http://www.w3.org/2000/svg}path")
    arrowhead = root.find(
        ".//{http://www.w3.org/2000/svg}marker/{http://www.w3.org/2000/svg}path"
    )
    span = root.find(".//{http://www.w3.org/1999/xhtml}span")

    assert rect is not None and "fill:#000000 !important" in rect.get("style", "")
    assert "stroke:#ffff00 !important" in rect.get("style", "")
    assert path is not None and "stroke:#ffff00 !important" in path.get("style", "")
    assert path is not None and "fill:none !important" in path.get("style", "")
    assert arrowhead is not None and "fill:#ffff00 !important" in arrowhead.get(
        "style", ""
    )
    assert span is not None and "color:#ffff00 !important" in span.get("style", "")


def test_conversation_uses_system_palette_for_high_contrast_mermaid(
    monkeypatch,
) -> None:
    pytest.importorskip("PySide6")
    from PySide6 import QtGui, QtWidgets

    from uagent.scheckgui_impl import theme
    from uagent.scheckgui_impl.conversation_view import ConversationView

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    browser = QtWidgets.QTextBrowser()
    palette = browser.palette()
    palette.setColor(QtGui.QPalette.Base, QtGui.QColor("#000000"))
    palette.setColor(QtGui.QPalette.Text, QtGui.QColor("#ffff00"))
    browser.setPalette(palette)
    monkeypatch.setattr(theme, "_is_high_contrast", lambda: True)

    view = ConversationView(browser, lambda _text: None, lambda: None)
    style = view._style()

    assert style.mermaid_theme == "high-contrast"
    assert style.mermaid_contrast_colors == ("#000000", "#ffff00")
    assert app is not None
