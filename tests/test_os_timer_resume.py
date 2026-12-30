"""An OS timer continues the conversation that set it, unless it is open."""

from __future__ import annotations

import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from uagent import util_cmd_session
from uagent.runtime.session_restore import bind_session
from uagent.runtime.session_store import SessionStore
from uagent.scheduler.os_payload import (
    consume_scheduled_payload,
    create_scheduled_payload,
)
from uagent.scheduler import os_timer
from uagent.scheduler.os_timer import os_timer_turn_text, resume_timer_conversation


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.delenv("UAGENT_SESSION_BACKEND", raising=False)
    monkeypatch.chdir(tmp_path)
    with SessionStore(tmp_path / "sessions.sqlite3") as opened:
        yield opened


def _session(store, tmp_path, *messages):
    session_id = store.create_session(
        project="p", project_path=tmp_path, entry_point="cli"
    ).session_id
    for role, content in messages:
        store.append_message(session_id, role, content)
    return session_id


def _core(session_id):
    return SimpleNamespace(
        session_id=session_id,
        _session_store_active_id=session_id,
        SYSTEM_PROMPT="system",
        tool_context={},
        responses_state={},
        log_message=lambda message: None,
    )


@pytest.fixture
def conversation(store, tmp_path):
    return _session(
        store, tmp_path, ("user", "run the build"), ("assistant", "started")
    )


def _hold_open(store, session_id, *, pid, create_time, kind="interactive"):
    store._execute(
        "INSERT OR REPLACE INTO open_sessions VALUES (?, ?, '', ?, ?)",
        (pid, create_time, session_id, kind),
    )


@pytest.fixture
def other_process():
    import psutil

    process = subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE
    )
    try:
        yield process.pid, psutil.Process(process.pid).create_time()
    finally:
        process.communicate()


def test_timer_continues_its_conversation(store, tmp_path, conversation):
    fresh = _session(store, tmp_path, ("system", "fresh"))
    core, messages = _core(fresh), [{"role": "system", "content": "fresh"}]
    store.publish_open_session(fresh)

    assert resume_timer_conversation(core, store, messages, conversation)

    assert core.session_id == conversation
    assert [m["content"] for m in messages if m["role"] != "system"] == [
        "run the build",
        "started",
    ]
    # The conversation this process had started is not left behind.
    assert [row["session_id"] for row in store.list_sessions()] == [conversation]


@pytest.mark.parametrize("kind", ["interactive", "timer"])
def test_open_conversation_is_left_alone(
    store, tmp_path, conversation, other_process, kind, monkeypatch
):
    monkeypatch.setattr(os_timer, "_TIMER_WAIT_SEC", 0.0)
    pid, create_time = other_process
    _hold_open(store, conversation, pid=pid, create_time=create_time, kind=kind)
    fresh = _session(store, tmp_path, ("system", "fresh"))
    core, messages = _core(fresh), [{"role": "system", "content": "fresh"}]

    assert not resume_timer_conversation(core, store, messages, conversation)

    assert core.session_id == fresh
    assert messages == [{"role": "system", "content": "fresh"}]
    assert len(store.list_sessions()) == 2


def test_timer_waits_for_another_timer_in_its_conversation(
    store, tmp_path, conversation, other_process, monkeypatch
):
    pid, create_time = other_process
    _hold_open(store, conversation, pid=pid, create_time=create_time, kind="timer")

    def other_timer_finishes(_seconds):
        store.append_message(conversation, "assistant", "from the other timer")
        store._execute("DELETE FROM open_sessions WHERE pid = ?", (pid,))

    monkeypatch.setattr(os_timer.time, "sleep", other_timer_finishes)
    messages = []
    core = _core(_session(store, tmp_path))
    assert resume_timer_conversation(core, store, messages, conversation)
    assert messages[-1]["content"] == "from the other timer"


def test_crashed_process_does_not_keep_a_conversation(store, conversation):
    # This pid runs, but not as the process that was recorded.
    _hold_open(store, conversation, pid=os.getppid(), create_time=1.0)
    assert store.open_session_kinds(conversation) == set()
    assert store.claim_session_for_timer(conversation)


def test_unavailable_conversation_keeps_the_new_one(store, tmp_path, conversation):
    fresh = _session(store, tmp_path)
    core, messages = _core(fresh), []
    empty = _session(store, tmp_path)
    store._execute(
        "UPDATE sessions SET principal_id='someone' WHERE session_id=?",
        (conversation,),
    )
    for target in ("", "gone", empty, conversation):
        assert not resume_timer_conversation(core, store, messages, target)
    assert not resume_timer_conversation(core, None, messages, conversation)
    assert core.session_id == fresh
    assert messages == []


def test_failed_restore_returns_to_the_new_conversation(
    store, tmp_path, conversation, monkeypatch
):
    fresh = _session(store, tmp_path)
    core, messages = _core(fresh), []

    def fail(target, loaded, *, core, store):
        bind_session(core, target, store)
        raise RuntimeError("broken")

    monkeypatch.setattr(util_cmd_session, "_restore_sqlite_session_context", fail)
    assert not resume_timer_conversation(core, store, messages, conversation)
    assert core.session_id == fresh
    assert messages == []


