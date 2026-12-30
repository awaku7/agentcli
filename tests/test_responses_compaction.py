from __future__ import annotations

from types import SimpleNamespace

import pytest

from uagent.providers.responses_common import parse_responses_response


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
