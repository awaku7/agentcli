from __future__ import annotations

from uagent import reasoning_display


def test_show_reasoning_strips_terminal_controls(monkeypatch) -> None:
    monkeypatch.setattr(reasoning_display, "get_display_reasoning", lambda: True)
    output: list[str] = []

    reasoning_display.show_reasoning(
        "thinking\x1b[31m red\x1b[0m\nnext\tline\x9b32m",
        print_fn=output.append,
    )

    assert output == ["thinking red\nnext\tline"]
    assert "\x1b" not in output[0]
    assert "\x9b" not in output[0]


def test_show_reasoning_strips_osc_terminal_controls(monkeypatch) -> None:
    monkeypatch.setattr(reasoning_display, "get_display_reasoning", lambda: True)
    output: list[str] = []

    reasoning_display.show_reasoning(
        "before\x1b]0;malicious title\x07after",
        print_fn=output.append,
    )

    assert output == ["beforeafter"]


def test_show_reasoning_emits_plain_text_for_renderers(monkeypatch) -> None:
    # Colouring reasoning is the renderer's decision: show_reasoning
    # itself emits plain text (the input's own escapes are stripped
    # by _safe_terminal_text, and none are added).
    monkeypatch.setattr(reasoning_display, "get_display_reasoning", lambda: True)
    output: list[str] = []

    class Core:
        @staticmethod
        def print_reasoning_delta(text: str) -> None:
            output.append(text)

    reasoning_display.show_reasoning(
        "thinking\x1b[31m in gray\x1b[0m",
        provider="openai",
        is_first=True,
        core=Core(),
    )

    assert output == ["[Openai Reasoning] thinking in gray"]


def test_core_reasoning_printer_applies_gray_and_tracks_lines(
    monkeypatch, capsys
) -> None:
    # The legacy terminal renderer (core_impl.display) applies the
    # gray, and computes the line-open flag from the original text —
    # the wrapped text ends with the reset sequence, not a newline.
    from uagent import core
    from uagent.core_impl import display as core_display

    monkeypatch.setattr(
        reasoning_display, "_reasoning_ansi_enabled", lambda core=None: True
    )
    core_display.print_reasoning_delta("thought")
    assert capsys.readouterr().out == "\x1b[90mthought\x1b[0m"
    assert core._reasoning_stream_open is True
    core_display.print_reasoning_delta("done\n")
    assert capsys.readouterr().out == "\x1b[90mdone\n\x1b[0m"
    assert core._reasoning_stream_open is False
    assert core._stream_line_open is False


def test_reasoning_ansi_respects_no_color(monkeypatch) -> None:
    monkeypatch.setenv("NO_COLOR", "")

    assert reasoning_display._reasoning_ansi_enabled() is False


def test_reasoning_hidden_suppresses_every_display(monkeypatch) -> None:
    monkeypatch.setattr(reasoning_display, "get_display_reasoning", lambda: True)
    output: list[str] = []

    with reasoning_display.reasoning_hidden():
        reasoning_display.show_reasoning("hidden", print_fn=output.append)
    reasoning_display.show_reasoning("shown", print_fn=output.append)

    assert output == ["shown"]
