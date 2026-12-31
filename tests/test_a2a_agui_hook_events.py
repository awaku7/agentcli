"""Hooks-engine events bridged into the AG-UI stream.

Covers the engine-side observer tap (every fired event is reported,
registered plugin hooks or not), the two new engine events
(PreCompact fired by both compaction paths, Notification fired when
human_ask starts waiting), and the AG-UI bridge that mirrors the
events into a run's stream as ``hook_event`` CUSTOM events.  The
sub-agent lifecycle additionally goes out as the dedicated
SUBAGENT_STARTED / SUBAGENT_FINISHED / SUBAGENT_ERROR events, from
the identity the sub-agent tool attaches to its observer
notifications.
"""

from __future__ import annotations

import json
import queue as queue_module
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from uagent import hooks_engine
from uagent.a2a import server
from uagent.a2a.task_store import InMemoryTaskStore

# -- engine observer ------------------------------------------------------


def _collect():
    seen: list = []
    return seen, lambda name, tool, extra: seen.append((name, tool, extra))


def test_observer_notified_without_registered_hooks():
    seen, observer = _collect()
    with hooks_engine.bind_hook_event_observer(observer):
        results = hooks_engine.fire_event("SubagentStart", {})
    assert results == []
    assert seen == [("SubagentStart", None, None)]


def test_observer_notified_for_tool_events():
    seen, observer = _collect()
    with hooks_engine.bind_hook_event_observer(observer):
        hooks_engine.fire_tool_event("PreToolUse", {}, tool_name="read_file")
    assert seen == [("PreToolUse", "read_file", None)]


def test_observer_failure_never_breaks_firing():
    def bad_observer(_name, _tool, _extra):
        raise RuntimeError("observer blew up")

    with hooks_engine.bind_hook_event_observer(bad_observer):
        assert hooks_engine.fire_event("Stop", {}) == []


def test_unbound_observer_is_silent():
    # No binding: firing works exactly as before.
    assert hooks_engine.fire_event("SubagentStop", {}) == []


def test_production_tool_hook_path_notifies_with_empty_registry(monkeypatch):
    # llm_flow_helpers._fire_tool_hooks is the production caller for the
    # tool events; it must reach the observer even when the registry on
    # disk is empty (the default), not only when plugin hooks exist.
    monkeypatch.setattr(hooks_engine, "get_default_registry_path", lambda: "unused")
    monkeypatch.setattr(hooks_engine, "load_hooks_registry", lambda _path=None: {})
    from uagent import llm_flow_helpers

    seen, observer = _collect()
    with hooks_engine.bind_hook_event_observer(observer):
        llm_flow_helpers._fire_tool_hooks("PreToolUse", "read_file")
        llm_flow_helpers._fire_tool_hooks("PostToolBatch", "")
    assert seen == [
        ("PreToolUse", "read_file", None),
        ("PostToolBatch", None, None),
    ]


def _stub_sub_agent_tool(monkeypatch, result: dict):
    """sub_agent_tool.run_tool with a scripted runner and no registry."""
    monkeypatch.setattr(hooks_engine, "get_default_registry_path", lambda: "unused")
    monkeypatch.setattr(hooks_engine, "load_hooks_registry", lambda _path=None: {})
    from uagent.tools import sub_agent_tool

    class Callbacks:
        def set_status(self, _busy, _label=""):
            pass

    monkeypatch.setattr(sub_agent_tool, "get_callbacks", lambda: Callbacks())
    monkeypatch.setattr(
        sub_agent_tool._runner,
        "run",
        lambda *_args, **_kwargs: json.dumps(result),
    )
    with sub_agent_tool._SUB_AGENT_STATUS_LOCK:
        sub_agent_tool._SUB_AGENT_ACTIVE_RUNS = 0
    return sub_agent_tool


