"""Foundation for the memory forgetting design (Refs #1007).

Stage 1 only records bookkeeping: a last-used timestamp that advances
when a record's evidence is actually projected, and a pin flag for
explicitly important records. Nothing expires or is deleted yet.
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace

import pytest


def _use_sqlite(monkeypatch: pytest.MonkeyPatch, tmp: Path) -> Path:
    db_path = tmp / "memory.sqlite3"
    monkeypatch.setenv("UAGENT_MEMORY_BACKEND", "sqlite")
    monkeypatch.setenv("UAGENT_MEMORY_DB", str(db_path))
    return db_path


def _use_jsonl(monkeypatch: pytest.MonkeyPatch, tmp: Path) -> None:
    monkeypatch.setenv("UAGENT_MEMORY_BACKEND", "jsonl")
    monkeypatch.setenv("UAGENT_MEMORY_FILE", str(tmp / "mem.jsonl"))


_OLD_MEMORIES_DDL = (
    "CREATE TABLE memories ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, "
    "memory_id TEXT, created_at REAL NOT NULL, updated_at REAL, "
    "note TEXT NOT NULL, owner TEXT, project TEXT, "
    "kind TEXT NOT NULL DEFAULT 'note', source TEXT, source_id TEXT, "
    "revision INTEGER NOT NULL DEFAULT 1, "
    "status TEXT NOT NULL DEFAULT 'active', supersedes_id TEXT, "
    "aliases TEXT)"
)


def test_migration_adds_columns_and_initializes_last_used(tmp_path: Path) -> None:
    from uagent.runtime.memory_store import SCHEMA_VERSION, MemoryStore

    db_path = tmp_path / "old.sqlite3"
    conn = sqlite3.connect(db_path)
    conn.execute(_OLD_MEMORIES_DDL)
    conn.execute(
        "INSERT INTO memories(memory_id, created_at, updated_at, note) "
        "VALUES ('legacy-1', 100.0, 200.0, 'updated later')"
    )
    conn.execute(
        "INSERT INTO memories(memory_id, created_at, updated_at, note) "
        "VALUES ('legacy-2', 300.0, NULL, 'never updated')"
    )
    conn.commit()
    conn.close()

    store = MemoryStore(db_path)
    try:
        columns = {
            str(row["name"])
            for row in store.db.execute("PRAGMA table_info(memories)").fetchall()
        }
        assert "last_used_at" in columns
        assert "pinned" in columns
        first = store.get("legacy-1")
        second = store.get("legacy-2")
        assert first is not None and second is not None
        # Existing rows start from their last update (or creation), so
        # the migration itself makes nothing newly expirable.
        assert first["last_used_at"] == 200.0
        assert second["last_used_at"] == 300.0
        assert first["pinned"] == 0
        version = store.db.execute(
            "SELECT value FROM memory_metadata WHERE key = 'schema_version'"
        ).fetchone()
        assert int(version["value"]) == SCHEMA_VERSION
    finally:
        store.close()


def test_new_records_start_unpinned_with_last_used_at_creation(
    tmp_path: Path,
) -> None:
    from uagent.runtime.memory_store import MemoryStore

    store = MemoryStore(tmp_path / "memory.sqlite3")
    try:
        before = time.time()
        record = store.append("a plain note")
        assert record["pinned"] == 0
        assert before <= float(record["last_used_at"]) <= time.time()
        pinned = store.append("an explicit note", pinned=True)
        assert pinned["pinned"] == 1
    finally:
        store.close()


def test_store_set_pinned_roundtrip_and_guards(tmp_path: Path) -> None:
    from uagent.runtime.memory_store import MemoryStore

    store = MemoryStore(tmp_path / "memory.sqlite3")
    try:
        record = store.append("pin me")
        memory_id = str(record["memory_id"])
        assert store.set_pinned(memory_id, True) is True
        assert store.get(memory_id)["pinned"] == 1
        # Pinning is metadata only: the revision must not move, or read
        # grants keyed to it would be revoked as a side effect.
        assert store.get(memory_id)["revision"] == record["revision"]
        assert store.set_pinned(memory_id, False) is True
        assert store.get(memory_id)["pinned"] == 0
        assert store.set_pinned("no-such-id", True) is False
        store.tombstone_by_id(memory_id)
        assert store.set_pinned(memory_id, True) is False
    finally:
        store.close()


def test_touch_last_used_updates_only_named_records(tmp_path: Path) -> None:
    from uagent.runtime.memory_store import MemoryStore

    store = MemoryStore(tmp_path / "memory.sqlite3")
    try:
        first = store.append("first note")
        second = store.append("second note")
        updated = store.touch_last_used([str(first["memory_id"])], at=1234.5)
        assert updated == 1
        assert store.get(str(first["memory_id"]))["last_used_at"] == 1234.5
        assert store.get(str(second["memory_id"]))["last_used_at"] != 1234.5
        assert store.touch_last_used([]) == 0
    finally:
        store.close()


@pytest.mark.parametrize("backend", ["sqlite", "jsonl"])
def test_marker_save_is_pinned_and_tool_save_is_not(
    backend: str, repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.tools import long_memory

    if backend == "sqlite":
        _use_sqlite(monkeypatch, repo_tmp_path)
    else:
        _use_jsonl(monkeypatch, repo_tmp_path)

    marked = long_memory.save_long_memory("住所は大阪", source="marker")
    assert marked["saved"] is True
    plain = long_memory.save_long_memory("趣味は将棋", source="tool")
    assert plain["saved"] is True

    records = {
        str(r.get("memory_id") or ""): r for r in long_memory.load_long_memory_records()
    }
    assert records[marked["memory_id"]].get("pinned") == 1
    assert not records[plain["memory_id"]].get("pinned")


@pytest.mark.parametrize("backend", ["sqlite", "jsonl"])
def test_marker_resave_pins_existing_record(
    backend: str, repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.tools import long_memory

    if backend == "sqlite":
        _use_sqlite(monkeypatch, repo_tmp_path)
    else:
        _use_jsonl(monkeypatch, repo_tmp_path)

    saved = long_memory.save_long_memory("住所は大阪", source="tool")
    assert saved["saved"] is True
    repeated = long_memory.save_long_memory(
        "住所は大阪", source="marker", source_id="marker:abc"
    )
    assert repeated["saved"] is False
    assert repeated["reason"] == "duplicate"
    records = {
        str(r.get("memory_id") or ""): r for r in long_memory.load_long_memory_records()
    }
    assert records[saved["memory_id"]].get("pinned") == 1


def test_projection_touches_only_projected_records(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_projection import (
        apply_memory_projection,
        prepare_memory_projection,
    )
    from uagent.runtime.memory_store import open_memory_store
    from uagent.tools import long_memory

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    monkeypatch.setenv("UAGENT_MEMORY_PROJECT", "proj-a")
    monkeypatch.setenv("UAGENT_MEMORY_PROJECTION", "1")

    used = long_memory.save_long_memory(
        "quokka feeding schedule is daily", source="tool"
    )
    unused = long_memory.save_long_memory(
        "zephyr balloon color is crimson", source="tool"
    )
    assert used["saved"] is True and unused["saved"] is True

    store = open_memory_store(db_path)
    try:
        store.db.execute("UPDATE memories SET last_used_at = 1000.0")
        store.db.commit()
    finally:
        store.close()

    core = type("Core", (), {})()
    core.workdir = str(repo_tmp_path)
    core.memory_owner = ""
    messages = [{"role": "user", "content": "tell me the quokka feeding schedule"}]
    snapshot = prepare_memory_projection(messages, core)
    assert snapshot is not None
    assert "quokka feeding schedule" in snapshot.evidence_content
    # The snapshot must still apply after the touch (the touch is a
    # store write and must not make the snapshot look stale).
    projected = apply_memory_projection(messages, snapshot, core)
    contents = [str(m.get("content")) for m in projected]
    assert any("quokka feeding schedule" in c for c in contents)

    store = open_memory_store(db_path)
    try:
        used_after = store.get(str(used["memory_id"]))
        unused_after = store.get(str(unused["memory_id"]))
    finally:
        store.close()
    assert used_after is not None and float(used_after["last_used_at"]) > 1000.0
    assert unused_after is not None and float(unused_after["last_used_at"]) == 1000.0


def _access(principal_id: str, *, private_session: bool = True, audiences: tuple = ()):
    from uagent.runtime.memory_access import MemoryAccessContext

    return MemoryAccessContext(
        principal_id=principal_id,
        project_id="demo",
        authenticated=True,
        private_session=private_session,
        readable_audiences=audiences,
    )


def test_scoped_pin_is_author_only(tmp_path: Path) -> None:
    from uagent.runtime.memory_access import MemoryAccessError, ScopedMemoryStore
    from uagent.runtime.memory_store import MemoryStore

    store = MemoryStore(tmp_path / "memory.sqlite3")
    try:
        author = ScopedMemoryStore(
            store, _access("alice", audiences=(("project", "demo"),))
        )
        record = author.append_audience("project", "demo", "shared release rule")
        memory_id = str(record["memory_id"])

        pinned = author.set_pinned(memory_id, True, expected_revision=1)
        assert pinned["pinned"] == 1
        # The revision is checked but not incremented by pinning.
        unpinned = author.set_pinned(memory_id, False, expected_revision=1)
        assert unpinned["pinned"] == 0

        member = ScopedMemoryStore(
            store, _access("bob", audiences=(("project", "demo"),))
        )
        with pytest.raises(MemoryAccessError):
            member.set_pinned(memory_id, True, expected_revision=1)

        own = author.append("alice private note", pinned=True)
        assert own["pinned"] == 1
        other = ScopedMemoryStore(store, _access("bob"))
        with pytest.raises(MemoryAccessError):
            other.set_pinned(str(own["memory_id"]), False, expected_revision=1)
    finally:
        store.close()


def test_scoped_projection_touches_shared_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.identity_context import TurnContext, bind_turn_context
    from uagent.runtime.memory_access import ScopedMemoryStore
    from uagent.runtime.memory_projection import prepare_memory_projection
    from uagent.runtime.memory_store import MemoryStore
    from uagent.runtime.project_access import ProjectAccessPolicy
    from uagent.runtime.room_access import RoomAccessPolicy

    db_path = tmp_path / "memory.sqlite3"
    monkeypatch.setenv("UAGENT_MEMORY_BACKEND", "sqlite")
    monkeypatch.setenv("UAGENT_MEMORY_DB", str(db_path))
    monkeypatch.setenv("UAGENT_MEMORY_PROJECTION", "1")

    store = MemoryStore(db_path)
    alice = ScopedMemoryStore(store, _access("alice"))
    policy = ProjectAccessPolicy(store, admin_principals=frozenset({"root"}))
    policy.set_membership("root", "demo", "alice", "editor")
    record = alice.append("walnut harvest checklist for autumn")
    RoomAccessPolicy(store).create_private_room(
        "alice", "private-alice", project_id="demo", session_id="session-alice"
    )
    store.db.execute(
        "UPDATE memories SET last_used_at = 1000.0 WHERE memory_id = ?",
        (record["memory_id"],),
    )
    store.db.commit()
    store.close()

    turn = TurnContext(
        principal_id="alice",
        room_id="private-alice",
        project_id="demo",
        session_id="session-alice",
        entry_point="web",
        authenticated=True,
        authn_kind="oidc",
        private_session=True,
    )
    core = SimpleNamespace()
    messages = [{"role": "user", "content": "show the walnut harvest checklist"}]
    with bind_turn_context(turn):
        snapshot = prepare_memory_projection(messages, core)
    assert snapshot is not None
    assert "walnut harvest checklist" in snapshot.evidence_content

    store = MemoryStore(db_path)
    try:
        after = store.get(str(record["memory_id"]))
    finally:
        store.close()
    assert after is not None and float(after["last_used_at"]) > 1000.0


def test_cli_mem_pin_unpin_and_list(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    from uagent.tools import long_memory
    from uagent.util_tools import handle_command

    _use_sqlite(monkeypatch, repo_tmp_path)
    saved = long_memory.save_long_memory("quokka feeding schedule", source="tool")
    assert saved["saved"] is True
    core = SimpleNamespace()

    assert handle_command(":mem-pin 0", [], None, "", core=core) is True
    out = capsys.readouterr().out
    assert "Pinned long-term memory entry [0]." in out
    records = long_memory.load_long_memory_records()
    assert records[0].get("pinned") == 1

    assert handle_command(":mem-list", [], None, "", core=core) is True
    out = capsys.readouterr().out
    assert "pinned" in out
    assert "last used:" in out

    assert handle_command(":mem-unpin 0", [], None, "", core=core) is True
    out = capsys.readouterr().out
    assert "Unpinned long-term memory entry [0]." in out
    records = long_memory.load_long_memory_records()
    assert not records[0].get("pinned")

    assert handle_command(":mem-pin 9", [], None, "", core=core) is True
    out = capsys.readouterr().out
    assert "[mem-pin] Failed to pin index=9." in out


def test_cli_mem_list_flags_records_that_look_like_secrets(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    from uagent.runtime.memory_store import MemoryStore
    from uagent.tools import long_memory
    from uagent.util_tools import handle_command

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    saved = long_memory.save_long_memory("quokka feeding schedule", source="tool")
    assert saved["saved"] is True
    # A record written before the unified secret screen, straight
    # into the store: the checked save refuses this text today, but
    # the old narrower check let it through. It is not removed
    # automatically; :mem-list flags it so the user can spot it.
    store = MemoryStore(db_path)
    try:
        store.append("postgres://bob:pa55word@db/x", source="tool")
    finally:
        store.close()

    assert handle_command(":mem-list", [], None, "", core=SimpleNamespace()) is True
    out = capsys.readouterr().out
    flagged = [line for line in out.splitlines() if "may contain a secret" in line]
    assert len(flagged) == 1
    assert "postgres://bob:pa55word@db/x" in flagged[0]
    plain = [line for line in out.splitlines() if "quokka feeding schedule" in line]
    assert len(plain) == 1
    assert "may contain a secret" not in plain[0]


def _restriction_generation(store) -> int:
    row = store.db.execute(
        "SELECT value FROM memory_metadata WHERE key = 'restriction_generation'"
    ).fetchone()
    return int(row["value"])


def test_touch_and_pin_do_not_advance_restriction_generation(
    tmp_path: Path,
) -> None:
    from uagent.runtime.memory_store import MemoryStore

    db_path = tmp_path / "memory.sqlite3"
    store = MemoryStore(db_path)
    try:
        record = store.append("bookkeeping target")
        memory_id = str(record["memory_id"])
        before = _restriction_generation(store)
        # Bookkeeping writes must not look like a restriction change:
        # they run on every projection, for every principal sharing
        # the database.
        assert store.touch_last_used([memory_id], at=2000.0) == 1
        assert _restriction_generation(store) == before
        assert store.set_pinned(memory_id, True) is True
        assert _restriction_generation(store) == before
        # A content change still advances the generation.
        store.db.execute(
            "UPDATE memories SET note = 'edited' WHERE memory_id = ?",
            (memory_id,),
        )
        store.db.commit()
        assert _restriction_generation(store) > before
    finally:
        store.close()

    # A database created before the trigger was restricted carries the
    # old unrestricted trigger; reopening must replace it, because
    # CREATE TRIGGER IF NOT EXISTS alone would keep the old one.
    conn = sqlite3.connect(db_path)
    conn.execute("DROP TRIGGER IF EXISTS memories_restriction_UPDATE")
    conn.execute(
        "CREATE TRIGGER memories_restriction_UPDATE AFTER UPDATE ON memories "
        "BEGIN UPDATE memory_metadata SET value = "
        "CAST(CAST(value AS INTEGER) + 1 AS TEXT) "
        "WHERE key = 'restriction_generation'; END"
    )
    conn.commit()
    conn.close()

    store = MemoryStore(db_path)
    try:
        trigger_sql = str(
            store.db.execute(
                "SELECT sql FROM sqlite_master "
                "WHERE type = 'trigger' AND name = 'memories_restriction_UPDATE'"
            ).fetchone()["sql"]
        )
        assert "UPDATE OF" in trigger_sql
        before = _restriction_generation(store)
        assert store.touch_last_used([memory_id], at=3000.0) == 1
        assert _restriction_generation(store) == before
    finally:
        store.close()


def test_other_projection_does_not_invalidate_snapshot(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_projection import (
        apply_memory_projection,
        memory_projection_access_is_current,
        prepare_memory_projection,
    )
    from uagent.tools import long_memory

    _use_sqlite(monkeypatch, repo_tmp_path)
    monkeypatch.setenv("UAGENT_MEMORY_PROJECT", "proj-a")
    monkeypatch.setenv("UAGENT_MEMORY_PROJECTION", "1")

    assert (
        long_memory.save_long_memory("quokka feeding schedule is daily", source="tool")[
            "saved"
        ]
        is True
    )
    assert (
        long_memory.save_long_memory("zephyr balloon color is crimson", source="tool")[
            "saved"
        ]
        is True
    )

    core = type("Core", (), {})()
    core.workdir = str(repo_tmp_path)
    core.memory_owner = ""
    first_messages = [
        {"role": "user", "content": "tell me the quokka feeding schedule"}
    ]
    first = prepare_memory_projection(first_messages, core)
    assert first is not None
    assert "quokka feeding schedule" in first.evidence_content

    # Another turn (possibly another principal on the same database)
    # projecting an unrelated record records its use the same way.
    second = prepare_memory_projection(
        [{"role": "user", "content": "what color is the zephyr balloon"}], core
    )
    assert second is not None
    assert "zephyr balloon" in second.evidence_content

    # The second projection's bookkeeping must not invalidate the
    # first snapshot.
    assert memory_projection_access_is_current(first, core) is True
    projected = apply_memory_projection(first_messages, first, core)
    assert any(
        "quokka feeding schedule is daily" in str(m.get("content")) for m in projected
    )


def test_revocation_during_projection_touch_is_detected(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import uagent.runtime.memory_projection as projection
    from uagent.runtime.memory_store import open_memory_store
    from uagent.tools import long_memory

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    monkeypatch.setenv("UAGENT_MEMORY_PROJECT", "proj-a")
    monkeypatch.setenv("UAGENT_MEMORY_PROJECTION", "1")

    used = long_memory.save_long_memory(
        "quokka feeding schedule is daily", source="tool"
    )
    assert used["saved"] is True

    original_touch = projection._touch_last_used

    def tombstone_then_touch(memory_ids) -> None:
        # A revocation landing after the records were loaded but
        # before the use is recorded: the snapshot must not adopt the
        # post-revocation generation and call itself current.
        store = open_memory_store(db_path)
        try:
            store.tombstone_by_id(str(used["memory_id"]))
        finally:
            store.close()
        original_touch(memory_ids)

    monkeypatch.setattr(projection, "_touch_last_used", tombstone_then_touch)

    core = type("Core", (), {})()
    core.workdir = str(repo_tmp_path)
    core.memory_owner = ""
    messages = [{"role": "user", "content": "tell me the quokka feeding schedule"}]
    snapshot = projection.prepare_memory_projection(messages, core)
    assert snapshot is not None
    assert "quokka feeding schedule" in snapshot.evidence_content
    assert projection.memory_projection_access_is_current(snapshot, core) is False
    projected = projection.apply_memory_projection(messages, snapshot, core)
    assert not any(
        "quokka feeding schedule is daily" in str(m.get("content")) for m in projected
    )


def test_scoped_marker_resave_pins_existing_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.identity_context import TurnContext, bind_turn_context
    from uagent.runtime.memory_access import ScopedMemoryStore
    from uagent.runtime.memory_marker import save_memory_marker
    from uagent.runtime.memory_store import MemoryStore
    from uagent.runtime.project_access import ProjectAccessPolicy
    from uagent.runtime.room_access import RoomAccessPolicy

    db_path = tmp_path / "memory.sqlite3"
    monkeypatch.setenv("UAGENT_MEMORY_BACKEND", "sqlite")
    monkeypatch.setenv("UAGENT_MEMORY_DB", str(db_path))

    store = MemoryStore(db_path)
    alice = ScopedMemoryStore(store, _access("alice"))
    policy = ProjectAccessPolicy(store, admin_principals=frozenset({"root"}))
    policy.set_membership("root", "demo", "alice", "editor")
    # Saved without the marker (e.g. by a tool), so it starts unpinned.
    record = alice.append("walnut harvest checklist for autumn")
    assert record["pinned"] == 0
    RoomAccessPolicy(store).create_private_room(
        "alice", "private-alice", project_id="demo", session_id="session-alice"
    )
    store.close()

    turn = TurnContext(
        principal_id="alice",
        room_id="private-alice",
        project_id="demo",
        session_id="session-alice",
        entry_point="web",
        authenticated=True,
        authn_kind="oidc",
        private_session=True,
    )
    with bind_turn_context(turn):
        result = save_memory_marker("remember: walnut harvest checklist for autumn")
    assert result is not None
    assert result["saved"] is False
    assert result["reason"] == "duplicate"
    assert result["memory_id"] == str(record["memory_id"])

    store = MemoryStore(db_path)
    try:
        after = store.get(str(record["memory_id"]))
    finally:
        store.close()
    assert after is not None and after["pinned"] == 1


def test_migration_pins_preexisting_marker_records(tmp_path: Path) -> None:
    from uagent.runtime.memory_store import MemoryStore

    db_path = tmp_path / "old.sqlite3"
    conn = sqlite3.connect(db_path)
    conn.execute(_OLD_MEMORIES_DDL)
    conn.execute(
        "INSERT INTO memories(memory_id, created_at, updated_at, note, source) "
        "VALUES ('legacy-marker', 100.0, 200.0, 'saved by marker', 'marker')"
    )
    conn.execute(
        "INSERT INTO memories(memory_id, created_at, updated_at, note, source) "
        "VALUES ('legacy-tool', 100.0, 200.0, 'saved by tool', 'tool')"
    )
    conn.execute(
        "INSERT INTO memories(memory_id, created_at, updated_at, note, source) "
        "VALUES ('legacy-scoped-like', 100.0, 200.0, 'no source kept', NULL)"
    )
    conn.commit()
    conn.close()

    store = MemoryStore(db_path)
    try:
        marker = store.get("legacy-marker")
        tool = store.get("legacy-tool")
        no_source = store.get("legacy-scoped-like")
        assert marker is not None and marker["pinned"] == 1
        assert tool is not None and tool["pinned"] == 0
        # Scoped records store no source, so a pre-existing scoped
        # marker save cannot be told apart and stays unpinned.
        assert no_source is not None and no_source["pinned"] == 0
        # The migration pin is one-time: unpinning afterwards sticks.
        assert store.set_pinned("legacy-marker", False) is True
    finally:
        store.close()

    store = MemoryStore(db_path)
    try:
        marker = store.get("legacy-marker")
        assert marker is not None and marker["pinned"] == 0
    finally:
        store.close()


def test_update_and_restore_advance_last_used(tmp_path: Path) -> None:
    from uagent.runtime.memory_store import MemoryStore

    store = MemoryStore(tmp_path / "memory.sqlite3")
    try:
        record = store.append("editable note")
        memory_id = str(record["memory_id"])
        assert store.touch_last_used([memory_id], at=1000.0) == 1
        updated = store.update_by_id(memory_id, "edited note")
        assert updated is not None
        assert float(updated["last_used_at"]) > 1000.0
        assert updated["last_used_at"] == updated["updated_at"]

        assert store.touch_last_used([memory_id], at=1000.0) == 1
        assert store.tombstone_by_id(memory_id) is True
        # A tombstone is a deletion, not a use: it must not advance.
        tombstoned = store.get(memory_id)
        assert tombstoned is not None
        assert float(tombstoned["last_used_at"]) == 1000.0
        assert store.restore_by_id(memory_id) is True
        restored = store.get(memory_id)
        assert restored is not None
        assert float(restored["last_used_at"]) > 1000.0
        assert restored["last_used_at"] == restored["updated_at"]
    finally:
        store.close()


def test_scoped_pin_rejects_other_project_audience_record(
    tmp_path: Path,
) -> None:
    from uagent.runtime.memory_access import (
        MemoryAccessContext,
        MemoryAccessError,
        ScopedMemoryStore,
    )
    from uagent.runtime.memory_store import MemoryStore

    store = MemoryStore(tmp_path / "memory.sqlite3")
    try:
        author = ScopedMemoryStore(store, _access("alice", audiences=(("global", ""),)))
        record = author.append_audience("global", "", "global team rule")
        memory_id = str(record["memory_id"])

        # The same principal in another project (with the global
        # audience authorized there too) cannot even read the record,
        # so pinning it from there must fail as well and change nothing.
        other_project = ScopedMemoryStore(
            store,
            MemoryAccessContext(
                principal_id="alice",
                project_id="other",
                authenticated=True,
                private_session=True,
                readable_audiences=(("global", ""),),
            ),
        )
        assert other_project.get(memory_id) is None
        with pytest.raises(MemoryAccessError):
            other_project.set_pinned(memory_id, True, expected_revision=1)
        after = store.get(memory_id)
        assert after is not None and after["pinned"] == 0

        # The owning project can pin it.
        pinned = author.set_pinned(memory_id, True, expected_revision=1)
        assert pinned["pinned"] == 1
    finally:
        store.close()


def test_scoped_update_and_update_audience_advance_last_used(
    tmp_path: Path,
) -> None:
    from uagent.runtime.memory_access import ScopedMemoryStore
    from uagent.runtime.memory_store import MemoryStore

    store = MemoryStore(tmp_path / "memory.sqlite3")
    try:
        author = ScopedMemoryStore(
            store, _access("alice", audiences=(("project", "demo"),))
        )
        own = author.append("alice own note")
        own_id = str(own["memory_id"])
        store.db.execute(
            "UPDATE memories SET last_used_at = 1000.0 WHERE memory_id = ?",
            (own_id,),
        )
        store.db.commit()
        updated = author.update(own_id, "alice own note v2", expected_revision=1)
        assert float(updated["last_used_at"]) > 1000.0

        shared = author.append_audience("project", "demo", "shared team note")
        shared_id = str(shared["memory_id"])
        store.db.execute(
            "UPDATE memories SET last_used_at = 1000.0 WHERE memory_id = ?",
            (shared_id,),
        )
        store.db.commit()
        updated_shared = author.update_audience(
            shared_id, "shared team note v2", expected_revision=1
        )
        assert float(updated_shared["last_used_at"]) > 1000.0
    finally:
        store.close()


@pytest.mark.parametrize("backend", ["sqlite", "jsonl"])
def test_public_update_and_restore_advance_last_used(
    backend: str, repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from uagent.tools import long_memory

    if backend == "sqlite":
        db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    else:
        _use_jsonl(monkeypatch, repo_tmp_path)

    saved = long_memory.save_long_memory("住所は大阪", source="tool")
    assert saved["saved"] is True
    memory_id = saved["memory_id"]

    def set_last_used(value: float) -> None:
        if backend == "sqlite":
            from uagent.runtime.memory_store import open_memory_store

            store = open_memory_store(db_path)
            try:
                store.db.execute(
                    "UPDATE memories SET last_used_at = ? WHERE memory_id = ?",
                    (value, memory_id),
                )
                store.db.commit()
            finally:
                store.close()
        else:
            path = repo_tmp_path / "mem.jsonl"
            rows = [
                json.loads(line)
                for line in path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            for row in rows:
                if str(row.get("memory_id") or "") == memory_id:
                    row["last_used_at"] = value
            path.write_text(
                "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
                encoding="utf-8",
            )

    def current_last_used() -> float:
        records = {
            str(r.get("memory_id") or ""): r
            for r in long_memory.load_long_memory_records()
        }
        return float(records[memory_id]["last_used_at"])

    set_last_used(1000.0)
    result = long_memory.update_long_memory_by_id(memory_id, "住所は京都")
    assert result["saved"] is True
    assert current_last_used() > 1000.0

    assert long_memory.delete_long_memory_by_id(memory_id) is True
    set_last_used(1000.0)
    assert long_memory.restore_long_memory_by_id(memory_id) is True
    assert current_last_used() > 1000.0


@pytest.mark.parametrize("backend", ["sqlite", "jsonl"])
def test_supersede_carries_pin_to_replacement(
    backend: str, repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.tools import long_memory

    if backend == "sqlite":
        _use_sqlite(monkeypatch, repo_tmp_path)
    else:
        _use_jsonl(monkeypatch, repo_tmp_path)

    marked = long_memory.save_long_memory("住所は大阪", source="marker")
    assert marked["saved"] is True
    replaced = long_memory.save_long_memory(
        "住所は京都", source="tool", supersedes_id=marked["memory_id"]
    )
    assert replaced["saved"] is True
    assert replaced["superseded_id"] == marked["memory_id"]
    records = {
        str(r.get("memory_id") or ""): r for r in long_memory.load_long_memory_records()
    }
    # The pin was the user's explicit mark on the fact; the routine
    # replacement must not silently make it expirable.
    assert records[replaced["memory_id"]].get("pinned") == 1

    # An unpinned record's replacement stays unpinned.
    plain = long_memory.save_long_memory("趣味は将棋", source="tool")
    assert plain["saved"] is True
    plain_replaced = long_memory.save_long_memory(
        "趣味は囲碁", source="tool", supersedes_id=plain["memory_id"]
    )
    assert plain_replaced["saved"] is True
    records = {
        str(r.get("memory_id") or ""): r for r in long_memory.load_long_memory_records()
    }
    assert not records[plain_replaced["memory_id"]].get("pinned")

    # The duplicate-save path is a replacement too: the already-saved
    # record that retires a pinned record inherits its pin.
    existing = long_memory.save_long_memory("勤務先は東京", source="tool")
    assert existing["saved"] is True
    pinned_old = long_memory.save_long_memory("勤務先は旧社名", source="marker")
    assert pinned_old["saved"] is True
    duplicate = long_memory.save_long_memory(
        "勤務先は東京", source="tool", supersedes_id=pinned_old["memory_id"]
    )
    assert duplicate["saved"] is False
    assert duplicate["reason"] == "duplicate"
    assert duplicate["superseded_id"] == pinned_old["memory_id"]
    records = {
        str(r.get("memory_id") or ""): r for r in long_memory.load_long_memory_records()
    }
    assert records[existing["memory_id"]].get("pinned") == 1


@pytest.mark.parametrize("backend", ["sqlite", "jsonl"])
def test_replay_resave_does_not_resurrect_removed_pin(
    backend: str, repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.tools import long_memory

    if backend == "sqlite":
        _use_sqlite(monkeypatch, repo_tmp_path)
    else:
        _use_jsonl(monkeypatch, repo_tmp_path)

    saved = long_memory.save_long_memory(
        "住所は大阪", source="marker", source_id="marker:abc"
    )
    assert saved["saved"] is True
    assert long_memory.set_long_memory_pinned(0, False) is True

    def pinned_now() -> int:
        records = long_memory.load_long_memory_records()
        return int(records[0].get("pinned") or 0)

    assert pinned_now() == 0
    # A history re-scan replays the same marker mechanically; it is not
    # fresh intent and must not bring the removed pin back, through
    # either the source_id duplicate path or the note-key one.
    replayed = long_memory.save_long_memory(
        "住所は大阪", source="marker", source_id="marker:abc", replay=True
    )
    assert replayed["reason"] == "duplicate"
    assert pinned_now() == 0
    replayed = long_memory.save_long_memory("住所は大阪", source="marker", replay=True)
    assert replayed["reason"] == "duplicate"
    assert pinned_now() == 0
    # A fresh explicit marker save does re-pin.
    fresh = long_memory.save_long_memory(
        "住所は大阪", source="marker", source_id="marker:abc"
    )
    assert fresh["reason"] == "duplicate"
    assert pinned_now() == 1


def test_supersede_pin_carry_failure_keeps_result_and_propagation(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_store import MemoryStore
    from uagent.tools import long_memory

    _use_sqlite(monkeypatch, repo_tmp_path)

    marked = long_memory.save_long_memory("住所は大阪", source="marker")
    assert marked["saved"] is True

    propagations: list[int] = []
    monkeypatch.setattr(
        long_memory,
        "_propagate_memory_forget",
        lambda core=None: propagations.append(1),
    )

    def failing_set_pinned(self, memory_id, pinned):  # noqa: ANN001, ANN202
        raise RuntimeError("database is locked")

    monkeypatch.setattr(MemoryStore, "set_pinned", failing_set_pinned)

    # New-save path: the pin is part of the insert, so a set_pinned
    # failure cannot lose it, and the supersede result and the forget
    # propagation still happen.
    replaced = long_memory.save_long_memory(
        "住所は京都", source="tool", supersedes_id=marked["memory_id"]
    )
    assert replaced["saved"] is True
    assert replaced["superseded_id"] == marked["memory_id"]
    assert len(propagations) == 1
    records = {
        str(r.get("memory_id") or ""): r for r in long_memory.load_long_memory_records()
    }
    assert records[replaced["memory_id"]].get("pinned") == 1

    # Duplicate-save path: the pin carry is best effort in its own
    # try; its failure leaves the supersede result and propagation
    # intact (the replacement simply stays unpinned).
    existing = long_memory.save_long_memory("勤務先は東京", source="tool")
    assert existing["saved"] is True
    pinned_old = long_memory.save_long_memory("勤務先は旧社名", source="marker")
    assert pinned_old["saved"] is True
    propagations.clear()
    duplicate = long_memory.save_long_memory(
        "勤務先は東京", source="tool", supersedes_id=pinned_old["memory_id"]
    )
    assert duplicate["reason"] == "duplicate"
    assert duplicate["superseded_id"] == pinned_old["memory_id"]
    assert len(propagations) == 1
    records = {
        str(r.get("memory_id") or ""): r for r in long_memory.load_long_memory_records()
    }
    assert not records[existing["memory_id"]].get("pinned")


def test_shared_record_hides_owner_bookkeeping(tmp_path: Path) -> None:
    from uagent.runtime.memory_access import ScopedMemoryStore
    from uagent.runtime.memory_store import MemoryStore

    store = MemoryStore(tmp_path / "memory.sqlite3")
    try:
        author = ScopedMemoryStore(store, _access("alice"))
        member = ScopedMemoryStore(store, _access("bob"))
        record = author.append("alice pinned note", pinned=True)
        memory_id = str(record["memory_id"])
        author.share(memory_id, "bob", expected_revision=1)

        shared = member.get(memory_id)
        assert shared is not None
        assert shared["shared_reference"] is True
        # When the owner last used the record and whether they pinned
        # it are the owner's own bookkeeping, not the receiver's.
        assert "last_used_at" not in shared
        assert "pinned" not in shared

        own = author.get(memory_id)
        assert own is not None
        assert own["pinned"] == 1
        assert own["last_used_at"] is not None
    finally:
        store.close()
