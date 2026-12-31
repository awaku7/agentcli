"""The provider registry recovers from provider failures by itself.

These tests pin which failures are tried again, and how often.
"""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import openai
import pytest

import uagent.core as core_mod
from uagent import llm_errors
from uagent.providers.responses_runtime import ResponsesRuntime
from uagent.runtime import round_error_recovery
from uagent.uagent_llm import run_llm_rounds
from tests.test_round_integration_regressions import (
    DeterministicTestWorkspaceKeyProvider,
)

MODEL = "gpt-5.4-nano"
OK = "the answer"


def _status_error(cls, status: int, message: str, *, headers=None, body=None):
    request = httpx.Request("POST", "https://example.com/v1/responses")
    response = httpx.Response(status, headers=headers, request=request)
    return cls(message, response=response, body=body)


def _bad_request(message: str):
    return _status_error(openai.BadRequestError, 400, message)


def _rate_limited():
    return _status_error(
        openai.RateLimitError, 429, "Rate limit", headers={"retry-after": "3"}
    )


def _reply(text: str, response_id: str | None = "resp_new"):
    return SimpleNamespace(
        id=response_id,
        status="completed",
        output_text=text,
        output=[
            SimpleNamespace(
                type="message",
                content=[SimpleNamespace(type="output_text", text=text)],
            )
        ],
    )


class _Responses:
    def __init__(self, steps: list[object]) -> None:
        self.steps = list(steps)
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        step = self.steps.pop(0) if self.steps else _reply(OK)
        if isinstance(step, Exception):
            raise step
        return step


class _Core:
    SYSTEM_PROMPT = "sys"
    _is_web = False
    tools_enabled = True

    def __init__(self, state: dict) -> None:
        self.responses_state = state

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


@pytest.fixture(autouse=True)
def workspace_key(monkeypatch):
    monkeypatch.setattr(
        "uagent.runtime.round_identity.CredentialStoreWorkspaceKeyProvider",
        lambda: DeterministicTestWorkspaceKeyProvider(),
    )


@pytest.fixture
def turn(monkeypatch):
    """Run one turn."""
    monkeypatch.setenv("UAGENT_STREAMING", "0")
    monkeypatch.setenv("UAGENT_RESPONSES", "1")
    monkeypatch.setenv("UAGENT_REASONING", "off")
    monkeypatch.setenv("UAGENT_429_MAX_RETRIES", "2")
    monkeypatch.setattr(core_mod, "tools_enabled", False)
    waits: list[float] = []
    monkeypatch.setattr(llm_errors.time, "sleep", waits.append)
    recorded: list[BaseException] = []
    monkeypatch.setattr(
        "uagent.runtime.llm_error_log.record_llm_error",
        lambda *, error, **_kw: recorded.append(error),
    )

    def run(*steps, state=None, messages=None):
        state = dict(state or {}, provider="openai", model=MODEL)
        core = _Core(state)
        core.responses_runtime = ResponsesRuntime(provider="openai", model=MODEL)
        monkeypatch.setattr(core_mod, "responses_state", state)
        responses = _Responses(list(steps))
        clients: list[object] = []

        def make_client(_core):
            clients.append(SimpleNamespace(responses=responses))
            return "openai", clients[-1], MODEL

        messages = messages or [{"role": "user", "content": "hello"}]
        answer = run_llm_rounds(
            "openai",
            SimpleNamespace(responses=responses),
            MODEL,
            messages,
            core=core,
            make_client_fn=make_client,
            append_result_to_outfile_fn=lambda _text: None,
            try_open_images_from_text_fn=lambda _text: None,
        )
        return SimpleNamespace(
            answer=answer,
            calls=responses.calls,
            messages=messages,
            state=state,
            core=core,
            clients=clients,
            waits=waits,
            recorded=recorded,
        )

    return run


def test_a_rate_limit_waits_and_repeats_on_the_registry(turn):
    result = turn(
        _rate_limited(),
        _status_error(openai.InternalServerError, 503, "Service unavailable"),
    )

    assert len(result.calls) == 3
    # Every sleep of the process is collected, not only the retry's.
    assert 3 in result.waits
    assert len(result.clients) == 2
    assert result.messages[-1]["content"] == OK
    assert result.recorded == []
    assert result.state["previous_response_id"] == "resp_new"
    assert result.core.responses_runtime.state == "Fresh"


