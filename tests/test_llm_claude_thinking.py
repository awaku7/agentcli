"""Tests for Claude thinking parameter handling in llm_claude.py.

Covers:
- adaptive thinking model detection (Fable 5+ / Claude 5+)
- first-request adaptive thinking (no 400 round-trip)
- legacy enabled+budget_tokens path for older models
- runtime fallback (enabled rejected -> adaptive) and memoization
- empty thinking block does not print a bare [Claude Thinking] header
"""

from __future__ import annotations

import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from uagent import tools as uag_tools  # noqa: E402
from uagent.providers.llm_claude import (  # noqa: E402
    _ADAPTIVE_THINKING_MODELS,
    _claude_requires_adaptive_thinking,
    _claude_stable_cache_control,
    build_claude_output_config_for_effort,
    claude_chat_with_tools,
)
from uagent.runtime import tool_discovery  # noqa: E402

ENABLED_REJECT_ERR = (
    "Error code: 400 - {'type': 'error', 'error': {'type': 'invalid_request_error', "
    "'message': '\"thinking.type.enabled\" is not supported for this model. "
    'Use "thinking.type.adaptive" and "output_config.effort" to control '
    "thinking behavior.'}}"
)


class Block:
    def __init__(self, type: str, **kw):
        self.type = type
        for k, v in kw.items():
            setattr(self, k, v)

    def __repr__(self) -> str:  # pragma: no cover
        return f"Block(type={self.type!r})"


class FakeResponse:
    def __init__(self, content):
        self.content = content


class FakeMessages:
    """Fake Anthropic messages endpoint.

    reject_enabled=True simulates newer models that 400 on thinking.type=enabled.
    """

    def __init__(self, content, reject_enabled=False):
        self._content = content
        self._reject_enabled = reject_enabled
        self.calls: list[dict] = []

    def create(self, **kw):
        self.calls.append(dict(kw))
        th = kw.get("thinking")
        if self._reject_enabled and th and th.get("type") == "enabled":
            raise Exception(ENABLED_REJECT_ERR)
        return FakeResponse(self._content)


class FakeClient:
    def __init__(self, content, reject_enabled=False):
        self.messages = FakeMessages(content, reject_enabled=reject_enabled)


MSGS = [{"role": "user", "content": "test"}]


@pytest.fixture(autouse=True)
def _clear_memo():
    _ADAPTIVE_THINKING_MODELS.clear()
    yield
    _ADAPTIVE_THINKING_MODELS.clear()


# ---------------------------------------------------------------------------
# Model detection
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "model,expected",
    [
        ("claude-fable-5", True),
        ("claude-fable-5-1", True),
        ("claude-haiku-4-5", False),
        ("claude-sonnet-5", True),
        ("claude-sonnet-4-5", False),
        ("claude-3-7-sonnet", False),
        ("claude-opus-4-6", True),
    ],
)
def test_requires_adaptive_thinking(model, expected):
    assert _claude_requires_adaptive_thinking(model) is expected


def test_memoized_model_requires_adaptive():
    assert _claude_requires_adaptive_thinking("claude-opus-4-6") is True
    _ADAPTIVE_THINKING_MODELS.add("claude-opus-4-6")
    assert _claude_requires_adaptive_thinking("claude-opus-4-6") is True


# ---------------------------------------------------------------------------
# Request building
# ---------------------------------------------------------------------------


def test_fable5_sends_adaptive_first_request(capsys):
    client = FakeClient([Block("text", text="ok")], reject_enabled=True)
    out_cfg = build_claude_output_config_for_effort("claude-fable-5", "high")
    assert out_cfg == {"effort": "high"}

    text, calls = claude_chat_with_tools(
        client, "claude-fable-5", MSGS, output_config=out_cfg
    )
    assert text == "ok"
    assert calls == []
    # Exactly one API call: no 400 round-trip.
    assert len(client.messages.calls) == 1
    req = client.messages.calls[0]
    assert req["thinking"] == {"type": "adaptive", "display": "summarized"}
    assert req["output_config"] == {"effort": "high"}
    assert "temperature" not in req


