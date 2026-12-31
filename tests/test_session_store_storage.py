"""The compact form of stored messages, and the conversion of old rows."""

from __future__ import annotations

import base64
import json
import os
import random
import signal
import sqlite3
from pathlib import Path

import pytest

from uagent.runtime import session_store_storage as storage
from uagent.runtime import session_store_tools as tools
from uagent.runtime.session_store import SessionStore

PICTURE = random.Random(7).randbytes(60_000)
URL = "data:image/png;base64," + base64.b64encode(PICTURE).decode()
IMAGE_MESSAGE = {
    "role": "user",
    "content": [
        {"type": "text", "text": "look at the 桜"},
        {"type": "image_url", "image_url": {"url": URL}},
    ],
    "attachments": [{"name": "a.png", "data_url": URL}],
}
MESSAGES = [
    {"role": "system", "content": "be brief"},
    {"role": "user", "content": "find the zebra"},
    IMAGE_MESSAGE,
    {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": "c1",
                "type": "function",
                "function": {"name": "read_file", "arguments": "{}"},
            }
        ],
    },
    {
        "role": "tool",
        "tool_call_id": "c1",
        "name": "read_file",
        "content": "giraffe " * 500,
    },
    {"role": "assistant", "content": "done", "reasoning_content": "because"},
]


def _fill(store: SessionStore) -> str:
    session = store.create_session(project="p", project_path="/w", entry_point="cli")
    for message in MESSAGES:
        store.append_message(
            session.session_id,
            message["role"],
            str(message["content"]),
            payload=message,
        )
        if message["role"] == "tool":
            store.record_tool_call(
                session.session_id,
                tool_name="read_file",
                args={},
                result=message["content"],
                status="success",
                call_id="c1",
            )
    store.append_message(session.session_id, "user", "without a payload")
    return session.session_id


def _make_old(store: SessionStore) -> None:
    """Turn every row into what 0.8.49 wrote."""
    db = store._connection
    rows = db.execute(
        "SELECT message_id, session_id, role, content, payload_json, compact "
        "FROM messages ORDER BY message_id"
    ).fetchall()
    for row in rows:
        content, payload = store._expand_row(row)
        db.execute(
            "INSERT INTO message_index(message_index, rowid, content) "
            "VALUES ('delete', ?, ?)",
            (row["message_id"], row["content"]),
        )
        db.execute(
            "UPDATE messages SET content = ?, payload_json = ?, compact = 0 "
            "WHERE message_id = ?",
            (
                content,
                None if payload is None else json.dumps(payload, ensure_ascii=False),
                row["message_id"],
            ),
        )
        db.execute(
            "INSERT INTO message_search(content, session_id, message_id) "
            "VALUES (?, ?, ?)",
            (content, row["session_id"], row["message_id"]),
        )
        db.execute(
            "UPDATE tool_calls SET result = ?, result_message_id = NULL "
            "WHERE result_message_id = ?",
            (content, row["message_id"]),
        )
    db.execute("DELETE FROM message_media")


def _convert(store: SessionStore) -> None:
    while store.compact_step():
        pass


def _view(store: SessionStore, session_id: str) -> tuple:
    calls = [
        {key: value for key, value in call.items() if key != "created_at"}
        for call in store.list_tool_calls(session_id)
    ]
    return (
        store.list_messages(session_id),
        store.list_indexed_messages(session_id),
        calls,
    )


def _count(store: SessionStore, table: str) -> int:
    return store._connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def _check_index(store: SessionStore) -> None:
    store._connection.execute(
        "INSERT INTO message_index(message_index, rank) VALUES ('integrity-check', 1)"
    )


@pytest.fixture
def store(tmp_path: Path):
    with SessionStore(tmp_path / "s.sqlite3") as opened:
        yield opened


