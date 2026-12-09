"""AG-UI Stop hook: the turn-end continuation consultation.

A run may declare ``{"point": "Stop"}``; when its turn ends
naturally the server emits the ``hook`` CUSTOM event with an
excerpt of the final answer, and the client may answer
``{hookId, decision: "continue", reason}`` to run one more turn
with the reason appended as a user message (at most 3 continues
per run).  The consultation is advisory and fail-open: no answer,
a ``stop`` verdict, or a failing consultant simply ends the run.
"""

from __future__ import annotations

import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from uagent.a2a import agui as agui_mod
from uagent.a2a import server
from uagent.a2a.task_store import InMemoryTaskStore
from uagent.runtime.identity_context import (
    RunScope,
    bind_hook_consultant,
    bind_run_scope,
    current_run_scope,
)


async def _allow_auth():
    return {"subject": "test"}


def _serve(monkeypatch: pytest.MonkeyPatch, fake) -> TestClient:
    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1")
    # Keep a missed hook answer from parking a test for minutes:
    # the hook wait shares the human_ask timeout.
    monkeypatch.setenv("UAGENT_HUMAN_ASK_TIMEOUT_SEC", "10")
    monkeypatch.setattr(server, "require_bearer_auth", _allow_auth)
    monkeypatch.setattr(server, "_build_task_store", InMemoryTaskStore)
    monkeypatch.setattr(server, "run_once", fake)
    app = server.build_app(credential_store=object(), sandbox_required=False)
    return TestClient(app)


def _payload(**extra):
    payload = {
        "threadId": "thread-stop",
        "runId": "run-stop",
        "messages": [{"role": "user", "content": "do it"}],
    }
    payload.update(extra)
    return payload


def _final_text(events) -> str:
    finished = [e for e in events if e["type"] == "RUN_FINISHED"]
    assert finished, events
    return finished[0]["result"]


def _make_stop_fake(seen):
    def fake_run_once(*, user_text, task_id, history=None):
        from uagent.runtime.identity_context import hook_consultant

        consultant = hook_consultant()
        reason = consultant("Stop", "first answer") if consultant else None
        seen.append(reason)
        if reason:
            return {
                "role": "assistant",
                "content": f"continued: {reason}",
            }, None
        return {"role": "assistant", "content": "first answer"}, None

    return fake_run_once


# -- Declaration validation ---------------------------------------------------


def test_stop_declaration_with_matcher_is_400(monkeypatch) -> None:
    client = _serve(monkeypatch, _make_stop_fake([]))
    resp = client.post(
        "/agui/run",
        json=_payload(hooks=[{"point": "Stop", "matcher": "x"}]),
    )
    assert resp.status_code == 400


# -- Round trip through the endpoint ------------------------------------------


def test_stop_continue_round_trip(monkeypatch) -> None:
    seen: list = []
    client = _serve(monkeypatch, _make_stop_fake(seen))
    events = []
    with client.stream(
        "POST", "/agui/run", json=_payload(hooks=[{"point": "Stop"}])
    ) as resp:
        assert resp.status_code == 200
        for line in resp.iter_lines():
            if not line.startswith("data: "):
                continue
            event = json.loads(line[len("data: ") :])
            events.append(event)
            if event["type"] == "CUSTOM" and event.get("name") == "hook":
                value = event["value"]
                assert value["point"] == "Stop"
                assert value["response"] == "first answer"
                ans = client.post(
                    "/agui/runs/run-stop/answer",
                    json={
                        "hookId": value["hookId"],
                        "decision": "continue",
                        "reason": "also check the tests",
                    },
                )
                assert ans.status_code == 200, ans.text
            if event["type"] in ("RUN_FINISHED", "RUN_ERROR"):
                break
    assert seen == ["also check the tests"]
    assert _final_text(events) == "continued: also check the tests"


