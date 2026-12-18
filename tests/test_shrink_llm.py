# -*- coding: utf-8 -*-
"""Verify :shrink_llm / compress_history_with_llm after first success.

Focus:
- first compress produces exactly one history-summary system message
- second compress merges prior summary (no stacking)
- auto-shrink hysteresis avoids immediate re-trigger after a summary exists
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest import mock

import pytest

from uagent import core
from uagent import llm_message_helpers as lmh
from uagent.core_impl import history


class _FakeChoiceMsg:
    def __init__(self, content: str) -> None:
        self.content = content


class _FakeChoice:
    def __init__(self, content: str) -> None:
        self.message = _FakeChoiceMsg(content)


class _FakeResp:
    def __init__(self, content: str) -> None:
        self.choices = [_FakeChoice(content)]


class _FakeCompletions:
    def __init__(self, contents: list[str]) -> None:
        self._contents = list(contents)
        self.calls: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> _FakeResp:
        self.calls.append(kwargs)
        if not self._contents:
            raise AssertionError("unexpected extra LLM call")
        return _FakeResp(self._contents.pop(0))


class _FakeChat:
    def __init__(self, contents: list[str]) -> None:
        self.completions = _FakeCompletions(contents)


class _FakeClient:
    def __init__(self, contents: list[str]) -> None:
        self.chat = _FakeChat(contents)


class _RejectTemperatureCompletions(_FakeCompletions):
    def create(self, **kwargs: Any) -> _FakeResp:
        self.calls.append(kwargs)
        if "temperature" in kwargs:
            raise RuntimeError(
                "Unsupported value: 'temperature' does not support 0.0; "
                "only the default (1) value is supported."
            )
        if not self._contents:
            raise AssertionError("unexpected extra LLM call")
        return _FakeResp(self._contents.pop(0))


class _RejectTemperatureClient:
    def __init__(self, contents: list[str]) -> None:
        self.chat = SimpleNamespace(completions=_RejectTemperatureCompletions(contents))


class _RejectLegacyMaxTokensCompletions(_FakeCompletions):
    def create(self, **kwargs: Any) -> _FakeResp:
        self.calls.append(kwargs)
        if "max_tokens" in kwargs:
            raise RuntimeError(
                "Unsupported parameter: 'max_tokens' is not supported with this model. "
                "Use 'max_completion_tokens' instead."
            )
        if not self._contents:
            raise AssertionError("unexpected extra LLM call")
        return _FakeResp(self._contents.pop(0))


class _RejectLegacyMaxTokensClient:
    def __init__(self, contents: list[str]) -> None:
        self.chat = SimpleNamespace(
            completions=_RejectLegacyMaxTokensCompletions(contents)
        )


def _make_dialog(n_user: int = 6) -> list[dict[str, Any]]:
    msgs: list[dict[str, Any]] = [
        {"role": "system", "content": "SYSTEM_PROMPT"},
    ]
    for i in range(n_user):
        msgs.append({"role": "user", "content": f"user-{i} fact-{i}"})
        msgs.append({"role": "assistant", "content": f"assistant-{i} answer-{i}"})
    return msgs


@pytest.mark.parametrize("provider", ("openai", "gemini"))
def test_provider_call_messages_drop_local_actor_id_without_mutating_history(
    monkeypatch: pytest.MonkeyPatch, provider: str
):
    history = [{"role": "user", "content": "hello", "actor_id": "user-a"}]
    monkeypatch.setattr(lmh, "build_image_session_message", lambda *_args: None)
    test_core = SimpleNamespace(
        sanitize_messages_for_tools=lambda messages: list(messages)
    )

    call_messages = lmh._build_call_messages(
        provider=provider,
        messages=history,
        core=test_core,
        depname="test-model",
        gemini_cache_name=None,
    )

    assert call_messages == [{"role": "user", "content": "hello"}]
    assert history[0]["actor_id"] == "user-a"


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("UAGENT_PROVIDER", "openai")
    monkeypatch.delenv("UAGENT_RESPONSES", raising=False)
    monkeypatch.delenv("UAGENT_SESSION_SUMMARY_DEBUG", raising=False)
    monkeypatch.delenv("UAGENT_SHRINK_SINGLE_SHOT", raising=False)
    monkeypatch.setenv("UAGENT_SHRINK_CHUNK_SIZE", "50")
    monkeypatch.setattr(
        "uagent.providers.util_providers.detect_provider", lambda: "openai"
    )
    monkeypatch.setattr(core, "log_message", lambda m: None)
    yield


@pytest.mark.parametrize(
    ("configured", "expected"),
    [
        ("8192", 8192),
        ("0", 0),
        ('{"gpt-6-luna": 8192}', 50000),
        ("not-a-number", 50000),
        (None, 50000),
    ],
)
def test_shrink_max_tokens_uses_only_shared_setting(
    monkeypatch: pytest.MonkeyPatch,
    configured: str | None,
    expected: int,
):
    # Legacy per-model variables must not override the shared setting.
    monkeypatch.setenv("UAGENT_SHRINK_MAX_TOKENS_GPT_6_LUNA", "1024")
    if configured is None:
        monkeypatch.delenv("UAGENT_SHRINK_MAX_TOKENS", raising=False)
    else:
        monkeypatch.setenv("UAGENT_SHRINK_MAX_TOKENS", configured)
    monkeypatch.setattr(lmh, "_get_default_shrink_max_tokens", lambda _: 50000)

    assert lmh._get_shrink_max_tokens("gpt-6-luna") == expected
    assert lmh._get_shrink_max_tokens("another-model") == expected


def test_history_summary_helpers_detect_and_strip():
    prefix = "Summary of the conversation so far:\n"
    body = "Decided to use X. Pending Y."
    msg = {"role": "system", "content": prefix + body}
    assert lmh._is_history_summary_message(msg) is True
    assert (
        lmh._is_history_summary_message({"role": "system", "content": "other"}) is False
    )
    assert lmh._strip_history_summary_prefix(prefix + body) == body
    assert lmh._messages_have_history_summary([msg]) is True
    assert lmh._messages_have_history_summary(_make_dialog(1)) is False


def test_token_count_cache_recounts_after_leading_system_insertion(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(lmh, "_token_count_cache", {})
    messages = [
        {"role": "system", "content": "system"},
        {"role": "user", "content": "hello"},
    ]

    lmh._count_messages_tokens(messages)
    # Skill activation inserts at the end of the leading system-message block,
    # not at the end of the whole conversation.
    messages.insert(1, {"role": "system", "content": "[SKILL] " + ("x" * 120)})

    actual = lmh._count_messages_tokens(messages)
    expected = sum(len(message["content"]) for message in messages) // 3
    assert actual == expected


def test_compress_first_run_single_summary(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("uagent.i18n.get_locale", lambda: "ja")
    msgs = _make_dialog(6)
    client = _FakeClient(["FIRST_SUMMARY about user-0..5"])

    out = core.compress_history_with_llm(
        client=client,
        depname="gpt-test",
        messages=msgs,
        keep_last=4,
        use_responses_api=False,
    )

    assert client.chat.completions.calls, "LLM should be called once"
    system_prompt = client.chat.completions.calls[0]["messages"][0]["content"]
    assert "in English" not in system_prompt
    assert "ja" in system_prompt
    summaries = [m for m in out if lmh._is_history_summary_message(m)]
    assert len(summaries) == 1
    assert "FIRST_SUMMARY" in summaries[0]["content"]
    assert out[0]["role"] == "system"
    assert out[0]["content"] == "SYSTEM_PROMPT"
    assert lmh._is_history_summary_message(out[1])
    others = out[2:]
    assert len(others) == 4


def test_compress_keep_last_zero_summarizes_entire_tool_heavy_turn():
    # One logical turn is kept intact when keep_last=1, leaving no old part to
    # summarize. Session summaries must pass keep_last=0 to include this turn.
    messages = [
        {"role": "system", "content": "SYSTEM_PROMPT"},
        {"role": "user", "content": "Inspect these results."},
        {"role": "assistant", "content": ""},
        {"role": "tool", "name": "lookup", "content": "TOOL_RESULT_1"},
        {"role": "assistant", "content": ""},
        {"role": "tool", "name": "lookup", "content": "TOOL_RESULT_2"},
    ]
    client = _FakeClient(["SUMMARY_INCLUDES_TOOL_RESULTS"])

    out = core.compress_history_with_llm(
        client=client,
        depname="gpt-test",
        messages=messages,
        keep_last=0,
        emit_log=False,
    )

    assert len(client.chat.completions.calls) == 1
    user_prompt = client.chat.completions.calls[0]["messages"][1]["content"]
    assert "TOOL_RESULT_1" in user_prompt
    assert "TOOL_RESULT_2" in user_prompt
    summaries = [message for message in out if lmh._is_history_summary_message(message)]
    assert len(summaries) == 1
    assert "SUMMARY_INCLUDES_TOOL_RESULTS" in summaries[0]["content"]
    assert out[0] == messages[0]
    assert len(out) == 2


def test_summary_chunk_token_budget_is_clamped_by_context_window(
    monkeypatch: pytest.MonkeyPatch,
):
    from uagent.core_impl.history import _history_summary_chunk_token_budget

    monkeypatch.setenv("UAGENT_SHRINK_CHUNK_TOKENS", "20000")
    monkeypatch.setattr("uagent.llmcapa_util.get_context_window", lambda *_args: 16384)
    assert _history_summary_chunk_token_budget("gpt-test", "openai") == 6144


def test_summary_chunk_token_budget_scales_from_known_context_window(
    monkeypatch: pytest.MonkeyPatch,
):
    from uagent.core_impl.history import _history_summary_chunk_token_budget

    monkeypatch.delenv("UAGENT_SHRINK_CHUNK_TOKENS", raising=False)
    monkeypatch.setattr("uagent.llmcapa_util.get_context_window", lambda *_args: 131072)
    assert _history_summary_chunk_token_budget("gpt-test", "openai") == 63488

    monkeypatch.setattr(
        "uagent.llmcapa_util.get_context_window", lambda *_args: 1050000
    )
    assert _history_summary_chunk_token_budget("gpt-6-luna", "openai") == 522952

    monkeypatch.setattr("uagent.llmcapa_util.get_context_window", lambda *_args: None)
    assert _history_summary_chunk_token_budget("unknown-model", "openai") is None
    monkeypatch.setenv("UAGENT_SHRINK_CHUNK_TOKENS", "12000")
    assert _history_summary_chunk_token_budget("unknown-model", "openai") == 12000


def test_summary_token_estimator_uses_responses_count_endpoint_as_fallback(
    monkeypatch: pytest.MonkeyPatch,
):
    from uagent.core_impl.history import _estimate_history_summary_tokens

    class InputTokenCounter:
        def __init__(self):
            self.calls = []

        def count(self, **kwargs):
            self.calls.append(kwargs)
            return SimpleNamespace(input_tokens=73)

    counter = InputTokenCounter()
    client = SimpleNamespace(responses=SimpleNamespace(input_tokens=counter))
    monkeypatch.setattr(
        "uagent.llmcapa_util.count_messages_tokens", lambda *_args: None
    )
    messages = [
        {"role": "system", "content": "summary rules"},
        {"role": "user", "content": "conversation chunk"},
    ]

    count = _estimate_history_summary_tokens(
        messages,
        "gpt-test",
        "openai",
        client=client,
        use_responses_api=True,
        allow_provider_counter=True,
    )

    assert count == 73
    assert counter.calls[0]["instructions"] == "summary rules"
    assert counter.calls[0]["input"][0]["content"][0]["text"] == "conversation chunk"


def test_compress_chunks_by_estimated_tokens_and_includes_rolling_summary(
    monkeypatch: pytest.MonkeyPatch,
):
    def _fake_estimate(prompt_messages, _depname, _provider, **_kwargs):
        text = prompt_messages[1]["content"]
        dialogue_lines = [
            line
            for line in text.splitlines()
            if line.startswith(("User: ", "Assistant: ", "Tool: "))
        ]
        prior_summary_overhead = 30 if "ROLLING_" in text else 0
        return len(dialogue_lines) * 50 + prior_summary_overhead

    monkeypatch.setattr(
        "uagent.core_impl.history._history_summary_chunk_token_budget",
        lambda *_args: 110,
    )
    monkeypatch.setattr(
        "uagent.core_impl.history._estimate_history_summary_tokens",
        _fake_estimate,
    )
    monkeypatch.setenv("UAGENT_SHRINK_CHUNK_SIZE", "50")

    client = _FakeClient(["ROLLING_1", "ROLLING_2"])
    out = core.compress_history_with_llm(
        client=client,
        depname="gpt-test",
        messages=_make_dialog(2),
        keep_last=0,
        emit_log=False,
    )

    calls = client.chat.completions.calls
    assert len(calls) == 2
    first_chunk = calls[0]["messages"][1]["content"]
    second_chunk = calls[1]["messages"][1]["content"]
    assert "user-0" in first_chunk and "assistant-0" in first_chunk
    assert "user-1" in second_chunk and "assistant-1" in second_chunk
    assert "ROLLING_1" in second_chunk
    assert lmh._is_history_summary_message(out[1])


def test_compress_emit_log_false_is_quiet(capsys):
    client = _FakeClient(["QUIET_SUMMARY"])
    core.compress_history_with_llm(
        client=client,
        depname="gpt-test",
        messages=_make_dialog(3),
        keep_last=2,
        emit_log=False,
    )
    captured = capsys.readouterr()
    assert "shrink_llm" not in captured.out
    assert "shrink_llm" not in captured.err


def test_compress_retries_without_unsupported_temperature():
    msgs = _make_dialog(3)
    client = _RejectTemperatureClient(["SUMMARY_WITH_DEFAULT_TEMPERATURE"])

    out = core.compress_history_with_llm(
        client=client,
        depname="gpt-5-test",
        messages=msgs,
        keep_last=2,
        use_responses_api=False,
    )

    calls = client.chat.completions.calls
    assert len(calls) == 2
    assert calls[0]["temperature"] == 0.0
    assert "temperature" not in calls[1]
    assert any("SUMMARY_WITH_DEFAULT_TEMPERATURE" in m["content"] for m in out)


def test_compress_new_reasoning_model_uses_modern_token_parameter(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        "uagent.llmcapa_util.supports_feature",
        lambda feature, *_args, default=None: (
            True if feature == "reasoning" else default
        ),
    )
    client = _FakeClient(["GPT6_SUMMARY"])

    core.compress_history_with_llm(
        client=client,
        depname="gpt-6-luna",
        messages=_make_dialog(3),
        keep_last=2,
        use_responses_api=False,
    )

    kwargs = client.chat.completions.calls[0]
    assert kwargs["max_completion_tokens"] == 2048
    assert "max_tokens" not in kwargs


def test_compress_retries_with_modern_token_parameter_when_model_rejects_legacy():
    client = _RejectLegacyMaxTokensClient(["RETRIED_WITH_MODERN_TOKEN_PARAMETER"])

    out = core.compress_history_with_llm(
        client=client,
        depname="new-unknown-model",
        messages=_make_dialog(3),
        keep_last=2,
        use_responses_api=False,
    )

    calls = client.chat.completions.calls
    assert len(calls) == 2
    assert "max_tokens" in calls[0]
    assert calls[1]["max_completion_tokens"] == calls[0]["max_tokens"]
    assert "max_tokens" not in calls[1]
    assert any("RETRIED_WITH_MODERN_TOKEN_PARAMETER" in m["content"] for m in out)


def test_compress_second_run_merges_prior_summary_no_stack():
    prefix = "Summary of the conversation so far:\n"
    msgs: list[dict[str, Any]] = [
        {"role": "system", "content": "SYSTEM_PROMPT"},
        {"role": "system", "content": prefix + "PRIOR_SUMMARY keep-me"},
        {"role": "user", "content": "new-user-a"},
        {"role": "assistant", "content": "new-asst-a"},
        {"role": "user", "content": "new-user-b"},
        {"role": "assistant", "content": "new-asst-b"},
        {"role": "user", "content": "new-user-c"},
        {"role": "assistant", "content": "new-asst-c"},
        {"role": "user", "content": "new-user-d"},
        {"role": "assistant", "content": "new-asst-d"},
    ]
    client = _FakeClient(["MERGED_SUMMARY prior+new"])

    out = core.compress_history_with_llm(
        client=client,
        depname="gpt-test",
        messages=msgs,
        keep_last=2,
        use_responses_api=False,
    )

    assert len(client.chat.completions.calls) == 1
    call = client.chat.completions.calls[0]
    sent = call["messages"]
    user_payload = sent[1]["content"]
    assert "PRIOR_SUMMARY keep-me" in user_payload

    summaries = [m for m in out if lmh._is_history_summary_message(m)]
    assert len(summaries) == 1, f"stacked summaries: {summaries!r}"
    assert "MERGED_SUMMARY" in summaries[0]["content"]
    system_after_lead = [m for m in out[1:] if m.get("role") == "system"]
    assert len(system_after_lead) == 1
    assert out[-2]["content"] == "new-user-d"
    assert out[-1]["content"] == "new-asst-d"


def test_compress_second_run_with_two_prior_summaries_folds_both():
    prefix = "Summary of the conversation so far:\n"
    msgs = [
        {"role": "system", "content": "SYSTEM_PROMPT"},
        {"role": "system", "content": prefix + "SUM_A"},
        {"role": "system", "content": prefix + "SUM_B"},
        {"role": "user", "content": "u1"},
        {"role": "assistant", "content": "a1"},
        {"role": "user", "content": "u2"},
        {"role": "assistant", "content": "a2"},
        {"role": "user", "content": "u3"},
        {"role": "assistant", "content": "a3"},
    ]
    client = _FakeClient(["SUM_AB_MERGED"])

    out = core.compress_history_with_llm(
        client=client,
        depname="gpt-test",
        messages=msgs,
        keep_last=2,
        use_responses_api=False,
    )
    user_payload = client.chat.completions.calls[0]["messages"][1]["content"]
    assert "SUM_A" in user_payload
    assert "SUM_B" in user_payload
    summaries = [m for m in out if lmh._is_history_summary_message(m)]
    assert len(summaries) == 1
    assert "SUM_AB_MERGED" in summaries[0]["content"]


def test_auto_shrink_hysteresis_skips_right_after_summary(
    monkeypatch: pytest.MonkeyPatch,
):
    prefix = "Summary of the conversation so far:\n"
    msgs = [
        {"role": "system", "content": "SYSTEM_PROMPT"},
        {"role": "system", "content": prefix + "already done"},
    ]
    for i in range(5):
        msgs.append({"role": "user", "content": f"u{i}"})
        msgs.append({"role": "assistant", "content": f"a{i}"})

    monkeypatch.setenv("UAGENT_SHRINK_KEEP_LAST", "5")
    monkeypatch.setenv("UAGENT_SHRINK_CNT", "6")
    monkeypatch.setenv("UAGENT_SHRINK_MAX_TOKENS", "0")

    called = {"n": 0}

    def _fake_compress(**kwargs):
        called["n"] += 1
        return list(kwargs["messages"])

    core_obj = SimpleNamespace(compress_history_with_llm=_fake_compress)

    out_cache = lmh._maybe_auto_shrink_messages(
        provider="openai",
        client=object(),
        depname="gpt-test",
        messages=msgs,
        core=core_obj,
        cache_mgr=SimpleNamespace(clear_cache=lambda c: None),
        gemini_cache_name=None,
        call_maybe_thread_fn=lambda fn: fn(),
        use_responses_api=False,
    )
    assert called["n"] == 0
    assert out_cache is None


def test_auto_shrink_hysteresis_fires_after_enough_growth(
    monkeypatch: pytest.MonkeyPatch,
):
    prefix = "Summary of the conversation so far:\n"
    msgs = [
        {"role": "system", "content": "SYSTEM_PROMPT"},
        {"role": "system", "content": prefix + "already done"},
    ]
    # Summary is treated as a leading system message for others_count, so only
    # dialog messages count. keep_last=5 -> re_cnt = max(10, 15) = 15.
    # Need others_count >= 15 dialog messages to re-trigger.
    for i in range(8):
        msgs.append({"role": "user", "content": f"u{i}"})
        msgs.append({"role": "assistant", "content": f"a{i}"})

    monkeypatch.setenv("UAGENT_SHRINK_KEEP_LAST", "5")
    monkeypatch.setenv("UAGENT_SHRINK_CNT", "6")
    monkeypatch.setenv("UAGENT_SHRINK_MAX_TOKENS", "0")

    called = {"n": 0}

    def _fake_compress(**kwargs):
        called["n"] += 1
        return [
            {"role": "system", "content": "SYSTEM_PROMPT"},
            {"role": "system", "content": prefix + "new"},
            {"role": "user", "content": "tail-u"},
            {"role": "assistant", "content": "tail-a"},
        ]

    core_obj = SimpleNamespace(
        compress_history_with_llm=_fake_compress,
        rewrite_current_log_from_messages=lambda m: None,
    )

    with mock.patch.object(lmh, "get_callbacks", return_value=SimpleNamespace()):
        lmh._maybe_auto_shrink_messages(
            provider="openai",
            client=object(),
            depname="gpt-test",
            messages=msgs,
            core=core_obj,
            cache_mgr=SimpleNamespace(clear_cache=lambda c: None),
            gemini_cache_name=None,
            call_maybe_thread_fn=lambda fn: fn(),
            use_responses_api=False,
        )
    assert called["n"] == 1
    assert lmh._messages_have_history_summary(msgs)
    assert any(m.get("content") == "tail-u" for m in msgs)


def test_auto_shrink_first_time_by_cnt(monkeypatch: pytest.MonkeyPatch):
    msgs = _make_dialog(5)
    monkeypatch.setenv("UAGENT_SHRINK_KEEP_LAST", "4")
    monkeypatch.setenv("UAGENT_SHRINK_CNT", "8")
    monkeypatch.setenv("UAGENT_SHRINK_MAX_TOKENS", "0")

    called = {"n": 0}

    def _fake_compress(**kwargs):
        called["n"] += 1
        return [
            {"role": "system", "content": "SYSTEM_PROMPT"},
            {
                "role": "system",
                "content": "Summary of the conversation so far:\nS",
            },
            {"role": "user", "content": "u"},
            {"role": "assistant", "content": "a"},
        ]

    core_obj = SimpleNamespace(
        compress_history_with_llm=_fake_compress,
        rewrite_current_log_from_messages=lambda m: None,
    )
    with mock.patch.object(lmh, "get_callbacks", return_value=SimpleNamespace()):
        lmh._maybe_auto_shrink_messages(
            provider="openai",
            client=object(),
            depname="gpt-test",
            messages=msgs,
            core=core_obj,
            cache_mgr=SimpleNamespace(clear_cache=lambda c: None),
            gemini_cache_name=None,
            call_maybe_thread_fn=lambda fn: fn(),
            use_responses_api=False,
        )
    assert called["n"] == 1


def test_auto_shrink_honors_token_budget_for_small_oversized_turn(monkeypatch):
    messages = _make_dialog(1)
    monkeypatch.setenv("UAGENT_SHRINK_KEEP_LAST", "20")
    monkeypatch.setenv("UAGENT_SHRINK_CNT", "100")
    monkeypatch.setenv("UAGENT_SHRINK_MAX_TOKENS", "10")
    monkeypatch.setattr(lmh, "_count_messages_tokens", lambda *_args: 100)

    called = {"n": 0}

    def _fake_compress(**kwargs):
        called["n"] += 1
        return [
            {"role": "system", "content": "SYSTEM_PROMPT"},
            {"role": "system", "content": "Summary of the conversation so far:\nS"},
            *kwargs["messages"][1:],
        ]

    core_obj = SimpleNamespace(
        compress_history_with_llm=_fake_compress,
        rewrite_current_log_from_messages=lambda _messages: None,
    )

    lmh._maybe_auto_shrink_messages(
        provider="openai",
        client=object(),
        depname="gpt-test",
        messages=messages,
        core=core_obj,
        cache_mgr=SimpleNamespace(clear_cache=lambda _client: None),
        gemini_cache_name=None,
        call_maybe_thread_fn=lambda fn: fn(),
        use_responses_api=False,
    )

    assert called["n"] == 1


def test_local_auto_shrink_skips_when_responses_server_compaction_is_active(
    monkeypatch: pytest.MonkeyPatch,
):
    msgs = _make_dialog(5)
    original = [dict(message) for message in msgs]
    monkeypatch.setenv("UAGENT_SHRINK_KEEP_LAST", "4")
    monkeypatch.setenv("UAGENT_SHRINK_CNT", "4")
    monkeypatch.setenv("UAGENT_SHRINK_MAX_TOKENS", "100000")

    called = {"n": 0}

    def _fake_compress(**kwargs):
        called["n"] += 1
        return list(kwargs["messages"])

    projected_cache, projected = lmh._build_auto_shrink_projection(
        provider="openai",
        client=object(),
        depname="gpt-test",
        messages=msgs,
        core=SimpleNamespace(compress_history_with_llm=_fake_compress),
        cache_mgr=SimpleNamespace(clear_cache=lambda _client: None),
        gemini_cache_name=None,
        call_maybe_thread_fn=lambda fn: fn(),
        use_responses_api=True,
    )

    assert called["n"] == 0
    assert projected_cache is None
    assert projected == original
    assert msgs == original


def test_local_auto_shrink_remains_for_responses_provider_without_server_compaction(
    monkeypatch: pytest.MonkeyPatch,
):
    msgs = _make_dialog(5)
    monkeypatch.setenv("UAGENT_SHRINK_KEEP_LAST", "4")
    monkeypatch.setenv("UAGENT_SHRINK_CNT", "4")
    monkeypatch.setenv("UAGENT_SHRINK_MAX_TOKENS", "0")

    called = {"n": 0}

    def _fake_compress(**kwargs):
        called["n"] += 1
        return [
            {"role": "system", "content": "SYSTEM_PROMPT"},
            {"role": "user", "content": "tail"},
        ]

    projected_cache, projected = lmh._build_auto_shrink_projection(
        provider="deepseek",
        client=object(),
        depname="deepseek-test",
        messages=msgs,
        core=SimpleNamespace(compress_history_with_llm=_fake_compress),
        cache_mgr=SimpleNamespace(clear_cache=lambda _client: None),
        gemini_cache_name=None,
        call_maybe_thread_fn=lambda fn: fn(),
        use_responses_api=True,
    )

    assert called["n"] == 1
    assert projected_cache is None
    assert projected != msgs


def test_manual_cmd_shrink_llm_uses_compress(monkeypatch: pytest.MonkeyPatch):
    from uagent import util_tools as ut

    msgs = _make_dialog(4)
    captured: dict[str, Any] = {}

    def _fake_compress(**kwargs):
        captured.update(kwargs)
        return [
            {"role": "system", "content": "SYSTEM_PROMPT"},
            {
                "role": "system",
                "content": "Summary of the conversation so far:\nM",
            },
            {"role": "user", "content": "tail"},
        ]

    core_obj = SimpleNamespace(
        compress_history_with_llm=_fake_compress,
        rewrite_current_log_from_messages=lambda m: None,
    )
    monkeypatch.setattr(ut, "_persist_messages_with_warn", lambda *a, **k: None)
    monkeypatch.setenv("UAGENT_PROVIDER", "openai")
    monkeypatch.delenv("UAGENT_RESPONSES", raising=False)

    ok = ut._handle_cmd_shrink_llm(
        "3",
        msgs,
        client=object(),
        depname="gpt-test",
        core=core_obj,
    )
    assert ok is True
    assert captured.get("keep_last") == 3
    assert lmh._messages_have_history_summary(msgs)
    assert msgs[-1]["content"] == "tail"


def test_auto_shrink_projection_does_not_mutate_persistent_messages(
    monkeypatch: pytest.MonkeyPatch,
):
    msgs = _make_dialog(5)
    original = [dict(message) for message in msgs]
    monkeypatch.setenv("UAGENT_SHRINK_KEEP_LAST", "4")
    monkeypatch.setenv("UAGENT_SHRINK_CNT", "8")
    monkeypatch.setenv("UAGENT_SHRINK_MAX_TOKENS", "0")

    def _fake_compress(**kwargs):
        return [
            {"role": "system", "content": "SYSTEM_PROMPT"},
            {
                "role": "system",
                "content": "Summary of the conversation so far:\nS",
            },
            {"role": "user", "content": "tail"},
        ]

    projected_cache, projected = lmh._build_auto_shrink_projection(
        provider="openai",
        client=object(),
        depname="gpt-test",
        messages=msgs,
        core=SimpleNamespace(compress_history_with_llm=_fake_compress),
        cache_mgr=SimpleNamespace(clear_cache=lambda c: None),
        gemini_cache_name=None,
        call_maybe_thread_fn=lambda fn: fn(),
        use_responses_api=False,
    )

    assert projected_cache is None
    assert msgs == original
    assert projected != msgs
    assert lmh._messages_have_history_summary(projected)

    projection = lmh.build_auto_shrink_projection(
        provider="openai",
        client=object(),
        depname="gpt-test",
        messages=msgs,
        core=SimpleNamespace(compress_history_with_llm=_fake_compress),
        cache_mgr=SimpleNamespace(clear_cache=lambda c: None),
        gemini_cache_name=None,
        call_maybe_thread_fn=lambda fn: fn(),
        use_responses_api=False,
    )
    assert projection.changed is True
    assert projection.source_message_count == len(msgs)
    assert projection.projected_message_count == len(projection.messages)


def test_auto_shrink_projection_reuses_summary_across_appended_rounds(
    monkeypatch: pytest.MonkeyPatch,
):
    msgs = _make_dialog(5)
    monkeypatch.setenv("UAGENT_SHRINK_KEEP_LAST", "4")
    monkeypatch.setenv("UAGENT_SHRINK_CNT", "8")
    monkeypatch.setenv("UAGENT_SHRINK_MAX_TOKENS", "0")

    calls = {"n": 0}

    def _fake_compress(**kwargs):
        calls["n"] += 1
        return [
            {"role": "system", "content": "SYSTEM_PROMPT"},
            {
                "role": "system",
                "content": "Summary of the conversation so far:\nS",
            },
            {"role": "user", "content": "tail"},
        ]

    core = SimpleNamespace(compress_history_with_llm=_fake_compress)
    cache_mgr = SimpleNamespace(clear_cache=lambda c: None)

    first = lmh.build_auto_shrink_projection(
        provider="vertexai",
        client=object(),
        depname="gemini-2.5-pro",
        messages=msgs,
        core=core,
        cache_mgr=cache_mgr,
        gemini_cache_name="cached-1",
        call_maybe_thread_fn=lambda fn: fn(),
        use_responses_api=False,
    )
    assert calls["n"] == 1
    assert first.changed is True
    assert first.cache_name is None

    # Simulate next tool round appending messages to the unchanged raw history.
    msgs.append({"role": "assistant", "content": "tool call"})
    msgs.append({"role": "tool", "content": "tool result"})

    second = lmh.build_auto_shrink_projection(
        provider="vertexai",
        client=object(),
        depname="gemini-2.5-pro",
        messages=msgs,
        core=core,
        cache_mgr=cache_mgr,
        gemini_cache_name="cached-2",
        call_maybe_thread_fn=lambda fn: fn(),
        use_responses_api=False,
    )
    assert calls["n"] == 1
    assert second.changed is True
    assert second.cache_name is None
    assert core._gemini_cache_needs_refresh is True
    assert [m["content"] for m in second.messages[-2:]] == [
        "tool call",
        "tool result",
    ]
    assert lmh._messages_have_history_summary(list(second.messages))


def test_compress_preserves_complete_latest_tool_block():
    messages = [
        {"role": "system", "content": "SYSTEM_PROMPT"},
        {"role": "user", "content": "old request"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call-1",
                    "type": "function",
                    "function": {"name": "cmd_exec_json", "arguments": "{}"},
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "call-1",
            "name": "cmd_exec_json",
            "content": "result",
        },
        {"role": "user", "content": "latest request"},
    ]
    client = _FakeClient(["SUMMARY"])

    out = core.compress_history_with_llm(
        client=client,
        depname="gpt-test",
        messages=messages,
        keep_last=2,
        use_responses_api=False,
    )

    assert [message["role"] for message in out[-3:]] == ["assistant", "tool", "user"]


def test_logical_turn_spans_keep_parallel_tool_results_together():
    messages = [
        {"role": "user", "content": "first"},
        {
            "role": "assistant",
            "content": "dispatching tools",
            "tool_calls": [{"id": "call-a"}, {"id": "call-b"}],
        },
        {"role": "tool", "tool_call_id": "call-a", "content": "result a"},
        {"role": "tool", "tool_call_id": "call-b", "content": "result b"},
        {"role": "assistant", "content": "completed"},
        {"role": "user", "content": "second"},
        {"role": "assistant", "content": "answered"},
    ]

    assert history._logical_turn_spans(messages) == [(0, 5), (5, 7)]
    assert history._tool_aware_tail_start(messages, 2) == 0


def test_logical_turn_does_not_close_while_a_tool_call_is_pending():
    messages = [
        {"role": "user", "content": "first"},
        {"role": "assistant", "tool_calls": [{"id": "pending"}]},
        {"role": "user", "content": "interleaved"},
        {"role": "tool", "tool_call_id": "pending", "content": "result"},
        {"role": "assistant", "content": "completed"},
        {"role": "user", "content": "next turn"},
    ]

    assert history._logical_turn_spans(messages) == [(0, 5), (5, 6)]


def test_compression_chunks_never_split_a_logical_tool_turn(monkeypatch):
    monkeypatch.setenv("UAGENT_SHRINK_CHUNK_SIZE", "3")
    monkeypatch.setenv("UAGENT_SHRINK_SINGLE_SHOT", "0")
    monkeypatch.setattr(
        history, "_history_summary_chunk_token_budget", lambda *_args: 100_000
    )
    monkeypatch.setattr(
        history, "_estimate_history_summary_tokens", lambda *_args, **_kwargs: 1
    )
    monkeypatch.setattr(
        "uagent.providers.util_providers.detect_provider", lambda: "openai"
    )
    messages = [
        {"role": "system", "content": "SYSTEM_PROMPT"},
        {"role": "user", "content": "first request"},
        {
            "role": "assistant",
            "content": "dispatching tools",
            "tool_calls": [{"id": "call-a"}, {"id": "call-b"}],
        },
        {"role": "tool", "tool_call_id": "call-a", "content": "result a"},
        {"role": "tool", "tool_call_id": "call-b", "content": "result b"},
        {"role": "assistant", "content": "first request completed"},
        {"role": "user", "content": "second request"},
        {"role": "assistant", "content": "second response"},
        {"role": "user", "content": "latest request"},
        {"role": "assistant", "content": "latest response"},
    ]
    client = _FakeClient(["SUMMARY 1", "SUMMARY 2"])

    core.compress_history_with_llm(
        client=client,
        depname="gpt-test",
        messages=messages,
        keep_last=2,
        use_responses_api=False,
        emit_log=False,
    )

    calls = client.chat.completions.calls
    assert len(calls) == 2
    first_chunk = calls[0]["messages"][1]["content"]
    second_chunk = calls[1]["messages"][1]["content"]
    assert "result a" in first_chunk
    assert "result b" in first_chunk
    assert "result a" not in second_chunk
    assert "result b" not in second_chunk


def test_safe_assistant_cut_points_wait_for_all_parallel_tool_results():
    messages = [
        {"role": "user", "content": "request"},
        {"role": "assistant", "content": "pre-tool update"},
        {
            "role": "assistant",
            "tool_calls": [{"id": "call-a"}, {"id": "call-b"}],
        },
        {"role": "tool", "tool_call_id": "call-a", "content": "result a"},
        {"role": "tool", "tool_call_id": "call-b", "content": "result b"},
        {"role": "assistant", "content": "tools complete"},
        {"role": "assistant", "content": "later continuation"},
    ]

    cut_points = history._safe_assistant_cut_points(messages, 0, len(messages))

    assert cut_points == [2, 6]


def test_oversized_logical_turn_keeps_suffix_after_assistant_boundary(monkeypatch):
    monkeypatch.setattr(
        "uagent.providers.util_providers.detect_provider", lambda: "openai"
    )
    monkeypatch.setattr(
        history, "_history_summary_chunk_token_budget", lambda *_args: 50
    )

    def _estimate(items, *_args, **_kwargs):
        if items and items[0].get("role") == "system":
            text = str(items[1].get("content") or "")
            dialogue = [
                line
                for line in text.splitlines()
                if line.startswith(("User: ", "Assistant: ", "Tool: "))
            ]
            return sum(len(line) for line in dialogue) // 4
        return sum(len(str(item.get("content") or "")) for item in items) // 4

    monkeypatch.setattr(history, "_estimate_history_summary_tokens", _estimate)
    messages = [
        {"role": "system", "content": "SYSTEM_PROMPT"},
        {"role": "user", "content": "earlier request"},
        {"role": "assistant", "content": "earlier response"},
        {"role": "user", "content": "request"},
        {"role": "assistant", "content": "prefix to compact"},
        {"role": "assistant", "content": "recent suffix " + "x" * 300},
    ]
    client = _FakeClient(["COMPACTED PREFIX"])

    projected = core.compress_history_with_llm(
        client=client,
        depname="gpt-test",
        messages=messages,
        keep_last=2,
        use_responses_api=False,
        emit_log=False,
    )

    assert len(client.chat.completions.calls) == 1
    prompt_text = client.chat.completions.calls[0]["messages"][1]["content"]
    assert "prefix to compact" in prompt_text
    assert "recent suffix" not in prompt_text
    assert projected[-1] == messages[-1]


def test_oversized_turn_without_safe_assistant_cut_is_left_intact(monkeypatch):
    monkeypatch.setattr(
        "uagent.providers.util_providers.detect_provider", lambda: "openai"
    )
    monkeypatch.setattr(
        history, "_history_summary_chunk_token_budget", lambda *_args: 10
    )
    monkeypatch.setattr(
        history, "_estimate_history_summary_tokens", lambda *_args, **_kwargs: 100
    )
    messages = [
        {"role": "system", "content": "SYSTEM_PROMPT"},
        {"role": "user", "content": "request"},
        {
            "role": "assistant",
            "tool_calls": [{"id": "call-a"}, {"id": "call-b"}],
        },
        {"role": "tool", "tool_call_id": "call-a", "content": "result a"},
        {"role": "tool", "tool_call_id": "call-b", "content": "result b"},
        {"role": "assistant", "content": "complete"},
    ]
    client = _FakeClient([])

    projected = core.compress_history_with_llm(
        client=client,
        depname="gpt-test",
        messages=messages,
        keep_last=2,
        use_responses_api=False,
        emit_log=False,
    )

    assert projected == messages
    assert client.chat.completions.calls == []


def test_session_summary_debug_is_opt_in_and_does_not_log_content(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    messages = _make_dialog(2)

    core.compress_history_with_llm(
        client=_FakeClient([""]),
        depname="gpt-test",
        messages=messages,
        keep_last=1,
        emit_log=False,
    )
    assert "session-summary-debug" not in capsys.readouterr().err

    monkeypatch.setenv("UAGENT_SESSION_SUMMARY_DEBUG", "1")
    core.compress_history_with_llm(
        client=_FakeClient([""]),
        depname="gpt-test",
        messages=messages,
        keep_last=1,
        emit_log=False,
    )
    debug_output = capsys.readouterr().err
    assert '"event": "compression_input"' in debug_output
    assert '"call_path": "chat.completions"' in debug_output
    assert '"blank": true' in debug_output
    assert "user-0 fact-0" not in debug_output


def test_session_summary_debug_reports_llm_call_duration(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.setenv("UAGENT_SESSION_SUMMARY_DEBUG", "1")
    core.compress_history_with_llm(
        client=_FakeClient(["A concise summary"]),
        depname="gpt-test",
        messages=_make_dialog(2),
        keep_last=1,
        emit_log=False,
    )
    debug_output = capsys.readouterr().err
    assert '"event": "summary_llm_call"' in debug_output
    assert '"duration_ms":' in debug_output


def test_session_summary_debug_reports_responses_output_shape(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.setenv("UAGENT_SESSION_SUMMARY_DEBUG", "true")
    response = SimpleNamespace(
        status="incomplete",
        incomplete_details=SimpleNamespace(reason="max_output_tokens"),
        output=[
            SimpleNamespace(
                type="message",
                status="incomplete",
                content=[
                    SimpleNamespace(type="refusal", refusal="PRIVATE_RESPONSE_TEXT")
                ],
            )
        ],
    )
    client = SimpleNamespace(
        responses=SimpleNamespace(create=lambda **_kwargs: response)
    )

    core.compress_history_with_llm(
        client=client,
        depname="gpt-test",
        messages=_make_dialog(2),
        keep_last=1,
        use_responses_api=True,
        emit_log=False,
    )

    debug_output = capsys.readouterr().err
    assert '"call_path": "responses"' in debug_output
    assert '"response_status": "incomplete"' in debug_output
    assert '"incomplete_reason": "max_output_tokens"' in debug_output
    assert '"type": "refusal"' in debug_output
    assert "PRIVATE_RESPONSE_TEXT" not in debug_output


def test_compress_responses_api_accepts_mapping_shaped_response():
    response = {
        "output": [
            {
                "type": "message",
                "content": [{"type": "output_text", "text": "MAPPING_SUMMARY"}],
            }
        ]
    }
    client = SimpleNamespace(
        responses=SimpleNamespace(create=lambda **_kwargs: response)
    )

    out = core.compress_history_with_llm(
        client=client,
        depname="gpt-test",
        messages=_make_dialog(2),
        keep_last=0,
        use_responses_api=True,
        emit_log=False,
    )

    summaries = [message for message in out if lmh._is_history_summary_message(message)]
    assert len(summaries) == 1
    assert "MAPPING_SUMMARY" in summaries[0]["content"]


def test_compaction_hides_the_summarizer_reasoning(monkeypatch):
    # Compaction is background work: Gemini's thoughts used to appear on
    # screen during it, while the OpenAI paths show none.
    from uagent import reasoning_display
    from uagent.providers import llm_gemini

    monkeypatch.setattr(reasoning_display, "get_display_reasoning", lambda: True)
    shown: list[str] = []

    def fake_gemini(**kwargs):
        reasoning_display.show_reasoning(
            "THINKING", provider="Gemini", is_first=True, print_fn=shown.append
        )
        return "GEMINI_SUMMARY", [], {}

    monkeypatch.setattr(llm_gemini, "gemini_chat_with_tools", fake_gemini)
    monkeypatch.setenv("UAGENT_PROVIDER", "gemini")
    monkeypatch.setattr(
        "uagent.providers.util_providers.detect_provider", lambda: "gemini"
    )

    out = core.compress_history_with_llm(
        client=SimpleNamespace(),
        depname="gemini-test",
        messages=_make_dialog(3),
        keep_last=2,
        use_responses_api=False,
    )

    assert shown == []
    assert any("GEMINI_SUMMARY" in str(m.get("content")) for m in out)


def _patch_converse_summarizer(monkeypatch, fake_converse):
    from uagent.providers import llm_bedrock_converse

    monkeypatch.setattr(
        llm_bedrock_converse, "bedrock_converse_chat_with_tools", fake_converse
    )
    monkeypatch.setenv("UAGENT_PROVIDER", "bedrock")
    monkeypatch.delenv("UAGENT_BEDROCK_API", raising=False)
    monkeypatch.setattr(
        "uagent.providers.util_providers.detect_provider", lambda: "bedrock"
    )


def test_compress_converse_summary_disables_tools(monkeypatch):
    # The summarizer has no tool-execution loop: with tools enabled a
    # tool-only Converse response yields empty text, and accepting it
    # would drop the summarized history.
    seen: list[dict[str, Any]] = []

    def fake_converse(**kwargs):
        seen.append(kwargs)
        if kwargs.get("send_tools"):
            return "", [{"id": "call-1", "function": {"name": "read_file"}}]
        return "CONVERSE_SUMMARY", []

    _patch_converse_summarizer(monkeypatch, fake_converse)

    messages = _make_dialog(3)
    out = core.compress_history_with_llm(
        client=SimpleNamespace(),
        depname="bedrock-test",
        messages=messages,
        keep_last=2,
        use_responses_api=False,
        emit_log=False,
    )

    assert seen and all(call.get("send_tools") is False for call in seen)
    assert any("CONVERSE_SUMMARY" in str(m.get("content")) for m in out)


def test_compress_converse_empty_summary_keeps_history(monkeypatch):
    def fake_converse(**_kwargs):
        return "", [{"id": "call-1", "function": {"name": "read_file"}}]

    _patch_converse_summarizer(monkeypatch, fake_converse)

    messages = _make_dialog(3)
    out = core.compress_history_with_llm(
        client=SimpleNamespace(),
        depname="bedrock-test",
        messages=messages,
        keep_last=2,
        use_responses_api=False,
        emit_log=False,
    )

    assert out == messages


def test_compress_claude_summary_disables_tools(monkeypatch):
    from uagent.providers import llm_claude

    seen: list[dict[str, Any]] = []

    def fake_claude(**kwargs):
        seen.append(kwargs)
        if kwargs.get("send_tools"):
            return "", [{"id": "call-1", "function": {"name": "read_file"}}]
        return "CLAUDE_SUMMARY", []

    monkeypatch.setattr(llm_claude, "claude_chat_with_tools", fake_claude)
    monkeypatch.setenv("UAGENT_PROVIDER", "claude")
    monkeypatch.setattr(
        "uagent.providers.util_providers.detect_provider", lambda: "claude"
    )

    out = core.compress_history_with_llm(
        client=SimpleNamespace(),
        depname="claude-test",
        messages=_make_dialog(3),
        keep_last=2,
        use_responses_api=False,
        emit_log=False,
    )

    assert seen and all(call.get("send_tools") is False for call in seen)
    assert any("CLAUDE_SUMMARY" in str(m.get("content")) for m in out)


def test_compress_empty_summary_keeps_history():
    messages = _make_dialog(2)
    out = core.compress_history_with_llm(
        client=_FakeClient([""]),
        depname="gpt-test",
        messages=messages,
        keep_last=1,
        emit_log=False,
    )

    assert out == messages