def test_everything_reads_back_and_is_stored_once(store) -> None:
    session_id = _fill(store)
    messages = store.list_messages(session_id)
    assert messages[2]["content"] == IMAGE_MESSAGE["content"]
    assert messages[2]["attachments"] == IMAGE_MESSAGE["attachments"]
    assert messages[4] == MESSAGES[4]
    assert messages[5] == MESSAGES[5]
    assert messages[6] == {"role": "user", "content": "without a payload"}
    assert store.list_indexed_messages(session_id)[6]["payload"] is None
    assert store.list_tool_calls(session_id)[0]["result"] == MESSAGES[4]["content"]

    (media,) = store._connection.execute("SELECT data FROM message_media").fetchall()
    assert media["data"] == PICTURE
    text = store._connection.execute(
        "SELECT SUM(LENGTH(content) + IFNULL(LENGTH(payload_json), 0)) FROM messages"
    ).fetchone()[0]
    assert text < 6_000
    assert (
        store._connection.execute("SELECT result FROM tool_calls").fetchone()[0] == ""
    )
    assert _count(store, "message_search") == 0


def test_old_rows_are_converted_without_a_change_for_readers(store) -> None:
    session_id = _fill(store)
    _make_old(store)
    before = _view(store, session_id)
    assert store.old_message_count() == 7
    _convert(store)
    assert store.old_message_count() == 0
    assert _view(store, session_id) == before
    assert _count(store, "message_search") == 0
    assert _count(store, "message_media") == 1
    _check_index(store)


@pytest.mark.parametrize("steps", [0, 1, 99])
def test_search_finds_the_same_before_during_and_after(
    store, monkeypatch, steps
) -> None:
    monkeypatch.setattr(storage, "_BATCH_ROWS", 3)
    session_id = _fill(store)
    _make_old(store)
    for _index in range(steps):
        store.convert_old_messages()
    for word in ("zebra", "ZEBRA", "桜", "giraffe", "read_file"):
        assert store.search(word), word
        assert [r["session_id"] for r in store.search_sessions(word)] == [session_id]
    # A phrase that only the index finds.
    assert store.search("giraffe, giraffe")
    assert store.search("no such word") == []


def test_rows_that_were_never_searchable_are_converted(store) -> None:
    session_id = _fill(store)
    _make_old(store)
    store._connection.execute("DELETE FROM message_search")
    before = _view(store, session_id)
    _convert(store)
    assert store.old_message_count() == 0
    assert _view(store, session_id) == before
    # An older UAG that adds a row later is picked up again.
    store._connection.execute(
        "INSERT INTO messages(session_id, role, content) VALUES (?, 'user', 'late')",
        (session_id,),
    )
    _convert(store)
    assert store.old_message_count() == 0


def test_a_failed_batch_changes_nothing(store, monkeypatch) -> None:
    session_id = _fill(store)
    _make_old(store)
    before = _view(store, session_id)
    original = store._link_tool_result_unlocked

    def fail(*_args):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(store, "_link_tool_result_unlocked", fail)
    with pytest.raises(sqlite3.Error):
        store.convert_old_messages()
    assert store.old_message_count() == 7
    assert _view(store, session_id) == before
    monkeypatch.setattr(store, "_link_tool_result_unlocked", original)
    _convert(store)
    assert _view(store, session_id) == before


def test_rewriting_a_history_keeps_the_tool_results(store) -> None:
    session_id = _fill(store)
    store.replace_messages(session_id, [{"role": "user", "content": "summary"}])
    assert store.list_tool_calls(session_id)[0]["result"] == MESSAGES[4]["content"]
    assert store.search("zebra") == []
    assert _count(store, "message_media") == 0
    _check_index(store)


@pytest.mark.parametrize("old", [False, True])
def test_deleting_a_session_leaves_nothing(store, old) -> None:
    session_id = _fill(store)
    if old:
        _make_old(store)
    store.delete_session(session_id)
    for table in ("messages", "message_media", "message_search", "tool_calls"):
        assert _count(store, table) == 0
    _check_index(store)


@pytest.mark.parametrize(
    "text",
    [
        "x;base64," + "A" * 2001,  # not a whole number of bytes
        "x;base64," + "A" * 2003 + "=",
        "x;base64," + "B" * 2001 + "R==",  # not how these bytes are encoded
        "uag-media:" + "0" * 64,
        URL + " and again " + URL,
        "",
    ],
)
def test_any_text_survives(store, text) -> None:
    session = store.create_session(project="p", project_path="/w", entry_point="cli")
    store.append_message(
        session.session_id, "user", text, payload={"role": "user", "content": text}
    )
    assert store.list_messages(session.session_id) == [
        {"role": "user", "content": text}
    ]


