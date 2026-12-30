"""The compact form of stored messages, and the conversion of old rows."""

from __future__ import annotations

import base64
import json
import os
import random
import sqlite3
from pathlib import Path

import pytest

from uagent.runtime import session_store_storage as storage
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
    while store.convert_old_messages():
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
        assert store._pragma("auto_vacuum") == 2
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


def test_only_a_large_unused_part_is_worth_it(store, monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(store, "shrink_with_messages", lambda: calls.append(1))
    monkeypatch.setattr(store, "storage_sizes", lambda: (400_000_000, 90_000_000))
    store.shrink_on_close = True
    store.shrink_before_close()
    assert calls == []
    monkeypatch.setattr(store, "storage_sizes", lambda: (400_000_000, 200_000_000))
    store.shrink_before_close()
    assert calls == [1]
    store.shrink_on_close = False
    store.shrink_before_close()
    assert calls == [1]


def test_the_background_thread_converts_everything(store, monkeypatch) -> None:
    session_id = _fill(store)
    _make_old(store)
    before = _view(store, session_id)
    monkeypatch.setattr(storage, "_START_DELAY", 0.0)
    monkeypatch.setattr(storage.time, "sleep", lambda _seconds: None)
    store._run_storage_compaction()
    assert store.old_message_count() == 0
    assert _view(store, session_id) == before


def test_the_commands(store, capsys) -> None:
    from uagent import util_cmd_session

    session_id = _fill(store)
    _make_old(store)
    util_cmd_session._print_storage_sizes(store, details=True)
    assert "messages (tool)" in capsys.readouterr().out
    before = _view(store, session_id)
    util_cmd_session._compact_storage(store)
    assert store.old_message_count() == 0
    assert _view(store, session_id) == before