def test_haiku_5_5_uses_llmcapa_effort_and_adaptive_thinking():
    model = "claude-haiku-5-5"
    assert _claude_requires_adaptive_thinking(model) is True
    out_cfg = build_claude_output_config_for_effort(model, "xhigh")
    assert out_cfg == {"effort": "xhigh"}

    client = FakeClient([Block("text", text="ok")], reject_enabled=True)
    text, _ = claude_chat_with_tools(client, model, MSGS, output_config=out_cfg)
    assert text == "ok"
    assert len(client.messages.calls) == 1
    req = client.messages.calls[0]
    assert req["thinking"] == {"type": "adaptive", "display": "summarized"}
    assert req["output_config"] == {"effort": "xhigh"}


def test_legacy_modern_model_sends_enabled_budget():
    # "claude-opus-4-5" matches the is_modern_claude regex (claude-[4-9])
    # and is not detected as adaptive -> legacy enabled+budget path.
    client = FakeClient([Block("text", text="ok")])
    out_cfg = build_claude_output_config_for_effort("claude-opus-4-5", "high")
    assert out_cfg == {"effort": "high"}

    text, _ = claude_chat_with_tools(
        client, "claude-opus-4-5", MSGS, output_config=out_cfg
    )
    assert text == "ok"
    assert len(client.messages.calls) == 1
    req = client.messages.calls[0]
    assert req["thinking"]["type"] == "enabled"
    assert req["thinking"]["budget_tokens"] >= 1024
    assert "output_config" not in req


@pytest.mark.parametrize("model", ["claude-sonnet-4-5", "claude-haiku-4-5"])
def test_manual_budget_models_use_enabled_thinking(model, monkeypatch):
    # Pin the capability decision so this test remains independent of whichever
    # llmcapa catalog version happens to be installed in the test environment.
    from uagent.providers import llm_claude

    monkeypatch.setattr(llm_claude, "_claude_supports_effort", lambda _model: False)
    monkeypatch.setattr(
        llm_claude, "_claude_supports_manual_thinking_budget", lambda _model: True
    )

    client = FakeClient([Block("text", text="ok")])
    out_cfg = build_claude_output_config_for_effort(model, "high")
    assert out_cfg == {"effort": "high"}

    text, _ = claude_chat_with_tools(client, model, MSGS, output_config=out_cfg)
    assert text == "ok"
    assert len(client.messages.calls) == 1
    req = client.messages.calls[0]
    assert req["thinking"]["type"] == "enabled"
    assert req["thinking"]["budget_tokens"] >= 1024
    assert "output_config" not in req


# ---------------------------------------------------------------------------
# Runtime fallback + memoization
# ---------------------------------------------------------------------------


def test_enabled_rejected_falls_back_to_adaptive_and_memoizes():
    # Use a model that is modern (sends thinking.type=enabled first) but is
    # NOT detected as adaptive, so the runtime fallback path is exercised.
    model = "claude-opus-4-5"
    content = [
        Block("thinking", thinking="思考過程"),
        Block("text", text="answer"),
    ]
    client = FakeClient(content, reject_enabled=True)
    out_cfg = build_claude_output_config_for_effort(model, "high")

    text, _ = claude_chat_with_tools(client, model, MSGS, output_config=out_cfg)
    assert "answer" in text
    assert "<thinking>" in text
    # Two calls: enabled (400) then adaptive (success).
    assert len(client.messages.calls) == 2
    assert client.messages.calls[0]["thinking"]["type"] == "enabled"
    assert client.messages.calls[1]["thinking"] == {
        "type": "adaptive",
        "display": "summarized",
    }
    assert client.messages.calls[1]["output_config"] == {"effort": "high"}
    # Model is memoized for the rest of the session.
    assert model in _ADAPTIVE_THINKING_MODELS

    # Second request in the same session goes adaptive directly (one call).
    client2 = FakeClient(content, reject_enabled=True)
    claude_chat_with_tools(client2, model, MSGS, output_config=out_cfg)
    assert len(client2.messages.calls) == 1
    assert client2.messages.calls[0]["thinking"] == {
        "type": "adaptive",
        "display": "summarized",
    }