def test_a_lasting_rate_limit_ends_the_round_once(turn):
    result = turn(*[_rate_limited() for _ in range(9)])

    # UAGENT_429_MAX_RETRIES=2: the first request and two repeats.
    assert len(result.calls) == 3
    assert len(result.recorded) == 1
    assert result.core._last_round_reason == "error"
    assert result.messages[-1]["role"] == "user"


def test_a_stale_response_id_is_replaced_by_the_full_history(turn):
    messages = [
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "reply"},
        {"role": "user", "content": "second"},
    ]
    result = turn(
        _bad_request("Previous response with id 'resp_old' not found."),
        state={"previous_response_id": "resp_old"},
        messages=messages,
    )

    assert result.calls[0]["previous_response_id"] == "resp_old"
    assert "previous_response_id" not in result.calls[1]
    assert "first" in str(result.calls[1]["input"])
    assert len(result.calls) == 2
    # The next turn may continue the new response again.
    assert "_stale_rid_occurred" not in result.state
    assert result.state["previous_response_id"] == "resp_new"


def test_a_plain_bad_request_is_not_sent_again(turn):
    result = turn(_bad_request("Unknown parameter: 'foo'."))

    assert len(result.calls) == 1
    assert len(result.recorded) == 1


def test_a_refused_key_is_not_sent_again(turn):
    result = turn(_status_error(openai.AuthenticationError, 401, "Invalid API key"))

    assert len(result.calls) == 1
    assert len(result.recorded) == 1


@pytest.mark.parametrize("failures", [1, 5])
def test_a_connection_error_is_repeated_once(turn, failures):
    request = httpx.Request("POST", "https://example.com/v1/responses")
    result = turn(
        *[openai.APIConnectionError(request=request) for _ in range(failures)]
    )

    assert len(result.calls) == 2
    assert len(result.recorded) == (0 if failures == 1 else 1)


def test_reasoning_is_dropped_when_the_model_rejects_it(turn, monkeypatch):
    monkeypatch.setenv("UAGENT_REASONING", "high")
    result = turn(_bad_request("this model does not support thinking"))

    assert result.calls[0]["reasoning"]["effort"] == "high"
    assert "effort" not in result.calls[1].get("reasoning", {})
    assert len(result.calls) == 2


def test_an_unsupported_effort_falls_back_to_the_nearest(turn, monkeypatch):
    monkeypatch.setenv("UAGENT_REASONING", "xhigh")
    result = turn(_bad_request("Invalid value: 'xhigh' for reasoning.effort"))

    assert [call["reasoning"]["effort"] for call in result.calls] == ["xhigh", "high"]


@pytest.mark.parametrize("failures", [1, 5])
def test_a_context_overflow_repeats_once_with_less_history(turn, failures):
    overflow = _status_error(
        openai.BadRequestError,
        400,
        "too long",
        body={"code": "context_length_exceeded", "message": "too long"},
    )
    messages = [
        {"role": "user", "content": "older context " + "x" * 4_000},
        {"role": "assistant", "content": "old reply"},
        {"role": "user", "content": "latest request"},
    ]
    result = turn(*[overflow] * failures, messages=messages)

    assert len(result.calls) == 2
    assert "latest request" in str(result.calls[1]["input"])
    assert "older context" not in str(result.calls[1]["input"])
    answered = result.messages[-1]["content"] == OK
    assert answered is (failures == 1)


def test_an_empty_reply_is_repeated_and_then_handed_to_the_round_loop(turn):
    result = turn(_reply("", None), _reply("", None))

    # Two empty replies end the round; the loop's nudge starts the next one.
    assert len(result.calls) == 3
    assert result.messages[-1]["content"] == OK
    assert "previous assistant reply was empty" in str(result.messages[-2])


def _early_end(text: str = "", reason: str = "max_output_tokens"):
    reply = _reply(text)
    reply.status = "incomplete"
    reply.incomplete_details = SimpleNamespace(reason=reason)
    return reply


