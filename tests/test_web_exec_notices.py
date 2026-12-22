from __future__ import annotations

import json
import os
import time

import pytest

from uagent.runtime.identity_context import IdentityContext, TurnContext
from uagent.runtime.session_store import project_id_from_path
from uagent.web_impl.process_workers import RoomWorkerPool
from uagent.web_impl.rooms import WebRoom


def _exec_child(connection, payload, pending):
    """Real pooled worker and command; only the model is a stand-in.

    ``run N`` starts a command of N seconds, a completion notice is answered
    with the output from ``exec_poll``, anything else is echoed.
    """
    from uagent import core
    from uagent.runtime import runtime_plugins
    from uagent.web_impl import agent_worker
    from uagent.web_impl.process_workers import _child_turn

    runtime_plugins.load_plugins_status_at_startup = lambda **kwargs: ([], "")
    agent_worker.providers.make_client = lambda bound_core: ("openai", None, "offline")

    def run_rounds(provider, client, model, history, **kwargs):
        from uagent.tools import exec_background, exec_poll_tool, python_exec_tool

        text = history[-1]["content"]
        if text.startswith("run "):
            seconds = float(text.split()[1])
            python_exec_tool.run_tool(
                {"code": f"import time; time.sleep({seconds}); print('build-ok')"}
            )
            (entry,) = exec_background._REGISTRY.values()
            pid = entry.streamed.proc.pid
            reply = f"STARTED {entry.exec_id} {pid} running={entry.running}"
            if text.endswith("wait"):
                exec_background.poll_exec(entry.exec_id, wait_ms=20000)
            if text.endswith("idle"):
                entry.finished_event.wait(20)
                time.sleep(0.5)
        elif "[Background exec" in text:
            polled = json.loads(exec_poll_tool.run_tool({"exec_id": "exec-1"}))
            reply = f"NOTICED {text!r} -> {polled['d']['stdout'].strip()}"
        else:
            reply = f"ECHO {text}"
        message = {"role": "assistant", "content": reply}
        history.append(message)
        core.log_message(message)

    agent_worker.llm_util.run_llm_rounds = run_rounds
    _child_turn(connection, payload, pooled=True, pending_payloads=pending)


class _Connection:
    def __init__(self, room):
        self.room = room
        self.identity = IdentityContext("owner", True, "local")

    def make_turn(self, *, project_path, session_id):
        return TurnContext.from_identity(
            self.identity,
            room_id=self.room.room_id,
            project_id=project_id_from_path(project_path),
            session_id=session_id,
            entry_point="web",
            private_session=True,
        )


@pytest.fixture
def web(monkeypatch, tmp_path):
    from uagent import core
    from uagent.tools import _tool_load_util
    from uagent.web_impl.rooms import web_manager

    monkeypatch.setenv("UAGENT_PROVIDER", "offline-test")
    monkeypatch.setenv("UAGENT_IDENTITY_MODE", "local")
    monkeypatch.setenv("UAGENT_EXEC_SLICE_MS", "300")
    monkeypatch.setattr(web_manager, "execution_profile", "remote", raising=False)
    monkeypatch.setattr(web_manager, "sandbox_enabled", False, raising=False)
    monkeypatch.setattr(core, "session_store", None, raising=False)
    monkeypatch.setattr(core, "auto_pilot_active", False)
    monkeypatch.setattr(_tool_load_util, "get_enabled_tool_names", lambda: [])
    pool = RoomWorkerPool(2, pooled_target=_exec_child, warm_workers=1)
    monkeypatch.setattr(web_manager, "room_worker_pool", pool)
    room = WebRoom("exec-room")
    room.private_session = True
    room.session_id = "session-1"
    room.base_dir = str(tmp_path)
    room.lang = "en"
    room.history_initialized = True
    room.history = [{"role": "system", "content": "offline"}]
    connection = _Connection(room)
    room._connection_contexts = {1: connection}

    def say(text):
        pool.run(
            room,
            text,
            turn_context=connection.make_turn(
                project_path=room.base_dir, session_id="session-1"
            ),
            identity_context=connection.identity,
            project_path=room.base_dir,
        )

    yield pool, room, say
    pool.shutdown()