def test_sub_agent_tool_notifies_with_empty_registry(monkeypatch):
    # Same for the SubagentStart/SubagentStop production caller in
    # sub_agent_tool.run_tool.  The notifications carry the call's
    # identity in the observer extra: one fresh subagentRunId shared
    # by the pair, the agent name, and the outcome at stop time.
    sub_agent_tool = _stub_sub_agent_tool(
        monkeypatch, {"status": "completed", "role": "general", "summary": "ok"}
    )

    seen, observer = _collect()
    with hooks_engine.bind_hook_event_observer(observer):
        sub_agent_tool.run_tool({"agent_name": "general", "task": "hi"})
    assert [name for name, _tool, _extra in seen] == [
        "SubagentStart",
        "SubagentStop",
    ]
    start_extra = seen[0][2]
    stop_extra = seen[1][2]
    assert start_extra["agentName"] == "general"
    assert start_extra["subagentRunId"]
    assert stop_extra["subagentRunId"] == start_extra["subagentRunId"]
    assert stop_extra["agentName"] == "general"
    assert stop_extra["status"] == "completed"
    assert stop_extra["message"] == "ok"
    assert stop_extra["result"] == {
        "status": "completed",
        "role": "general",
        "summary": "ok",
    }


def test_sub_agent_tool_in_background_job_carries_no_identity(monkeypatch):
    # A background job's worker calls run_tool with the parent run's
    # observer still bound (the manager runs the context snapshot
    # captured at spawn time).  Attaching a fresh identity there
    # would publish a second sub-agent lifecycle next to the one the
    # job manager reports under the job id, so the notifications
    # fire without an identity; the outcome still rides along.
    sub_agent_tool = _stub_sub_agent_tool(
        monkeypatch, {"status": "completed", "role": "general", "summary": "ok"}
    )
    from uagent.runtime.sub_agent_jobs import CURRENT_SUB_AGENT_JOB_MODE

    seen, observer = _collect()
    token = CURRENT_SUB_AGENT_JOB_MODE.set("background")
    try:
        with hooks_engine.bind_hook_event_observer(observer):
            sub_agent_tool.run_tool({"agent_name": "general", "task": "hi"})
    finally:
        CURRENT_SUB_AGENT_JOB_MODE.reset(token)
    assert [name for name, _tool, _extra in seen] == [
        "SubagentStart",
        "SubagentStop",
    ]
    for _name, _tool, extra in seen:
        assert "subagentRunId" not in extra
        assert "agentName" not in extra
    assert seen[1][2]["status"] == "completed"
    assert seen[1][2]["message"] == "ok"


# -- PreCompact ------------------------------------------------------------


def test_fire_pre_compact_notifies():
    seen, observer = _collect()
    with hooks_engine.bind_hook_event_observer(observer):
        hooks_engine.fire_pre_compact()
    assert [name for name, _tool, _extra in seen] == ["PreCompact"]


def test_structured_compaction_fires_pre_compact(monkeypatch):
    calls: list = []
    monkeypatch.setattr(hooks_engine, "fire_pre_compact", lambda: calls.append("fired"))
    from uagent.runtime import structured_compaction

    monkeypatch.setattr(
        structured_compaction,
        "_attempt_structured_compaction",
        lambda **_kw: SimpleNamespace(
            status="skipped", reason="test", source_message_count=0
        ),
    )
    outcome = structured_compaction.attempt_structured_compaction(
        store=SimpleNamespace(),
        session_id="s1",
        source_messages=[],
        provider="test",
        model="test",
        locale="en",
        generate_text=lambda _msgs: "",
    )
    assert outcome.status == "skipped"
    assert calls == ["fired"]


def test_responses_manager_compact_fires_pre_compact(monkeypatch):
    calls: list = []
    monkeypatch.setattr(hooks_engine, "fire_pre_compact", lambda: calls.append("fired"))
    from uagent.providers.responses_manager import ResponsesManager

    manager = object.__new__(ResponsesManager)
    fake_responses = SimpleNamespace(compact=lambda **_kw: "compacted")
    monkeypatch.setattr(manager, "_require", lambda _op: fake_responses)
    assert manager.compact("resp-1") == "compacted"
    assert calls == ["fired"]


# -- Notification ------------------------------------------------------------


