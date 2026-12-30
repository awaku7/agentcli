"""DeepSeek over the Responses API, and reasoning that is sent back."""

from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest

import uagent.core as core_mod
from uagent import llm_errors, tools, uagent_llm
from uagent.providers.llm_deepseek_responses import can_replay_output_items
from uagent.runtime.provider_context import project_messages_for_provider
from tests.test_registry_chat_parity import SPEC, _Core, _wire
from tests.test_round_integration_regressions import (
    DeterministicTestWorkspaceKeyProvider,
)

MODEL = "deepseek-v4-pro"
USAGE = SimpleNamespace(input_tokens=11, output_tokens=3, total_tokens=14)


def _item(**fields):
    return SimpleNamespace(**fields, model_dump=lambda **_kwargs: copy.deepcopy(fields))


def _reasoning(text="think"):
    return _item(
        type="reasoning",
        id="rs_1",
        summary=[],
        content=[{"type": "reasoning_text", "text": text}],
    )


def _function_call(call_id="call_1"):
    return _item(
        type="function_call",
        id="fc_1",
        call_id=call_id,
        name="no_such_tool",
        arguments='{"a": "x"}',
    )


def _message(text="done"):
    return _item(
        type="message",
        id="msg_1",
        role="assistant",
        content=[{"type": "output_text", "text": text}],
    )


def _response(*items):
    text = "".join(
        part["text"]
        for item in items
        if item.type == "message"
        for part in item.content
    )
    return SimpleNamespace(
        id="resp_1", output=list(items), output_text=text, usage=USAGE
    )


def _events(response):
    """The stream that carries a complete response."""
    for item in response.output:
        yield SimpleNamespace(type="response.output_item.added", item=item)
        fields = item.model_dump()
        if item.type == "reasoning":
            for part in fields["content"]:
                yield SimpleNamespace(
                    type="response.reasoning_text.delta", delta=part["text"]
                )
        elif item.type == "message":
            for part in fields["content"]:
                yield SimpleNamespace(
                    type="response.output_text.delta", delta=part["text"]
                )
        elif item.type == "function_call":
            yield SimpleNamespace(
                type="response.function_call_arguments.delta",
                item_id=item.id,
                delta=item.arguments,
            )
        yield SimpleNamespace(type="response.output_item.done", item=item)
    yield SimpleNamespace(type="response.completed", response=response)


