"""AG-UI PreToolUse hook round trip on the A2A server.

The fake turn executes one real tool call through the shared
dispatcher (``uagent.tools.run_tool``), so the hook responder bound
by the AG-UI execute path is consulted exactly as in production:
the call blocks, a CUSTOM ``hook`` event goes out, and the client's
decision (allow / deny / updatedArgs) comes back through the answer
endpoint.
"""

from __future__ import annotations

import json
import re
import threading
import time

import pytest
from fastapi.testclient import TestClient

from uagent.a2a import agui as agui_mod
from uagent.a2a import server
from uagent.a2a.task_store import InMemoryTaskStore
from uagent.tools import run_tool


async def _allow_auth():
    return {"subject": "test"}


def _make_fake(path_holder):
    def fake_run_once(*, user_text, task_id, history=None):
        result = run_tool("read_file", {"path": path_holder["path"]})
        return {"role": "assistant", "content": f"tool result: {result}"}, None

    return fake_run_once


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


def _run_with_hook_answer(client: TestClient, payload, decide):
    """Stream a run; when the hook event arrives, answer it.

    ``decide`` maps the hook event's value to the decision dict to
    post (or None to leave the hook unanswered).  Returns all events.
    """
    events = []
    answered = False
    with client.stream("POST", "/agui/run", json=payload) as resp:
        assert resp.status_code == 200
        run_id = payload["runId"]
        for line in resp.iter_lines():
            if not line.startswith("data: "):
                continue
            event = json.loads(line[len("data: ") :])
            events.append(event)
            if (
                not answered
                and event["type"] == "CUSTOM"
                and event.get("name") == "hook"
            ):
                decision = decide(event["value"])
                if decision is not None:
                    ans = client.post(
                        f"/agui/runs/{run_id}/answer",
                        json={
                            "hookId": event["value"]["hookId"],
                            "decision": decision,
                        },
                    )
                    assert ans.status_code == 200, ans.text
                answered = True
            if event["type"] in ("RUN_FINISHED", "RUN_ERROR"):
                break
    return events


def _payload(**extra):
    payload = {
        "threadId": "thread-hooks",
        "runId": "run-hooks",
        "messages": [{"role": "user", "content": "read it"}],
    }
    payload.update(extra)
    return payload


def _final_text(events) -> str:
    finished = [e for e in events if e["type"] == "RUN_FINISHED"]
    assert finished, events
    return finished[0]["result"]


@pytest.fixture()
def two_files(tmp_path):
    a = tmp_path / "a.txt"
    a.write_text("CONTENT-AAA", encoding="utf-8")
    b = tmp_path / "b.txt"
    b.write_text("CONTENT-BBB", encoding="utf-8")
    return a, b


def test_hook_deny_blocks_the_call(monkeypatch, two_files):
    a, _b = two_files
    client = _serve(monkeypatch, _make_fake({"path": str(a)}))
    seen = {}

    def decide(value):
        seen.update(value)
        return {"behavior": "deny", "message": "not today"}

    events = _run_with_hook_answer(
        client,
        _payload(hooks=[{"point": "PreToolUse", "matcher": "read_file"}]),
        decide,
    )
    assert seen["kind"] == "hook"
    assert seen["point"] == "PreToolUse"
    assert seen["toolName"] == "read_file"
    assert seen["toolArgs"]["path"] == str(a)
    final = _final_text(events)
    assert "denied by PreToolUse hook: not today" in final
    assert "CONTENT-AAA" not in final


def test_hook_updated_args_replace_the_call(monkeypatch, two_files):
    a, b = two_files
    client = _serve(monkeypatch, _make_fake({"path": str(a)}))

    def decide(_value):
        return {"behavior": "allow", "updatedArgs": {"path": str(b)}}

    events = _run_with_hook_answer(
        client,
        _payload(hooks=[{"point": "PreToolUse", "matcher": "read_.*"}]),
        decide,
    )
    final = _final_text(events)
    assert "CONTENT-BBB" in final
    assert "CONTENT-AAA" not in final


def test_hook_allow_without_changes(monkeypatch, two_files):
    a, _b = two_files
    client = _serve(monkeypatch, _make_fake({"path": str(a)}))
    events = _run_with_hook_answer(
        client,
        _payload(hooks=[{"point": "PreToolUse"}]),
        lambda _value: {"behavior": "allow"},
    )
    assert "CONTENT-AAA" in _final_text(events)


