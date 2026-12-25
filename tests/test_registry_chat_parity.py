"""The registry sends what the older round sent, and reads the same replies.

Each case runs the same turn with ``UAGENT_PROVIDER_REGISTRY=off`` and with the
default, and compares the requests and the resulting conversation.
"""

from __future__ import annotations

import copy
import re
import threading
import time
from types import SimpleNamespace

import pytest

import uagent.core as core_mod
from uagent import llm_errors, tools, uagent_llm
from uagent.llm_helpers import LLMWaitInterrupted
from uagent.providers.provider_caps import (
    COLLECTED_CHAT_PROVIDERS,
    REASONING_CHAT_PROVIDERS,
)
from uagent.providers.runtime_registry import supports_provider_runtime
from uagent.runtime.error_renderer import provider_error_label
from uagent.uagent_llm import run_llm_rounds
from tests.test_round_integration_regressions import (
    DeterministicTestWorkspaceKeyProvider,
)

COLLECTED = sorted(COLLECTED_CHAT_PROVIDERS)
REASONING = sorted(REASONING_CHAT_PROVIDERS)
PROVIDERS = COLLECTED + REASONING
SPEC = {
    "type": "function",
    "function": {
        "name": "no_such_tool",
        "description": "A tool.",
        "parameters": {
            "type": "object",
            "properties": {"a": {"type": "string"}, "b": {"type": "integer"}},
            "required": ["a"],
        },
    },
}


class _Core:
    SYSTEM_PROMPT = "sys"
    _is_web = False
    tools_enabled = True

    def __init__(self) -> None:
        self.responses_state: dict = {}
        self.labels: list[str] = []

    def set_status(self, busy, label):
        if label.startswith("LLM:"):
            self.labels.append(label)

    def log_message(self, msg):
        return None

    def sanitize_messages_for_tools(self, messages):
        return messages

    def compress_history_with_llm(self, client, depname, messages, keep_last):
        return messages

    def rewrite_current_log_from_messages(self, messages):
        return None

    def build_tools_system_prompt(self, tool_specs):
        return "tools"


def _reply(content="done", *, tool_calls=None, reasoning=None, choices=True):
    message = SimpleNamespace(
        content=content, tool_calls=tool_calls, reasoning_content=reasoning
    )
    return SimpleNamespace(
        choices=(
            [SimpleNamespace(message=message, finish_reason="stop")] if choices else []
        ),
        usage=SimpleNamespace(prompt_tokens=11, completion_tokens=3, total_tokens=14),
    )


def _call(arguments, *, call_id="call_1", name="no_such_tool", index=0):
    return SimpleNamespace(
        index=index,
        id=call_id,
        type="function",
        function=SimpleNamespace(name=name, arguments=arguments),
    )


def _chunks(reply):
    """The stream that carries the parts of a complete reply."""

    def chunk(*, content=None, tool_calls=None, reasoning=None, usage=None, choices=1):
        delta = SimpleNamespace(
            content=content, tool_calls=tool_calls, reasoning_content=reasoning
        )
        return SimpleNamespace(
            choices=[SimpleNamespace(delta=delta)] * choices, usage=usage
        )

    message = reply.choices[0].message
    if message.reasoning_content:
        yield chunk(reasoning=message.reasoning_content[:3])
        yield chunk(reasoning=message.reasoning_content[3:])
    if message.content:
        yield chunk(content=message.content[:2])
        yield chunk(content=message.content[2:])
    for index, call in enumerate(message.tool_calls or []):
        arguments = call.function.arguments or ""
        name = call.function.name
        yield chunk(
            tool_calls=[_call(arguments[:4], call_id=call.id, name=name, index=index)]
        )
        yield chunk(
            tool_calls=[_call(arguments[4:], call_id=None, name=None, index=index)]
        )
    yield chunk(usage=reply.usage, choices=0)