@pytest.fixture
def turn(monkeypatch):
    monkeypatch.setenv("UAGENT_PROVIDER", "deepseek")
    monkeypatch.setenv("UAGENT_RESPONSES", "1")
    monkeypatch.setenv("UAGENT_DEEPSEEK_TOOL_SEARCH", "off")
    monkeypatch.setattr(core_mod, "tools_enabled", True)
    monkeypatch.setattr(tools, "get_tool_specs", lambda: [copy.deepcopy(SPEC)])
    monkeypatch.setattr(llm_errors.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(
        "uagent.runtime.round_identity.CredentialStoreWorkspaceKeyProvider",
        lambda: DeterministicTestWorkspaceKeyProvider(),
    )
    older_adapter = uagent_llm.run_legacy_provider_outcome

    def run(*steps, registry=True, model=MODEL, **core_attributes):
        monkeypatch.setenv("UAGENT_PROVIDER_REGISTRY", "" if registry else "off")
        older: list[bool] = []

        def counted_adapter(**kwargs):
            older.append(True)
            return older_adapter(**kwargs)

        monkeypatch.setattr(uagent_llm, "run_legacy_provider_outcome", counted_adapter)
        calls: list[dict] = []
        pending = list(steps)

        def create(**kwargs):
            calls.append(copy.deepcopy(kwargs))
            step = pending.pop(0) if pending else _response(_message())
            if isinstance(step, BaseException):
                raise step
            return _events(step) if kwargs.get("stream") else step

        client = SimpleNamespace(responses=SimpleNamespace(create=create))
        core = _Core()
        vars(core).update(core_attributes)
        monkeypatch.setattr(core_mod, "responses_state", core.responses_state)
        history = [{"role": "user", "content": "hello"}]
        uagent_llm.run_llm_rounds(
            "deepseek",
            client,
            model,
            history,
            core=core,
            make_client_fn=lambda _core: ("deepseek", client, model),
            append_result_to_outfile_fn=lambda _text: None,
            try_open_images_from_text_fn=lambda _text: None,
        )
        assert bool(older) is not registry
        return SimpleNamespace(calls=calls, history=history, core=core)

    return run


@pytest.fixture(params=["1", "0"], ids=["streaming", "complete"])
def streaming(monkeypatch, request):
    monkeypatch.setenv("UAGENT_STREAMING", request.param)
    return request.param == "1"


def _request(call):
    # The two rounds spell "do not stream" differently.
    return {key: value for key, value in call.items() if key != "stream"}


@pytest.mark.parametrize("reasoning", ["", "off", "minimal", "low", "medium", "xhigh"])
def test_the_responses_request_is_unchanged(monkeypatch, turn, streaming, reasoning):
    monkeypatch.setenv("UAGENT_REASONING", reasoning)
    monkeypatch.setenv("UAGENT_VERBOSITY", "medium")

    def steps():
        return (_response(_reasoning(), _function_call()),)

    older = turn(*steps(), registry=False)
    current = turn(*steps())

    assert len(current.calls) == 2
    assert [_request(c) for c in current.calls] == [_request(c) for c in older.calls]
    assert bool(current.calls[0].get("stream")) is streaming
    assert current.core.labels == older.core.labels
    assert _wire(current.history) == _wire(older.history)
    assert (
        current.core._last_responses_usage["output_tokens"]
        == older.core._last_responses_usage["output_tokens"]
    )


@pytest.mark.parametrize("registry", [True, False])
@pytest.mark.parametrize(
    ("reasoning", "sent"),
    [
        ("off", {"effort": "none"}),
        ("none", {"effort": "none"}),
        # DeepSeek decides; it reasons by default.
        ("", None),
    ],
)
def test_reasoning_off_is_sent(monkeypatch, turn, streaming, registry, reasoning, sent):
    monkeypatch.setenv("UAGENT_REASONING", reasoning)

    result = turn(registry=registry)

    assert result.calls[0].get("reasoning") == sent
    assert result.core.labels == []


@pytest.mark.parametrize("registry", [True, False])
def test_the_reasoning_of_a_tool_call_is_sent_back(turn, streaming, registry):
    result = turn(_response(_reasoning(), _function_call()), registry=registry)

    replayed = result.calls[1]["input"][1:]
    assert [item["type"] for item in replayed] == [
        "reasoning",
        "function_call",
        "function_call_output",
    ]
    assert replayed[0]["content"] == [{"type": "reasoning_text", "text": "think"}]
    assert {item["call_id"] for item in replayed[1:]} == {"call_1"}


def test_the_reasoning_is_shown_while_it_arrives(monkeypatch, turn):
    monkeypatch.setenv("UAGENT_STREAMING", "1")
    shown = []

    turn(
        _response(_reasoning(), _message("answer")),
        print_stream_delta=lambda text: shown.append(("answer", text)),
        print_reasoning_delta=lambda text: shown.append(("reasoning", text)),
    )

    kinds = [kind for kind, text in shown if text.strip()]
    assert kinds == ["reasoning", "answer"]
    assert "[DeepSeek Reasoning]" in shown[0][1]


def test_a_found_tool_reaches_the_model(monkeypatch, turn, streaming):
    monkeypatch.setenv("UAGENT_DEEPSEEK_TOOL_SEARCH", "native")
    monkeypatch.setattr(
        "uagent.runtime.tool_discovery.deepseek_responses_tool_search_enabled",
        lambda *_args, **_kwargs: True,
    )
    monkeypatch.setattr(
        tools, "get_tool_catalog", lambda **_kwargs: [{"name": "read_file"}]
    )
    search = _item(
        type="tool_search_call",
        id="ts_1",
        call_id="search_1",
        execution="client",
        arguments={"query": "a tool"},
    )

    result = turn(_response(_reasoning(), search), model="deepseek-flash")

    replayed = result.calls[1]["input"][1:]
    assert [item["type"] for item in replayed] == [
        "reasoning",
        "tool_search_call",
        "tool_search_output",
    ]
    assert [tool["name"] for tool in replayed[2]["tools"]] == ["read_file"]


def test_a_tool_found_twice_is_sent_once(monkeypatch, turn, streaming, capsys):
    """DeepSeek answers 400 "Tool names must be unique" otherwise."""
    monkeypatch.setenv("UAGENT_DEEPSEEK_TOOL_SEARCH", "native")
    monkeypatch.setenv("UAGENT_SHOW_TOOL_RESULTS", "2")
    monkeypatch.setattr(
        "uagent.runtime.tool_discovery.deepseek_responses_tool_search_enabled",
        lambda *_args, **_kwargs: True,
    )
    names = ["python_exec", "git_ops", "cmd_exec_json", "mcp_ext_mine"]
    specs = [
        {**copy.deepcopy(SPEC), "function": {**SPEC["function"], "name": name}}
        for name in names
    ]
    monkeypatch.setattr(tools, "get_tool_specs", lambda: copy.deepcopy(specs))
    monkeypatch.setattr(
        "uagent.runtime.identity_context.EXTERNAL_TOOL_PREFIX", "mcp_ext_"
    )
    found = {"git": ["git_ops", "mcp_ext_mine"], "shell": ["git_ops", "cmd_exec_json"]}
    monkeypatch.setattr(
        tools,
        "get_tool_catalog",
        lambda *, query, **_kwargs: [{"name": name} for name in found[query]],
    )

    def search(number, query):
        item = _item(
            type="tool_search_call",
            id=f"ts_{number}",
            call_id=f"twice_{number}",
            execution="client",
            arguments={"query": query},
        )
        return _response(_reasoning(), item)

    result = turn(
        search(1, "git"),
        search(2, "shell"),
        search(3, "git"),
        model="deepseek-flash",
    )

    request = result.calls[3]
    outputs = [
        [tool["name"] for tool in item["tools"]]
        for item in request["input"]
        if item.get("type") == "tool_search_output"
    ]
    # Earlier results never change, so the prompt cache stays valid.
    assert outputs == [["git_ops"], ["cmd_exec_json"], []]
    defined = [tool["name"] for tool in request["tools"] if tool.get("name")]
    defined += [name for output in outputs for name in output]
    assert len(defined) == len(set(defined))
    assert set(names) <= set(defined)
    # The console names the tool that the model used.
    shown = capsys.readouterr()
    assert "tool_search" in shown.out + shown.err
    assert "tool_catalog" not in shown.out + shown.err


def test_only_the_search_of_the_model_is_shown_as_tool_search():
    from uagent.runtime.tool_discovery import (
        displayed_tool_name,
        note_client_tool_search,
    )

    note_client_tool_search("shown_1")
    assert displayed_tool_name("tool_catalog", "shown_1") == "tool_search"
    assert displayed_tool_name("tool_catalog", "shown_2") == "tool_catalog"
    assert displayed_tool_name("tool_catalog", None) == "tool_catalog"
    assert displayed_tool_name("git_ops", "shown_1") == "git_ops"


def test_output_items_are_replayed_only_with_all_their_calls():
    call = {"type": "function_call", "call_id": "call_1"}
    reasoning = {"type": "reasoning"}
    kept = {"tool_calls": [{"id": "call_1"}]}

    assert can_replay_output_items([reasoning, call], kept)
    assert can_replay_output_items([reasoning], {"content": "done"})
    # The conversation no longer contains the call, or contains another one.
    assert not can_replay_output_items([reasoning, call], {"content": "done"})
    assert not can_replay_output_items([reasoning], kept)
    assert not can_replay_output_items([{"type": "tool_search_call"}], {})
    assert not can_replay_output_items(None, kept)


@pytest.mark.parametrize(
    ("provider", "with_call", "without_call"),
    [
        ("deepseek", True, True),
        ("mimo", True, False),
        ("zai", True, False),
        ("novita", False, False),
        ("openai", False, False),
    ],
)
def test_only_documented_providers_get_their_reasoning_back(
    provider, with_call, without_call
):
    messages = [
        {
            "role": "assistant",
            "content": "",
            "reasoning_content": "think",
            "tool_calls": [{"id": "call_1"}],
        },
        {"role": "assistant", "content": "done", "reasoning_content": "think"},
    ]

    sent = project_messages_for_provider(
        messages, provider=provider, use_responses_api=False
    )
    over_responses = project_messages_for_provider(
        messages, provider=provider, use_responses_api=True
    )

    assert ["reasoning_content" in item for item in sent] == [with_call, without_call]
    assert not any("reasoning_content" in item for item in over_responses)
    assert all("reasoning_content" in item for item in messages)


def test_the_messages_api_does_not_get_the_chat_field(monkeypatch):
    monkeypatch.setenv("UAGENT_DEEPSEEK_API", "messages")
    message = {"role": "assistant", "content": "done", "reasoning_content": "think"}

    (sent,) = project_messages_for_provider(
        [message], provider="deepseek", use_responses_api=False
    )

    assert "reasoning_content" not in sent


def test_a_saved_tool_call_loses_the_fields_of_the_stream_event():
    function = {"name": "no_such_tool", "arguments": "{}"}
    call = {"id": "call_1", "type": "function", "function": function}
    stored = {
        **call,
        "index": 0,
        "tool_call_id": "call_1",
        "name": "no_such_tool",
        "arguments": "{}",
        "validated_arguments": {},
    }

    (sent,) = project_messages_for_provider(
        [{"role": "assistant", "content": "", "tool_calls": [stored]}],
        provider="openai",
        use_responses_api=False,
    )

    assert sent["tool_calls"] == [call]


@pytest.mark.parametrize("registry", [False, True])
def test_deepseek_goes_on_after_an_image(turn, streaming, registry):
    call = _function_call()
    call.name = "generate_image"

    result = turn(_response(call), registry=registry)

    assert len(result.calls) == 2
