from __future__ import annotations

from contextvars import ContextVar
from types import SimpleNamespace
from typing import Any

import pytest

from uagent.runtime.observability import bootstrap
from uagent.tools import context as tool_context
from uagent.tools.sub_agent_tool import SubAgentRunner


class _FakeSpan:
    def __init__(self, call: dict[str, Any]) -> None:
        self.call = call

    def set_attribute(self, key: str, value: Any) -> None:
        self.call["attributes"][key] = value

    def set_status(self, status: str, description: str | None = None) -> None:
        self.call.setdefault("statuses", []).append((status, description))


class _FakeSpanManager:
    def __init__(self, backend: "_FakeBackend", call: dict[str, Any]) -> None:
        self.backend = backend
        self.call = call
        self.span = _FakeSpan(call)
        self.token = None

    def __enter__(self) -> _FakeSpan:
        self.call["parent"] = self.backend.active.get()
        label = self.call["attributes"].get("uag.agent.name") or self.call["operation"]
        self.token = self.backend.active.set(label)
        return self.span

    def __exit__(self, exc_type, exc, traceback) -> bool:
        self.call["exc_type"] = exc_type
        if self.token is not None:
            self.backend.active.reset(self.token)
        return False


class _FakeBackend:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.active: ContextVar[str | None] = ContextVar(
            "fake_observability_active_subagent_llm", default="root"
        )

    def start_span(
        self,
        operation: str,
        *,
        attributes: dict[str, Any] | None = None,
        root: bool = False,
    ) -> _FakeSpanManager:
        call = {
            "operation": operation,
            "attributes": dict(attributes or {}),
            "root": root,
        }
        self.calls.append(call)
        return _FakeSpanManager(self, call)


@pytest.fixture
def backend(monkeypatch) -> _FakeBackend:
    fake = _FakeBackend()
    monkeypatch.setattr(bootstrap, "get_observability_backend", lambda: fake)
    return fake


def _chat_calls(backend: _FakeBackend) -> list[dict[str, Any]]:
    return [call for call in backend.calls if call["operation"] == "chat"]


def test_retry_round_opens_one_chat_span_for_all_attempts(backend, monkeypatch) -> None:
    runner = SubAgentRunner()
    attempts = {"count": 0}

    def flaky_single_round(
        provider, client, model_name, system_prompt, user_prompt, timeout
    ):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise RuntimeError("transient")
        return "done", {
            "prompt_tokens": 11,
            "completion_tokens": 7,
            "total_tokens": 18,
        }

    monkeypatch.setattr(runner, "_call_llm_single_round", flaky_single_round)
    monkeypatch.setattr(runner, "_wait_for_retry", lambda seconds: None)

    raw, retries, usage = runner._call_with_retry(
        "openai", object(), "gpt-test", "sys", "user", 0, 2, "text"
    )

    assert raw == "done"
    assert retries == 1
    assert usage["total_tokens"] == 18
    chats = _chat_calls(backend)
    assert len(chats) == 1
    assert chats[0]["attributes"]["uag.llm.provider"] == "openai"
    assert chats[0]["attributes"]["uag.llm.model"] == "gpt-test"
    assert chats[0]["attributes"]["uag.tokens.reported.input"] == 11
    assert chats[0]["attributes"]["uag.tokens.reported.output"] == 7
    assert chats[0]["exc_type"] is None


def test_exhausted_retry_round_marks_chat_span_error(backend, monkeypatch) -> None:
    runner = SubAgentRunner()

    def always_fail(*args):
        raise RuntimeError("provider down")

    monkeypatch.setattr(runner, "_call_llm_single_round", always_fail)
    monkeypatch.setattr(runner, "_wait_for_retry", lambda seconds: None)

    raw, retries, usage = runner._call_with_retry(
        "openai", object(), "gpt-test", "sys", "user", 0, 1, "text"
    )

    assert '"status": "error"' in raw
    assert retries == 1
    chats = _chat_calls(backend)
    assert len(chats) == 1
    assert chats[0]["statuses"] == [("error", "llm call failed after retries")]
    assert chats[0]["exc_type"] is None


def test_native_openai_round_opens_chat_span_with_usage(backend) -> None:
    runner = SubAgentRunner()
    response = SimpleNamespace(
        choices=[
            SimpleNamespace(message=SimpleNamespace(content="done", tool_calls=None))
        ],
        usage=SimpleNamespace(prompt_tokens=5, completion_tokens=3, total_tokens=8),
    )
    client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=lambda **kwargs: response)
        )
    )

    text, calls, usage = runner._call_openai_with_tools(
        client, "gpt-test", "sys", [{"role": "user", "content": "hi"}], [], 0, "openai"
    )

    assert text == "done"
    assert calls == []
    assert usage["total_tokens"] == 8
    chats = _chat_calls(backend)
    assert len(chats) == 1
    assert chats[0]["attributes"]["uag.tokens.reported.input"] == 5
    assert chats[0]["attributes"]["uag.tokens.reported.output"] == 3


def test_native_responses_round_opens_chat_span_with_usage(
    backend, monkeypatch
) -> None:
    runner = SubAgentRunner()
    monkeypatch.setattr(
        "uagent.providers.responses_common.parse_responses_response",
        lambda response: ("done", "", [], "resp-1", []),
    )
    response = SimpleNamespace(
        usage=SimpleNamespace(input_tokens=9, output_tokens=4, total_tokens=13)
    )
    client = SimpleNamespace(
        responses=SimpleNamespace(create=lambda **kwargs: response)
    )

    text, calls, usage = runner._call_responses_with_tools(
        client, "gpt-test", "sys", [{"role": "user", "content": "hi"}], [], 0, "openai"
    )

    assert text == "done"
    assert calls == []
    assert usage["total_tokens"] == 13
    chats = _chat_calls(backend)
    assert len(chats) == 1
    assert chats[0]["attributes"]["uag.tokens.reported.input"] == 9
    assert chats[0]["attributes"]["uag.tokens.reported.output"] == 4


def test_chat_span_parents_under_active_sub_agent_span(backend, monkeypatch) -> None:
    runner = SubAgentRunner()
    monkeypatch.setattr(
        runner,
        "_call_llm_single_round",
        lambda *args: (
            "done",
            {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        ),
    )

    token = tool_context.set_active_sub_agent("planner")
    try:
        runner._call_with_retry(
            "openai", object(), "gpt-test", "sys", "user", 0, 0, "text"
        )
    finally:
        tool_context.reset_active_sub_agent(token)

    assert [call["operation"] for call in backend.calls] == ["invoke_agent", "chat"]
    assert backend.calls[1]["parent"] == "planner"


def test_broken_backend_does_not_break_round(monkeypatch) -> None:
    class _BrokenBackend:
        def start_span(self, *args, **kwargs):
            raise RuntimeError("otel unavailable")

    monkeypatch.setattr(
        bootstrap, "get_observability_backend", lambda: _BrokenBackend()
    )
    runner = SubAgentRunner()
    monkeypatch.setattr(
        runner,
        "_call_llm_single_round",
        lambda *args: (
            "done",
            {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        ),
    )

    raw, _retries, usage = runner._call_with_retry(
        "openai", object(), "gpt-test", "sys", "user", 0, 0, "text"
    )

    assert raw == "done"
    assert usage["total_tokens"] == 2