def test_shrinking_and_what_prevents_it(tmp_path: Path) -> None:
    path = tmp_path / "s.sqlite3"
    with SessionStore(path) as store:
        session_id = _fill(store)
        for _index in range(20):
            other = store.create_session(
                project="p", project_path="/w", entry_point="cli"
            )
            store.append_message(other.session_id, "user", os.urandom(100_000).hex())
            store.delete_session(other.session_id)
        before = store.storage_sizes()
        with SessionStore(path):
            assert store.shrink() is False
        assert store.storage_sizes()[1] > 0
        view = _view(store, session_id)
        assert store.shrink() is True
        after = store.storage_sizes()
        assert after[0] < before[0] and after[1] == 0
        assert _view(store, session_id) == view
        mode = store._connection.execute("PRAGMA journal_mode").fetchone()[0]
        assert mode == "wal"
        assert not storage._shrink_mark(path).exists()
        _check_index(store)


def test_a_full_disk_prevents_shrinking(store, monkeypatch) -> None:
    monkeypatch.setattr(
        storage.shutil, "disk_usage", lambda _path: type("U", (), {"free": 1000})
    )
    assert store.shrink() is False


def test_opening_waits_while_another_process_shrinks(tmp_path, monkeypatch) -> None:
    path = tmp_path / "s.sqlite3"
    mark = storage._shrink_mark(path)
    mark.write_text(str(os.getppid()), encoding="ascii")
    waits = []

    def sleep(seconds: float) -> None:
        waits.append(seconds)
        if len(waits) == 3:
            mark.unlink()

    monkeypatch.setattr(storage.time, "sleep", sleep)
    storage.wait_for_shrink(path)
    assert len(waits) == 3
    # The mark of a process that crashed is ignored.
    mark.write_text("999999999", encoding="ascii")
    storage.wait_for_shrink(path)
    assert len(waits) == 3


def _old_store(store: SessionStore, monkeypatch) -> tuple[str, tuple]:
    """A store as 0.8.49 left it, with every kind of old data."""
    session_id = _fill(store)
    monkeypatch.setattr(tools, "pack_text", lambda text: text)
    for number in range(3):
        store.record_tool_result(
            session_id,
            {"result_id": f"r{number}", "tool_name": "read_file", "summary": "s"},
            {"text": "a giraffe 桜 " * 400},
        )
    monkeypatch.undo()
    _make_old(store)
    store._connection.executescript(_DECISIONS_DDL)
    store._connection.executemany(
        "INSERT INTO context_decisions(session_id, item_id) VALUES (?, ?)",
        [(session_id, str(number)) for number in range(35)],
    )
    store._connection.executemany(
        "INSERT INTO response_states(session_id, provider, model, response_id, status)"
        " VALUES (?, 'p', 'm', ?, 'completed')",
        [(session_id, f"old{number}") for number in range(4)],
    )
    return session_id, _everything(store, session_id)


def _everything(store: SessionStore, session_id: str) -> tuple:
    return (
        *_view(store, session_id),
        store.list_tool_results(session_id),
        store.get_tool_result(session_id, "r1"),
        store.search_tool_results(session_id, "giraffe"),
        store.latest_response_state(session_id),
    )


def test_the_start_compacts_an_old_store(store, monkeypatch, capsys) -> None:
    session_id, before = _old_store(store, monkeypatch)
    monkeypatch.setattr(storage, "_QUIET_SECONDS", 0.0)
    monkeypatch.setattr(storage, "_BATCH_ROWS", 2)
    store.compact_now()
    shown = capsys.readouterr().out
    assert "[sessions] 100%" in shown
    assert _everything(store, session_id) == before
    assert store._work_left() == 0
    assert _count(store, "response_states") == 1
    kinds = store._connection.execute(
        "SELECT DISTINCT TYPEOF(persistent_json) FROM tool_results"
    ).fetchall()
    assert [row[0] for row in kinds] == ["blob"]
    # The next start has nothing to do and says nothing.
    store.compact_now()
    assert capsys.readouterr().out == ""


