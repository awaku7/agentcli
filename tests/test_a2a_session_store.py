from __future__ import annotations

from types import SimpleNamespace

from uagent.runtime.session_store import (
    attach_opt_in_session_store,
    detach_opt_in_session_store,
)


def test_detach_closes_store_and_restores_log_callback(monkeypatch, tmp_path):
    monkeypatch.setenv("UAGENT_SESSION_STORE", "1")
    monkeypatch.setenv("UAGENT_SESSION_STORE_PATH", str(tmp_path / "sessions.sqlite3"))

    def original(message):
        del message

    core = SimpleNamespace(log_message=original)

    store, session_id = attach_opt_in_session_store(
        core, project_path=tmp_path, entry_point="a2a"
    )
    assert store is not None and session_id
    assert core.log_message is not original
    assert callable(core.fail_agent_step)

    detach_opt_in_session_store(core)
    assert core.log_message is original
    assert not hasattr(core, "session_store")
    assert not hasattr(core, "session_id")
    assert not hasattr(core, "fail_agent_step")


def test_concurrent_tasks_do_not_cross_wire_sessions(monkeypatch, tmp_path):
    """Two store-attached A2A tasks must not record into each other.

    Attaching rewires process-wide core state, so the engine
    serializes store-attached tasks: while task A is inside its
    turn, task B cannot attach, and each session ends up holding
    only its own task's messages. After both finish, the pristine
    log callback is back in place.
    """
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from uagent import core
    import uagent.uagent_llm as uagent_llm
    import uagent.providers.util_providers as util_providers
    import uagent.util_tools as util_tools
    from uagent.a2a.engine import run_once_uag
    from uagent.runtime.execution import lifecycle_execution
    from uagent.runtime.session_store import SessionStore

    monkeypatch.setenv("UAGENT_SESSION_STORE", "1")
    monkeypatch.setenv("UAGENT_SESSION_STORE_PATH", str(tmp_path / "sessions.sqlite3"))
    monkeypatch.setattr(
        util_providers, "make_client", lambda _core: ("openai", object(), "model")
    )
    monkeypatch.setattr(util_tools, "build_initial_messages", lambda **_kw: [])
    original_log_message = core.log_message

    b_inside = threading.Event()

    def run_rounds(_provider, _client, _model, messages, **_kwargs):
        text = next(m["content"] for m in messages if m.get("role") == "user")
        if text == "task-a":
            # Give task B every chance to attach over this task;
            # with serialized attachment it cannot, and this wait
            # simply times out.
            b_inside.wait(timeout=3)
        else:
            b_inside.set()
        reply = {"role": "assistant", "content": f"reply:{text}"}
        core.log_message(reply)
        messages.append(reply)

    monkeypatch.setattr(uagent_llm, "run_llm_rounds", run_rounds)

    def run_task(task_id: str):
        with lifecycle_execution():
            return run_once_uag(user_text=task_id, task_id=task_id)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(run_task, ("task-a", "task-b")))

    assert all(error is None for _message, error in results)
    assert core.log_message is original_log_message

    store = SessionStore(tmp_path / "sessions.sqlite3")
    try:
        sessions = [s for s in store.list_sessions() if s.get("entry_point") == "a2a"]
        assert len(sessions) == 2
        contents = {}
        for session in sessions:
            texts = [
                str(m.get("content") or "")
                for m in store.list_messages(session["session_id"])
            ]
            owner = next(t for t in texts if t in ("task-a", "task-b"))
            contents[owner] = texts
    finally:
        store.close()
    assert "reply:task-a" in contents["task-a"]
    assert "reply:task-b" not in contents["task-a"]
    assert "reply:task-b" in contents["task-b"]
    assert "reply:task-a" not in contents["task-b"]


def test_sandbox_cleanup_failure_still_detaches_and_releases_lock(monkeypatch):
    """A close_scope failure must not wedge every later A2A task.

    Sandbox cleanup runs in the turn's finally block before the
    session detach and the attach-lock release; if it raised there
    without a nested finally, detachment was skipped and the lock
    stayed held forever.
    """
    import pytest

    from uagent import core
    import uagent.a2a.engine as engine
    import uagent.uagent_llm as uagent_llm
    import uagent.providers.util_providers as util_providers
    import uagent.util_tools as util_tools
    from uagent.a2a.engine import run_once_uag
    from uagent.runtime import mxc_backend, session_store
    from uagent.runtime.execution import lifecycle_execution

    detached = []
    monkeypatch.setattr(core, "tools_enabled", True, raising=False)
    # Sandbox staging is opt-in for A2A; select it explicitly.
    monkeypatch.setattr(core, "a2a_sandbox_mode", "mxc", raising=False)
    monkeypatch.setattr(
        util_providers, "make_client", lambda _core: ("openai", object(), "model")
    )
    monkeypatch.setattr(
        session_store,
        "attach_opt_in_session_store",
        lambda *_args, **_kwargs: (object(), "a2a-cleanup-session"),
    )
    monkeypatch.setattr(
        session_store,
        "detach_opt_in_session_store",
        lambda *_args: detached.append(True),
    )
    monkeypatch.setattr(util_tools, "build_initial_messages", lambda **_kw: [])
    monkeypatch.setattr(core, "log_message", lambda _message: None)

    class RaisingManager:
        def activate_scope(self, _scope):
            pass

        def close_scope(self, _scope):
            raise RuntimeError("sandbox cleanup failed")

    monkeypatch.setattr(
        mxc_backend, "current_session_manager", lambda: RaisingManager()
    )

    def run_rounds(_provider, _client, _model, messages, **_kwargs):
        messages.append({"role": "assistant", "content": "done"})

    monkeypatch.setattr(uagent_llm, "run_llm_rounds", run_rounds)

    with lifecycle_execution():
        with pytest.raises(RuntimeError, match="sandbox cleanup failed"):
            run_once_uag(user_text="hello", task_id="task-cleanup")

    assert detached == [True]
    assert not engine._SESSION_ATTACH_LOCK.locked()