def test_non_matching_hook_never_fires(monkeypatch, two_files):
    a, _b = two_files
    client = _serve(monkeypatch, _make_fake({"path": str(a)}))
    events = _run_with_hook_answer(
        client,
        _payload(hooks=[{"point": "PreToolUse", "matcher": "write_file"}]),
        lambda _value: {"behavior": "deny", "message": "must not happen"},
    )
    assert not [e for e in events if e.get("name") == "hook"]
    assert "CONTENT-AAA" in _final_text(events)


@pytest.mark.parametrize(
    "hooks",
    [
        [{"point": "PostToolUse"}],
        [{"point": "PreToolUse", "matcher": "["}],
        [{"matcher": "read_file"}],
        [{"point": "SessionStart", "matcher": "x"}],
        [{"point": "UserPromptSubmit", "matcher": "x"}],
        "read_file",
    ],
)
def test_malformed_hook_declarations_rejected(monkeypatch, two_files, hooks):
    a, _b = two_files
    client = _serve(monkeypatch, _make_fake({"path": str(a)}))
    resp = client.post("/agui/run", json=_payload(hooks=hooks))
    assert resp.status_code == 400, resp.text


def test_hook_answer_validation(monkeypatch, two_files):
    a, _b = two_files
    client = _serve(monkeypatch, _make_fake({"path": str(a)}))
    events = []
    with client.stream(
        "POST",
        "/agui/run",
        json=_payload(hooks=[{"point": "PreToolUse", "matcher": "read_file"}]),
    ) as resp:
        assert resp.status_code == 200
        for line in resp.iter_lines():
            if not line.startswith("data: "):
                continue
            event = json.loads(line[len("data: ") :])
            events.append(event)
            if event["type"] == "CUSTOM" and event.get("name") == "hook":
                hook_id = event["value"]["hookId"]
                bad = client.post(
                    "/agui/runs/run-hooks/answer",
                    json={"hookId": hook_id, "decision": {"behavior": "maybe"}},
                )
                assert bad.status_code == 400, bad.text
                bad_args = client.post(
                    "/agui/runs/run-hooks/answer",
                    json={
                        "hookId": hook_id,
                        "decision": {"behavior": "allow", "updatedArgs": "x"},
                    },
                )
                assert bad_args.status_code == 400, bad_args.text
                unknown = client.post(
                    "/agui/runs/run-hooks/answer",
                    json={"hookId": "nope", "decision": {"behavior": "allow"}},
                )
                assert unknown.status_code == 409, unknown.text
                ok = client.post(
                    "/agui/runs/run-hooks/answer",
                    json={"hookId": hook_id, "decision": {"behavior": "allow"}},
                )
                assert ok.status_code == 200, ok.text
            if event["type"] in ("RUN_FINISHED", "RUN_ERROR"):
                break
    assert "CONTENT-AAA" in _final_text(events)


def test_cancelled_run_wakes_pending_hook_wait():
    run = agui_mod.AguiRun(
        run_id="r",
        thread_id="t",
        task_id="task",
        hook_matchers=[re.compile("read_file")],
        hook_timeout=30,
    )
    result = {}
    thread = threading.Thread(
        target=lambda: result.update(
            decision=run.run_pre_tool_hook("read_file", {"path": "/tmp/x"})
        )
    )
    thread.start()
    deadline = time.monotonic() + 5
    hook_id = None
    while time.monotonic() < deadline:
        for event in run.buffer.wait_events(0, 0.05):
            if event.get("name") == "hook":
                hook_id = event["value"]["hookId"]
        if hook_id:
            break
    assert hook_id, "the hook event never went out"
    started = time.monotonic()
    run.cancel_pending_hooks()
    thread.join(timeout=5)
    assert not thread.is_alive(), "the hook wait sat out its timeout"
    assert time.monotonic() - started < 5
    decision = result["decision"]
    assert decision["behavior"] == "deny"
    assert "cancelled" in decision["message"]
    # The wait is spent: a late answer no longer matches.
    assert run.deliver_hook_answer(hook_id, {"behavior": "allow"}) is False
    # And a later hook call on the cancelled run denies at once
    # instead of parking the detached thread again.
    started = time.monotonic()
    decision = run.run_pre_tool_hook("read_file", {"path": "/tmp/x"})
    assert time.monotonic() - started < 5
    assert decision is not None
    assert decision["behavior"] == "deny"
    assert "cancelled" in decision["message"]


