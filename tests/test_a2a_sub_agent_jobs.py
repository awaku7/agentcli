from __future__ import annotations

import json
import os
import threading
import time

import pytest
from fastapi.testclient import TestClient

from uagent.a2a import server
from uagent.a2a.task_store import InMemoryTaskStore
from uagent.runtime.turn_context_runtime import resolved_turn_context
from uagent.runtime.sub_agent_job_access import get_job_runtime_context
from uagent.runtime.sub_agent_jobs import SubAgentJobOwner


async def _allow_auth():
    return {"subject": "test"}


def _task_id(response) -> str:
    return str(response.json()["task"]["id"])


def test_a2a_sandbox_scopes_are_bound_to_server_task_ids(tmp_path):
    import pytest

    from uagent.a2a.engine import _trusted_a2a_task_scope

    first = _trusted_a2a_task_scope("task-a", str(tmp_path))
    second = _trusted_a2a_task_scope("task-b", str(tmp_path))

    assert first.scope_kind == "a2a-task"
    assert first.principal_id == "a2a-service"
    assert first.scope_id == "task-a"
    assert second.scope_id == "task-b"
    assert first != second
    with pytest.raises(ValueError, match="task_id is required"):
        _trusted_a2a_task_scope("", str(tmp_path))


def test_a2a_sandbox_is_initialized_and_closed_with_server_lifespan(
    monkeypatch, tmp_path
):
    from uagent.runtime import mxc_backend
    from uagent.runtime.execution_broker import (
        IsolationLevel,
        SandboxCapabilities,
        SandboxCapability,
    )

    monkeypatch.delenv("UAGENT_REMOTE_SANDBOX_MIN_ISOLATION", raising=False)

    class FakeManager:
        capabilities = SandboxCapabilities(
            isolation_level=IsolationLevel.CONTAINER,
            available=frozenset(SandboxCapability),
        )
        close_all_calls = 0

        def close_all(self):
            self.close_all_calls += 1

    manager = FakeManager()
    monkeypatch.setattr(
        mxc_backend.MxcSessionManager,
        "initialize",
        classmethod(lambda cls, *, allow_install=False: (manager, {"probe": "ok"})),
    )
    monkeypatch.setattr(mxc_backend, "describe_probe", lambda _report: "test backend")
    # MXC is opt-in for A2A: the lifespan initializes the backend
    # only when a sandbox mode is selected.
    app = server.build_app(credential_store=object(), sandbox_mode="mxc")
    with TestClient(app, headers={"A2A-Version": "1.0"}):
        assert app.state.sandbox_session_manager is manager
        assert mxc_backend.current_session_manager() is manager
    assert manager.close_all_calls == 1
    assert mxc_backend.current_session_manager() is None


def test_a2a_default_mode_starts_without_mxc_initialization(monkeypatch):
    from uagent.runtime import mxc_backend

    monkeypatch.delenv("UAGENT_SANDBOX_MODE", raising=False)

    def _fail_initialize(cls, *, allow_install=False):
        raise AssertionError("MXC must not initialize in the default mode")

    monkeypatch.setattr(
        mxc_backend.MxcSessionManager, "initialize", classmethod(_fail_initialize)
    )
    app = server.build_app(credential_store=object())
    assert app.state.a2a_sandbox_mode == "off"
    with TestClient(app, headers={"A2A-Version": "1.0"}):
        assert app.state.sandbox_session_manager is None
        assert mxc_backend.current_session_manager() is None


def test_a2a_opted_in_mode_fails_closed_without_a_backend(monkeypatch):
    from uagent.runtime import mxc_backend

    def _missing_backend(cls, *, allow_install=False):
        raise RuntimeError("MXC helper package is incomplete")

    monkeypatch.setattr(
        mxc_backend.MxcSessionManager, "initialize", classmethod(_missing_backend)
    )
    app = server.build_app(credential_store=object(), sandbox_mode="mxc")
    assert app.state.a2a_sandbox_mode == "mxc"
    with pytest.raises(RuntimeError, match="MXC helper package is incomplete"):
        with TestClient(app, headers={"A2A-Version": "1.0"}):
            pass


