"""Expiry of unused long-term memory records (Refs #1007).

Stage 2 of the forgetting design: unpinned records that go unused
for 90 days are marked ``expired`` by a pass riding along with
background consolidation. Expiry is not a tombstone — the fact can
be saved again and the record restored — and pinned records never
expire.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

_DAY = 86400.0


def _use_sqlite(monkeypatch: pytest.MonkeyPatch, tmp: Path) -> Path:
    db_path = tmp / "memory.sqlite3"
    monkeypatch.setenv("UAGENT_MEMORY_BACKEND", "sqlite")
    monkeypatch.setenv("UAGENT_MEMORY_DB", str(db_path))
    # The consolidation state file (pending notices) lives next to
    # the JSONL memory file path; keep it inside the tmp dir too.
    monkeypatch.setenv("UAGENT_MEMORY_FILE", str(tmp / "mem.jsonl"))
    return db_path


def _access(principal_id: str, *, private_session: bool = True, audiences: tuple = ()):
    from uagent.runtime.memory_access import MemoryAccessContext

    return MemoryAccessContext(
        principal_id=principal_id,
        project_id="demo",
        authenticated=True,
        private_session=private_session,
        readable_audiences=audiences,
    )


def _age(store, memory_id: str, *, days: float) -> None:
    store.touch_last_used([memory_id], at=time.time() - days * _DAY)


def test_record_expires_after_90_unused_days(tmp_path: Path) -> None:
    from uagent.runtime.memory_store import MemoryStore

    store = MemoryStore(tmp_path / "memory.sqlite3")
    try:
        record = store.append("a stale note")
        memory_id = str(record["memory_id"])
        _age(store, memory_id, days=91)
        expired = store.expire_unused()
        assert [str(r["memory_id"]) for r in expired] == [memory_id]
        assert store.get(memory_id)["status"] == "expired"
        # Expired records leave the active reads.
        assert store.records() == []
        # A second pass has nothing left to expire.
        assert store.expire_unused() == []
    finally:
        store.close()


def test_recently_used_record_does_not_expire(tmp_path: Path) -> None:
    from uagent.runtime.memory_store import MemoryStore

    store = MemoryStore(tmp_path / "memory.sqlite3")
    try:
        fresh = store.append("a fresh note")
        borderline = store.append("an almost stale note")
        _age(store, str(borderline["memory_id"]), days=89)
        assert store.expire_unused() == []
        assert store.get(str(fresh["memory_id"]))["status"] == "active"
        assert store.get(str(borderline["memory_id"]))["status"] == "active"
    finally:
        store.close()


def test_pinned_record_never_expires(tmp_path: Path) -> None:
    from uagent.runtime.memory_store import MemoryStore

    store = MemoryStore(tmp_path / "memory.sqlite3")
    try:
        record = store.append("an important note", pinned=True)
        memory_id = str(record["memory_id"])
        _age(store, memory_id, days=365)
        assert store.expire_unused() == []
        assert store.get(memory_id)["status"] == "active"
    finally:
        store.close()


def test_marker_save_does_not_expire_but_tool_save_does(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_expiry import run_expiry_pass
    from uagent.runtime.memory_store import MemoryStore
    from uagent.tools import long_memory

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    marked = long_memory.save_long_memory("住所は大阪", source="marker")
    plain = long_memory.save_long_memory("趣味は将棋", source="tool")
    assert marked["saved"] is True and plain["saved"] is True

    store = MemoryStore(db_path)
    try:
        _age(store, str(marked["memory_id"]), days=120)
        _age(store, str(plain["memory_id"]), days=120)
    finally:
        store.close()

    expired = run_expiry_pass()
    assert [str(r["memory_id"]) for r in expired] == [str(plain["memory_id"])]
    records = {
        str(r.get("memory_id") or ""): r for r in long_memory.load_long_memory_records()
    }
    assert str(marked["memory_id"]) in records
    assert str(plain["memory_id"]) not in records


def test_expiry_is_blocked_for_jsonl_backend(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_expiry import run_expiry_pass

    monkeypatch.setenv("UAGENT_MEMORY_BACKEND", "jsonl")
    monkeypatch.setenv("UAGENT_MEMORY_FILE", str(repo_tmp_path / "mem.jsonl"))
    # JSONL never advances last-used on projection, so the pass must
    # not run there at all.
    assert run_expiry_pass() == []


def test_expiry_opt_out_switch(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_expiry import expiry_enabled, run_expiry_pass
    from uagent.runtime.memory_store import MemoryStore
    from uagent.tools import long_memory

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    saved = long_memory.save_long_memory("古いメモ", source="tool")
    assert saved["saved"] is True
    store = MemoryStore(db_path)
    try:
        _age(store, str(saved["memory_id"]), days=120)
    finally:
        store.close()

    monkeypatch.setenv("UAGENT_MEMORY_EXPIRY", "0")
    assert expiry_enabled() is False
    assert run_expiry_pass() == []
    store = MemoryStore(db_path)
    try:
        assert store.get(str(saved["memory_id"]))["status"] == "active"
    finally:
        store.close()

    monkeypatch.setenv("UAGENT_MEMORY_EXPIRY", "1")
    monkeypatch.setenv("UAGENT_MEMORY", "0")
    assert expiry_enabled() is False
    monkeypatch.delenv("UAGENT_MEMORY")
    assert expiry_enabled() is True
    assert len(run_expiry_pass()) == 1


def test_expiry_notice_is_queued_and_printed(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    from uagent.runtime import memory_consolidation, memory_notices
    from uagent.runtime.memory_expiry import run_expiry_pass
    from uagent.runtime.memory_store import MemoryStore
    from uagent.tools import long_memory

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    saved = long_memory.save_long_memory("期限切れになるメモ", source="tool")
    assert saved["saved"] is True
    store = MemoryStore(db_path)
    try:
        _age(store, str(saved["memory_id"]), days=100)
    finally:
        store.close()

    assert len(run_expiry_pass()) == 1
    # The notice waits in the consolidation state file and drains
    # exactly once, one line per expired record.
    assert memory_consolidation.pop_pending_expiry_texts() == ["期限切れになるメモ"]
    assert memory_consolidation.pop_pending_expiry_texts() == []

    saved2 = long_memory.save_long_memory("もう一つの古いメモ", source="tool")
    assert saved2["saved"] is True
    store = MemoryStore(db_path)
    try:
        _age(store, str(saved2["memory_id"]), days=100)
    finally:
        store.close()
    assert len(run_expiry_pass()) == 1
    memory_notices.print_memory_notices()
    out = capsys.readouterr().out
    assert "[memory] expired: もう一つの古いメモ" in out


def test_expired_record_can_be_restored_and_listed(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_expiry import run_expiry_pass
    from uagent.runtime.memory_store import MemoryStore
    from uagent.tools import long_memory

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    saved = long_memory.save_long_memory("戻せるメモ", source="tool")
    memory_id = str(saved["memory_id"])
    store = MemoryStore(db_path)
    try:
        _age(store, memory_id, days=100)
    finally:
        store.close()
    assert len(run_expiry_pass()) == 1

    # The restore listing shows the expired record with its status.
    listing = {
        str(r.get("memory_id") or ""): r
        for r in long_memory.list_deleted_long_memory_records()
    }
    assert listing[memory_id]["status"] == "expired"

    assert long_memory.restore_long_memory_by_id(memory_id) is True
    records = {
        str(r.get("memory_id") or ""): r for r in long_memory.load_long_memory_records()
    }
    assert memory_id in records
    # Restoring restarts the 90 days: the record is fresh again.
    assert run_expiry_pass() == []


def test_expired_fact_can_be_saved_again(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_consolidation import (
        consolidation_source_id,
        save_consolidation_notes,
    )
    from uagent.runtime.memory_expiry import run_expiry_pass
    from uagent.runtime.memory_store import MemoryStore
    from uagent.tools import long_memory

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    note = "勤務先は大阪の物流会社"
    assert save_consolidation_notes([note]) == 1
    records = long_memory.load_long_memory_records()
    memory_id = str(records[0]["memory_id"])
    store = MemoryStore(db_path)
    try:
        _age(store, memory_id, days=100)
    finally:
        store.close()
    assert len(run_expiry_pass()) == 1
    assert long_memory.load_long_memory_records() == []

    # The same fact extracted again (same content-derived source_id)
    # is not refused as a tombstone: the record comes back.
    assert save_consolidation_notes([note]) == 1
    records = long_memory.load_long_memory_records()
    assert [str(r["memory_id"]) for r in records] == [memory_id]
    assert records[0]["status"] == "active"

    # A plain re-save of the same text also works once it expires
    # again: no tombstone blocks it.
    store = MemoryStore(db_path)
    try:
        _age(store, memory_id, days=100)
    finally:
        store.close()
    assert len(run_expiry_pass()) == 1
    result = long_memory.save_long_memory(note, source="tool")
    assert result["saved"] is True
    assert long_memory.load_long_memory_records()

    # Sanity: the source_id derivation used above is the checked one.
    assert consolidation_source_id(note).startswith("consolidation:")


def test_deleted_fact_still_blocks_background_resave(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_consolidation import save_consolidation_notes
    from uagent.tools import long_memory

    _use_sqlite(monkeypatch, repo_tmp_path)
    note = "忘れてほしいメモ"
    assert save_consolidation_notes([note]) == 1
    records = long_memory.load_long_memory_records()
    memory_id = str(records[0]["memory_id"])
    assert long_memory.delete_long_memory_by_id(memory_id) is True
    # A tombstone (unlike an expiry) keeps blocking re-learning.
    assert save_consolidation_notes([note]) == 0
    assert long_memory.load_long_memory_records() == []


def test_forget_boundary_excludes_expired_but_keeps_deleted(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_expiry import run_expiry_pass
    from uagent.runtime.memory_store import MemoryStore
    from uagent.tools import long_memory

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    stale = long_memory.save_long_memory("古くなった事実", source="tool")
    gone = long_memory.save_long_memory("消した事実", source="tool")
    assert stale["saved"] is True and gone["saved"] is True
    assert long_memory.delete_long_memory_by_id(str(gone["memory_id"])) is True
    store = MemoryStore(db_path)
    try:
        _age(store, str(stale["memory_id"]), days=100)
    finally:
        store.close()
    assert len(run_expiry_pass()) == 1

    # Past-session screening hides excerpts restating a forgotten
    # note, but an expired note is not forgotten: its key must not
    # enter the boundary set.
    keys = long_memory.forgotten_note_keys_strict()
    assert long_memory.note_key_for("消した事実") in keys
    assert long_memory.note_key_for("古くなった事実") not in keys


def test_scoped_records_expire_and_restore(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_access import (
        MemoryAccessError,
        ScopedMemoryStore,
    )
    from uagent.runtime.memory_expiry import run_expiry_pass
    from uagent.runtime.memory_store import MemoryStore

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    store = MemoryStore(db_path)
    try:
        alice = ScopedMemoryStore(
            store, _access("alice", audiences=(("project", "demo"),))
        )
        personal = alice.append("alice private stale note")
        shared = alice.append_audience("project", "demo", "shared stale rule")
        pinned = alice.append("alice pinned note", pinned=True)
        for record in (personal, shared, pinned):
            _age(store, str(record["memory_id"]), days=100)
    finally:
        store.close()

    expired = run_expiry_pass()
    expired_ids = {str(r["memory_id"]) for r in expired}
    assert expired_ids == {
        str(personal["memory_id"]),
        str(shared["memory_id"]),
    }

    store = MemoryStore(db_path)
    try:
        alice = ScopedMemoryStore(
            store, _access("alice", audiences=(("project", "demo"),))
        )
        # Expired scoped records leave the scoped reads; only the
        # pinned record is still there.
        assert [str(r["memory_id"]) for r in alice.records()] == [
            str(pinned["memory_id"])
        ]
        assert store.get(str(pinned["memory_id"]))["status"] == "active"

        # Only the author may restore a scoped record.
        bob = ScopedMemoryStore(store, _access("bob", audiences=(("project", "demo"),)))
        current = store.get(str(shared["memory_id"]))
        with pytest.raises(MemoryAccessError):
            bob.restore(
                str(shared["memory_id"]),
                expected_revision=int(current["revision"]),
            )
        restored = alice.restore(
            str(shared["memory_id"]),
            expected_revision=int(current["revision"]),
        )
        assert restored["status"] == "active"
        # The restore advanced the last-used timestamp.
        assert float(restored["last_used_at"]) > time.time() - 60
        assert {str(r["memory_id"]) for r in alice.records()} == {
            str(shared["memory_id"]),
            str(pinned["memory_id"]),
        }
    finally:
        store.close()


def test_consolidation_worker_runs_expiry_without_a_client(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.providers import util_providers
    from uagent.runtime import memory_consolidation
    from uagent.runtime.memory_store import MemoryStore
    from uagent.tools import long_memory

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    saved = long_memory.save_long_memory("統合処理で期限切れになるメモ", source="tool")
    assert saved["saved"] is True
    store = MemoryStore(db_path)
    try:
        _age(store, str(saved["memory_id"]), days=100)
    finally:
        store.close()

    # No provider client: the extraction pass cannot run, but expiry
    # rides along before the client is even built.
    monkeypatch.setattr(
        util_providers, "make_client", lambda core: ("provider", None, "model")
    )
    messages = [{"role": "user", "content": "hello"}]
    assert memory_consolidation._consolidation_worker(messages, core=None) is False
    store = MemoryStore(db_path)
    try:
        assert store.get(str(saved["memory_id"]))["status"] == "expired"
    finally:
        store.close()


def test_expired_record_not_revived_over_a_later_tombstone(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_consolidation import save_consolidation_notes
    from uagent.runtime.memory_expiry import run_expiry_pass
    from uagent.runtime.memory_store import MemoryStore
    from uagent.tools import long_memory

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    note = "一度期限切れになり消された事実"
    assert save_consolidation_notes([note]) == 1
    records = long_memory.load_long_memory_records()
    original_id = str(records[0]["memory_id"])
    store = MemoryStore(db_path)
    try:
        _age(store, original_id, days=100)
    finally:
        store.close()
    assert len(run_expiry_pass()) == 1

    # The same fact saved again through the tool is a new record, and
    # the user then explicitly deletes that record: the deletion is a
    # tombstone for the fact, not just for that one row.
    result = long_memory.save_long_memory(note, source="tool")
    assert result["saved"] is True
    newer_id = str(result["memory_id"])
    assert newer_id != original_id
    assert long_memory.delete_long_memory_by_id(newer_id) is True

    # A later background pass must not resurrect the fact by reviving
    # the expired original through its source_id match.
    assert save_consolidation_notes([note]) == 0
    assert long_memory.load_long_memory_records() == []
    store = MemoryStore(db_path)
    try:
        assert store.get(original_id)["status"] == "expired"
    finally:
        store.close()


class _InterleavingDB:
    """Connection wrapper running an action just before the expiry UPDATE.

    Simulates another connection changing a record after
    ``expire_unused`` selected it but before its UPDATE lands.
    """

    def __init__(self, real, action) -> None:
        object.__setattr__(self, "_real", real)
        object.__setattr__(self, "_action", action)
        object.__setattr__(self, "_done", False)

    def execute(self, sql, parameters=()):
        if not self._done and isinstance(sql, str) and "SET status = 'expired'" in sql:
            object.__setattr__(self, "_done", True)
            self._action()
        return self._real.execute(sql, parameters)

    def __getattr__(self, name):
        return getattr(self._real, name)

    def __setattr__(self, name, value):
        setattr(self._real, name, value)


def test_expire_unused_rechecks_a_pin_set_after_selection(tmp_path: Path) -> None:
    from uagent.runtime.memory_store import MemoryStore

    db_path = tmp_path / "memory.sqlite3"
    store = MemoryStore(db_path)
    try:
        record = store.append("a note pinned during expiry")
        memory_id = str(record["memory_id"])
        _age(store, memory_id, days=100)

        def pin_from_another_connection() -> None:
            other = MemoryStore(db_path)
            try:
                assert other.set_pinned(memory_id, True) is True
            finally:
                other.close()

        store.db = _InterleavingDB(store.db, pin_from_another_connection)
        assert store.expire_unused() == []
        current = store.get(memory_id)
        assert current["status"] == "active"
        assert current["pinned"]
    finally:
        store.close()


def test_expire_unused_rechecks_a_use_after_selection(tmp_path: Path) -> None:
    from uagent.runtime.memory_store import MemoryStore

    db_path = tmp_path / "memory.sqlite3"
    store = MemoryStore(db_path)
    try:
        record = store.append("a note used during expiry")
        memory_id = str(record["memory_id"])
        _age(store, memory_id, days=100)

        def use_from_another_connection() -> None:
            other = MemoryStore(db_path)
            try:
                other.touch_last_used([memory_id])
            finally:
                other.close()

        store.db = _InterleavingDB(store.db, use_from_another_connection)
        assert store.expire_unused() == []
        assert store.get(memory_id)["status"] == "active"
    finally:
        store.close()