@pytest.fixture
def turn(monkeypatch):
    monkeypatch.setenv("UAGENT_STREAMING", "1")
    monkeypatch.setenv("UAGENT_RESPONSES", "0")
    monkeypatch.setattr(core_mod, "tools_enabled", True)
    monkeypatch.setattr(tools, "get_tool_specs", lambda: [copy.deepcopy(SPEC)])
    monkeypatch.setattr(llm_errors.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(
        "uagent.runtime.round_identity.CredentialStoreWorkspaceKeyProvider",
        lambda: DeterministicTestWorkspaceKeyProvider(),
    )
    older_round = uagent_llm.call_legacy_openai_compatible_outcome
    older_adapter = uagent_llm.run_legacy_provider_outcome

    def run(provider, *steps, registry, messages=None, **core_attributes):
        monkeypatch.setenv("UAGENT_PROVIDER_REGISTRY", "" if registry else "off")
        older: list[bool] = []

        def counted(**kwargs):
            older.append(True)
            return older_round(**kwargs)

        def counted_adapter(**kwargs):
            if kwargs["provider"] in REASONING_CHAT_PROVIDERS:
                older.append(True)
            return older_adapter(**kwargs)

        monkeypatch.setattr(
            uagent_llm, "call_legacy_openai_compatible_outcome", counted
        )
        monkeypatch.setattr(uagent_llm, "run_legacy_provider_outcome", counted_adapter)
        calls: list[dict] = []
        pending = list(steps)

        def create(**kwargs):
            calls.append(copy.deepcopy(kwargs))
            step = pending.pop(0) if pending else _reply()
            if isinstance(step, BaseException):
                raise step
            if not kwargs.get("stream") or not hasattr(step, "choices"):
                return step
            return _chunks(step)

        client = SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=create))
        )
        core = _Core()
        vars(core).update(core_attributes)
        monkeypatch.setattr(core_mod, "responses_state", core.responses_state)
        history = copy.deepcopy(messages or [{"role": "user", "content": "hello"}])
        run_llm_rounds(
            provider,
            client,
            "some-model",
            history,
            core=core,
            make_client_fn=lambda _core: (provider, client, "some-model"),
            append_result_to_outfile_fn=lambda _text: None,
            try_open_images_from_text_fn=lambda _text: None,
        )
        # Only the switched-off registry may use the older round.
        assert bool(older) is not registry
        return SimpleNamespace(calls=calls, history=history, core=core)

    return run


def _both(turn, provider, make_steps=lambda: (), **kwargs):
    older = turn(provider, *make_steps(), registry=False, **kwargs)
    current = turn(provider, *make_steps(), registry=True, **kwargs)
    return older, current


def _wire(history):
    """A stored conversation without the generated call IDs."""
    kept = []
    for message in history:
        item = {
            key: value
            for key, value in message.items()
            if key in {"role", "content", "name", "tool_calls", "reasoning_content"}
        }
        if item.get("tool_calls"):
            item["tool_calls"] = [call["function"] for call in item["tool_calls"]]
        kept.append(item)
    return kept