def test_an_empty_reply_with_a_response_id_does_not_end_the_turn(turn, capsys):
    messages = [
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "reply"},
        {"role": "user", "content": "second"},
    ]
    thinking_only = SimpleNamespace(
        id="resp_empty",
        status="completed",
        output_text="",
        output=[SimpleNamespace(type="reasoning", summary=[], content=[])],
    )
    result = turn(
        thinking_only, state={"previous_response_id": "resp_old"}, messages=messages
    )

    assert len(result.calls) == 2
    # The empty response is not continued; the history is sent again.
    assert "previous_response_id" not in result.calls[1]
    assert "first" in str(result.calls[1]["input"])
    assert result.messages[-1]["content"] == OK
    assert result.state["previous_response_id"] == "resp_new"
    assert "completed without text" in capsys.readouterr().out


def test_an_empty_reply_says_what_it_consisted_of(turn, monkeypatch, capsys):
    monkeypatch.setenv("UAGENT_VERBOSITY", "medium")
    reply = _early_end()
    reply.output = [
        SimpleNamespace(type="reasoning", summary=[], content=[]),
        SimpleNamespace(type="compaction"),
    ]
    reply.usage = SimpleNamespace(
        input_tokens=10, output_tokens=4096, total_tokens=4106
    )
    turn(reply)

    assert (
        "max_output_tokens; output: reasoning, compaction; "
        "output tokens: 4096, limit: 4096 from UAGENT_VERBOSITY"
    ) in capsys.readouterr().out


def test_a_lasting_empty_reply_is_reported_with_its_reason(turn, capsys):
    result = turn(*[_early_end(reason="content_filter") for _ in range(20)])

    # Two requests in each of the three rounds.
    assert len(result.calls) == 6
    shown = capsys.readouterr()
    assert "empty assistant message" in shown.err
    assert "content_filter" in shown.err


@pytest.mark.parametrize("streaming", ["0", "1"])
def test_a_cut_off_reply_is_shown_and_marked(turn, monkeypatch, capsys, streaming):
    monkeypatch.setenv("UAGENT_STREAMING", streaming)
    reply = _early_end("the beginning")
    if streaming == "1":
        reply = iter(
            [
                SimpleNamespace(
                    type="response.output_text.delta", delta="the beginning"
                ),
                SimpleNamespace(type="response.incomplete", response=reply),
            ]
        )
    result = turn(reply)

    assert len(result.calls) == 1
    assert result.messages[-1]["content"] == "the beginning"
    assert "max_output_tokens" in capsys.readouterr().out


def test_a_refusal_is_shown_as_the_answer(turn):
    refusal = SimpleNamespace(
        id="resp_no",
        status="completed",
        output_text="",
        output=[
            SimpleNamespace(
                type="message",
                content=[SimpleNamespace(type="refusal", refusal="I can't do that.")],
            )
        ],
    )
    result = turn(refusal)

    assert len(result.calls) == 1
    assert result.messages[-1]["content"] == "I can't do that."


def test_a_failure_inside_the_stream_is_repeated(turn, monkeypatch):
    monkeypatch.setenv("UAGENT_STREAMING", "1")
    failed = SimpleNamespace(
        type="response.failed",
        response=SimpleNamespace(
            error=SimpleNamespace(code="server_error", message="please retry")
        ),
    )
    answered = [
        SimpleNamespace(type="response.output_text.delta", delta=OK),
        SimpleNamespace(
            type="response.completed", response=SimpleNamespace(id="resp_new")
        ),
    ]
    result = turn(iter([failed]), iter(answered))

    assert len(result.calls) == 2
    assert result.messages[-1]["content"] == OK


def test_a_fault_in_our_own_code_is_shown_and_not_repeated(turn, capsys):
    result = turn(TypeError("cannot convert"), _reply(OK))

    assert len(result.calls) == 1
    assert "[LLM Error]" in capsys.readouterr().out
    assert [type(error) for error in result.recorded] == [TypeError]
    assert result.messages[-1]["role"] == "user"


def test_a_fault_before_the_request_is_shown(turn, monkeypatch, capsys):
    def fail(**_kwargs):
        raise ValueError("a bad setting")

    monkeypatch.setattr(
        "uagent.providers.openai_projection_policy.build_openai_projection", fail
    )

    result = turn(_reply(OK))

    assert result.calls == []
    assert "a bad setting" in capsys.readouterr().out