def test_timer_stays_in_the_folder_it_was_set_in(store, tmp_path, conversation):
    set_in = tmp_path / "set-in"
    set_in.mkdir()
    os.chdir(set_in)
    core = _core(_session(store, tmp_path))
    assert resume_timer_conversation(core, store, [], conversation)
    assert os.path.samefile(os.getcwd(), set_in)


def test_switching_conversations_moves_the_record(store, tmp_path, conversation):
    def recorded():
        return [
            row["session_id"] for row in store._execute("SELECT * FROM open_sessions")
        ]

    other = _session(store, tmp_path)
    core = _core(conversation)
    bind_session(core, other, store)
    assert recorded() == []

    store.publish_open_session(conversation)
    bind_session(core, other, store)
    assert recorded() == [other]
    # A process does not see its own conversation as taken.
    assert store.open_session_kinds(other) == set()

    store.release_open_session()
    assert recorded() == []


def test_load_is_refused_while_a_timer_runs(store, conversation, other_process, capsys):
    pid, create_time = other_process
    refuse = util_cmd_session._refuse_session_of_running_timer
    _hold_open(store, conversation, pid=pid, create_time=create_time)
    assert not refuse(store, conversation)
    _hold_open(store, conversation, pid=pid, create_time=create_time, kind="timer")
    assert refuse(store, conversation)
    assert "[load]" in capsys.readouterr().out


def test_opening_a_conversation_keeps_timers_out_before_it_is_read(
    store, tmp_path, conversation, other_process
):
    current = _session(store, tmp_path)
    core = _core(current)
    store.publish_open_session(current)
    assert not util_cmd_session._refuse_session_of_running_timer(store, conversation)

    # What the process of a timer that fires now would find.
    pid, create_time = other_process
    store._execute(
        "UPDATE open_sessions SET pid = ?, create_time = ?, start_key = ''",
        (pid, create_time),
    )
    assert store.open_session_kinds(conversation) == {"interactive"}

    # Not opened after all: the conversation is free again.
    store._execute("DELETE FROM open_sessions")
    util_cmd_session._note_open_session(store, core=core)
    rows = store._execute("SELECT session_id FROM open_sessions").fetchall()
    assert [row["session_id"] for row in rows] == [current]


def test_web_host_checks_without_recording(store, conversation, other_process):
    assert store.claim_session_for_user(conversation)
    assert not store._execute("SELECT * FROM open_sessions").fetchall()
    pid, create_time = other_process
    _hold_open(store, conversation, pid=pid, create_time=create_time, kind="timer")
    assert not store.claim_session_for_user(conversation)


def test_cont_skips_a_conversation_made_by_a_timer(store, tmp_path, conversation):
    _, text = os_timer_turn_text({}, "check the build", resumed=False)
    timer_only = _session(store, tmp_path, ("user", text), ("assistant", "done"))
    continued = _session(store, tmp_path, ("user", text), ("user", "thanks"))
    rows = {row["session_id"]: row for row in store.list_sessions()}
    skipped = util_cmd_session._holds_only_a_timer_run
    assert skipped(rows[timer_only])
    assert not skipped(rows[continued])
    assert not skipped(rows[conversation])


def test_turn_text_names_an_earlier_conversation_only_when_it_is_one():
    timer = {
        "session_id": "s",
        "created_at": "2026-12-30T00:00:00+00:00",
        "due_at": "2026-12-30T01:00:00+00:00",
    }
    line, resumed = os_timer_turn_text(timer, "check", resumed=True)
    assert "check" in line
    assert "Set at: 2026" in resumed and resumed.endswith("check")
    assert "earlier conversation" not in resumed
    assert (
        "earlier conversation" in os_timer_turn_text(timer, "check", resumed=False)[1]
    )


def test_payload_of_an_earlier_version_is_read(tmp_path, monkeypatch):
    monkeypatch.setenv("UAGENT_STATE_DIR", str(tmp_path / "state"))
    payload_id = create_scheduled_payload({"message": "m", "workdir": ""})
    payload = consume_scheduled_payload(payload_id)
    assert (payload["session_id"], payload["created_at"], payload["due_at"]) == (
        "",
        "",
        "",
    )
    with pytest.raises(ValueError, match="timer details"):
        create_scheduled_payload({"message": "m", "session_id": 1})


@pytest.mark.parametrize("name", ["workdir", "cwd"])
def test_missing_folder_stops_the_run(tmp_path, monkeypatch, capsys, name):
    from uagent.util_common import parse_startup_args

    monkeypatch.setenv("UAGENT_STATE_DIR", str(tmp_path / "state"))
    gone = tmp_path / "gone"
    payload_id = create_scheduled_payload({"message": "m", name: str(gone)})
    monkeypatch.setattr(sys, "argv", ["uag", "--scheduled-payload-id", payload_id])
    with pytest.raises(SystemExit):
        parse_startup_args()
    assert "gone" in capsys.readouterr().err
    assert not gone.exists()
