"""A tool call the model wrote badly must not end the turn."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests import test_deepseek_registry
from tests.test_deepseek_registry import _item, _message, _response
from tests.test_deepseek_registry import turn as responses_turn  # noqa: F401
from tests.test_registry_chat_parity import _call, _reply
from tests.test_registry_chat_parity import turn  # noqa: F401

# A line break inside a JSON string must be escaped; the second one is cut off.
BROKEN = ['{"a": "one\ntwo"}', '{"a": "one']
PROVIDERS = ["deepseek", "openai", "openrouter", "vllm", "pfn", "zai", "foundry_local"]


def _tool_results(history):
    return [message for message in history if message.get("role") == "tool"]


@pytest.fixture(params=["1", "0"], ids=["streaming", "complete"])
def streaming(monkeypatch, request):
    monkeypatch.setenv("UAGENT_STREAMING", request.param)


@pytest.mark.parametrize("arguments", BROKEN)
@pytest.mark.parametrize("provider", PROVIDERS)
def test_the_model_is_told_and_can_correct_the_call(
    turn, streaming, capsys, provider, arguments  # noqa: F811
) -> None:
    result = turn(
        provider,
        _reply(content=None, tool_calls=[_call(arguments)]),
        _reply(content="corrected"),
    )

    assert "[LLM Error]" not in capsys.readouterr().out
    assert len(result.calls) == 2
    (answer,) = _tool_results(result.history)
    assert "[tool args error]" in answer["content"]
    assert result.history[-1]["content"] == "corrected"


@pytest.mark.parametrize("arguments", BROKEN)
def test_the_model_is_told_over_the_responses_api(
    responses_turn, streaming, capsys, arguments  # noqa: F811
) -> None:
    call = _item(
        type="function_call",
        id="fc_1",
        call_id="call_1",
        name="no_such_tool",
        arguments=arguments,
    )
    result = responses_turn(_response(call), _response(_message("corrected")))

    assert "[LLM Error]" not in capsys.readouterr().out
    assert len(result.calls) == 2
    (answer,) = _tool_results(result.history)
    assert "[tool args error]" in answer["content"]


@pytest.mark.parametrize("provider", PROVIDERS)
def test_a_call_without_a_name_is_left_out(
    turn, streaming, capsys, provider  # noqa: F811
) -> None:
    calls = [_call("{}", name=""), _call("{}", call_id="call_2", index=1)]
    result = turn(provider, _reply(content=None, tool_calls=calls))

    assert "[LLM Error]" not in capsys.readouterr().out
    assert len(_tool_results(result.history)) == 1


@pytest.mark.parametrize("provider", ["deepseek", "openai"])
def test_two_calls_with_one_id_both_run(
    turn, streaming, capsys, provider  # noqa: F811
) -> None:
    calls = [_call('{"a": "1"}'), _call('{"a": "2"}', index=1)]
    result = turn(provider, _reply(content=None, tool_calls=calls))

    assert "[LLM Error]" not in capsys.readouterr().out
    ids = {message["tool_call_id"] for message in _tool_results(result.history)}
    assert len(ids) == 2


def test_a_name_that_arrives_late_keeps_the_earlier_arguments() -> None:
    from uagent.providers.openai_compatible_runtime import OpenAICompatibleRuntime

    runtime = object.__new__(OpenAICompatibleRuntime)
    runtime._announced_calls = set()
    runtime._identifiers = SimpleNamespace(stream_id="s")
    call = {"id": "c", "name": "", "arguments": '{"a"'}
    assert list(runtime._tool_delta(0, call, "", '{"a"')) == []
    call.update(name="tool", arguments='{"a": 1}')
    (event,) = runtime._tool_delta(0, call, "tool", ": 1}")
    assert event.data["name_fragment"] == "tool"
    assert event.data["arguments_fragment"] == '{"a": 1}'


def test_an_id_that_arrives_at_the_end_is_the_one_that_is_answered(
    responses_turn, monkeypatch, capsys  # noqa: F811
) -> None:
    monkeypatch.setenv("UAGENT_STREAMING", "1")
    complete = test_deepseek_registry._function_call("call_9")

    def events(response):
        if response.output[0] is not complete:
            yield from original(response)
            return
        first = _item(
            type="function_call", id="fc_1", name="no_such_tool", arguments=""
        )
        yield SimpleNamespace(type="response.output_item.added", item=first)
        yield SimpleNamespace(
            type="response.function_call_arguments.delta",
            item_id="fc_1",
            delta=complete.arguments,
        )
        yield SimpleNamespace(type="response.output_item.done", item=complete)
        yield SimpleNamespace(type="response.completed", response=response)

    original = test_deepseek_registry._events
    monkeypatch.setattr(test_deepseek_registry, "_events", events)
    result = responses_turn(_response(complete))

    assert "[LLM Error]" not in capsys.readouterr().out
    (answer,) = _tool_results(result.history)
    assert answer["tool_call_id"] == "call_9"