MESSAGES = {
    "plain": [{"role": "user", "content": "hello"}],
    "history": [
        {"role": "system", "content": "one"},
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "reply", "reasoning_content": "hidden"},
        {"role": "system", "content": "two"},
        {"role": "user", "content": "second"},
    ],
    "image": [
        {
            "role": "user",
            "content": [
                {"type": "input_text", "text": "look"},
                {"type": "input_image", "image_url": "data:image/png;base64,AA=="},
            ],
        }
    ],
    "video": [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "watch"},
                {"type": "input_video", "input_video": {"data": "AA=="}},
            ],
        }
    ],
}
SETTINGS = {
    "defaults": {},
    "sampling": {
        "UAGENT_TEMPERATURE": "0.7",
        "UAGENT_TOP_P": "0.9",
        "UAGENT_VERBOSITY": "medium",
    },
    "provider temperature": {
        "UAGENT_TEMPERATURE": "0.7",
        "UAGENT_SAKURA_TEMPERATURE": "0.4",
    },
    "bad temperature": {"UAGENT_TEMPERATURE": "warm"},
    "reasoning": {"UAGENT_REASONING": "high"},
    "reasoning off": {"UAGENT_REASONING": "off"},
    "reasoning unknown": {"UAGENT_REASONING": "none"},
    "token limit": {"UAGENT_MAX_TOKENS": "500"},
    "provider sampling": {
        f"UAGENT_{name.upper()}_{key}": value
        for name in REASONING
        for key, value in {
            "TEMPERATURE": "0.3",
            "TOP_P": "0.8",
            "PRESENCE_PENALTY": "0.1",
            "FREQUENCY_PENALTY": "0.2",
        }.items()
    },
    "reasoning auto": {"UAGENT_REASONING": "auto"},
    "llama options": {
        "UAGENT_LLAMA_CPP_TOP_K": "40",
        "UAGENT_LLAMA_CPP_MIN_P": "0.05",
        "UAGENT_LLAMA_CPP_REPEAT_PENALTY": "1.1",
        "UAGENT_LLAMA_CPP_GRAMMAR": "root ::= object",
    },
}


@pytest.fixture(params=["1", "0"], ids=["streaming", "complete"])
def streaming(monkeypatch, request, turn):
    monkeypatch.setenv("UAGENT_STREAMING", request.param)
    return request.param == "1"


@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize("settings", SETTINGS)
@pytest.mark.parametrize("messages", MESSAGES)
def test_the_request_is_unchanged(
    monkeypatch, turn, streaming, provider, settings, messages
):
    for name, value in SETTINGS[settings].items():
        monkeypatch.setenv(name, value)

    older, current = _both(turn, provider, messages=MESSAGES[messages])

    assert current.calls == older.calls
    assert len(current.calls) == 1
    assert bool(current.calls[0].get("stream")) is (streaming and provider in REASONING)
    if provider in REASONING:
        assert current.core.labels == older.core.labels


@pytest.mark.parametrize("provider", REASONING)
@pytest.mark.parametrize("effort", ["minimal", "low", "medium", "high", "max", "auto"])
def test_the_reasoning_effort_is_unchanged(monkeypatch, turn, provider, effort):
    monkeypatch.setenv("UAGENT_REASONING", effort)
    hard_task = "Analyze the root cause of this bug step by step and design a fix."

    older, current = _both(
        turn, provider, messages=[{"role": "user", "content": hard_task}]
    )

    assert current.calls == older.calls
    assert current.core.labels == older.core.labels


def test_every_tool_is_offered(monkeypatch, turn):
    specs = []
    for number in range(130):
        spec = copy.deepcopy(SPEC)
        spec["function"]["name"] = f"tool_{number}"
        specs.append(spec)
    monkeypatch.setattr(tools, "get_tool_specs", lambda: copy.deepcopy(specs))

    older, current = _both(turn, "novita")

    assert current.calls == older.calls
    assert len(current.calls[0]["tools"]) == 130


@pytest.mark.parametrize("provider", PROVIDERS)
def test_the_request_without_tools_is_unchanged(monkeypatch, turn, provider):
    monkeypatch.setattr(core_mod, "tools_enabled", False)

    older, current = _both(turn, provider)

    assert current.calls == older.calls
    assert "tools" not in current.calls[0]
    assert "tool_choice" not in current.calls[0]


REPLIES = {
    "tool call": lambda: _reply(None, tool_calls=[_call('{"a": "x"}')]),
    "two calls": lambda: _reply(
        "wait",
        tool_calls=[_call('{"a": "x"}'), _call('{"a": "y"}', call_id="call_2")],
        reasoning="thinking",
    ),
    "mapping arguments": lambda: _reply(None, tool_calls=[_call({"a": "日本"})]),
    "no arguments": lambda: _reply(None, tool_calls=[_call(None)]),
    "broken arguments": lambda: _reply(None, tool_calls=[_call('{"a": ')]),
    "no id": lambda: _reply(None, tool_calls=[_call('{"a": "x"}', call_id=None)]),
    "call in text": lambda: _reply('[TOOL_CALLS] no_such_tool{"a": "x"}'),
    "text parts": lambda: _reply([{"type": "text", "text": "a"}, "b"]),
    "reasoning": lambda: _reply("answer", reasoning="thinking"),
}


