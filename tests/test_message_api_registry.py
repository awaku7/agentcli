"""The Messages API of other providers and Bedrock's Converse API on the registry.

Each comparison sends the same conversation through the registry and through the
older round.
"""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace

import pytest

from tests.test_claude_registry import (
    REPLIES,
    _response,
    _specs,
    _text,
    _thinking,
    _tool_use,
)
from tests.test_registry_chat_parity import APIStatusError, _Core, _wire
from uagent import core as core_mod
from uagent import llm_errors, tools, uagent_llm
from uagent.providers import llm_bedrock_converse
from uagent.runtime import tool_discovery
from uagent.runtime.round_identity import DeterministicTestWorkspaceKeyProvider

MODEL = "claude-opus-4-5"
API_SETTINGS = {
    "openrouter": "UAGENT_OPENROUTER_API",
    "deepseek": "UAGENT_DEEPSEEK_API",
    "bedrock": "UAGENT_BEDROCK_API",
}
MESSAGES = sorted(API_SETTINGS)
PNG = "data:image/png;base64,iVBORw0KGgo="


class ClientError(Exception):
    """Shaped like botocore.exceptions.ClientError."""

    def __init__(self, status, code, message):
        super().__init__(f"An error occurred ({code}): {message}")
        self.response = {
            "Error": {"Code": code, "Message": message},
            "ResponseMetadata": {"HTTPStatusCode": status, "HTTPHeaders": {}},
        }


def _content(*blocks, stop="end_turn"):
    return {
        "output": {"message": {"role": "assistant", "content": list(blocks)}},
        "stopReason": stop,
        "usage": {
            "inputTokens": 11,
            "outputTokens": 3,
            "totalTokens": 14,
            "cacheReadInputTokens": 5,
        },
    }


def _use(name="no_such_tool", call_id="tooluse_1", **values):
    return {"toolUse": {"toolUseId": call_id, "name": name, "input": values}}


def _reasoning():
    text = {"text": "let me see", "signature": "signed"}
    return {"reasoningContent": {"reasoningText": text}}


def _events(response):
    """The stream that carries ``response``."""
    events = [{"messageStart": {"role": "assistant"}}]
    for index, block in enumerate(response["output"]["message"]["content"]):
        place = {"contentBlockIndex": index}
        deltas = []
        if "text" in block:
            deltas = [{"text": block["text"]}]
        elif "toolUse" in block:
            use = block["toolUse"]
            start = {"toolUse": {k: use[k] for k in ("toolUseId", "name")}}
            events.append({"contentBlockStart": {**place, "start": start}})
            deltas = [{"toolUse": {"input": json.dumps(use["input"])}}]
        else:
            reasoning = block["reasoningContent"]["reasoningText"]
            deltas = [
                {"reasoningContent": {key: value}} for key, value in reasoning.items()
            ]
        events += [{"contentBlockDelta": {**place, "delta": d}} for d in deltas]
        events.append({"contentBlockStop": place})
    events.append({"messageStop": {"stopReason": response["stopReason"]}})
    events.append({"metadata": {"usage": response["usage"]}})
    return events


