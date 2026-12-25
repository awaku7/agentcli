"""Auto-Pilot's reviewer asks from outside the conversation, on both paths."""

from __future__ import annotations

import copy

import pytest

from tests import (
    test_claude_registry,
    test_gemini_registry,
    test_message_api_registry,
    test_registry_chat_parity,
    test_responses_registry_parity,
)
from uagent import uagent_llm
from uagent.runtime.judgment_core import JudgmentCore

JUDGE = [
    {"role": "system", "content": "You are a reviewer."},
    {"role": "user", "content": "a goal"},
    {"role": "assistant", "content": "It is done."},
    {"role": "user", "content": "COMPLETE or CONTINUE?"},
]
MODULES = {
    "responses": test_responses_registry_parity,
    "chat": test_registry_chat_parity,
    "claude": test_claude_registry,
    "gemini": test_gemini_registry,
    "message_api": test_message_api_registry,
}

responses_turn = test_responses_registry_parity.turn
chat_turn = test_registry_chat_parity.turn
claude_turn = test_claude_registry.turn
gemini_turn = test_gemini_registry.turn
message_api_turn = test_message_api_registry.turn


@pytest.fixture
def sdk(monkeypatch):
    test_gemini_registry._stand_in_sdk(monkeypatch)
    return "stand-in"


@pytest.fixture(params=["1", "0"], ids=["streaming", "complete"])
def judge(monkeypatch, request):
    """Run a turn of one of the fixtures as a reviewer request."""
    real = uagent_llm.run_llm_rounds
    verdicts: list[str] = []

    def reviewer(*args, **kwargs):
        verdicts.append(
            real(
                *args,
                judgment_mode=True,
                judgment_messages=copy.deepcopy(JUDGE),
                preserve_tool_loop_state=True,
                **kwargs,
            )
        )

    def run(kind, *args, **kwargs):
        turn = request.getfixturevalue(f"{kind}_turn")
        monkeypatch.setenv("UAGENT_STREAMING", request.param)
        monkeypatch.setattr(uagent_llm, "run_llm_rounds", reviewer)
        monkeypatch.setattr(MODULES[kind], "run_llm_rounds", reviewer, raising=False)
        result = turn(*args, **kwargs)
        result.verdict = verdicts.pop()
        return result

    return run


CASES = [
    ("responses", "openai"),
    ("responses", "azure"),
    ("responses", "deepseek"),
    ("responses", "openrouter"),
    ("responses", "bedrock"),
    ("chat", "openai"),
    ("chat", "ollama"),
    ("chat", "vllm"),
    ("chat", "pfn"),
    ("chat", "inception"),
    ("chat", "foundry_local"),
    ("chat", "mimo"),
    ("chat", "zai"),
    ("message_api", "bedrock"),
    ("claude", "claude"),
    ("gemini", "gemini"),
    ("gemini", "vertexai"),
]


@pytest.mark.parametrize("registry", [True, False], ids=["registry", "older"])
@pytest.mark.parametrize(("kind", "provider"), CASES)
def test_the_reviewer_leaves_the_conversation_alone(
    judge, capsys, kind, provider, registry
):
    if not registry and provider in {"pfn", "inception"}:
        pytest.skip("the older adapters offer tools or cut the answer")
    state = {"previous_response_id": "resp_main", "provider": provider}
    logged: list = []
    args = (provider,) if kind == "chat" else ()
    kwargs = {} if kind in {"chat", "claude"} else {"provider": provider}

    capsys.readouterr()
    result = judge(
        kind,
        *args,
        registry=registry,
        responses_state=state,
        log_message=logged.append,
        **kwargs,
    )

    assert result.verdict == "done"
    assert len(result.calls) == 1
    call = result.calls[0]
    assert "You are a reviewer." in str(call)
    assert "COMPLETE or CONTINUE?" in str(call)
    assert not call.get("tools")
    assert not call.get("previous_response_id")
    # Nothing of it reaches the conversation, the session or the screen.
    assert result.history == [{"role": "user", "content": "hello"}]
    assert state["previous_response_id"] == "resp_main"
    assert getattr(result.core, "records", []) == []
    assert logged == []
    assert capsys.readouterr().out.strip() == ""


def test_other_state_is_shared_with_the_host():
    class Host:
        responses_state = {"previous_response_id": "resp_main"}
        workdir = "/work"

    host = Host()
    core = JudgmentCore(host)

    core.responses_state["previous_response_id"] = "resp_judge"
    core.context_plan = "plan"
    core._last_responses_usage = {"input_tokens": 3}

    assert core.workdir == "/work"
    assert core.context_plan == "plan"
    assert host.responses_state == {"previous_response_id": "resp_main"}
    assert not hasattr(host, "context_plan")
    assert host._last_responses_usage == {"input_tokens": 3}
    assert not hasattr(core, "no_such_attribute")