# A stream has no form for these.
COMPLETE_ONLY = {"mapping arguments", "text parts", "no arguments"}


@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize("reply", REPLIES)
def test_the_reply_is_read_the_same_way(turn, streaming, provider, reply):
    if streaming and provider in REASONING and reply in COMPLETE_ONLY:
        pytest.skip("not a streamed reply")

    older, current = _both(turn, provider, lambda: (REPLIES[reply](),))

    assert _wire(current.history) == _wire(older.history)
    assert len(current.calls) == len(older.calls)
    assert current.core._last_responses_usage["input_tokens"] == 11


@pytest.mark.parametrize("provider", REASONING)
def test_translated_replies_are_stored_the_same_way(
    monkeypatch, turn, streaming, provider
):
    monkeypatch.setattr(
        uagent_llm,
        "load_translate_config",
        lambda: SimpleNamespace(to_llm="", from_llm="ja"),
    )
    monkeypatch.setattr(
        "uagent.llm_round_helpers.translate_text",
        lambda text, **_kwargs: (f"<{text}>", ""),
    )

    def steps():
        return (_reply("wait", tool_calls=[_call('{"a": "x"}')]), _reply("done"))

    older, current = _both(turn, provider, steps)

    assert _wire(current.history) == _wire(older.history)
    replies = [m["content"] for m in current.history if m["role"] == "assistant"]
    assert replies == ["<wait>", "<done>"]


@pytest.mark.parametrize("provider", PROVIDERS)
def test_the_request_after_a_tool_call_is_unchanged(turn, streaming, provider):
    def steps():
        return (_reply("wait", tool_calls=[_call('{"a": "x"}')], reasoning="think"),)

    older, current = _both(turn, provider, steps)

    assert len(current.calls) == 2
    assert current.calls == older.calls


@pytest.mark.parametrize("provider", PROVIDERS)
def test_the_turn_after_an_image_is_unchanged(turn, provider):
    def steps():
        call = _call('{"prompt": "a cat"}', name="generate_image")
        return (_reply("", tool_calls=[call]),)

    older, current = _both(turn, provider, steps)

    assert len(current.calls) == len(older.calls)
    assert _wire(current.history) == _wire(older.history)
    # These have always commented on the image.
    assert len(current.calls) == (2 if provider in REASONING else 1)


@pytest.mark.parametrize("provider", REASONING)
def test_the_usage_is_counted_the_same_way(turn, streaming, provider):
    def steps():
        reply = _reply("answer")
        reply.usage = {
            "prompt_tokens": 100,
            "completion_tokens": 20,
            "total_tokens": 120,
            "cached_tokens": 30,
            "prompt_tokens_details": {"cache_write_tokens": 5},
            "completion_tokens_details": {"reasoning_tokens": 7},
        }
        return (reply,)

    older, current = _both(turn, provider, steps)

    counts = [
        {
            key: value
            for key, value in result.core._last_responses_usage.items()
            if key.endswith("_tokens")
        }
        for result in (older, current)
    ]
    assert counts[1] == counts[0]
    assert counts[0]["output_tokens"] == 20


@pytest.mark.parametrize("provider", ["llama_cpp", "novita", "zai"])
def test_generated_call_ids_differ_between_rounds(turn, streaming, provider):
    def steps():
        return tuple(
            _reply(None, tool_calls=[_call(f'{{"a": "{n}"}}', call_id=None)])
            for n in range(2)
        )

    current = turn(provider, *steps(), registry=True)

    ids = [
        call["id"]
        for message in current.history
        for call in message.get("tool_calls") or []
    ]
    assert len(ids) == len(set(ids)) == 2