def _recovery(core, client):
    return round_error_recovery.RoundErrorRecovery(
        provider="any",
        model="m",
        core=core,
        make_client_fn=lambda _core: ("any", client, "m"),
        max_retries_429=1,
        retry_base=0.0,
        retry_cap=0.0,
        responses_state={},
        retry_once=True,
    )


@pytest.mark.parametrize("provider", ["pfn", "inception", "nvidia"])
def test_other_registry_runtimes_keep_the_error_for_recovery(
    monkeypatch, tmp_path, provider
):
    from uagent.llm_registry_round import _try_registry_simple_chat_round

    monkeypatch.setattr(llm_errors.time, "sleep", lambda _seconds: None)
    calls: list[dict] = []

    def create(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise _rate_limited()
        chunk = SimpleNamespace(
            choices=[
                SimpleNamespace(
                    delta=SimpleNamespace(content=OK, tool_calls=[]),
                    finish_reason="stop",
                )
            ]
        )
        return iter([chunk])

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
    )
    core = SimpleNamespace(
        workdir=str(tmp_path), cancellation_token=None, responses_state={}
    )

    result = _try_registry_simple_chat_round(
        provider=provider,
        client=client,
        depname="m",
        call_messages=[{"role": "user", "content": "hello"}],
        core=core,
        use_responses_api=False,
        stream_responses=True,
        send_tools_this_round=False,
        round_count=1,
        recovery=_recovery(core, client),
    )

    assert result is not None and result[:2] == (True, OK)
    assert len(calls) == 2


@pytest.mark.parametrize("remote", [True, False])
def test_a_changed_server_context_is_sent_once_more(monkeypatch, remote):
    """After a remote compaction, or once xAI drops its compaction item."""
    from uagent import llm_registry_round

    state = {"previous_response_id": "resp_compacted"}
    core = SimpleNamespace(responses_state=state, cancellation_token=None)
    seen: list[tuple[int, str | None]] = []

    def attempt_once(*, attempt, **_kwargs):
        seen.append((attempt.number, state.get("previous_response_id")))
        if attempt.number == 0:
            attempt.resend = True
            attempt.remote_recovery_used = remote
            attempt.error = None if remote else RuntimeError("item rejected")
            return None
        assert attempt.remote_recovery_used is remote
        return True, OK, "", []

    monkeypatch.setattr(llm_registry_round, "_registry_attempt", attempt_once)

    result = llm_registry_round._try_registry_simple_chat_round(
        provider="any",
        client=None,
        depname="m",
        call_messages=[],
        core=core,
        use_responses_api=remote,
        send_tools_this_round=False,
        recovery=_recovery(core, None),
    )

    assert result == (True, OK, "", [])
    # Only a compacted server context is worth continuing.
    assert seen[1] == (1, "resp_compacted" if remote else None)


def test_unexpected_errors_are_not_repeated_without_retry_once():
    recovery = round_error_recovery.RoundErrorRecovery(
        provider="openai",
        model="m",
        core=SimpleNamespace(),
        make_client_fn=lambda _core: ("openai", None, "m"),
        max_retries_429=1,
        retry_base=0.0,
        retry_cap=0.0,
    )

    decision = recovery.handle(
        RuntimeError("odd"),
        client=None,
        call_messages=[],
        send_tools=False,
        use_responses_api=False,
        used_previous_response_id=False,
    )

    assert decision.retry is False


def test_a_cut_tool_result_takes_its_call_along():
    from uagent.runtime.round_error_recovery import _without_cut_tool_rounds

    def calling(*call_ids):
        return {"role": "assistant", "tool_calls": [{"id": id_} for id_ in call_ids]}

    def result(call_id):
        return {"role": "tool", "tool_call_id": call_id}

    user = {"role": "user", "content": "go on"}
    whole = [user, calling("a", "b"), result("a"), result("b")]

    assert _without_cut_tool_rounds(whole) == whole
    # One of two results is gone, and a call has none at all.
    assert _without_cut_tool_rounds(
        [*whole, calling("c", "d"), result("c"), calling("e"), user]
    ) == [*whole, user]