def test_cancel_wakes_pending_hook_and_finishes_cancelled(monkeypatch, two_files):
    a, _b = two_files
    recorded = {}

    def fake_run_once(*, user_text, task_id, history=None):
        result = run_tool("read_file", {"path": str(a)})
        recorded["result"] = result
        return {"role": "assistant", "content": f"tool result: {result}"}, None

    client = _serve(monkeypatch, fake_run_once)
    events = []
    with client.stream(
        "POST",
        "/agui/run",
        json=_payload(hooks=[{"point": "PreToolUse", "matcher": "read_file"}]),
    ) as resp:
        assert resp.status_code == 200
        for line in resp.iter_lines():
            if not line.startswith("data: "):
                continue
            event = json.loads(line[len("data: ") :])
            events.append(event)
            if event["type"] == "CUSTOM" and event.get("name") == "hook":
                cancelled = client.post("/agui/runs/run-hooks/cancel")
                assert cancelled.status_code == 200, cancelled.text
            if event["type"] in ("RUN_FINISHED", "RUN_ERROR"):
                break
    assert events[-1]["type"] == "RUN_FINISHED"
    assert events[-1]["outcome"] == {"type": "cancelled"}
    # The parked tool call was released by the cancellation's denial,
    # not by the hook timeout (10s in this fixture): the deny message
    # the dispatcher handed back names the cancellation.
    assert "the run was cancelled" in recorded["result"]
    assert "CONTENT-AAA" not in recorded["result"]


def test_unanswered_hook_times_out_to_deny():
    run = agui_mod.AguiRun(
        run_id="r",
        thread_id="t",
        task_id="task",
        hook_matchers=[re.compile("read_file")],
        hook_timeout=0.2,
    )
    decision = run.run_pre_tool_hook("read_file", {"path": "/tmp/x"})
    assert decision is not None
    assert decision["behavior"] == "deny"
    assert "timed out" in decision["message"]
    # A non-matching call is not judged at all.
    assert run.run_pre_tool_hook("write_file", {}) is None
    # And a run without declarations never judges.
    plain = agui_mod.AguiRun(run_id="r2", thread_id="t", task_id="task")
    assert plain.run_pre_tool_hook("read_file", {}) is None


# -- Context hooks (SessionStart / UserPromptSubmit) --------------------


def _make_context_fake(seen):
    def fake_run_once(*, user_text, task_id, history=None):
        from uagent.runtime.identity_context import hook_consultant

        consultant = hook_consultant()
        parts = []
        if consultant is not None:
            for point in ("SessionStart", "UserPromptSubmit"):
                text = consultant(
                    point, user_text if point == "UserPromptSubmit" else ""
                )
                seen.append((point, text))
                if text:
                    parts.append(text)
        return {"role": "assistant", "content": " ".join(parts) or "none"}, None

    return fake_run_once


def _run_with_context_answer(client: TestClient, payload, answer_for):
    """Stream a run; answer each context hook event with context.

    ``answer_for`` maps the hook event's value to the context string
    to post (or None to leave that hook unanswered).
    """
    events = []
    with client.stream("POST", "/agui/run", json=payload) as resp:
        assert resp.status_code == 200
        run_id = payload["runId"]
        for line in resp.iter_lines():
            if not line.startswith("data: "):
                continue
            event = json.loads(line[len("data: ") :])
            events.append(event)
            if event["type"] == "CUSTOM" and event.get("name") == "hook":
                context = answer_for(event["value"])
                if context is not None:
                    ans = client.post(
                        f"/agui/runs/{run_id}/answer",
                        json={
                            "hookId": event["value"]["hookId"],
                            "additionalContext": context,
                        },
                    )
                    assert ans.status_code == 200, ans.text
            if event["type"] in ("RUN_FINISHED", "RUN_ERROR"):
                break
    return events


def test_context_hooks_round_trip(monkeypatch):
    seen: list = []
    client = _serve(monkeypatch, _make_context_fake(seen))
    events = _run_with_context_answer(
        client,
        _payload(hooks=[{"point": "SessionStart"}, {"point": "UserPromptSubmit"}]),
        lambda value: f"CTX for {value['point']}",
    )
    hook_values = [e["value"] for e in events if e.get("name") == "hook"]
    assert [v["point"] for v in hook_values] == [
        "SessionStart",
        "UserPromptSubmit",
    ]
    # The prompt submit consultation carries the prompt itself.
    assert hook_values[1]["prompt"] == "read it"
    assert "toolName" not in hook_values[0]
    assert seen == [
        ("SessionStart", "CTX for SessionStart"),
        ("UserPromptSubmit", "CTX for UserPromptSubmit"),
    ]
    assert "CTX for SessionStart" in _final_text(events)