@pytest.mark.parametrize("provider", ["llama_cpp", "vercel"])
def test_an_interrupted_wait_ends_the_turn_without_a_second_request(turn, provider):
    older, current = _both(
        turn, provider, lambda: (LLMWaitInterrupted("stop requested"),)
    )

    assert len(current.calls) == len(older.calls) == 1
    assert _wire(current.history) == _wire(older.history)


@pytest.mark.parametrize("provider", PROVIDERS)
def test_the_provider_is_on_the_registry(provider):
    assert supports_provider_runtime(provider)


def _shown(turn, provider, step, *, registry):
    """What a turn prints, as (kind, text) pairs."""
    shown: list[tuple[str, str]] = []
    turn(
        provider,
        step,
        registry=registry,
        print_stream_delta=lambda text: shown.append(("answer", text)),
        print_reasoning_delta=lambda text: shown.append(("reasoning", text)),
    )
    return shown


@pytest.mark.parametrize("provider", REASONING)
@pytest.mark.parametrize("reasoning_mode", ["high", "auto"])
@pytest.mark.parametrize(
    "reply",
    [
        lambda: _reply("answer", reasoning="thinking"),
        lambda: _reply("line\n", reasoning="thinking"),
        lambda: _reply("answer"),
        lambda: _reply(None, tool_calls=[_call('{"a": "x"}')], reasoning="thinking"),
    ],
    ids=["answer", "closed line", "no reasoning", "tool call"],
)
def test_the_stream_is_shown_the_same_way(
    monkeypatch, turn, provider, reasoning_mode, reply
):
    monkeypatch.setenv("UAGENT_REASONING", reasoning_mode)

    older = _shown(turn, provider, reply(), registry=False)
    current = _shown(turn, provider, reply(), registry=True)

    # The older round labelled the reasoning of MiMo and Z.AI as DeepSeek's.
    label = re.compile(r"\[[^\]]+ Reasoning\]")
    assert [(kind, label.sub("[]", text)) for kind, text in current] == [
        (kind, label.sub("[]", text)) for kind, text in older
    ]
    labels = {match for _kind, text in current for match in label.findall(text)}
    assert labels <= {f"[{provider_error_label(provider)} Reasoning]"}


@pytest.mark.parametrize("provider", REASONING)
def test_reasoning_under_the_newer_name_is_shown(turn, provider):
    delta = SimpleNamespace(content=None, tool_calls=None, reasoning="thinking")
    stream = iter(
        [SimpleNamespace(choices=[SimpleNamespace(delta=delta)], usage=None)]
        + list(_chunks(_reply("answer")))
    )

    shown = _shown(turn, provider, stream, registry=True)

    assert any(kind == "reasoning" and "thinking" in text for kind, text in shown)


@pytest.fixture
def stop_requested(monkeypatch):
    def request_stop():
        with core_mod.interrupt_lock:
            core_mod.interrupt_requested = True

    monkeypatch.setattr(core_mod, "interrupt_requested", False)
    return request_stop


def test_stop_does_not_wait_for_a_silent_stream(turn, stop_requested):
    release = threading.Event()
    closed = threading.Event()

    def stream():
        try:
            yield from list(_chunks(_reply("partial")))[:1]
            stop_requested()
            release.wait(30)
            yield from _chunks(_reply("late"))
        finally:
            closed.set()

    started = time.monotonic()
    try:
        current = turn("novita", stream(), registry=True)
        waited = time.monotonic() - started
    finally:
        release.set()

    assert waited < 10
    assert len(current.calls) == 1
    assert "late" not in str(current.history)
    # The abandoned reader closes the connection as soon as it wakes up.
    assert closed.wait(10)


def test_a_broken_stream_is_requested_once_more(turn):
    def broken():
        yield from list(_chunks(_reply("partial")))[:1]
        raise ConnectionResetError("reset")

    current = turn("together", broken(), _reply("done"), registry=True)

    assert len(current.calls) == 2
    assert current.history[-1]["content"] == "done"


