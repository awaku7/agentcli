"""Final-answer emit: relayed reasoning must render before the answer."""

from __future__ import annotations

import time

import pytest

from uagent import core
from uagent.llm_flow_helpers import _emit_final_answer_if_any
from uagent.runtime import display_channel as dc
from uagent.util_mode import get_display_reasoning, set_display_reasoning


def test_relayed_reasoning_renders_before_the_final_answer(monkeypatch, capsys):
    # Regression (PR #482 Codex P2): with the stream relay bound, the
    # reasoning render only queues a delta while print(assistant_text)
    # writes immediately, so the answer could appear before the
    # reasoning block.  Slowing the pump's render makes the race
    # deterministic: without the drain in the emit path, the answer
    # always wins.
    real_render = dc._render_stream_event

    def _slow_render(core_obj, channel, event):
        time.sleep(0.3)
        return real_render(core_obj, channel, event)

    monkeypatch.setattr(dc, "_render_stream_event", _slow_render)
    channel = dc.default_channel()
    dc.ensure_pump()
    channel.wait_for_stream_drain(timeout=5.0)

    was_enabled = get_display_reasoning()
    set_display_reasoning(True)
    try:
        with dc.bind_stream_relay(channel):
            _emit_final_answer_if_any(
                assistant_text="FINAL ANSWER",
                reasoning_content="THINKING",
                use_responses_api=False,
                stream_responses=False,
                append_result_to_outfile_fn=lambda text: None,
                try_open_images_from_text_fn=lambda text: None,
                core=core,
                provider="LLM",
            )
    finally:
        set_display_reasoning(was_enabled)
    channel.wait_for_stream_drain(timeout=5.0)

    out = capsys.readouterr().out
    assert "THINKING" in out
    assert "FINAL ANSWER" in out
    assert out.index("THINKING") < out.index("FINAL ANSWER")


def test_final_answer_is_kept_in_the_document_while_the_view_is_suspended(
    monkeypatch, capsys
):
    # Regression (PR #483 Codex P2): the non-streaming final answer
    # was a bare print().  While the console view is suspended for a
    # legacy reply prompt, the stream capture is uninstalled, so the
    # print reached only the restored terminal and the answer vanished
    # from the transcript when the view resumed.
    from uagent import llm_flow_helpers
    from uagent.cli_impl import console_view

    document = dc.default_document()

    def _document_text() -> str:
        return "".join(s.text for s in document.snapshot()[0])

    # No view on screen (suspended or legacy): the answer is both
    # recorded in the document and printed live.
    monkeypatch.setattr(console_view, "_active_view", None)
    llm_flow_helpers._print_final_answer("SUSPENDED ANSWER")
    assert "SUSPENDED ANSWER" in _document_text()
    assert "SUSPENDED ANSWER" in capsys.readouterr().out
    segment = next(s for s in document.snapshot()[0] if "SUSPENDED ANSWER" in s.text)
    assert segment.kind == "answer"

    # View on screen: recorded, but not printed — the view renders
    # the document, and a print would double back as a captured
    # "output" segment.
    monkeypatch.setattr(console_view, "_active_view", object())
    llm_flow_helpers._print_final_answer("ACTIVE ANSWER")
    assert "ACTIVE ANSWER" in _document_text()
    assert "ACTIVE ANSWER" not in capsys.readouterr().out


@pytest.mark.parametrize("relayed", [False, True])
def test_the_answer_starts_below_reasoning_shown_by_the_adapter(relayed, capsys):
    # The Claude and Bedrock adapters show the reasoning themselves, so the
    # final answer arrives here without it.
    from contextlib import nullcontext

    from uagent.reasoning_display import show_reasoning

    channel = dc.default_channel()
    if relayed:
        dc.ensure_pump()
    channel.wait_for_stream_drain(timeout=5.0)
    was_enabled = get_display_reasoning()
    set_display_reasoning(True)
    try:
        with dc.bind_stream_relay(channel) if relayed else nullcontext():
            show_reasoning("THINKING", provider="Claude", is_first=True, core=core)
            _emit_final_answer_if_any(
                assistant_text="FINAL ANSWER",
                use_responses_api=False,
                stream_responses=False,
                append_result_to_outfile_fn=lambda text: None,
                try_open_images_from_text_fn=lambda text: None,
                core=core,
                provider="claude",
            )
    finally:
        set_display_reasoning(was_enabled)
    channel.wait_for_stream_drain(timeout=5.0)

    lines = capsys.readouterr().out.splitlines()
    assert "[Claude Reasoning] THINKING" in lines
    assert lines[-1] == "FINAL ANSWER"