# ---------------------------------------------------------------------------
# Thinking block display
# ---------------------------------------------------------------------------


def test_nonempty_thinking_is_printed_and_embedded(capsys):
    content = [
        Block("thinking", thinking="ここが思考です"),
        Block("text", text="final"),
    ]
    client = FakeClient(content)
    text, _ = claude_chat_with_tools(client, "claude-fable-5", MSGS)
    out = capsys.readouterr().out
    assert "[Claude Reasoning]" in out
    assert "ここが思考です" in out
    assert text.startswith("<thinking>")
    assert "final" in text


def test_empty_thinking_block_prints_no_header(capsys, monkeypatch):
    monkeypatch.delenv("UAGENT_DEBUG", raising=False)
    content = [
        Block("thinking", thinking="", signature="xxx"),
        Block("text", text="final"),
    ]
    client = FakeClient(content)
    text, _ = claude_chat_with_tools(client, "claude-fable-5", MSGS)
    out = capsys.readouterr().out
    assert "[Claude Thinking]" not in out
    assert text == "final"


def test_redacted_thinking_block_is_ignored(capsys, monkeypatch):
    monkeypatch.delenv("UAGENT_DEBUG", raising=False)
    content = [
        Block("redacted_thinking", data="opaque"),
        Block("text", text="final"),
    ]
    client = FakeClient(content)
    text, _ = claude_chat_with_tools(client, "claude-fable-5", MSGS)
    out = capsys.readouterr().out
    assert "[Claude Thinking]" not in out
    assert text == "final"


def test_claude_success_stores_only_current_response_usage() -> None:
    client = FakeClient([Block("text", text="ok")])
    usage = SimpleNamespace(
        input_tokens=9,
        output_tokens=4,
        cache_read_input_tokens=80,
        cache_creation_input_tokens=11,
    )
    client.messages.create = lambda **_kwargs: SimpleNamespace(
        content=[Block("text", text="ok")], usage=usage
    )
    old = {"input_tokens": 10000, "output_tokens": 8000}
    core = SimpleNamespace(_last_responses_usage=old)
    text, calls = claude_chat_with_tools(
        client, "claude-fable-5", MSGS, core=core, send_tools=False
    )
    assert (text, calls) == ("ok", [])
    assert core._last_responses_usage == {
        "input_tokens": 100,
        "output_tokens": 4,
        "total_tokens": 104,
        "cache_read_input_tokens": 80,
        "cache_write_input_tokens": 11,
    }
    assert core._last_responses_usage is not old


def test_claude_missing_usage_does_not_reuse_previous_response() -> None:
    client = FakeClient([Block("text", text="ok")])
    previous = {"input_tokens": 5000}
    core = SimpleNamespace(_last_responses_usage=previous)
    text, calls = claude_chat_with_tools(
        client, "claude-fable-5", MSGS, core=core, send_tools=False
    )
    assert (text, calls) == ("ok", [])
    assert core._last_responses_usage is previous


def test_claude_retry_only_records_final_successful_usage() -> None:
    client = FakeClient([Block("text", text="ok")], reject_enabled=True)
    original_create = client.messages.create

    def succeeding_with_usage(**kwargs):
        response = original_create(**kwargs)
        response.usage = SimpleNamespace(
            input_tokens=12,
            output_tokens=2,
            cache_read_input_tokens=50,
            cache_creation_input_tokens=0,
        )
        return response

    client.messages.create = succeeding_with_usage
    core = SimpleNamespace(_last_responses_usage={"input_tokens": 9999})
    out_cfg = build_claude_output_config_for_effort("claude-opus-4-5", "high")
    text, calls = claude_chat_with_tools(
        client,
        "claude-opus-4-5",
        MSGS,
        output_config=out_cfg,
        core=core,
        send_tools=False,
    )
    assert (text, calls) == ("ok", [])
    assert len(client.messages.calls) == 2
    assert core._last_responses_usage["input_tokens"] == 62
    assert core._last_responses_usage["cache_read_input_tokens"] == 50