def test_context_answer_validation(monkeypatch):
    seen: list = []
    client = _serve(monkeypatch, _make_context_fake(seen))
    with client.stream(
        "POST",
        "/agui/run",
        json=_payload(hooks=[{"point": "SessionStart"}]),
    ) as resp:
        assert resp.status_code == 200
        for line in resp.iter_lines():
            if not line.startswith("data: "):
                continue
            event = json.loads(line[len("data: ") :])
            if event["type"] == "CUSTOM" and event.get("name") == "hook":
                hook_id = event["value"]["hookId"]
                bad = client.post(
                    "/agui/runs/run-hooks/answer",
                    json={"hookId": hook_id, "additionalContext": 123},
                )
                assert bad.status_code == 400, bad.text
                ok = client.post(
                    "/agui/runs/run-hooks/answer",
                    json={"hookId": hook_id, "additionalContext": "fine"},
                )
                assert ok.status_code == 200, ok.text
            if event["type"] in ("RUN_FINISHED", "RUN_ERROR"):
                break
    assert seen[0] == ("SessionStart", "fine")


def _context_run(points=("UserPromptSubmit",), timeout=5):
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


def test_context_hook_returns_client_context():
    run = _context_run()
    result: dict = {}
    thread = threading.Thread(
        target=lambda: result.update(
            text=run.run_context_hook("UserPromptSubmit", "hello")
        )
    )
    thread.start()
    value = _wait_hook_value(run)
    assert value["point"] == "UserPromptSubmit"
    assert value["prompt"] == "hello"
    assert run.deliver_hook_answer(value["hookId"], {"additionalContext": "CTX"})
    thread.join(timeout=5)
    assert result["text"] == "CTX"


def test_context_hook_event_matches_the_schema():
    from pathlib import Path

    import jsonschema

    schema = json.loads(
        (
            Path(__file__).resolve().parents[1]
            / "src"
            / "uagent"
            / "a2a"
            / "agui-events.schema.json"
        ).read_text(encoding="utf-8")
    )
    run = _context_run()
    thread = threading.Thread(
        target=lambda: run.run_context_hook("UserPromptSubmit", "hello")
    )
    thread.start()
    deadline = time.monotonic() + 5
    event = None
    while time.monotonic() < deadline and event is None:
        for candidate in run.buffer.wait_events(0, 0.05):
            if candidate.get("name") == "hook":
                event = candidate
    assert event is not None
    jsonschema.validate(event, schema)
    run.deliver_hook_answer(event["value"]["hookId"], {"additionalContext": "x"})
    thread.join(timeout=5)


def test_context_hook_undeclared_point_is_silent():
    run = _context_run(points=("SessionStart",))
    started = time.monotonic()
    assert run.run_context_hook("UserPromptSubmit", "hi") is None
    # No wait happened: an undeclared point never parks the caller.
    assert time.monotonic() - started < 2


def test_context_hook_timeout_means_no_context():
    run = _context_run(timeout=0.2)
    started = time.monotonic()
    assert run.run_context_hook("UserPromptSubmit", "hi") is None
    assert time.monotonic() - started < 5


def test_context_hook_cancel_means_no_context():
    run = _context_run(timeout=30)
    result: dict = {}
    thread = threading.Thread(
        target=lambda: result.update(
            text=run.run_context_hook("UserPromptSubmit", "hi")
        )
    )
    thread.start()
    _wait_hook_value(run)
    run.cancel_pending_hooks()
    thread.join(timeout=5)
    assert not thread.is_alive(), "the context wait sat out its timeout"
    assert result["text"] is None


def test_context_hook_caps_long_context():
    run = _context_run()
    result: dict = {}
    thread = threading.Thread(
        target=lambda: result.update(
            text=run.run_context_hook("UserPromptSubmit", "hi")
        )
    )
    thread.start()
    value = _wait_hook_value(run)
    assert run.deliver_hook_answer(value["hookId"], {"additionalContext": "x" * 20000})
    thread.join(timeout=5)
    assert result["text"] is not None
    assert len(result["text"]) == 16384


def test_context_hook_decision_shaped_answer_is_no_context():
    run = _context_run()
    result: dict = {}
    thread = threading.Thread(
        target=lambda: result.update(
            text=run.run_context_hook("UserPromptSubmit", "hi")
        )
    )
    thread.start()
    value = _wait_hook_value(run)
    assert run.deliver_hook_answer(value["hookId"], {"behavior": "allow"})
    thread.join(timeout=5)
    assert result["text"] is None