def test_a_quick_run_says_nothing(store, monkeypatch, capsys) -> None:
    session_id, before = _old_store(store, monkeypatch)
    monkeypatch.setattr(storage, "_QUIET_SECONDS", 1000.0)
    store.compact_now()
    assert capsys.readouterr().out == ""
    assert _everything(store, session_id) == before


def test_ctrl_c_stops_and_the_next_start_goes_on(store, monkeypatch, capsys) -> None:
    session_id, before = _old_store(store, monkeypatch)
    monkeypatch.setattr(storage, "_DELETE_ROWS", 10)
    original = store.compact_step
    steps = []

    def interrupted() -> int:
        steps.append(1)
        if len(steps) == 2:
            signal.raise_signal(signal.SIGINT)
        return original()

    monkeypatch.setattr(store, "compact_step", interrupted)
    monkeypatch.setattr(store, "shrink_is_worthwhile", lambda: True)
    handler = signal.getsignal(signal.SIGINT)
    store.compact_now()
    assert len(steps) == 2
    assert signal.getsignal(signal.SIGINT) is handler
    assert store.old_message_count() == 7
    assert _everything(store, session_id) == before
    monkeypatch.setattr(store, "compact_step", original)
    store.compact_now()
    assert store._work_left() == 0
    assert _everything(store, session_id) == before


@pytest.mark.parametrize(("unused", "shrinks"), [(90, 0), (200, 1)])
def test_only_a_large_unused_part_is_worth_it(
    store, monkeypatch, capsys, unused, shrinks
) -> None:
    calls = []
    monkeypatch.setattr(store, "shrink", lambda *_args: bool(calls.append(1)))
    sizes = (400_000_000, unused * 1_000_000)
    monkeypatch.setattr(store, "storage_sizes", lambda: sizes)
    store.compact_now()
    assert len(calls) == shrinks
    # Another UAG that runs all the time must not cause a message at each start.
    assert capsys.readouterr().out == ""


def test_the_command_says_why_it_did_not_shrink(tmp_path, capsys) -> None:
    path = tmp_path / "s.sqlite3"
    with SessionStore(path) as store, SessionStore(path):
        store.compact_now(asked=True)
    assert "not made smaller" in capsys.readouterr().out


def test_the_size_command(store, capsys) -> None:
    from uagent import util_cmd_session

    _fill(store)
    util_cmd_session._print_storage_sizes(store, details=True)
    assert "messages (tool)" in capsys.readouterr().out


def test_only_the_newest_response_state_is_kept(store) -> None:
    session_id = _fill(store)
    for number in range(3):
        store.record_response_state(
            session_id,
            provider="p",
            model="m",
            response_id=f"r{number}",
            status="completed",
        )
    assert store.latest_response_state(session_id)["response_id"] == "r2"
    assert _count(store, "response_states") == 1


@pytest.mark.parametrize("text", ["", "short", "桜" * 2000, os.urandom(3000).hex()])
def test_packed_text_is_restored(text) -> None:
    packed = storage.pack_text(text)
    assert storage.unpack_text(packed) == text
    assert isinstance(packed, bytes) == (len(text) >= 1000)


_DECISIONS_DDL = """
    CREATE TABLE context_decisions (
        decision_id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
        item_id TEXT NOT NULL
    );
    CREATE INDEX idx_context_decisions_session_id
        ON context_decisions(session_id, decision_id);
"""


def test_the_unused_decision_records_disappear(store, monkeypatch) -> None:
    monkeypatch.setattr(storage, "_DELETE_ROWS", 10)
    session_id = _fill(store)
    before = _view(store, session_id)
    store._connection.executescript(_DECISIONS_DDL)
    store._connection.executemany(
        "INSERT INTO context_decisions(session_id, item_id) VALUES (?, ?)",
        [(session_id, str(number)) for number in range(35)],
    )
    # A gap in the numbers does not end the deletion early.
    store._connection.execute(
        "DELETE FROM context_decisions WHERE decision_id BETWEEN 5 AND 28"
    )
    assert store.delete_unused_records()
    assert _count(store, "context_decisions") == 7
    while store.compact_step():
        pass
    assert not store._has_unused_records()
    assert _view(store, session_id) == before


def test_a_new_store_has_no_decision_table(store) -> None:
    assert not store._has_unused_records()
