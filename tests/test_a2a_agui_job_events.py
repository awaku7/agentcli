"""Background sub-agent jobs bridged into the AG-UI stream.

The job manager reports a job's lifecycle (started, then one
terminal transition) as notices; the A2A server routes a task's
notices to that task's AG-UI run, which publishes them as the
dedicated SUBAGENT_STARTED / SUBAGENT_FINISHED / SUBAGENT_ERROR
events with the job id as ``subagentRunId``.  These tests cover
the run-side translation, the task -> run routing lookup, and the
manager's real notice shapes fed through that translation.
"""

from __future__ import annotations

import threading
import time

from uagent.a2a import agui
from uagent.a2a.agui import AguiRun, active_run_for_task, register_run
from uagent.runtime.sub_agent_jobs import (
    SubAgentJobManager,
    SubAgentJobOwner,
    SubAgentJobSettings,
)


def _run(task_id: str = "task-jobs") -> AguiRun:
    return AguiRun(run_id=f"run-{task_id}", thread_id="thread", task_id=task_id)


def _events(run: AguiRun) -> list:
    return run.buffer.wait_events(0, timeout=0.1)


def _notice(event: str, state: str = "", **overrides):
    notice = {
        "event": event,
        "job_id": "sa_abc123",
        "agent_name": "planner",
        "state": state,
        "reason": None,
    }
    notice.update(overrides)
    return notice


# -- translation ------------------------------------------------------------


def test_job_started_becomes_subagent_started():
    run = _run()
    run.emit_subagent_job_notice(_notice("started", "running"))
    events = _events(run)
    assert len(events) == 1
    assert events[0]["type"] == "SUBAGENT_STARTED"
    assert events[0]["subagentRunId"] == "sa_abc123"
    assert events[0]["name"] == "planner"


def test_job_completed_becomes_subagent_finished_with_result_object():
    run = _run()
    run.emit_subagent_job_notice(
        _notice("finished", "completed"),
        result_text='{"status": "completed", "summary": "done"}',
    )
    events = _events(run)
    assert len(events) == 1
    assert events[0]["type"] == "SUBAGENT_FINISHED"
    assert events[0]["subagentRunId"] == "sa_abc123"
    assert events[0]["outcome"] == {"type": "success"}
    assert events[0]["result"] == {"status": "completed", "summary": "done"}


def test_job_completed_result_secrets_are_masked():
    run = _run()
    run.emit_subagent_job_notice(
        _notice("finished", "completed"),
        result_text=(
            '{"status": "completed", "summary": "password=hunter2 done",'
            ' "api_key": "sk-live-secret",'
            ' "nested": {"password": "hunter2", "count": 3}}'
        ),
    )
    events = _events(run)
    assert len(events) == 1
    assert events[0]["type"] == "SUBAGENT_FINISHED"
    assert events[0]["result"] == {
        "status": "completed",
        "summary": "password=******** done",
        "api_key": "********",
        "nested": {"password": "********", "count": 3},
    }


def test_job_completed_with_plain_text_result_omits_result():
    run = _run()
    run.emit_subagent_job_notice(
        _notice("finished", "completed"), result_text="child result"
    )
    events = _events(run)
    assert len(events) == 1
    assert events[0]["type"] == "SUBAGENT_FINISHED"
    assert "result" not in events[0]


def test_job_failed_becomes_subagent_error_with_error_text():
    run = _run()
    run.emit_subagent_job_notice(
        _notice("finished", "failed"),
        error_text="RuntimeError: boom",
    )
    events = _events(run)
    assert len(events) == 1
    assert events[0]["type"] == "SUBAGENT_ERROR"
    assert events[0]["subagentRunId"] == "sa_abc123"
    assert events[0]["message"] == "RuntimeError: boom"
    assert events[0]["code"] == "failed"


def test_job_blocked_uses_reason_when_no_error_text():
    run = _run()
    run.emit_subagent_job_notice(
        _notice("finished", "blocked", reason="shared result was not published")
    )
    events = _events(run)
    assert len(events) == 1
    assert events[0]["type"] == "SUBAGENT_ERROR"
    assert events[0]["message"] == "shared result was not published"
    assert events[0]["code"] == "blocked"


def test_job_cancelled_becomes_subagent_error_not_suspended():
    # A cancelled job is over, not paused: the upstream outcome
    # vocabulary (success / suspended) has no entry for it, so it
    # is an error event whose code names the cancellation.
    run = _run()
    run.emit_subagent_job_notice(
        _notice("finished", "cancelled", reason="cancelled from CLI")
    )
    events = _events(run)
    assert len(events) == 1
    assert events[0]["type"] == "SUBAGENT_ERROR"
    assert events[0]["message"] == "cancelled from CLI"
    assert events[0]["code"] == "cancelled"


def test_job_timed_out_becomes_subagent_error():
    run = _run()
    run.emit_subagent_job_notice(
        _notice("finished", "timed_out", reason="absolute job deadline exceeded")
    )
    events = _events(run)
    assert len(events) == 1
    assert events[0]["type"] == "SUBAGENT_ERROR"
    assert events[0]["code"] == "timed_out"


def test_job_notice_without_job_id_or_kind_is_ignored():
    run = _run()
    run.emit_subagent_job_notice({"event": "started", "agent_name": "planner"})
    run.emit_subagent_job_notice(_notice("waiting_for_user", "waiting_for_user"))
    run.emit_subagent_job_notice(_notice("finished", "running"))
    assert _events(run) == []


def test_job_notice_after_the_run_finished_is_ignored():
    run = _run()
    run.emit_run_finished(outcome="success")
    run.emit_subagent_job_notice(_notice("started", "running"))
    run.emit_subagent_job_notice(_notice("finished", "completed"))
    assert [e["type"] for e in _events(run)] == ["RUN_FINISHED"]