def test_stop_answer_validation(monkeypatch) -> None:
    seen: list = []
    client = _serve(monkeypatch, _make_stop_fake(seen))
    with client.stream(
        "POST", "/agui/run", json=_payload(hooks=[{"point": "Stop"}])
    ) as resp:
        assert resp.status_code == 200
        for line in resp.iter_lines():
            if not line.startswith("data: "):
                continue
            event = json.loads(line[len("data: ") :])
            if event["type"] == "CUSTOM" and event.get("name") == "hook":
                hook_id = event["value"]["hookId"]
                no_reason = client.post(
                    "/agui/runs/run-stop/answer",
                    json={"hookId": hook_id, "decision": "continue"},
                )
                assert no_reason.status_code == 400, no_reason.text
                bogus = client.post(
                    "/agui/runs/run-stop/answer",
                    json={"hookId": hook_id, "decision": "bogus"},
                )
                assert bogus.status_code == 400, bogus.text
                ok = client.post(
                    "/agui/runs/run-stop/answer",
                    json={"hookId": hook_id, "decision": "stop"},
                )
                assert ok.status_code == 200, ok.text
            if event["type"] in ("RUN_FINISHED", "RUN_ERROR"):
                break
    assert seen == [None]


# -- AguiRun level --------------------------------------------------------------


def _stop_run(points=("Stop",), timeout=5):
    return agui_mod.AguiRun(
        run_id="r",
        thread_id="t",
        task_id="task",
        hook_points=frozenset(points),
        hook_timeout=timeout,
    )


def _wait_hook_value(run) -> dict:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        for event in run.buffer.wait_events(0, 0.05):
            if event.get("name") == "hook":
                return event["value"]
    raise AssertionError("the hook event never went out")


def _consult(run, answer) -> str | None:
    box: dict = {}

    def ask():
        box["reason"] = run.run_consult_hook("Stop", "the final answer")

    thread = threading.Thread(target=ask)
    thread.start()
    value = _wait_hook_value(run)
    assert value["point"] == "Stop"
    assert value["response"] == "the final answer"
    assert run.deliver_hook_answer(value["hookId"], answer)
    thread.join(timeout=5)
    assert not thread.is_alive()
    return box["reason"]


def test_run_stop_hook_continue_reason_is_capped() -> None:
    run = _stop_run()
    reason = _consult(run, {"decision": "continue", "reason": "x" * 2500})
    assert reason == "x" * 2000


def test_run_stop_hook_stop_and_malformed_answers_end_the_run() -> None:
    assert _consult(_stop_run(), {"decision": "stop"}) is None
    assert _consult(_stop_run(), {"decision": "continue"}) is None
    assert _consult(_stop_run(), {"decision": "continue", "reason": ""}) is None
    assert _consult(_stop_run(), {"additionalContext": "nope"}) is None


def test_run_stop_hook_undeclared_point_emits_nothing() -> None:
    run = _stop_run(points=())
    assert run.run_consult_hook("Stop", "anything") is None
    assert run.buffer.wait_events(0, 0.05) == []


# -- Engine level ---------------------------------------------------------------