# ---------------------------------------------------------------------------
# Effort level mapping (documented support, independent of llmcapa catalog)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("model", "effort", "expected"),
    [
        ("claude-opus-4-6", "xhigh", "max"),
        ("claude-sonnet-4-6", "xhigh", "max"),
        ("claude-opus-4-7", "xhigh", "xhigh"),
        ("claude-sonnet-5-5", "xhigh", "xhigh"),
        ("claude-haiku-5-5", "xhigh", "xhigh"),
        ("claude-opus-5-5", "xhigh", "xhigh"),
        ("claude-opus-5-5", "max", "max"),
        ("claude-opus-4-5", "xhigh", "high"),
    ],
)
def test_effort_mapping_follows_documented_support(
    model, effort, expected, monkeypatch
):
    from uagent.providers import llm_claude

    # Simulate an empty/stale llmcapa catalog.
    monkeypatch.setattr(llm_claude, "_claude_catalog_effort_levels", lambda _m: set())
    out_cfg = build_claude_output_config_for_effort(model, effort)
    assert out_cfg == {"effort": expected}


def test_haiku_5_effort_supported_without_catalog(monkeypatch):
    from uagent.providers import llm_claude

    monkeypatch.setattr(llm_claude, "_claude_catalog_effort_levels", lambda _m: set())
    monkeypatch.setattr(
        "uagent.llmcapa_util.get_capability", lambda *_a, **_k: None, raising=False
    )
    assert llm_claude._claude_supports_effort("claude-haiku-5-5") is True


def test_claude5_does_not_send_temperature(monkeypatch):
    monkeypatch.setenv("UAGENT_CLAUDE_TEMPERATURE", "0.2")
    client = FakeClient([Block("text", text="ok")])
    claude_chat_with_tools(client, "claude-opus-5-5", MSGS)
    assert "temperature" not in client.messages.calls[0]


def test_compatible_gateway_adaptive_has_no_display():
    from uagent.providers import llm_claude

    assert llm_claude._claude_adaptive_thinking_param("openrouter") == {
        "type": "adaptive"
    }


def test_tool_result_blocks_precede_user_text():
    client = FakeClient([Block("text", text="ok")])
    msgs = [
        {"role": "user", "content": "start"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "t1",
                    "type": "function",
                    "function": {"name": "calculator", "arguments": "{}"},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "t1", "content": "42"},
        {"role": "user", "content": "next"},
    ]
    claude_chat_with_tools(client, "claude-opus-4-5", msgs)
    last = client.messages.calls[0]["messages"][-1]
    assert last["role"] == "user"
    assert last["content"][0]["type"] == "tool_result"
    assert last["content"][-1]["type"] == "text"


# ---------------------------------------------------------------------------
# Signed thinking blocks must survive tool-use turns
# ---------------------------------------------------------------------------


def _tool_use_response_blocks():
    return [
        Block("thinking", thinking="plan", signature="sig-abc"),
        Block("tool_use", id="toolu_1", name="calculator", input={"expression": "1+1"}),
    ]


def test_thinking_blocks_saved_for_tool_use_turn():
    core = SimpleNamespace()
    client = FakeClient(_tool_use_response_blocks())
    out_cfg = build_claude_output_config_for_effort("claude-opus-4-6", "high")
    _text, calls = claude_chat_with_tools(
        client, "claude-opus-4-6", MSGS, output_config=out_cfg, core=core
    )
    assert calls and calls[0]["id"] == "toolu_1"
    saved = core._last_claude_content_blocks
    assert saved is not None
    assert saved[0]["type"] == "thinking"
    assert saved[0]["signature"] == "sig-abc"
    assert saved[1]["type"] == "tool_use"