def test_job_notice_racing_run_termination_is_dropped(monkeypatch):
    # The job callback runs on a manager thread: it passes the
    # initial finished check, then the run finishes while the
    # result is being masked.  The notice must not land after
    # RUN_FINISHED in the buffer.
    run = _run()
    original_mask = agui._masked_subagent_result

    def mask_and_finish(result):
        run.emit_run_finished(outcome="success")
        return original_mask(result)

    monkeypatch.setattr(agui, "_masked_subagent_result", mask_and_finish)
    run.emit_subagent_job_notice(
        _notice("finished", "completed"),
        result_text='{"status": "completed", "summary": "done"}',
    )
    assert [e["type"] for e in _events(run)] == ["RUN_FINISHED"]


# -- routing lookup -----------------------------------------------------------


def test_active_run_for_task_finds_only_unfinished_runs():
    run = register_run(_run("task-lookup"))
    try:
        assert active_run_for_task("task-lookup") is run
        assert active_run_for_task("task-other") is None
        assert active_run_for_task("") is None
        run.emit_run_finished(outcome="success")
        assert active_run_for_task("task-lookup") is None
    finally:
        with agui._RUNS_LOCK:
            agui._RUNS.pop(run.run_id, None)


# -- the manager's real notices through the translation -----------------------


def _route_like_the_server(manager, run):
    """The server router's three steps, minus the task lookup."""

    def route(notice):
        result_text = error_text = None
        if notice.get("event") == "finished":
            owner_info = notice["owner"]
            owner = SubAgentJobOwner(
                entry_point=owner_info["entry_point"],
                session_id=owner_info["session_id"],
                room_id=owner_info["room_id"],
                principal_id=owner_info["principal_id"],
                a2a_task_id=owner_info["a2a_task_id"],
            )
            snapshot = manager.get(owner=owner, job_id=notice["job_id"])
            result_text = snapshot.get("result")
            error_text = snapshot.get("error")
        run.emit_subagent_job_notice(
            notice, result_text=result_text, error_text=error_text
        )

    return route


def _wait_for_events(run: AguiRun, count: int, timeout: float = 3.0) -> list:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        events = run.buffer.wait_events(0, timeout=0.1)
        if len(events) >= count:
            return events
    return run.buffer.wait_events(0, timeout=0.1)


def test_manager_notices_become_dedicated_events_end_to_end():
    run = _run("task-manager")
    notices: list = []
    holder: dict = {}

    def callback(notice):
        notices.append(notice)
        holder["route"](notice)

    manager = SubAgentJobManager(
        SubAgentJobSettings(workers=1), notice_callback=callback
    )
    holder["route"] = _route_like_the_server(manager, run)
    owner = SubAgentJobOwner(
        entry_point="a2a", session_id="task-manager", a2a_task_id="task-manager"
    )
    try:
        accepted = manager.spawn(
            owner=owner,
            agent_name="planner",
            task="child task",
            worker=lambda _ctx: '{"status": "completed", "summary": "done"}',
            timeout=5,
        )
        assert accepted["status"] == "accepted"
        job_id = accepted["job_id"]
        snapshot = manager.wait(owner=owner, job_id=job_id, timeout=5)
        assert snapshot["state"] == "completed"

        events = _wait_for_events(run, 2)
        started = [e for e in events if e["type"] == "SUBAGENT_STARTED"]
        finished = [e for e in events if e["type"] == "SUBAGENT_FINISHED"]
        assert len(started) == 1
        assert started[0]["subagentRunId"] == job_id
        assert started[0]["name"] == "planner"
        assert len(finished) == 1
        assert finished[0]["subagentRunId"] == job_id
        assert finished[0]["outcome"] == {"type": "success"}
        assert finished[0]["result"] == {"status": "completed", "summary": "done"}
        assert [n["event"] for n in notices] == ["started", "finished"]
    finally:
        manager.shutdown(timeout=2)


def test_queued_job_cancelled_before_start_gets_one_error_event():
    run = _run("task-queued-cancel")
    notices: list = []
    holder: dict = {}

    def callback(notice):
        notices.append(notice)
        holder["route"](notice)

    manager = SubAgentJobManager(
        SubAgentJobSettings(workers=1), notice_callback=callback
    )
    holder["route"] = _route_like_the_server(manager, run)
    owner = SubAgentJobOwner(
        entry_point="a2a",
        session_id="task-queued-cancel",
        a2a_task_id="task-queued-cancel",
    )
    release = threading.Event()
    try:
        blocker = manager.spawn(
            owner=owner,
            agent_name="blocker",
            task="hold the only worker",
            worker=lambda _ctx: release.wait(5) and "released",
            timeout=10,
        )
        assert blocker["status"] == "accepted"
        queued = manager.spawn(
            owner=owner,
            agent_name="planner",
            task="never starts",
            worker=lambda _ctx: "unreachable",
            timeout=10,
        )
        assert queued["status"] == "accepted"
        result = manager.cancel(
            owner=owner, job_id=queued["job_id"], reason="cancelled by test"
        )
        assert result["state"] == "cancelled"

        queued_notices = [n for n in notices if n["job_id"] == queued["job_id"]]
        assert [n["event"] for n in queued_notices] == ["finished"]
        assert queued_notices[0]["state"] == "cancelled"
        errors = [
            e
            for e in _wait_for_events(run, 2)
            if e["type"] == "SUBAGENT_ERROR" and e["subagentRunId"] == queued["job_id"]
        ]
        assert len(errors) == 1
        assert errors[0]["code"] == "cancelled"
        assert errors[0]["message"] == "cancelled by test"
    finally:
        release.set()
        manager.shutdown(timeout=2)
