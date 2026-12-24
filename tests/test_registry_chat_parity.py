"""The registry sends what the older round sent, and reads the same replies.

Each case runs the same turn with ``UAGENT_PROVIDER_REGISTRY=off`` and with the
default, and compares the requests and the resulting conversation.
"""

from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest

import uagent.core as core_mod
from uagent import llm_errors, tools, uagent_llm
from uagent.llm_helpers import LLMWaitInterrupted
from uagent.providers.provider_caps import COLLECTED_CHAT_PROVIDERS
from uagent.providers.runtime_registry import supports_provider_runtime
from uagent.uagent_llm import run_llm_rounds
from tests.test_round_integration_regressions import (
    DeterministicTestWorkspaceKeyProvider,
)

PROVIDERS = sorted(COLLECTED_CHAT_PROVIDERS)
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

    def set_status(self, busy, label):
        return None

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


def _call(arguments, *, call_id="call_1", name="no_such_tool"):
    return SimpleNamespace(
        id=call_id,
        type="function",
        function=SimpleNamespace(name=name, arguments=arguments),
    )


@pytest.fixture
def turn(monkeypatch):
    monkeypatch.setenv("UAGENT_STREAMING", "1")
    monkeypatch.delenv("UAGENT_RESPONSES", raising=False)
    monkeypatch.setattr(core_mod, "tools_enabled", True)
    monkeypatch.setattr(tools, "get_tool_specs", lambda: [copy.deepcopy(SPEC)])
    monkeypatch.setattr(llm_errors.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(
        "uagent.runtime.round_identity.CredentialStoreWorkspaceKeyProvider",
        lambda: DeterministicTestWorkspaceKeyProvider(),
    )
    older_round = uagent_llm.call_legacy_openai_compatible_outcome

    def run(provider, *steps, registry, messages=None):
        monkeypatch.setenv("UAGENT_PROVIDER_REGISTRY", "" if registry else "off")
        older: list[bool] = []

        def counted(**kwargs):
            older.append(True)
            return older_round(**kwargs)

        monkeypatch.setattr(
            uagent_llm, "call_legacy_openai_compatible_outcome", counted
        )
        calls: list[dict] = []
        pending = list(steps)

        def create(**kwargs):
            calls.append(copy.deepcopy(kwargs))
            step = pending.pop(0) if pending else _reply()
            if isinstance(step, BaseException):
                raise step
            return step

        client = SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=create))
        )
        core = _Core()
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
    """The parts of a stored conversation that a later request can contain."""
    kept = []
    for message in history:
        item = {
            key: value
            for key, value in message.items()
            if key in {"role", "content", "name", "tool_calls"}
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
    "reasoning auto": {"UAGENT_REASONING": "auto"},
    "llama options": {
        "UAGENT_LLAMA_CPP_TOP_K": "40",
        "UAGENT_LLAMA_CPP_MIN_P": "0.05",
        "UAGENT_LLAMA_CPP_REPEAT_PENALTY": "1.1",
        "UAGENT_LLAMA_CPP_GRAMMAR": "root ::= object",
    },
}


@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize("settings", SETTINGS)
@pytest.mark.parametrize("messages", MESSAGES)
def test_the_request_is_unchanged(monkeypatch, turn, provider, settings, messages):
    for name, value in SETTINGS[settings].items():
        monkeypatch.setenv(name, value)

    older, current = _both(turn, provider, messages=MESSAGES[messages])

    assert current.calls == older.calls
    assert len(current.calls) == 1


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


@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize("reply", REPLIES)
def test_the_reply_is_read_the_same_way(turn, provider, reply):
    older, current = _both(turn, provider, lambda: (REPLIES[reply](),))

    assert _wire(current.history) == _wire(older.history)
    assert len(current.calls) == len(older.calls)
    assert current.core._last_responses_usage["input_tokens"] == 11


def test_generated_call_ids_differ_between_rounds(turn):
    def steps():
        return tuple(
            _reply(None, tool_calls=[_call(f'{{"a": "{n}"}}', call_id=None)])
            for n in range(2)
        )

    current = turn("llama_cpp", *steps(), registry=True)

    ids = [
        call["id"]
        for message in current.history
        for call in message.get("tool_calls") or []
    ]
    assert len(ids) == len(set(ids)) == 2


def test_an_interrupted_wait_ends_the_turn_without_a_second_request(turn):
    older, current = _both(
        turn, "llama_cpp", lambda: (LLMWaitInterrupted("stop requested"),)
    )

    assert len(current.calls) == len(older.calls) == 1
    assert _wire(current.history) == _wire(older.history)


@pytest.mark.parametrize("provider", PROVIDERS)
def test_the_provider_is_on_the_registry(provider):
    assert supports_provider_runtime(provider)