def _contents(room, role="assistant"):
    return [str(m.get("content")) for m in room.messages if m.get("role") == role]


def _wait(room, start, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for text in _contents(room):
            if text.startswith(start):
                return text
        time.sleep(0.05)
    raise AssertionError(f"no {start!r} in {_contents(room)}")


def _alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:
        with open(f"/proc/{pid}/stat") as handle:
            return handle.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return True


def test_long_command_moves_to_the_background_and_its_end_starts_a_turn(web):
    pool, room, say = web
    say("run 2")
    # The turn did not wait for the command.
    assert "running=True" in _wait(room, "STARTED")
    assert pool.background_count(room) == 1
    assert _contents(room, "user") == ["run 2"]

    noticed = _wait(room, "NOTICED")
    assert "exec-1 finished" in noticed and noticed.endswith("build-ok")
    assert _wait(room, "[exec-1 python_exec]").startswith(
        "[exec-1 python_exec] completed"
    )
    # The text for the model is not shown as something the person wrote.
    assert _contents(room, "user") == ["run 2"]
    deadline = time.monotonic() + 10
    while room.worker_lock.locked() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert pool.background_count(room) == 0
    assert room._exec_notices_pending == []


def test_result_already_read_in_the_turn_starts_no_further_turn(web):
    _pool, room, say = web
    say("run 1 wait")
    _wait(room, "[exec-1 python_exec]")
    time.sleep(1.5)
    assert not [text for text in _contents(room) if text.startswith("NOTICED")]


def test_without_the_starter_the_notice_waits_for_the_next_message(web):
    _pool, room, say = web
    say("run 1")
    room._connection_contexts = {}
    _wait(room, "[exec-1 python_exec]")
    time.sleep(1.0)
    assert not [text for text in _contents(room) if text.startswith("NOTICED")]

    say("hello")
    assert "hello" in _wait(room, "NOTICED")
    assert _contents(room, "user") == ["run 1", "hello"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX process check")
def test_recycling_the_worker_stops_its_commands_and_says_so(web):
    pool, room, say = web
    say("run 60")
    pid = int(_wait(room, "STARTED").split()[2])
    assert _alive(pid)
    pool._unbind(room.room_id)
    deadline = time.monotonic() + 10
    while _alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not _alive(pid)
    _wait(room, "[WARN] Background commands")


@pytest.mark.skipif(os.name == "nt", reason="POSIX kill")
def test_a_dead_worker_no_longer_keeps_the_room(web):
    pool, room, say = web
    say("run 5")
    pool._bound[room.room_id].process.kill()
    _wait(room, "[WARN] Background commands")
    assert pool.background_count(room) == 0
    assert room.room_id not in pool._bound


def test_worker_at_its_turn_limit_waits_until_the_result_was_read(web, monkeypatch):
    from uagent.web_impl import process_workers

    monkeypatch.setattr(process_workers, "_MAX_POOLED_TURNS", 1)
    pool, room, say = web
    # Ends within the turn, unread: the notice comes with the turn's end.
    say("run 1 idle")
    assert _wait(room, "NOTICED").endswith("build-ok")
    deadline = time.monotonic() + 10
    while room.room_id in pool._bound and time.monotonic() < deadline:
        time.sleep(0.05)
    assert room.room_id not in pool._bound


def test_a_room_with_a_running_command_is_kept(web):
    from uagent.web_impl.rooms import web_manager

    _pool, room, say = web
    room._connection_contexts = {}
    say("run 60")
    room.active_connections = []
    assert web_manager._room_is_active(room)


def test_only_hosts_that_receive_notices_slice(monkeypatch):
    from types import SimpleNamespace

    from uagent.tools import context, exec_background

    callbacks = SimpleNamespace(
        exec_progress_enabled=True, exec_slice_ms=15_000, frontend="a2a"
    )
    monkeypatch.setattr(context, "get_callbacks", lambda: callbacks)
    assert exec_background.progress_settings() == (True, None)
    monkeypatch.setattr(exec_background, "_NOTICE_HANDLER", lambda notice: None)
    assert exec_background.progress_settings() == (True, 15_000)