def test_build_app_resolves_the_sandbox_mode(monkeypatch):
    # The resolved mode lives on each app, so apps built in one
    # process keep their own mode.
    monkeypatch.delenv("UAGENT_SANDBOX_MODE", raising=False)
    app = server.build_app(credential_store=object(), sandbox_required=False)
    assert app.state.a2a_sandbox_mode == "off"

    monkeypatch.setenv("UAGENT_SANDBOX_MODE", "mxc")
    mxc_app = server.build_app(credential_store=object(), sandbox_required=False)
    assert mxc_app.state.a2a_sandbox_mode == "mxc"
    assert app.state.a2a_sandbox_mode == "off"

    # The explicit argument wins over the environment.
    auto_app = server.build_app(
        credential_store=object(), sandbox_required=False, sandbox_mode="auto"
    )
    assert auto_app.state.a2a_sandbox_mode == "auto"
    assert app.state.a2a_sandbox_mode == "off"


def test_a2a_task_waits_for_child_jobs_and_returns_results(monkeypatch):
    monkeypatch.setattr(server, "require_bearer_auth", _allow_auth)
    monkeypatch.setattr(server, "_build_task_store", InMemoryTaskStore)

    def fake_run_once(*, user_text: str, task_id: str, history=None):
        with resolved_turn_context(entry_point="a2a", project_path=os.getcwd()):
            runtime = get_job_runtime_context()
            assert runtime is not None
            manager, owner = runtime
            assert owner.a2a_task_id == task_id
            manager.spawn(
                owner=owner,
                agent_name="planner",
                task="child task",
                worker=lambda _context: "child result",
                timeout=3,
            )
        return {"role": "assistant", "content": "parent result"}, None

    monkeypatch.setattr(server, "run_once", fake_run_once)
    app = server.build_app(credential_store=object(), sandbox_required=False)
    with TestClient(app, headers={"A2A-Version": "1.0"}) as client:
        response = client.post(
            "/message:send",
            json={
                "message": {
                    "messageId": "m-1",
                    "role": "ROLE_USER",
                    "parts": [{"text": "delegate"}],
                },
                "configuration": {"returnImmediately": True},
            },
        )
        assert response.status_code == 200
        task_id = _task_id(response)
        deadline = time.monotonic() + 5
        task = response.json()["task"]
        while (
            task["status"]["state"] == "TASK_STATE_WORKING"
            and time.monotonic() < deadline
        ):
            time.sleep(0.03)
            task = client.get(f"/tasks/{task_id}").json()
        assert task["status"]["state"] == "TASK_STATE_COMPLETED"
        output = next(m for m in task["history"] if m["role"] == "ROLE_AGENT")
        reports = output["metadata"]["background_jobs"]
        assert len(reports) == 1
        assert reports[0]["state"] == "completed"
        assert reports[0]["result"] == "child result"


def test_a2a_task_cancel_cancels_jobs_owned_by_that_task(monkeypatch):
    monkeypatch.setattr(server, "require_bearer_auth", _allow_auth)
    monkeypatch.setattr(server, "_build_task_store", InMemoryTaskStore)
    child_started = threading.Event()
    cancellation_seen = threading.Event()

    def fake_run_once(*, user_text: str, task_id: str, history=None):
        with resolved_turn_context(entry_point="a2a", project_path=os.getcwd()):
            runtime = get_job_runtime_context()
            assert runtime is not None
            manager, owner = runtime

            def child(context):
                child_started.set()
                while not context.cancel_event.wait(0.01):
                    context.raise_if_cancelled()
                try:
                    context.raise_if_cancelled()
                except Exception:
                    cancellation_seen.set()
                    raise

            manager.spawn(
                owner=owner,
                agent_name="reviewer",
                task="child task",
                worker=child,
                timeout=10,
            )
        return {"role": "assistant", "content": "parent result"}, None

    monkeypatch.setattr(server, "run_once", fake_run_once)
    app = server.build_app(credential_store=object(), sandbox_required=False)
    with TestClient(app, headers={"A2A-Version": "1.0"}) as client:
        response = client.post(
            "/message:send",
            json={
                "message": {
                    "messageId": "m-2",
                    "role": "ROLE_USER",
                    "parts": [{"text": "delegate then cancel"}],
                },
                "configuration": {"returnImmediately": True},
            },
        )
        task_id = _task_id(response)
        assert child_started.wait(3)
        manager = app.state.sub_agent_job_manager
        owner = SubAgentJobOwner(
            entry_point="a2a", session_id=task_id, a2a_task_id=task_id
        )
        child_jobs = manager.summary(owner=owner)
        assert len(child_jobs) == 1
        cancelled = client.post(f"/tasks/{task_id}:cancel")
        assert cancelled.status_code == 200
        assert cancelled.json()["status"]["state"] == "TASK_STATE_CANCELED"
        assert (
            manager.get(owner=owner, job_id=child_jobs[0]["job_id"])["state"]
            == "cancelled"
        )
        assert cancellation_seen.wait(2)
        assert manager.spawn(
            owner=owner,
            agent_name="late-child",
            task="should not be admitted",
            worker=lambda _context: "unreachable",
        ) == {"status": "rejected", "reason": "owner_transition"}


