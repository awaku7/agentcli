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