def test_fire_notification_carries_message_and_kind():
    seen, observer = _collect()
    with hooks_engine.bind_hook_event_observer(observer):
        hooks_engine.fire_notification("Proceed?", kind="approval")
    assert seen == [("Notification", None, {"message": "Proceed?", "kind": "approval"})]


def _human_ask_callbacks(state):
    from uagent.tools.context import ToolCallbacks

    return ToolCallbacks(
        human_ask_lock=threading.RLock(),
        human_ask_active_ref=lambda: state["active"],
        human_ask_set_active=lambda v: state.__setitem__("active", bool(v)),
        human_ask_queue_ref=lambda: state["queue"],
        human_ask_set_queue=lambda q: state.__setitem__("queue", q),
        human_ask_lines_ref=lambda: state["lines"],
        human_ask_multiline_active_ref=lambda: False,
        human_ask_set_multiline_active=lambda v: None,
        human_ask_set_password=lambda v: None,
        human_ask_set_message=lambda v: state.__setitem__("message", v),
        is_auto_pilot_active=lambda: False,
    )


@pytest.mark.parametrize(
    "args,expected_kind",
    [
        ({"message": "which branch?"}, "question"),
        (
            {
                "message": "Run it?",
                "_confirmation_args": {"path": "x"},
                "_auto_pilot_tool": "read_file",
            },
            "approval",
        ),
    ],
)
def test_human_ask_fires_notification(monkeypatch, args, expected_kind):
    monkeypatch.delenv("UAGENT_NON_INTERACTIVE", raising=False)
    fired: list = []
    monkeypatch.setattr(
        hooks_engine,
        "fire_notification",
        lambda message, *, kind="": fired.append((message, kind)),
    )
    from uagent.tools import human_ask_tool

    state = {"active": False, "message": None, "queue": None, "lines": []}
    monkeypatch.setattr(
        human_ask_tool, "get_callbacks", lambda: _human_ask_callbacks(state)
    )
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(human_ask_tool.run_tool, args)
        deadline = threading.Event()
        while state["queue"] is None and not deadline.wait(0.05):
            pass
        assert isinstance(state["queue"], queue_module.Queue)
        state["queue"].put("yes")
        future.result(timeout=10)
    assert len(fired) == 1
    assert fired[0][1] == expected_kind
    assert fired[0][0].startswith(args["message"][:10])


# -- AG-UI bridge (end to end) ----------------------------------------------


async def _allow_auth():
    return {"subject": "test"}


def _fake_run_once(*, user_text, task_id, history=None):
    hooks_engine.fire_event("SubagentStart", {})
    hooks_engine.fire_tool_event("PostToolUse", {}, tool_name="read_file")
    hooks_engine.fire_pre_compact()
    hooks_engine.fire_notification("Proceed with the plan?", kind="approval")
    hooks_engine.fire_event("SubagentStop", {})
    return {"role": "assistant", "content": "done"}, None


def _collect_stream(monkeypatch, fake_run_once) -> list:
    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1")
    monkeypatch.setattr(server, "require_bearer_auth", _allow_auth)
    monkeypatch.setattr(server, "_build_task_store", InMemoryTaskStore)
    monkeypatch.setattr(server, "run_once", fake_run_once)
    app = server.build_app(credential_store=object(), sandbox_required=False)
    client = TestClient(app)

    events = []
    with client.stream(
        "POST",
        "/agui/run",
        json={
            "threadId": "thread-hooks",
            "runId": "run-hooks",
            "messages": [{"role": "user", "content": "go"}],
        },
    ) as resp:
        assert resp.status_code == 200
        for line in resp.iter_lines():
            if not line.startswith("data: "):
                continue
            event = json.loads(line[len("data: ") :])
            events.append(event)
            if event["type"] in ("RUN_FINISHED", "RUN_ERROR"):
                break
    return events


