from __future__ import annotations

from types import SimpleNamespace

import pytest

from uagent.providers.responses_common import (
    parse_responses_response,
    parse_responses_stream,
)
from uagent.runtime.stream_renderer import StreamCallbacks


def test_parse_responses_response_emits_compaction_notice() -> None:
    notices: list[str] = []
    core = SimpleNamespace(print_stream_delta=notices.append)
    response = SimpleNamespace(
        id="resp_compact_1",
        output=[SimpleNamespace(type="compaction", id="cmp_1")],
        usage=None,
    )

    text, reasoning, tools, response_id, items = parse_responses_response(
        response, core=core
    )

    assert (text, reasoning, tools, response_id) == ("", "", [], "resp_compact_1")
    assert items and items[0]["type"] == "compaction"
    assert len(notices) == 1
    assert "compressed" in notices[0] or "圧縮" in notices[0]


def test_parse_responses_response_falls_back_to_convenience_output_text() -> None:
    response = SimpleNamespace(
        id="resp_output_text_only",
        output=[],
        output_text="The weather is sunny.",
        usage=None,
    )

    text, reasoning, tools, response_id, items = parse_responses_response(response)

    assert text == "The weather is sunny."
    assert (reasoning, tools, response_id, items) == (
        "",
        [],
        "resp_output_text_only",
        [],
    )


def test_deepseek_responses_tool_search_call_is_a_client_catalog_call() -> None:
    item = SimpleNamespace(
        type="tool_search_call",
        id="tsc_1",
        call_id="call_search_1",
        execution="client",
        status="completed",
        arguments={"query": "read a file"},
    )
    response = SimpleNamespace(id="resp_search_1", output=[item], usage=None)

    _, _, tool_calls, _, output_items = parse_responses_response(
        response, provider="deepseek"
    )

    assert tool_calls == [
        {
            "id": "call_search_1",
            "type": "function",
            "function": {
                "name": "tool_catalog",
                "arguments": '{"query": "read a file"}',
            },
        }
    ]
    assert output_items[0]["type"] == "tool_search_call"


def test_deepseek_responses_stream_tool_search_call_is_normalized() -> None:
    item = SimpleNamespace(
        type="tool_search_call",
        id="tsc_1",
        call_id="call_search_1",
        execution="client",
        arguments={"query": "read a file"},
    )
    stream = [SimpleNamespace(type="response.output_item.done", item=item)]

    _, _, tool_calls, _, output_items = parse_responses_stream(
        stream,
        print_delta_fn=lambda _text: None,
        provider="deepseek",
    )

    assert tool_calls == [
        {
            "id": "call_search_1",
            "type": "function",
            "function": {
                "name": "tool_catalog",
                "arguments": '{"query": "read a file"}',
            },
        }
    ]
    assert output_items[0]["type"] == "tool_search_call"


def test_parse_responses_stream_emits_compaction_done_notice() -> None:
    notices: list[str] = []
    core = SimpleNamespace(_is_web=False, print_stream_delta=notices.append)
    stream = [
        SimpleNamespace(
            type="response.compaction.done",
            response=SimpleNamespace(id="resp_compact_2"),
        )
    ]

    text, reasoning, tools, response_id, items = parse_responses_stream(
        stream, print_delta_fn=lambda _text: None, core=core
    )

    assert (text, reasoning, tools, response_id, items) == ("", "", [], None, [])
    assert len(notices) == 1
    assert "compressed" in notices[0] or "圧縮" in notices[0]


def test_parse_responses_stream_records_usage_after_created_event() -> None:
    core = SimpleNamespace(_is_web=False, _last_responses_usage={})
    usage = SimpleNamespace(input_tokens=321, output_tokens=45, total_tokens=366)
    stream = [
        SimpleNamespace(
            type="response.created",
            response=SimpleNamespace(id="resp_usage_1"),
        ),
        SimpleNamespace(
            type="response.completed",
            response=SimpleNamespace(id="resp_usage_1", usage=usage),
        ),
    ]

    parse_responses_stream(
        stream,
        print_delta_fn=lambda _text: None,
        core=core,
        provider="openai",
    )

    assert core._last_responses_usage == {
        "input_tokens": 321,
        "output_tokens": 45,
        "total_tokens": 366,
        "response_id": "resp_usage_1",
    }