def test_thinking_without_tool_use_is_not_saved(monkeypatch):
    from uagent.runtime import tool_discovery

    # Isolate from native tool search, which preserves every block.
    monkeypatch.setattr(
        tool_discovery, "anthropic_messages_tool_search_variant", lambda *_a, **_k: None
    )
    core = SimpleNamespace()
    client = FakeClient(
        [Block("thinking", thinking="x", signature="s"), Block("text", text="hi")]
    )
    claude_chat_with_tools(client, "claude-opus-4-6", MSGS, core=core)
    assert getattr(core, "_last_claude_content_blocks", None) is None


def test_native_thinking_blocks_replayed_unchanged():
    native = [
        {"type": "thinking", "thinking": "plan", "signature": "sig-abc"},
        {"type": "tool_use", "id": "toolu_1", "name": "calculator", "input": {}},
    ]
    msgs = [
        {"role": "user", "content": "start"},
        {
            "role": "assistant",
            "content": "<thinking>\nplan\n</thinking>\n",
            "tool_calls": [
                {
                    "id": "toolu_1",
                    "type": "function",
                    "function": {"name": "calculator", "arguments": "{}"},
                }
            ],
            "_anthropic_content_blocks": native,
        },
        {"role": "tool", "tool_call_id": "toolu_1", "content": "2"},
    ]
    client = FakeClient([Block("text", text="ok")])
    claude_chat_with_tools(client, "claude-opus-4-6", msgs)
    assistant = client.messages.calls[0]["messages"][1]
    assert assistant["content"] == native


def test_native_blocks_not_replayed_for_compatible_gateway():
    native = [{"type": "thinking", "thinking": "plan", "signature": "sig-abc"}]
    msgs = [
        {"role": "user", "content": "start"},
        {"role": "assistant", "content": "answer", "_anthropic_content_blocks": native},
        {"role": "user", "content": "more"},
    ]
    client = FakeClient([Block("text", text="ok")])
    claude_chat_with_tools(client, "some-model", msgs, provider="openrouter")
    assistant = client.messages.calls[0]["messages"][1]
    assert assistant["content"] == [{"type": "text", "text": "answer"}]


# ---------------------------------------------------------------------------
# stop_reason handling
# ---------------------------------------------------------------------------


def _client_with_stop(content, stop_reason):
    client = FakeClient(content)
    original = client.messages.create

    def create(**kw):
        resp = original(**kw)
        resp.stop_reason = stop_reason
        return resp

    client.messages.create = create
    return client


def test_refusal_is_surfaced_instead_of_empty_text(capsys):
    client = _client_with_stop([], "refusal")
    text, calls = claude_chat_with_tools(client, "claude-opus-4-5", MSGS)
    assert "refusal" in text
    assert calls == []
    assert "refusal" in capsys.readouterr().out


def test_max_tokens_warns(capsys):
    client = _client_with_stop([Block("text", text="partial")], "max_tokens")
    text, _ = claude_chat_with_tools(client, "claude-opus-4-5", MSGS)
    assert text == "partial"
    assert "max_tokens" in capsys.readouterr().out


def test_temperature_dropped_when_sdk_has_no_sampling_params(monkeypatch):
    """anthropic 2.x create() has no temperature parameter."""
    monkeypatch.setenv("UAGENT_CLAUDE_TEMPERATURE", "0.2")

    calls: list[dict] = []

    def create(
        *,
        model,
        max_tokens,
        messages,
        system=None,
        tools=None,
        thinking=None,
        cache_control=None,
    ):
        calls.append({"model": model, "thinking": thinking})
        return FakeResponse([Block("text", text="ok")])

    client = SimpleNamespace(messages=SimpleNamespace(create=create))
    text, _ = claude_chat_with_tools(client, "claude-opus-4-5", MSGS)
    assert text == "ok"
    assert len(calls) == 1