def _collect_agui_stream(monkeypatch, fake_run_once) -> list:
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
            "threadId": "thread-jobs",
            "runId": "run-jobs",
            "messages": [{"role": "user", "content": "delegate"}],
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


def _spawn_in_fake_run_once(monkeypatch, worker) -> dict:
    spawned: dict = {}

    def fake_run_once(*, user_text: str, task_id: str, history=None):
        with resolved_turn_context(entry_point="a2a", project_path=os.getcwd()):
            runtime = get_job_runtime_context()
            assert runtime is not None
            manager, owner = runtime
            spawned.update(
                manager.spawn(
                    owner=owner,
                    agent_name="planner",
                    task="child task",
                    worker=worker,
                    timeout=5,
                )
            )
        return {"role": "assistant", "content": "parent result"}, None

    return _collect_agui_stream(monkeypatch, fake_run_once), spawned


def test_agui_stream_carries_background_job_lifecycle(monkeypatch):
    events, spawned = _spawn_in_fake_run_once(
        monkeypatch,
        lambda _ctx: '{"status": "completed", "summary": "child done"}',
    )
    assert spawned["status"] == "accepted"
    job_id = spawned["job_id"]

    started = [e for e in events if e["type"] == "SUBAGENT_STARTED"]
    finished = [e for e in events if e["type"] == "SUBAGENT_FINISHED"]
    assert len(started) == 1
    assert started[0]["subagentRunId"] == job_id
    assert started[0]["name"] == "planner"
    assert len(finished) == 1
    assert finished[0]["subagentRunId"] == job_id
    assert finished[0]["outcome"] == {"type": "success"}
    assert finished[0]["result"] == {"status": "completed", "summary": "child done"}
    assert events.index(started[0]) < events.index(finished[0])
    assert events[-1]["type"] == "RUN_FINISHED"


def test_agui_stream_carries_background_job_failure(monkeypatch):
    def worker(_ctx):
        raise RuntimeError("boom")

    events, spawned = _spawn_in_fake_run_once(monkeypatch, worker)
    assert spawned["status"] == "accepted"
    job_id = spawned["job_id"]

    started = [e for e in events if e["type"] == "SUBAGENT_STARTED"]
    errors = [e for e in events if e["type"] == "SUBAGENT_ERROR"]
    assert len(started) == 1
    assert started[0]["subagentRunId"] == job_id
    assert len(errors) == 1
    assert errors[0]["subagentRunId"] == job_id
    assert errors[0]["code"] == "failed"
    assert "boom" in errors[0]["message"]
    assert not [e for e in events if e["type"] == "SUBAGENT_FINISHED"]
    assert events[-1]["type"] == "RUN_FINISHED"


def test_a2a_stream_route_registers_runtime_and_completes(monkeypatch):
    monkeypatch.setattr(server, "require_bearer_auth", _allow_auth)
    monkeypatch.setattr(server, "_build_task_store", InMemoryTaskStore)

    def fake_run_once(*, user_text: str, task_id: str, history=None):
        return {"role": "assistant", "content": "stream result"}, None

    monkeypatch.setattr(server, "run_once", fake_run_once)
    app = server.build_app(credential_store=object(), sandbox_required=False)
    with TestClient(app, headers={"A2A-Version": "1.0"}) as client:
        response = client.post(
            "/message:stream",
            json={
                "message": {
                    "messageId": "m-3",
                    "role": "ROLE_USER",
                    "parts": [{"text": "stream"}],
                }
            },
        )
        assert response.status_code == 200
        assert "TASK_STATE_COMPLETED" in response.text
        assert "stream result" in response.text