def test_hook_events_bridged_into_the_stream(monkeypatch):
    events = _collect_stream(monkeypatch, _fake_run_once)

    bridged = [
        e["value"]
        for e in events
        if e["type"] == "CUSTOM" and e.get("name") == "hook_event"
    ]
    assert bridged == [
        {"kind": "hook_event", "event": "SubagentStart"},
        {"kind": "hook_event", "event": "PostToolUse", "toolName": "read_file"},
        {"kind": "hook_event", "event": "PreCompact"},
        {
            "kind": "hook_event",
            "event": "Notification",
            "message": "Proceed with the plan?",
        },
        {"kind": "hook_event", "event": "SubagentStop"},
    ]
    # The bare fires above carry no sub-agent identity, so no
    # dedicated lifecycle events are published for them.
    assert not [e for e in events if e["type"].startswith("SUBAGENT_")]
    assert events[-1]["type"] == "RUN_FINISHED"


def test_sub_agent_lifecycle_bridged_as_dedicated_events(monkeypatch):
    sub_agent_tool = _stub_sub_agent_tool(
        monkeypatch, {"status": "completed", "role": "general", "summary": "ok"}
    )

    def fake_run_once(*, user_text, task_id, history=None):
        sub_agent_tool.run_tool({"agent_name": "general", "task": "hi"})
        return {"role": "assistant", "content": "done"}, None

    events = _collect_stream(monkeypatch, fake_run_once)
    started = [e for e in events if e["type"] == "SUBAGENT_STARTED"]
    finished = [e for e in events if e["type"] == "SUBAGENT_FINISHED"]
    assert len(started) == 1
    assert len(finished) == 1
    assert started[0]["name"] == "general"
    assert started[0]["subagentRunId"]
    assert finished[0]["subagentRunId"] == started[0]["subagentRunId"]
    assert finished[0]["outcome"] == {"type": "success"}
    assert finished[0]["result"] == {
        "status": "completed",
        "role": "general",
        "summary": "ok",
    }
    # The generic hook_event mirror still goes out for both moments;
    # the stop mirror now also carries the call's summary message.
    bridged = [
        e["value"]
        for e in events
        if e["type"] == "CUSTOM" and e.get("name") == "hook_event"
    ]
    assert bridged == [
        {"kind": "hook_event", "event": "SubagentStart"},
        {"kind": "hook_event", "event": "SubagentStop", "message": "ok"},
    ]
    assert events[-1]["type"] == "RUN_FINISHED"


def test_sub_agent_result_secrets_are_masked_in_finished_event(monkeypatch):
    sub_agent_tool = _stub_sub_agent_tool(
        monkeypatch,
        {
            "status": "completed",
            "summary": "password=hunter2 done",
            "api_key": "sk-live-secret",
            "nested": {"password": "hunter2", "count": 3},
            "items": [{"token": "tok-secret"}],
        },
    )

    def fake_run_once(*, user_text, task_id, history=None):
        sub_agent_tool.run_tool({"agent_name": "general", "task": "hi"})
        return {"role": "assistant", "content": "done"}, None

    events = _collect_stream(monkeypatch, fake_run_once)
    finished = [e for e in events if e["type"] == "SUBAGENT_FINISHED"]
    assert len(finished) == 1
    assert finished[0]["result"] == {
        "status": "completed",
        "summary": "password=******** done",
        "api_key": "********",
        "nested": {"password": "********", "count": 3},
        "items": [{"token": "********"}],
    }


def test_sub_agent_failure_bridged_as_error_event(monkeypatch):
    sub_agent_tool = _stub_sub_agent_tool(
        monkeypatch, {"status": "error", "message": "model unavailable"}
    )

    def fake_run_once(*, user_text, task_id, history=None):
        sub_agent_tool.run_tool({"agent_name": "general", "task": "hi"})
        return {"role": "assistant", "content": "done"}, None

    events = _collect_stream(monkeypatch, fake_run_once)
    started = [e for e in events if e["type"] == "SUBAGENT_STARTED"]
    errors = [e for e in events if e["type"] == "SUBAGENT_ERROR"]
    assert len(started) == 1
    assert len(errors) == 1
    assert errors[0]["subagentRunId"] == started[0]["subagentRunId"]
    assert errors[0]["message"] == "model unavailable"
    assert not [e for e in events if e["type"] == "SUBAGENT_FINISHED"]
    assert events[-1]["type"] == "RUN_FINISHED"