def test_automatic_prompt_caching_enabled_for_direct_claude():
    client = FakeClient([Block("text", text="ok")])
    claude_chat_with_tools(client, "claude-opus-4-5", MSGS)
    assert client.messages.calls[0]["cache_control"] == {"type": "ephemeral"}


def test_automatic_prompt_caching_not_sent_to_gateways():
    client = FakeClient([Block("text", text="ok")])
    claude_chat_with_tools(client, "some-model", MSGS, provider="openrouter")
    req = client.messages.calls[0]
    assert "cache_control" not in req
    assert "extra_body" not in req


def test_cache_control_rejection_retries_without_it():
    calls: list[dict] = []

    def create(**kw):
        calls.append(dict(kw))
        if "cache_control" in kw:
            raise Exception("400 invalid_request_error: cache_control is not permitted")
        return FakeResponse([Block("text", text="ok")])

    client = SimpleNamespace(messages=SimpleNamespace(create=create))
    text, _ = claude_chat_with_tools(client, "claude-opus-4-5", MSGS)
    assert text == "ok"
    assert len(calls) == 2
    assert "cache_control" not in calls[1]


# ---------------------------------------------------------------------------
# Preserved thinking rejection: drop thinking blocks and retry once
# ---------------------------------------------------------------------------

PRESERVED_THINKING_ERR = (
    "Error code: 400 - {'type': 'error', 'error': {'type': 'invalid_request_error', "
    "'message': 'messages.1.content.0: `thinking` or `redacted_thinking` blocks in "
    "the latest assistant message cannot be modified. These blocks must remain as "
    "they were in the original response.'}}"
)


def _preserved_thinking_msgs():
    native = [
        {"type": "thinking", "thinking": "plan", "signature": "sig-abc"},
        {"type": "redacted_thinking", "data": "blob"},
        {"type": "text", "text": "let me compute"},
        {"type": "tool_use", "id": "toolu_1", "name": "calculator", "input": {}},
    ]
    return [
        {"role": "user", "content": "start"},
        {
            "role": "assistant",
            "content": "<thinking>\nplan\n</thinking>\nlet me compute",
            "tool_calls": [
                {
                    "id": "toolu_1",
                    "type": "function",
                    "function": {"name": "calculator", "arguments": "{}"},
                }
            ],
            "_anthropic_content_blocks": native,
        },
        {"role": "tool", "tool_call_id": "toolu_1", "content": "2"},
    ]


def _request_has_reasoning_block(kw) -> bool:
    return any(
        isinstance(block, dict)
        and block.get("type") in ("thinking", "redacted_thinking")
        for message in kw.get("messages") or []
        for block in (message.get("content") or [])
        if isinstance(message, dict)
    )


def test_preserved_thinking_rejection_retries_without_thinking_blocks():
    calls: list[dict] = []

    def create(**kw):
        calls.append(dict(kw))
        if _request_has_reasoning_block(kw):
            raise Exception(PRESERVED_THINKING_ERR)
        return FakeResponse([Block("text", text="ok")])

    client = SimpleNamespace(messages=SimpleNamespace(create=create))
    text, _ = claude_chat_with_tools(
        client, "claude-opus-5-6", _preserved_thinking_msgs()
    )
    assert text == "ok"
    assert len(calls) == 2
    # The first request really resent the signed thinking blocks.
    first_assistant = calls[0]["messages"][1]
    assert any(b["type"] == "thinking" for b in first_assistant["content"])
    # The retry drops only the reasoning blocks; text and tool_use stay,
    # in order, and the tool_result message is untouched.
    retried_assistant = calls[1]["messages"][1]
    assert retried_assistant["content"] == [
        {"type": "text", "text": "let me compute"},
        {"type": "tool_use", "id": "toolu_1", "name": "calculator", "input": {}},
    ]
    assert calls[1]["messages"][2] == calls[0]["messages"][2]