class TestEngineStopContinuations:
    def _drive(
        self,
        monkeypatch,
        *,
        scope,
        consultant,
        answers,
        stop_reason=None,
        fail_from_round=None,
        silent_from_round=None,
        budget_from_round=None,
    ):
        from uagent import core
        import uagent.uagent_llm as uagent_llm
        import uagent.providers.util_providers as util_providers
        import uagent.util_tools as util_tools
        from uagent.a2a.engine import run_once_uag
        from uagent.runtime import session_store
        from uagent.runtime.execution import lifecycle_execution

        state: dict = {"rounds": 0, "snapshots": []}

        def fake_make_client(_core, model_override=None):
            return "openai", object(), model_override or "configured-model"

        def fake_rounds(provider, client, depname, messages, **kwargs):
            idx = state["rounds"]
            state["rounds"] += 1
            state["snapshots"].append(list(messages))
            if stop_reason is not None:
                bound = current_run_scope()
                assert bound is not None
                bound.stop_reason = stop_reason
            if fail_from_round is not None and idx >= fail_from_round:
                bound = current_run_scope()
                assert bound is not None
                bound.stop_reason = "error"
                return
            if budget_from_round is not None and idx >= budget_from_round:
                bound = current_run_scope()
                assert bound is not None
                bound.stop_reason = "max_tool_rounds"
                return
            if silent_from_round is not None and idx >= silent_from_round:
                return
            messages.append(
                {"role": "assistant", "content": answers[min(idx, len(answers) - 1)]}
            )

        monkeypatch.setattr(util_providers, "make_client", fake_make_client)
        monkeypatch.setattr(
            session_store,
            "attach_opt_in_session_store",
            lambda *_args, **_kwargs: (None, "a2a-stop-session"),
        )
        monkeypatch.setattr(
            session_store, "detach_opt_in_session_store", lambda *_args: None
        )
        monkeypatch.setattr(
            util_tools,
            "build_initial_messages",
            lambda **_kw: [{"role": "system", "content": "base prompt"}],
        )
        monkeypatch.setattr(core, "log_message", lambda _message: None)
        monkeypatch.setattr(uagent_llm, "run_llm_rounds", fake_rounds)

        with lifecycle_execution():
            with bind_run_scope(scope):
                with bind_hook_consultant(consultant):
                    message, error = run_once_uag(
                        user_text="hello",
                        task_id="task-stop-hook",
                        history=None,
                    )
        return message, error, state

    def test_one_continue_runs_a_second_turn(self, monkeypatch) -> None:
        calls: list = []

        def consultant(point, excerpt):
            if point != "Stop":
                return None
            calls.append((point, excerpt))
            return "check the tests too" if len(calls) == 1 else None

        message, error, state = self._drive(
            monkeypatch,
            scope=RunScope(),
            consultant=consultant,
            answers=["first", "second"],
        )
        assert error is None
        assert message["content"] == "second"
        assert state["rounds"] == 2
        assert calls[0] == ("Stop", "first")
        # The reason went in as a user message before the second turn.
        second_snapshot = state["snapshots"][1]
        assert {"role": "user", "content": "check the tests too"} in second_snapshot

    def test_continues_are_capped_at_three(self, monkeypatch) -> None:
        calls: list = []

        def consultant(point, excerpt):
            if point != "Stop":
                return None
            calls.append(point)
            return "keep going"

        message, error, state = self._drive(
            monkeypatch,
            scope=RunScope(),
            consultant=consultant,
            answers=["a1", "a2", "a3", "a4"],
        )
        assert error is None
        assert state["rounds"] == 4  # the first turn + 3 continuations
        assert len(calls) == 3
        assert message["content"] == "a4"

    def test_no_consultation_when_the_budget_ran_out(self, monkeypatch) -> None:
        calls: list = []

        def consultant(point, excerpt):
            calls.append(point)
            return "keep going"

        _message, error, state = self._drive(
            monkeypatch,
            scope=RunScope(),
            consultant=consultant,
            answers=["only"],
            stop_reason="max_tool_rounds",
        )
        assert state["rounds"] == 1
        assert "Stop" not in calls

    def test_no_consultation_after_a_failed_turn(self, monkeypatch) -> None:
        calls: list = []

        def consultant(point, excerpt):
            calls.append(point)
            return "keep going"

        _message, error, state = self._drive(
            monkeypatch,
            scope=RunScope(),
            consultant=consultant,
            answers=["only"],
            stop_reason="error",
        )
        assert state["rounds"] == 1
        assert "Stop" not in calls

    def test_failing_consultant_is_fail_open(self, monkeypatch) -> None:
        def consultant(point, excerpt):
            raise RuntimeError("client gone")

        message, error, state = self._drive(
            monkeypatch,
            scope=RunScope(),
            consultant=consultant,
            answers=["only"],
        )
        assert error is None
        assert message["content"] == "only"
        assert state["rounds"] == 1

    def test_continuation_answer_is_structurally_validated(self, monkeypatch) -> None:
        calls: list = []

        def consultant(point, excerpt):
            if point != "Stop":
                return None
            calls.append(point)
            return "revise it" if len(calls) == 1 else None

        scope = RunScope(
            output_schema={
                "type": "object",
                "required": ["ok"],
                "properties": {"ok": {"type": "boolean"}},
            }
        )
        message, error, state = self._drive(
            monkeypatch,
            scope=scope,
            consultant=consultant,
            answers=['{"ok": true}', '{"ok": false}'],
        )
        assert error is None
        assert state["rounds"] == 2
        assert message["content"] == '{"ok": false}'
        from uagent.runtime.identity_context import structured_output_of

        present, value = structured_output_of(scope)
        assert present and value == {"ok": False}

    def test_continuation_replaces_the_structured_verdict(self, monkeypatch) -> None:
        # A valid first answer, then a continuation whose answer
        # (and its repair) never validates: the run must report the
        # invalid outcome, not the first answer's stale value.
        calls: list = []

        def consultant(point, excerpt):
            if point != "Stop":
                return None
            calls.append(point)
            return "revise it" if len(calls) == 1 else None

        scope = RunScope(
            output_schema={
                "type": "object",
                "required": ["ok"],
                "properties": {"ok": {"type": "boolean"}},
            }
        )
        _message, error, state = self._drive(
            monkeypatch,
            scope=scope,
            consultant=consultant,
            answers=['{"ok": true}', "not json", "still not json"],
        )
        assert state["rounds"] == 3  # first, continuation, its repair
        from uagent.runtime.identity_context import structured_output_of

        present, _value = structured_output_of(scope)
        assert not present
        assert scope.structured_output_invalid is True

    def test_failed_continuation_fails_the_run(self, monkeypatch) -> None:
        # The client asked for a continuation and its turn failed
        # without a new answer: the run must not quietly fall back
        # to the earlier answer and report success.
        def consultant(point, excerpt):
            if point != "Stop":
                return None
            return "keep going"

        _message, error, state = self._drive(
            monkeypatch,
            scope=RunScope(),
            consultant=consultant,
            answers=["first"],
            fail_from_round=1,
        )
        assert state["rounds"] == 2
        assert error is not None
        assert error["code"] == "INTERNAL"

    def test_answerless_continuation_fails_the_run(self, monkeypatch) -> None:
        # Same when the continuation turn ends without an error but
        # also without producing any new answer.
        def consultant(point, excerpt):
            if point != "Stop":
                return None
            return "keep going"

        _message, error, state = self._drive(
            monkeypatch,
            scope=RunScope(),
            consultant=consultant,
            answers=["first"],
            silent_from_round=1,
        )
        assert state["rounds"] == 2
        assert error is not None
        assert error["code"] == "INTERNAL"

    def test_budget_spent_continuation_keeps_its_outcome(self, monkeypatch) -> None:
        # A continuation that spends the tool-round budget on tool
        # calls produces no new answer, but that is the defined
        # max_tool_rounds outcome, not a failed continuation: the
        # run finishes with the earlier answer and that outcome.
        calls: list = []

        def consultant(point, excerpt):
            if point != "Stop":
                return None
            calls.append(point)
            return "keep going"

        scope = RunScope()
        message, error, state = self._drive(
            monkeypatch,
            scope=scope,
            consultant=consultant,
            answers=["first"],
            budget_from_round=1,
        )
        assert error is None
        assert message["content"] == "first"
        assert state["rounds"] == 2
        assert calls == ["Stop"]  # consulted once, never again
        assert scope.stop_reason == "max_tool_rounds"

    def test_continuation_clears_an_earlier_invalid_verdict(self, monkeypatch) -> None:
        # The mirror image: the first answer never validates, the
        # continuation's answer does — the invalid flag must not
        # survive into the reported outcome.
        calls: list = []

        def consultant(point, excerpt):
            if point != "Stop":
                return None
            calls.append(point)
            return "try again" if len(calls) == 1 else None

        scope = RunScope(
            output_schema={
                "type": "object",
                "required": ["ok"],
                "properties": {"ok": {"type": "boolean"}},
            }
        )
        _message, error, state = self._drive(
            monkeypatch,
            scope=scope,
            consultant=consultant,
            answers=["bad", "bad again", '{"ok": true}'],
        )
        assert state["rounds"] == 3  # first, its repair, continuation
        from uagent.runtime.identity_context import structured_output_of

        present, value = structured_output_of(scope)
        assert present and value == {"ok": True}
        assert scope.structured_output_invalid is False