def test_task_cancelled_while_waiting_for_lock_never_starts_turn(monkeypatch):
    """A task cancelled while blocked on the attach lock must not run.

    Cancelling the server's asyncio task does not stop the worker
    thread, so after the lock wait the engine rechecks the task
    lifecycle: a cancelled task releases the lock and returns a
    CANCELLED error without invoking the LLM.
    """
    import threading

    from uagent import core
    import uagent.a2a.engine as engine
    import uagent.uagent_llm as uagent_llm
    import uagent.providers.util_providers as util_providers
    import uagent.util_tools as util_tools
    from uagent.a2a.engine import run_once_uag
    from uagent.runtime import session_store
    from uagent.runtime.execution import lifecycle_execution
    from uagent.runtime.lifecycle import AgentLifecycle

    monkeypatch.setattr(
        util_providers, "make_client", lambda _core: ("openai", object(), "model")
    )
    monkeypatch.setattr(
        session_store,
        "attach_opt_in_session_store",
        lambda *_args, **_kwargs: (object(), "a2a-cancelled-session"),
    )
    monkeypatch.setattr(
        session_store, "detach_opt_in_session_store", lambda *_args: None
    )
    monkeypatch.setattr(util_tools, "build_initial_messages", lambda **_kw: [])
    monkeypatch.setattr(core, "log_message", lambda _message: None)

    rounds_called = []
    monkeypatch.setattr(
        uagent_llm,
        "run_llm_rounds",
        lambda *_args, **_kwargs: rounds_called.append(True),
    )

    lifecycle = AgentLifecycle()
    results = []

    def run_task():
        with lifecycle_execution(lifecycle):
            results.append(run_once_uag(user_text="hello", task_id="task-cancelled"))

    # Hold the lock as a preceding store-attached task would, then
    # cancel the waiting task before letting it through.
    engine._SESSION_ATTACH_LOCK.acquire()
    worker = threading.Thread(target=run_task)
    worker.start()
    lifecycle.cancel()
    engine._SESSION_ATTACH_LOCK.release()
    worker.join(timeout=10)

    assert not worker.is_alive()
    assert rounds_called == []
    _message, error = results[0]
    assert error is not None and error["code"] == "CANCELLED"
    assert not engine._SESSION_ATTACH_LOCK.locked()


def test_task_cancelled_after_attach_never_starts_turn(monkeypatch):
    """Cancellation arriving after attach is rechecked before the turn.

    The lock-wait recheck cannot see a cancellation that lands
    while the initial messages are being built, so the engine
    checks the lifecycle again right before invoking the LLM;
    cleanup (sandbox close, detach, lock release) still runs.
    """
    from uagent import core
    import uagent.a2a.engine as engine
    import uagent.uagent_llm as uagent_llm
    import uagent.providers.util_providers as util_providers
    import uagent.util_tools as util_tools
    from uagent.a2a.engine import run_once_uag
    from uagent.runtime import mxc_backend, session_store
    from uagent.runtime.execution import lifecycle_execution
    from uagent.runtime.lifecycle import AgentLifecycle

    detached = []
    closed = []
    monkeypatch.setattr(core, "tools_enabled", True, raising=False)
    # Sandbox staging is opt-in for A2A; select it explicitly.
    monkeypatch.setattr(core, "a2a_sandbox_mode", "mxc", raising=False)
    monkeypatch.setattr(
        util_providers, "make_client", lambda _core: ("openai", object(), "model")
    )
    monkeypatch.setattr(
        session_store,
        "attach_opt_in_session_store",
        lambda *_args, **_kwargs: (object(), "a2a-late-cancel-session"),
    )
    monkeypatch.setattr(
        session_store,
        "detach_opt_in_session_store",
        lambda *_args: detached.append(True),
    )

    lifecycle = AgentLifecycle()

    def build_messages(**_kwargs):
        lifecycle.cancel()
        return []

    monkeypatch.setattr(util_tools, "build_initial_messages", build_messages)
    monkeypatch.setattr(core, "log_message", lambda _message: None)

    class FakeManager:
        def activate_scope(self, _scope):
            pass

        def close_scope(self, scope):
            closed.append(scope)

    monkeypatch.setattr(mxc_backend, "current_session_manager", lambda: FakeManager())

    rounds_called = []
    monkeypatch.setattr(
        uagent_llm,
        "run_llm_rounds",
        lambda *_args, **_kwargs: rounds_called.append(True),
    )

    with lifecycle_execution(lifecycle):
        _message, error = run_once_uag(user_text="hello", task_id="task-late-cancel")

    assert rounds_called == []
    assert error is not None and error["code"] == "CANCELLED"
    assert len(closed) == 1
    assert detached == [True]
    assert not engine._SESSION_ATTACH_LOCK.locked()