def test_preserved_thinking_rejection_retries_at_most_once():
    calls: list[dict] = []

    def create(**kw):
        calls.append(dict(kw))
        raise Exception(PRESERVED_THINKING_ERR)

    client = SimpleNamespace(messages=SimpleNamespace(create=create))
    with pytest.raises(Exception, match="cannot be modified"):
        claude_chat_with_tools(client, "claude-opus-5-6", _preserved_thinking_msgs())
    # Initial request + exactly one retry, then the error propagates.
    assert len(calls) == 2


def test_unrelated_error_with_thinking_blocks_is_not_retried():
    calls: list[dict] = []

    def create(**kw):
        calls.append(dict(kw))
        raise Exception("Error code: 400 - some unrelated validation failure")

    client = SimpleNamespace(messages=SimpleNamespace(create=create))
    with pytest.raises(Exception, match="unrelated validation failure"):
        claude_chat_with_tools(client, "claude-opus-5-6", _preserved_thinking_msgs())
    assert len(calls) == 1


# ---------------------------------------------------------------------------
# Stable cache breakpoints (last tool definition + system) and TTL setting
# ---------------------------------------------------------------------------


def _function_spec(name):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": f"{name} tool",
            "parameters": {"type": "object", "properties": {}},
        },
    }


def _core_with_tools(*names):
    return SimpleNamespace(context_tool_specs=[_function_spec(n) for n in names])


def _no_tool_search(monkeypatch):
    monkeypatch.setattr(
        tool_discovery,
        "anthropic_messages_tool_search_variant",
        lambda *_args, **_kwargs: None,
    )


_CACHE_MSGS = [
    {"role": "system", "content": "You are a test agent."},
    {"role": "user", "content": "hello"},
]


def test_stable_cache_control_defaults_to_1h(monkeypatch):
    monkeypatch.delenv("UAGENT_CLAUDE_CACHE_TTL", raising=False)
    assert _claude_stable_cache_control() == {"type": "ephemeral", "ttl": "1h"}


@pytest.mark.parametrize("value", ["1h", "bogus", "2h", ""])
def test_stable_cache_control_non_5m_values_keep_1h(monkeypatch, value):
    monkeypatch.setenv("UAGENT_CLAUDE_CACHE_TTL", value)
    assert _claude_stable_cache_control() == {"type": "ephemeral", "ttl": "1h"}


def test_stable_cache_control_5m(monkeypatch):
    monkeypatch.setenv("UAGENT_CLAUDE_CACHE_TTL", "5m")
    assert _claude_stable_cache_control() == {"type": "ephemeral"}


def test_last_tool_definition_carries_breakpoint_for_claude(monkeypatch):
    _no_tool_search(monkeypatch)
    client = FakeClient([Block("text", text="ok")])
    core = _core_with_tools("alpha", "beta")
    claude_chat_with_tools(client, "claude-opus-4-5", _CACHE_MSGS, core=core)
    req = client.messages.calls[0]
    tools = req["tools"]
    assert [t["name"] for t in tools] == ["alpha", "beta"]
    assert "cache_control" not in tools[0]
    assert tools[-1]["cache_control"] == {"type": "ephemeral", "ttl": "1h"}
    assert req["system"][0]["cache_control"] == {"type": "ephemeral", "ttl": "1h"}