class APIStatusError(Exception):
    """Shaped like the errors of zai-sdk and the Together SDK."""

    def __init__(self, status_code, message):
        super().__init__(message)
        self.status_code = status_code
        self.response = SimpleNamespace(
            status_code=status_code, text=message, headers={}
        )


def test_zai_without_tools_support_is_asked_without_tools(turn):
    current = turn(
        "zai", APIStatusError(400, "model does not support tools"), registry=True
    )

    assert "tools" in current.calls[0]
    assert "tools" not in current.calls[1]
    assert "tool_choice" not in current.calls[1]


def test_zai_without_thinking_support_is_asked_without_it(monkeypatch, turn):
    monkeypatch.setenv("UAGENT_REASONING", "high")
    refused = APIStatusError(400, "model does not support thinking")

    current = turn(
        "zai", refused, _reply(None, tool_calls=[_call("{}")]), registry=True
    )

    assert current.calls[0]["thinking"] == {"type": "enabled"}
    # The rounds that follow do not ask for it again.
    assert [call["thinking"] for call in current.calls[1:]] == [
        {"type": "disabled"},
        {"type": "disabled"},
    ]
    assert "extra_body" not in current.calls[1]


def test_an_unanswered_tool_call_is_dropped_when_zai_refuses_it(turn):
    call = {
        "id": "call_1",
        "type": "function",
        "function": {"name": "no_such_tool", "arguments": "{}"},
    }
    messages = [
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "wait", "tool_calls": [call]},
        {"role": "user", "content": "second"},
    ]
    refused = APIStatusError(400, "insufficient tool messages following tool_calls")

    current = turn("zai", refused, registry=True, messages=messages)

    assert any("tool_calls" in message for message in current.calls[0]["messages"])
    assert not any("tool_calls" in message for message in current.calls[1]["messages"])


@pytest.mark.parametrize("provider", REASONING)
def test_other_refusals_end_the_turn(turn, provider):
    current = turn(provider, APIStatusError(400, "bad field"), registry=True)

    assert len(current.calls) == 1


def test_sarashina_gets_its_reasoning_back(monkeypatch, turn):
    monkeypatch.setenv("UAGENT_STREAMING", "0")

    def steps():
        return (_reply(None, tool_calls=[_call('{"a": "x"}')], reasoning="opaque=="),)

    older, current = _both(turn, "sarashina", steps)

    for result in (older, current):
        replies = [m for m in result.calls[1]["messages"] if m["role"] == "assistant"]
        assert [message.get("reasoning") for message in replies] == ["opaque=="]


@pytest.mark.parametrize("provider", ["deepseek", "mimo", "zai"])
@pytest.mark.parametrize("registry", [True, False])
def test_the_reasoning_of_a_tool_call_is_sent_back(
    monkeypatch, turn, streaming, provider, registry
):
    monkeypatch.setenv("UAGENT_REASONING", "high")

    result = turn(
        provider,
        _reply(None, tool_calls=[_call('{"a": "x"}')], reasoning="thinking"),
        registry=registry,
    )

    replies = [m for m in result.calls[1]["messages"] if m["role"] == "assistant"]
    assert [m.get("reasoning_content") for m in replies] == ["thinking"]


@pytest.mark.parametrize("provider", ["deepseek", "mimo"])
def test_a_history_without_reasoning_is_continued_without_it(
    monkeypatch, turn, provider
):
    monkeypatch.setenv("UAGENT_REASONING", "high")
    refused = APIStatusError(
        400, "The reasoning_content in the thinking mode must be passed back to the API"
    )

    result = turn(
        provider, refused, _reply(None, tool_calls=[_call("{}")]), registry=True
    )

    assert [call["extra_body"]["thinking"]["type"] for call in result.calls] == [
        "enabled",
        "disabled",
        "disabled",
    ]