@pytest.fixture
def turn(monkeypatch):
    monkeypatch.setenv("UAGENT_STREAMING", "1")
    for name in (
        "UAGENT_REASONING",
        "UAGENT_RESPONSES",
        "UAGENT_BEDROCK_TOOL_SEARCH",
        *API_SETTINGS.values(),
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(core_mod, "tools_enabled", True)
    monkeypatch.setattr(core_mod, "interrupt_requested", False)
    monkeypatch.setattr(tools, "get_tool_specs", lambda: _specs("no_such_tool"))
    monkeypatch.setattr(uagent_llm, "_LOADED_SINGLE_TOOLS", set())
    monkeypatch.setattr(
        tool_discovery, "anthropic_messages_tool_search_variant", lambda *_a, **_k: None
    )
    monkeypatch.setattr(llm_errors.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(
        "uagent.runtime.round_identity.CredentialStoreWorkspaceKeyProvider",
        lambda: DeterministicTestWorkspaceKeyProvider(),
    )
    older_adapter = uagent_llm.run_legacy_provider_outcome

    def run(
        *steps,
        provider="bedrock",
        api="converse",
        streams=True,
        registry=True,
        messages=None,
        model=MODEL,
        **core_attributes,
    ):
        monkeypatch.setenv("UAGENT_PROVIDER", provider)
        monkeypatch.setenv(API_SETTINGS[provider], api)
        monkeypatch.setenv("UAGENT_PROVIDER_REGISTRY", "" if registry else "off")
        # Every run has to learn by itself what the model refuses.
        for name in ("_MODELS_WITHOUT_LONG_CACHE_TTL", "_MODELS_WITHOUT_CACHE_POINTS"):
            monkeypatch.setattr(llm_bedrock_converse, name, set())
        older: list[bool] = []

        def counted_adapter(**kwargs):
            older.append(True)
            return older_adapter(**kwargs)

        monkeypatch.setattr(uagent_llm, "run_legacy_provider_outcome", counted_adapter)
        calls: list[dict] = []
        pending = list(steps)
        default = _content({"text": "done"}) if api == "converse" else None

        def answer(**kwargs):
            calls.append(copy.deepcopy(kwargs))
            step = pending.pop(0) if pending else default or _response(_text())
            if isinstance(step, BaseException):
                raise step
            return step

        client = SimpleNamespace(messages=SimpleNamespace(create=answer))
        if api == "converse":
            client = SimpleNamespace(converse=answer)
            if streams:
                client.converse_stream = lambda **kwargs: {
                    "stream": iter(_events(answer(**kwargs)))
                }
        core = _Core()
        vars(core).update(core_attributes)
        monkeypatch.setattr(core_mod, "responses_state", core.responses_state)
        history = copy.deepcopy(messages or [{"role": "user", "content": "hello"}])
        files: list[str] = []
        uagent_llm.run_llm_rounds(
            provider,
            client,
            model,
            history,
            core=core,
            make_client_fn=lambda _core: (provider, client, model),
            append_result_to_outfile_fn=files.append,
            try_open_images_from_text_fn=lambda _text: None,
        )
        assert bool(older) is not registry
        return SimpleNamespace(calls=calls, history=history, core=core, files=files)

    return run


def _blocks(history):
    keys = ("_anthropic_content_blocks", "_converse_content_blocks")
    return [[message.get(key) for key in keys] for message in history]


def _usage(core):
    usage = getattr(core, "_last_responses_usage", None) or {}
    return {key: usage[key] for key in usage if type(usage[key]) is int}


def _both(turn, capsys, make_steps=lambda: (), **kwargs):
    """Run both rounds and compare everything a user or the model can see."""
    capsys.readouterr()
    older = turn(*make_steps(), registry=False, **kwargs)
    older.shown = capsys.readouterr().out
    current = turn(*make_steps(), **kwargs)
    current.shown = capsys.readouterr().out
    assert current.calls == older.calls
    assert _wire(current.history) == _wire(older.history)
    assert _blocks(current.history) == _blocks(older.history)
    assert current.shown == older.shown
    assert current.files == older.files
    assert current.core.labels == older.core.labels
    assert _usage(current.core) == _usage(older.core)
    return older, current


CONVERSATION = [
    {"role": "system", "content": "rules"},
    {"role": "user", "content": "first"},
    {"role": "assistant", "content": "reply"},
    {
        "role": "user",
        "content": [
            {"type": "text", "text": "please analyze the design"},
            {"type": "image_url", "image_url": {"url": PNG}},
        ],
    },
]


# --- Messages API


@pytest.mark.parametrize("provider", MESSAGES)
@pytest.mark.parametrize("reply", REPLIES)
def test_a_messages_reply_is_read_the_same_way(turn, capsys, provider, reply):
    _both(
        turn, capsys, lambda: (REPLIES[reply](),), provider=provider, api="messages"
    )


@pytest.mark.parametrize("provider", MESSAGES)
@pytest.mark.parametrize("reasoning", ["", "off", "high", "auto"])
def test_the_messages_request_is_unchanged(
    monkeypatch, turn, capsys, provider, reasoning
):
    monkeypatch.setenv("UAGENT_REASONING", reasoning)
    # These settings belong to OpenRouter's Chat Completions API.
    monkeypatch.setenv("UAGENT_OPENROUTER_MODEL_FALLBACKS", "a/b,c/d")

    _older, current = _both(
        turn, capsys, provider=provider, api="messages", messages=CONVERSATION
    )

    assert set(current.calls[0]) <= {
        "max_tokens",
        "messages",
        "model",
        "output_config",
        "system",
        "temperature",
        "thinking",
        "tools",
    }


@pytest.mark.parametrize("provider", ["openrouter", "bedrock"])
def test_native_tool_search_is_unchanged(monkeypatch, turn, capsys, provider):
    names = ("tool_catalog", "calculator", "read_file", "no_such_tool", "extra_tool")
    monkeypatch.setattr(tools, "get_tool_specs", lambda: _specs(*names))
    monkeypatch.setattr(
        tool_discovery,
        "anthropic_messages_tool_search_variant",
        lambda *_a, **_k: "regex",
    )

    def steps():
        return (_response(_thinking(), _text("looking"), _tool_use()),)

    _older, current = _both(turn, capsys, steps, provider=provider, api="messages")

    assert current.history[1]["_anthropic_content_blocks"]
    assert len(current.calls) == 2


def test_deepseek_tool_search_is_unchanged(monkeypatch, turn, capsys):
    monkeypatch.setattr(
        tools, "get_tool_specs", lambda: _specs("tool_catalog", "no_such_tool")
    )
    monkeypatch.setattr(
        tool_discovery, "deepseek_messages_tool_search_enabled", lambda *_a, **_k: True
    )

    def steps():
        return (_response(_tool_use(name="tool_catalog", input={"query": "x"})),)

    _both(turn, capsys, steps, provider="deepseek", api="messages")


# --- Converse API


CONVERSE_REPLIES = {
    "text": lambda: _content({"text": "answer"}),
    "reasoning": lambda: _content(_reasoning(), {"text": "answer"}),
    "tool": lambda: _content(_use(a="x"), stop="tool_use"),
    "text and tools": lambda: _content(
        {"text": "wait"}, _use(a="x"), _use(call_id="tooluse_2", a="y")
    ),
    "reasoning and tool": lambda: _content(_reasoning(), _use(a="x")),
    "truncated": lambda: _content({"text": "par"}, stop="max_tokens"),
}


@pytest.fixture(params=[True, False], ids=["streaming", "complete"])
def streams(request):
    return request.param


@pytest.mark.parametrize("reply", CONVERSE_REPLIES)
def test_a_converse_reply_is_read_the_same_way(turn, capsys, streams, reply):
    _older, current = _both(
        turn, capsys, lambda: (CONVERSE_REPLIES[reply](),), streams=streams
    )

    assert _usage(current.core)["output_tokens"] == 3


def test_converse_is_the_default_of_bedrock(monkeypatch, turn):
    monkeypatch.setitem(API_SETTINGS, "bedrock", "UAGENT_SOMETHING_ELSE")

    assert len(turn().calls) == 1


def test_the_converse_request_is_unchanged(turn, capsys, streams):
    _both(turn, capsys, messages=CONVERSATION, streams=streams)


def test_signed_reasoning_is_sent_back(turn, capsys, streams):
    _older, current = _both(
        turn, capsys, lambda: (_content(_reasoning(), _use(a="x")),), streams=streams
    )

    assert _reasoning() in current.calls[1]["messages"][1]["content"]


@pytest.mark.parametrize("streams", [True, False])
def test_refused_cache_points_are_left_out(turn, capsys, streams):
    def steps():
        refusal = "cachePoint is not supported by this model"
        return [ClientError(400, "ValidationException", refusal) for _ in range(2)]

    _both(turn, capsys, steps, messages=CONVERSATION, streams=streams)


# --- Both APIs


CASES = [*((name, "messages") for name in MESSAGES), ("bedrock", "converse")]


def _calling(api, times=1, **call):
    """Replies that each make the same call."""
    if api == "converse":
        return [
            _content(
                _use(call["name"], f"tooluse_{i}", **call["input"]), stop="tool_use"
            )
            for i in range(times)
        ]
    return [_response(_tool_use(f"toolu_{i}", **call)) for i in range(times)]


@pytest.mark.parametrize("provider,api", CASES)
def test_the_model_goes_on_after_an_image(turn, capsys, provider, api):
    def steps():
        return _calling(api, name="generate_image", input={"prompt": "a cat"})

    _older, current = _both(turn, capsys, steps, provider=provider, api=api)

    assert len(current.calls) == 2


@pytest.mark.parametrize("provider,api", CASES)
def test_repeated_screen_actions_are_not_a_loop(turn, capsys, provider, api):
    def steps():
        return _calling(api, 8, name="computer", input={"action": "wait"})

    _older, current = _both(turn, capsys, steps, provider=provider, api=api)

    assert len(current.calls) == 9


@pytest.mark.parametrize("provider,api", CASES)
def test_the_web_host_gets_the_same_messages(turn, capsys, provider, api):
    logs = []
    for registry in (False, True):
        logged = []
        turn(
            *_calling(api, name="no_such_tool", input={"a": "x"}),
            provider=provider,
            api=api,
            registry=registry,
            _is_web=True,
            log_message=lambda message, logged=logged: logged.append(
                copy.deepcopy(message)
            ),
        )
        logs.append(logged)

    assert logs[1] == logs[0]
    assert logs[0]


# From here on the registry differs from the older round on purpose.


@pytest.mark.parametrize("provider,api", CASES)
def test_the_same_call_again_and_again_ends_the_turn(turn, provider, api):
    steps = _calling(api, 8, name="no_such_tool", input={"a": "x"})

    current = turn(*steps, provider=provider, api=api)

    assert len(current.calls) == 4
    assert current.core._last_round_reason == "loop_guard"


def _refusal(api, status, code, message):
    if api == "converse":
        return ClientError(status, code, message)
    return APIStatusError(status, message)


@pytest.mark.parametrize("provider,api", CASES)
def test_a_refusal_ends_the_turn(turn, capsys, provider, api):
    refusal = _refusal(api, 403, "AccessDeniedException", "no access")

    current = turn(refusal, provider=provider, api=api)

    assert len(current.calls) == 1
    assert current.core._last_round_reason == "error"
    assert "no access" in capsys.readouterr().out


@pytest.mark.parametrize("provider,api", CASES)
def test_a_busy_service_is_asked_again(turn, provider, api):
    busy = _refusal(api, 429, "ThrottlingException", "Too many requests")

    current = turn(busy, provider=provider, api=api)

    assert len(current.calls) == 2
    assert current.history[-1]["content"] == "done"


@pytest.mark.parametrize("provider,api", CASES)
def test_a_lost_connection_is_tried_once_more(turn, provider, api):
    current = turn(
        *[ConnectionError("reset") for _ in range(3)], provider=provider, api=api
    )

    assert len(current.calls) == 2


@pytest.mark.parametrize("provider,api", CASES)
def test_an_overflow_is_repeated_with_less_history(turn, provider, api):
    call = {
        "id": "call_1",
        "type": "function",
        "function": {"name": "no_such_tool", "arguments": "{}"},
    }
    messages = [
        {"role": "system", "content": "rules"},
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "", "tool_calls": [call]},
        {
            "role": "tool",
            "tool_call_id": "call_1",
            "name": "no_such_tool",
            "content": "x" * 5000,
        },
    ]
    text = "Input is too long for requested model."
    refusal = _refusal(api, 400, "ValidationException", text)

    current = turn(refusal, provider=provider, api=api, messages=messages)

    assert len(current.calls) == 2
    sent = current.calls[1]
    assert "x" * 5000 not in str(sent)
    assert "no_such_tool" not in str(sent["messages"])
    assert "first" in str(sent["messages"][-1])
    assert "x" * 5000 in str(current.history)
