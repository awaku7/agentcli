"""Shelf isolation between the legacy memory layer and Memory V3.

The legacy layer (``tools.long_memory``) and the V3 scoped store
(``ScopedMemoryStore``) share one SQLite database. The V3 side has
always been fenced: scoped reads never return legacy rows. The
legacy side was not: ``load_long_memory_records`` returned every
active row in the database and the by-id helpers resolved any id,
so a legacy caller (the agent's memory tools, the local Web
``/api/memories``, the AG-UI ``/agui/memories``) could read,
overwrite and tombstone records owned by V3 principals.

These tests pin the fence: legacy list/read surfaces return only
legacy-shelf rows, and the legacy by-id helpers treat a V3 id as
not found, leaving the row untouched.
"""

from __future__ import annotations

import pytest

from uagent.runtime.memory_access import MemoryAccessContext, ScopedMemoryStore
from uagent.runtime.memory_store import MemoryStore
from uagent.tools import long_memory

V3_NOTES = ("alice personal note", "project note", "room note")


@pytest.fixture(autouse=True)
def _sqlite_backend(monkeypatch, tmp_path):
    monkeypatch.setenv("UAGENT_MEMORY_BACKEND", "sqlite")
    monkeypatch.setenv("UAGENT_MEMORY_DB", str(tmp_path / "memory.sqlite3"))


def _context(**kwargs):
    values = {
        "principal_id": "alice",
        "project_id": "app",
        "authenticated": True,
        "private_session": True,
    }
    values.update(kwargs)
    return MemoryAccessContext(**values)


def _seed_mixed_store(tmp_path) -> dict[str, str]:
    """One legacy row plus V3 personal/project/room rows in one store."""
    store = MemoryStore(tmp_path / "memory.sqlite3")
    try:
        legacy = store.append("legacy note")
        scoped = ScopedMemoryStore(
            store,
            _context(
                room_id="room-1",
                readable_audiences=(("project", "app"), ("room", "room-1")),
            ),
        )
        personal = scoped.append(V3_NOTES[0])
        project = scoped.append_audience("project", "app", V3_NOTES[1])
        room = scoped.append_audience("room", "room-1", V3_NOTES[2])
        return {
            "legacy": str(legacy["memory_id"]),
            "personal": str(personal["memory_id"]),
            "project": str(project["memory_id"]),
            "room": str(room["memory_id"]),
        }
    finally:
        store.close()


def _raw_record(tmp_path, memory_id: str) -> dict | None:
    store = MemoryStore(tmp_path / "memory.sqlite3")
    try:
        return store.get(memory_id)
    finally:
        store.close()


def test_legacy_list_returns_only_legacy_rows(tmp_path) -> None:
    _seed_mixed_store(tmp_path)

    records = long_memory.load_long_memory_records()
    assert [record["note"] for record in records] == ["legacy note"]

    with_ids = long_memory.load_long_memory_records_with_ids()
    assert [record["note"] for record in with_ids] == ["legacy note"]

    raw = long_memory.load_long_memory_raw()
    assert "legacy note" in raw
    for note in V3_NOTES:
        assert note not in raw


def test_by_id_helpers_treat_v3_ids_as_not_found(tmp_path) -> None:
    ids = _seed_mixed_store(tmp_path)

    for key in ("personal", "project", "room"):
        memory_id = ids[key]
        assert long_memory.find_long_memory_by_id(memory_id) is None
        assert long_memory.update_long_memory_by_id(memory_id, "overwritten") == {
            "saved": False,
            "reason": "not_found",
            "memory_id": "",
        }
        assert long_memory.delete_long_memory_by_id(memory_id) is False

        # The V3 row is untouched: same note, still active, revision 1.
        record = _raw_record(tmp_path, memory_id)
        assert record is not None
        assert record["note"] == V3_NOTES[("personal", "project", "room").index(key)]
        assert record["status"] == "active"
        assert record["revision"] == 1

    # The owner's own scoped surface still sees all three records.
    store = MemoryStore(tmp_path / "memory.sqlite3")
    try:
        scoped = ScopedMemoryStore(
            store,
            _context(
                room_id="room-1",
                readable_audiences=(("project", "app"), ("room", "room-1")),
            ),
        )
        assert {record["note"] for record in scoped.records()} == set(V3_NOTES)
    finally:
        store.close()


def test_legacy_by_id_round_trip_still_works(tmp_path) -> None:
    ids = _seed_mixed_store(tmp_path)
    legacy_id = ids["legacy"]

    found = long_memory.find_long_memory_by_id(legacy_id)
    assert found is not None
    assert found["note"] == "legacy note"

    assert long_memory.update_long_memory_by_id(legacy_id, "legacy edited") == {
        "saved": True,
        "reason": "saved",
        "memory_id": legacy_id,
    }
    found = long_memory.find_long_memory_by_id(legacy_id)
    assert found is not None
    assert found["note"] == "legacy edited"

    assert long_memory.delete_long_memory_by_id(legacy_id) is True
    assert long_memory.find_long_memory_by_id(legacy_id) is None
    assert long_memory.load_long_memory_records() == []
    assert long_memory.delete_long_memory_by_id(legacy_id) is False


def test_deleted_listing_and_restore_stay_on_the_legacy_shelf(tmp_path) -> None:
    ids = _seed_mixed_store(tmp_path)

    # A non-active V3 row (however it got tombstoned) must not surface
    # in the legacy deleted listing, and legacy restore must not
    # resurrect it.
    store = MemoryStore(tmp_path / "memory.sqlite3")
    try:
        assert store.tombstone_by_id(ids["personal"]) is True
    finally:
        store.close()

    assert long_memory.delete_long_memory_by_id(ids["legacy"]) is True
    deleted_notes = [
        record["note"] for record in long_memory.list_deleted_long_memory_records()
    ]
    assert deleted_notes == ["legacy note"]

    assert long_memory.restore_long_memory_by_id(ids["personal"]) is False
    record = _raw_record(tmp_path, ids["personal"])
    assert record is not None
    assert record["status"] == "deleted"

    assert long_memory.restore_long_memory_by_id(ids["legacy"]) is True
    assert [r["note"] for r in long_memory.load_long_memory_records()] == [
        "legacy note"
    ]


def test_jsonl_backend_round_trip_unchanged(monkeypatch, tmp_path) -> None:
    # The JSONL backend holds legacy records only by construction; the
    # fence must not disturb it.
    monkeypatch.setenv("UAGENT_MEMORY_BACKEND", "jsonl")
    monkeypatch.setenv("UAGENT_MEMORY_FILE", str(tmp_path / "memory.jsonl"))

    assert long_memory.append_long_memory("jsonl note")
    records = long_memory.load_long_memory_records()
    assert [record["note"] for record in records] == ["jsonl note"]
    memory_id = str(records[0]["memory_id"])

    assert long_memory.find_long_memory_by_id(memory_id)["note"] == "jsonl note"
    assert long_memory.update_long_memory_by_id(memory_id, "jsonl edited")["saved"]
    assert long_memory.find_long_memory_by_id(memory_id)["note"] == "jsonl edited"
    assert long_memory.delete_long_memory_by_id(memory_id) is True
    assert long_memory.load_long_memory_records() == []