def test_parse_responses_stream_emits_compaction_output_item_notice() -> None:
    notices: list[str] = []
    core = SimpleNamespace(_is_web=False, print_stream_delta=notices.append)
    stream = [
        SimpleNamespace(
            type="response.output_item.done",
            item=SimpleNamespace(type="compaction", id="cmp_2"),
        )
    ]

    parse_responses_stream(stream, print_delta_fn=lambda _text: None, core=core)

    assert len(notices) == 1
    assert "compressed" in notices[0] or "圧縮" in notices[0]


def test_parse_responses_stream_uses_stream_callbacks() -> None:
    deltas: list[str] = []
    reasoning: list[str] = []
    tool_calls: list[dict] = []
    terminals: list[str] = []
    stream = [
        SimpleNamespace(type="response.output_text.delta", delta="hello"),
        SimpleNamespace(type="response.reasoning_text.delta", delta="raw reasoning"),
        SimpleNamespace(type="response.reasoning_summary_text.delta", delta="internal"),
        SimpleNamespace(
            type="response.output_item.done",
            item=SimpleNamespace(
                type="function_call",
                call_id="call_1",
                id="item_1",
                name="read_file",
                arguments='{"path":"a"}',
            ),
        ),
    ]

    result = parse_responses_stream(
        stream,
        print_delta_fn=lambda text: (_ for _ in ()).throw(
            AssertionError(f"legacy callback used: {text}")
        ),
        callbacks=StreamCallbacks(
            on_delta=deltas.append,
            on_reasoning=reasoning.append,
            on_tool_call=tool_calls.append,
            on_terminal=lambda event_type, _data: terminals.append(event_type),
        ),
    )

    assert result[0] == "hello"
    assert deltas == ["hello"]
    assert reasoning == ["internal"]
    assert tool_calls and tool_calls[0]["id"] == "call_1"
    assert terminals == ["ResponseStarted", "ResponseCompleted"]


def test_parse_responses_stream_debug_prints_reasoning_and_summary_separately(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("UAGENT_RESPONSES_REASONING_DEBUG", "1")
    stream = [
        SimpleNamespace(type="response.reasoning_text.delta", delta="Long raw text"),
        SimpleNamespace(
            type="response.reasoning_summary_text.delta", delta="Short summary"
        ),
    ]

    parse_responses_stream(stream, provider="openai")

    output = capsys.readouterr().err
    assert "[Responses debug] reasoning_text:" in output
    assert "Long raw text" in output
    assert "[Responses debug] summary_text:" in output
    assert "Short summary" in output


def test_parse_responses_stream_renders_final_reasoning_summary_item(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("UAGENT_RESPONSES_REASONING_DEBUG", "1")
    reasoning: list[str] = []
    item = SimpleNamespace(
        type="reasoning",
        id="reasoning_1",
        summary=[SimpleNamespace(type="summary_text", text="Final summary")],
        content=[SimpleNamespace(type="reasoning_text", text="raw reasoning")],
    )
    stream = [
        SimpleNamespace(
            type="response.completed",
            response=SimpleNamespace(id="resp_1", output=[item], usage=None),
        )
    ]

    result = parse_responses_stream(
        stream,
        callbacks=StreamCallbacks(on_reasoning=reasoning.append),
    )

    assert result[1] == "Final summary"
    assert reasoning == ["Final summary"]
    assert result[3] == "resp_1"
    assert result[4][0]["type"] == "reasoning"
    debug_output = capsys.readouterr().err
    assert "[Responses debug] reasoning_text:" in debug_output
    assert "raw reasoning" in debug_output
    assert "[Responses debug] summary_text:" in debug_output
    assert "Final summary" in debug_output


def test_parse_responses_response_uses_summary_not_reasoning_content(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("UAGENT_RESPONSES_REASONING_DEBUG", "1")
    response = SimpleNamespace(
        id="resp_2",
        usage=None,
        output=[
            SimpleNamespace(
                type="reasoning",
                id="reasoning_2",
                summary=[SimpleNamespace(type="summary_text", text="Summary only")],
                content=[SimpleNamespace(type="reasoning_text", text="Raw reasoning")],
            )
        ],
    )

    _, reasoning, _, _, _ = parse_responses_response(response, provider="openai")

    assert reasoning == "Summary only"
    debug_output = capsys.readouterr().err
    assert "[Responses debug] reasoning_text:" in debug_output
    assert "Raw reasoning" in debug_output
    assert "[Responses debug] summary_text:" in debug_output
    assert "Summary only" in debug_output


__all__ = []
