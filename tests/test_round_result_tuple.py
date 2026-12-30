"""How a completed provider round is handed to the round loop."""

from __future__ import annotations

from types import SimpleNamespace

from uagent.llm_registry_round import _result_tuple


def test_tool_calls_get_the_shape_of_the_conversation() -> None:
    result = SimpleNamespace(
        status="completed",
        assistant_text="tool answer",
        reasoning_text="thinking",
        continuation_update={},
        tool_calls=(
            {
                "tool_call_id": "call-1",
                "name": "read_file",
                "arguments": '{"path":"a.txt"}',
            },
        ),
    )

    assert _result_tuple(result) == (
        True,
        "tool answer",
        "thinking",
        [
            {
                "id": "call-1",
                "type": "function",
                "function": {
                    "name": "read_file",
                    "arguments": '{"path":"a.txt"}',
                },
            }
        ],
    )


def test_failed_and_empty_results_are_no_answer() -> None:
    assert (
        _result_tuple(SimpleNamespace(status="failed", assistant_text="error")) is None
    )
    assert (
        _result_tuple(
            SimpleNamespace(
                status="completed",
                assistant_text="",
                reasoning_text="",
                tool_calls=(),
                continuation_update={},
            )
        )
        is None
    )