def test_breakpoint_skips_deferred_tools_with_tool_search(monkeypatch):
    monkeypatch.setattr(
        tool_discovery,
        "anthropic_messages_tool_search_variant",
        lambda *_args, **_kwargs: "regex",
    )
    # With tool search active the request inventory comes from
    # get_tool_specs(); pin it so the deferred split is deterministic.
    monkeypatch.setattr(
        uag_tools,
        "get_tool_specs",
        lambda: [_function_spec(n) for n in ("alpha", "beta", "gamma", "delta")],
    )
    client = FakeClient([Block("text", text="ok")])
    core = _core_with_tools("alpha", "beta")
    claude_chat_with_tools(client, "claude-opus-4-5", _CACHE_MSGS, core=core)
    req = client.messages.calls[0]
    server_tools = [
        t
        for t in req["tools"]
        if str(t.get("type", "")).startswith("tool_search_tool_")
    ]
    assert len(server_tools) == 1
    assert "cache_control" not in server_tools[0]
    fn_tools = [t for t in req["tools"] if "input_schema" in t]
    assert [t["name"] for t in fn_tools] == ["alpha", "beta", "gamma", "delta"]
    # The trailing tools are deferred; a cache_control on a deferred tool
    # would be rejected, so exactly one breakpoint exists and it sits on
    # the last non-deferred tool.
    assert fn_tools[-1].get("defer_loading") is True
    assert "cache_control" not in fn_tools[-1]
    marked = [t for t in fn_tools if "cache_control" in t]
    assert len(marked) == 1
    assert marked[0].get("defer_loading") is not True
    assert marked[0]["cache_control"] == {"type": "ephemeral", "ttl": "1h"}
    tail = fn_tools[fn_tools.index(marked[0]) + 1 :]
    assert all(t.get("defer_loading") is True for t in tail)


def test_breakpoints_not_sent_to_gateways(monkeypatch):
    _no_tool_search(monkeypatch)
    client = FakeClient([Block("text", text="ok")])
    core = _core_with_tools("alpha", "beta")
    claude_chat_with_tools(
        client, "some-model", _CACHE_MSGS, provider="openrouter", core=core
    )
    req = client.messages.calls[0]
    assert all("cache_control" not in t for t in req["tools"])
    assert all("cache_control" not in b for b in req["system"])


def test_first_user_message_blocks_have_no_cache_control(monkeypatch):
    _no_tool_search(monkeypatch)
    msgs = [
        {"role": "system", "content": "You are a test agent."},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "first part"},
                {"type": "text", "text": "second part"},
            ],
        },
        {"role": "assistant", "content": "answer"},
        {"role": "user", "content": "follow-up"},
    ]
    client = FakeClient([Block("text", text="ok")])
    claude_chat_with_tools(client, "claude-opus-4-5", msgs, core=_core_with_tools())
    req = client.messages.calls[0]
    for message in req["messages"]:
        for block in message["content"]:
            assert "cache_control" not in block


def test_cache_ttl_default_1h_applies_to_tools_and_system_only(monkeypatch):
    _no_tool_search(monkeypatch)
    monkeypatch.delenv("UAGENT_CLAUDE_CACHE_TTL", raising=False)
    client = FakeClient([Block("text", text="ok")])
    core = _core_with_tools("alpha", "beta")
    claude_chat_with_tools(client, "claude-opus-4-5", _CACHE_MSGS, core=core)
    req = client.messages.calls[0]
    expected = {"type": "ephemeral", "ttl": "1h"}
    assert req["tools"][-1]["cache_control"] == expected
    assert req["system"][0]["cache_control"] == expected
    # The top-level automatic breakpoint always stays at the 5-minute default.
    assert req["cache_control"] == {"type": "ephemeral"}


def test_cache_ttl_5m_opts_stable_breakpoints_back(monkeypatch):
    _no_tool_search(monkeypatch)
    monkeypatch.setenv("UAGENT_CLAUDE_CACHE_TTL", "5m")
    client = FakeClient([Block("text", text="ok")])
    core = _core_with_tools("alpha", "beta")
    claude_chat_with_tools(client, "claude-opus-4-5", _CACHE_MSGS, core=core)
    req = client.messages.calls[0]
    assert req["tools"][-1]["cache_control"] == {"type": "ephemeral"}
    assert req["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert req["cache_control"] == {"type": "ephemeral"}
