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
    aged_at = time.time() - days * _DAY
    store.touch_last_used([memory_id], at=aged_at)
    # Aging a record simulates that much time really passing, so the
    # expiry measurement clock (which starts when the store is first
    # opened with expiry support) must have started before the aged
    # timestamp too — otherwise the clock guard would, correctly,
    # treat the record as measured only since the clock started.
    if store.expiry_clock_started_at() > aged_at:
        store.reset_expiry_clock(at=aged_at)
    # The passes kept running while that time passed (the last one
    # just now): without a recent last pass, the long-gap guard
    # would, correctly, read the aged clock as a database that was
    # left unused and restart the measurement instead of expiring.
    # Tests for the guard itself overwrite or delete this row.
    store.db.execute(
        "INSERT INTO memory_metadata(key, value) "
        "VALUES ('expiry_last_pass_at', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (str(time.time()),),
    )
    store.db.commit()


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


def test_scoped_records_do_not_expire_yet(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_access import ScopedMemoryStore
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

    # Scoped records stay out of expiry until their authors have a
    # notice and a restore surface (decision of 2027-01-02): a pass
    # must not retire a record its author never hears about.
    assert run_expiry_pass() == []

    store = MemoryStore(db_path)
    try:
        alice = ScopedMemoryStore(
            store, _access("alice", audiences=(("project", "demo"),))
        )
        assert {str(r["memory_id"]) for r in alice.records()} == {
            str(personal["memory_id"]),
            str(shared["memory_id"]),
            str(pinned["memory_id"]),
        }
        for record in (personal, shared, pinned):
            assert store.get(str(record["memory_id"]))["status"] == "active"
    finally:
        store.close()


def test_scoped_restore_stays_author_only_and_does_not_restore_grants(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_access import (
        MemoryAccessError,
        ScopedMemoryStore,
    )
    from uagent.runtime.memory_store import MemoryStore

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    store = MemoryStore(db_path)
    try:
        alice = ScopedMemoryStore(store, _access("alice"))
        personal = alice.append("alice shared stale note")
        memory_id = str(personal["memory_id"])
        alice.share(memory_id, "bob", expected_revision=1)
        # Place the record in the expired state directly (the state a
        # scoped record could already be in, and the one its restore
        # exists for) without going through the pass.
        store.db.execute(
            "UPDATE memories SET status = 'expired' WHERE memory_id = ?",
            (memory_id,),
        )
        store.db.commit()
        grant = store.db.execute(
            "SELECT status FROM memory_grants WHERE memory_id = ?", (memory_id,)
        ).fetchone()
        assert grant["status"] == "active"

        # Only the author may restore a scoped record.
        bob = ScopedMemoryStore(store, _access("bob"))
        current = store.get(memory_id)
        with pytest.raises(MemoryAccessError):
            bob.restore(memory_id, expected_revision=int(current["revision"]))
        restored = alice.restore(memory_id, expected_revision=int(current["revision"]))
        assert restored["status"] == "active"
        # The restore advanced the last-used timestamp.
        assert float(restored["last_used_at"]) > time.time() - 60
        # Restoring does not bring the read grant back: the author
        # shares the record again explicitly if it is still wanted.
        grant = store.db.execute(
            "SELECT status FROM memory_grants WHERE memory_id = ?", (memory_id,)
        ).fetchone()
        assert grant["status"] == "revoked"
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


def test_pre_tracking_record_gets_90_days_from_the_measurement_clock(
    tmp_path: Path,
) -> None:
    from uagent.runtime.memory_store import MemoryStore

    db_path = tmp_path / "memory.sqlite3"
    store = MemoryStore(db_path)
    try:
        record = store.append("a note from before last-used tracking")
        memory_id = str(record["memory_id"])
        # The record's last recorded use is 200 days ago (what the
        # stage-1 migration wrote for a record saved long before
        # tracking existed), but measurement only starts now: the
        # record must survive its first 90 measured days.
        store.touch_last_used([memory_id], at=time.time() - 200 * _DAY)
        store.reset_expiry_clock(at=time.time())
        assert store.expire_unused() == []
        assert store.get(memory_id)["status"] == "active"
        # Once 90 days have passed since the clock started, the same
        # record does expire.
        store.reset_expiry_clock(at=time.time() - 91 * _DAY)
        expired = store.expire_unused()
        assert [str(r["memory_id"]) for r in expired] == [memory_id]
    finally:
        store.close()


def test_missing_expiry_clock_is_recorded_at_the_first_pass(
    tmp_path: Path,
) -> None:
    from uagent.runtime.memory_store import MemoryStore

    store = MemoryStore(tmp_path / "memory.sqlite3")
    try:
        record = store.append("a note whose clock start was lost")
        memory_id = str(record["memory_id"])
        store.touch_last_used([memory_id], at=time.time() - 200 * _DAY)
        # A migrated database whose measurement start is missing must
        # not fall back to the migrated last_used_at values: the first
        # pass records the start instead of expiring anything.
        store.db.execute(
            "DELETE FROM memory_metadata WHERE key = 'expiry_clock_started_at'"
        )
        store.db.commit()
        assert store.expiry_clock_started_at() == 0
        before = time.time()
        assert store.expire_unused() == []
        assert store.expiry_clock_started_at() >= before
        assert store.get(memory_id)["status"] == "active"
    finally:
        store.close()


def test_long_gap_since_the_last_pass_restarts_the_clock(
    tmp_path: Path,
) -> None:
    from uagent.runtime.memory_store import MemoryStore

    store = MemoryStore(tmp_path / "memory.sqlite3")
    try:
        record = store.append("a note from before a long absence")
        memory_id = str(record["memory_id"])
        _age(store, memory_id, days=100)
        # The previous pass ran 100 days ago: the app was unused (or
        # projection and consolidation were both stopped, or the
        # backend was JSONL) for a full window, so no use could have
        # been recorded either way.
        store.db.execute(
            "INSERT INTO memory_metadata(key, value) "
            "VALUES ('expiry_last_pass_at', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (str(time.time() - 100 * _DAY),),
        )
        store.db.commit()
        before = time.time()
        assert store.expire_unused() == []
        assert store.get(memory_id)["status"] == "active"
        # Measurement restarts at the returning pass.
        assert store.expiry_clock_started_at() >= before
        # The record is not immune afterwards: with a recent last
        # pass and a clock that started 91 days ago, it expires.
        store.reset_expiry_clock(at=time.time() - 91 * _DAY)
        expired = store.expire_unused()
        assert [str(r["memory_id"]) for r in expired] == [memory_id]
    finally:
        store.close()


def test_first_pass_after_a_long_absence_restarts_the_clock(
    tmp_path: Path,
) -> None:
    from uagent.runtime.memory_store import MemoryStore

    store = MemoryStore(tmp_path / "memory.sqlite3")
    try:
        record = store.append("a note in a database that never ran a pass")
        memory_id = str(record["memory_id"])
        _age(store, memory_id, days=100)
        # No pass has ever run: remove the last-pass row _age leaves
        # behind. The clock start then stands in for the last pass,
        # so a database that was updated and then left unused for
        # 100 days does not lose everything at its first pass.
        store.db.execute(
            "DELETE FROM memory_metadata WHERE key = 'expiry_last_pass_at'"
        )
        store.db.commit()
        row = store.db.execute(
            "SELECT value FROM memory_metadata WHERE key = 'expiry_last_pass_at'"
        ).fetchone()
        assert row is None
        before = time.time()
        assert store.expire_unused() == []
        assert store.get(memory_id)["status"] == "active"
        assert store.expiry_clock_started_at() >= before
    finally:
        store.close()


def test_gap_of_40_days_since_the_last_pass_restarts_the_clock(
    tmp_path: Path,
) -> None:
    from uagent.runtime.memory_store import MemoryStore

    store = MemoryStore(tmp_path / "memory.sqlite3")
    try:
        record = store.append("a note from before a 40 day absence")
        memory_id = str(record["memory_id"])
        _age(store, memory_id, days=100)
        store.db.execute(
            "INSERT INTO memory_metadata(key, value) "
            "VALUES ('expiry_last_pass_at', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (str(time.time() - 40 * _DAY),),
        )
        store.db.commit()
        # The restart threshold is 30 days, not the 90-day window:
        # with a 90-day threshold an 89-day absence would retire
        # almost everything while a 90-day absence retired nothing.
        assert store.expire_unused() == []
        assert store.get(memory_id)["status"] == "active"
    finally:
        store.close()


def test_restore_expired_by_id_leaves_a_record_deleted_in_between(
    tmp_path: Path,
) -> None:
    from uagent.runtime.memory_store import MemoryStore

    store = MemoryStore(tmp_path / "memory.sqlite3")
    try:
        record = store.append("a note deleted while a save was reviving it")
        memory_id = str(record["memory_id"])
        _age(store, memory_id, days=100)
        expired = store.expire_unused()
        assert [str(r["memory_id"]) for r in expired] == [memory_id]
        observed_revision = int(expired[0]["revision"])
        # A foreground deletion lands after the background save read
        # the expired record: the revival's atomic fence must fail
        # instead of resurrecting the explicitly forgotten fact.
        assert store.tombstone_by_id(memory_id) is True
        assert (
            store.restore_expired_by_id(memory_id, expected_revision=observed_revision)
            is False
        )
        assert store.get(memory_id)["status"] == "deleted"
        # A wrong revision fails too, and the matching one succeeds
        # on a record that is still expired.
        other = store.append("a note that simply expired")
        other_id = str(other["memory_id"])
        _age(store, other_id, days=100)
        expired = store.expire_unused()
        assert [str(r["memory_id"]) for r in expired] == [other_id]
        revision = int(expired[0]["revision"])
        assert (
            store.restore_expired_by_id(other_id, expected_revision=revision + 5)
            is False
        )
        assert store.restore_expired_by_id(other_id, expected_revision=revision) is True
        assert store.get(other_id)["status"] == "active"
    finally:
        store.close()


def test_replay_and_background_saves_do_not_resurrect_pre_edit_text(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_consolidation import save_consolidation_notes
    from uagent.tools import long_memory

    _use_sqlite(monkeypatch, repo_tmp_path)
    saved = long_memory.save_long_memory(
        "address is osaka", source="marker", source_id="marker:edit-3"
    )
    original_id = str(saved["memory_id"])
    assert long_memory.update_long_memory_by_id(original_id, "address is kyoto")[
        "saved"
    ]

    # A history re-scan replays the original marker: the pre-edit
    # text must not come back as a new pinned record next to the
    # correction.
    replayed = long_memory.save_long_memory(
        "address is osaka",
        source="marker",
        source_id="marker:edit-3",
        replay=True,
    )
    assert replayed["saved"] is False
    assert [str(r["note"]) for r in long_memory.load_long_memory_records()] == [
        "address is kyoto"
    ]

    # Same for a background (consolidation) save whose record was
    # edited after the consolidation pass first saved it.
    assert save_consolidation_notes(["work is in osaka"]) == 1
    work = next(
        r
        for r in long_memory.load_long_memory_records()
        if str(r["note"]) == "work is in osaka"
    )
    assert long_memory.update_long_memory_by_id(
        str(work["memory_id"]), "work is in kyoto"
    )["saved"]
    assert save_consolidation_notes(["work is in osaka"]) == 0
    notes = {str(r["note"]) for r in long_memory.load_long_memory_records()}
    assert notes == {"address is kyoto", "work is in kyoto"}


def test_expired_record_can_be_deleted_directly(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_consolidation import save_consolidation_notes
    from uagent.runtime.memory_expiry import run_expiry_pass
    from uagent.runtime.memory_store import MemoryStore
    from uagent.tools import long_memory

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    note = "期限切れから直接消す事実"
    saved = long_memory.save_long_memory(note, source="tool")
    memory_id = str(saved["memory_id"])
    store = MemoryStore(db_path)
    try:
        _age(store, memory_id, days=100)
    finally:
        store.close()
    assert len(run_expiry_pass()) == 1

    # No restore first: the expired record tombstones directly, and
    # from then on it is an explicit forgetting — the forget boundary
    # covers it and background re-learning is blocked.
    assert long_memory.find_deletable_long_memory_by_id(memory_id) is not None
    assert long_memory.delete_long_memory_by_id(memory_id) is True
    store = MemoryStore(db_path)
    try:
        assert store.get(memory_id)["status"] == "deleted"
    finally:
        store.close()
    assert long_memory.note_key_for(note) in long_memory.forgotten_note_keys_strict()
    assert save_consolidation_notes([note]) == 0
    assert long_memory.delete_long_memory_by_id(memory_id) is False


def test_expiry_does_not_advance_the_restriction_generation(
    tmp_path: Path,
) -> None:
    from uagent.runtime.memory_store import MemoryStore

    store = MemoryStore(tmp_path / "memory.sqlite3")
    try:

        def restriction_generation() -> int:
            row = store.db.execute(
                "SELECT value FROM memory_metadata "
                "WHERE key = 'restriction_generation'"
            ).fetchone()
            return int(row["value"])

        record = store.append("a note expiring in the background")
        memory_id = str(record["memory_id"])
        _age(store, memory_id, days=100)
        before = restriction_generation()
        assert len(store.expire_unused()) == 1
        # Expiry is background bookkeeping, not a restriction change:
        # it must not invalidate an unrelated in-flight projection.
        assert restriction_generation() == before
        # An explicit deletion is a restriction change and still does.
        other = store.append("a note the user deletes")
        assert store.tombstone_by_id(str(other["memory_id"])) is True
        assert restriction_generation() > before
    finally:
        store.close()


def test_scoped_shared_record_is_not_expired_and_keeps_its_grant(
    tmp_path: Path,
) -> None:
    from uagent.runtime.memory_access import ScopedMemoryStore
    from uagent.runtime.memory_store import MemoryStore

    store = MemoryStore(tmp_path / "memory.sqlite3")
    try:

        def restriction_generation() -> int:
            row = store.db.execute(
                "SELECT value FROM memory_metadata "
                "WHERE key = 'restriction_generation'"
            ).fetchone()
            return int(row["value"])

        alice = ScopedMemoryStore(store, _access("alice"))
        record = alice.append("alice shared stale note")
        memory_id = str(record["memory_id"])
        alice.share(memory_id, "bob", expected_revision=1)
        _age(store, memory_id, days=100)
        before = restriction_generation()
        # Scoped records are out of expiry for now, so the pass leaves
        # the record, its grant and the restriction generation alone.
        assert store.expire_unused() == []
        assert store.get(memory_id)["status"] == "active"
        assert restriction_generation() == before
        grant = store.db.execute(
            "SELECT status FROM memory_grants WHERE memory_id = ?", (memory_id,)
        ).fetchone()
        assert grant["status"] == "active"
    finally:
        store.close()


def test_expire_unused_handles_more_ids_than_the_sqlite_variable_limit(
    tmp_path: Path,
) -> None:
    from uagent.runtime.memory_store import MemoryStore

    store = MemoryStore(tmp_path / "memory.sqlite3")
    try:
        now = time.time()
        old = now - 100 * _DAY
        store.reset_expiry_clock(at=old)
        # Passes have been running all along (the last one just now):
        # this test is about the variable limit, not the long-gap
        # restart, which would otherwise — correctly — reset the
        # clock on a database whose passes stopped 100 days ago.
        store.db.execute(
            "INSERT INTO memory_metadata(key, value) "
            "VALUES ('expiry_last_pass_at', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (str(now),),
        )
        store.db.commit()
        store.db.executemany(
            "INSERT INTO memories(memory_id, created_at, updated_at, note, "
            "kind, revision, status, last_used_at, pinned) "
            "VALUES (?, ?, ?, ?, 'note', 1, 'active', ?, 0)",
            [(f"bulk-{i}", old, old, f"bulk note {i}", old) for i in range(33_000)],
        )
        store.db.commit()
        expired = store.expire_unused()
        assert len(expired) == 33_000
        assert store.records() == []
    finally:
        store.close()


def test_expiry_notice_counts_records_past_the_text_cap(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    from uagent.runtime import memory_consolidation, memory_notices

    _use_sqlite(monkeypatch, repo_tmp_path)
    memory_consolidation.record_pending_expiry_notice(
        [f"古いメモ{i}" for i in range(25)]
    )
    texts, total = memory_consolidation.pop_pending_expiry_notices()
    assert total == 25
    assert len(texts) == 20

    memory_consolidation.record_pending_expiry_notice(
        [f"古いメモ{i}" for i in range(25)]
    )
    memory_notices.print_memory_notices()
    out = capsys.readouterr().out
    assert out.count("[memory] expired:") == 21
    assert "5 more" in out


def test_projection_disabled_stops_expiry_and_restarts_the_clock(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_expiry import expiry_enabled, run_expiry_pass
    from uagent.runtime.memory_store import MemoryStore
    from uagent.tools import long_memory

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    saved = long_memory.save_long_memory("投影なしで使っていたメモ", source="tool")
    assert saved["saved"] is True
    store = MemoryStore(db_path)
    try:
        _age(store, str(saved["memory_id"]), days=100)
        clock_before = store.expiry_clock_started_at()
    finally:
        store.close()

    monkeypatch.setenv("UAGENT_MEMORY_PROJECTION", "0")
    assert expiry_enabled() is False
    assert run_expiry_pass() == []
    store = MemoryStore(db_path)
    try:
        assert store.get(str(saved["memory_id"]))["status"] == "active"
        # The clock restarted while projection was off, so the
        # unrecorded period is not counted once projection returns.
        assert store.expiry_clock_started_at() > clock_before
    finally:
        store.close()

    monkeypatch.delenv("UAGENT_MEMORY_PROJECTION")
    assert run_expiry_pass() == []


def test_scoped_expiry_is_not_announced_in_local_notices(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime import memory_consolidation
    from uagent.runtime.memory_access import ScopedMemoryStore
    from uagent.runtime.memory_expiry import run_expiry_pass
    from uagent.runtime.memory_store import MemoryStore
    from uagent.tools import long_memory

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    store = MemoryStore(db_path)
    try:
        alice = ScopedMemoryStore(
            store, _access("alice", audiences=(("project", "demo"),))
        )
        personal = alice.append("alice private stale note")
        _age(store, str(personal["memory_id"]), days=100)
    finally:
        store.close()
    legacy = long_memory.save_long_memory("local stale note", source="tool")
    assert legacy["saved"] is True
    store = MemoryStore(db_path)
    try:
        _age(store, str(legacy["memory_id"]), days=100)
    finally:
        store.close()

    expired = run_expiry_pass()
    # The scoped record does not expire yet, and only the legacy
    # record's text may reach the local notice file: Alice's private
    # note must not be printed on a local turn.
    assert [str(r["memory_id"]) for r in expired] == [str(legacy["memory_id"])]
    assert memory_consolidation.pop_pending_expiry_texts() == ["local stale note"]


def test_revival_does_not_duplicate_a_fact_saved_again_while_expired(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_consolidation import save_consolidation_notes
    from uagent.runtime.memory_expiry import run_expiry_pass
    from uagent.runtime.memory_store import MemoryStore
    from uagent.tools import long_memory

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    note = "戻ってきた事実"
    assert save_consolidation_notes([note]) == 1
    original_id = str(long_memory.load_long_memory_records()[0]["memory_id"])
    store = MemoryStore(db_path)
    try:
        _age(store, original_id, days=100)
    finally:
        store.close()
    assert len(run_expiry_pass()) == 1

    # Saved again through the tool while expired: a new active record.
    result = long_memory.save_long_memory(note, source="tool")
    assert result["saved"] is True
    newer_id = str(result["memory_id"])
    assert newer_id != original_id

    # The consolidation source_id still points at the expired
    # original: saving through it must report the live record as a
    # duplicate, not revive a second active copy.
    assert save_consolidation_notes([note]) == 0
    records = long_memory.load_long_memory_records()
    assert [str(r["memory_id"]) for r in records] == [newer_id]
    store = MemoryStore(db_path)
    try:
        assert store.get(original_id)["status"] == "expired"
    finally:
        store.close()


def test_replay_with_a_different_source_does_not_revive_an_expired_record(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_consolidation import save_consolidation_notes
    from uagent.runtime.memory_expiry import run_expiry_pass
    from uagent.runtime.memory_store import MemoryStore
    from uagent.tools import long_memory

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    note = "address is osaka"
    assert save_consolidation_notes([note]) == 1
    original_id = str(long_memory.load_long_memory_records()[0]["memory_id"])
    # The user repeats the fact with a marker: a duplicate that pins.
    marked = long_memory.save_long_memory(note, source="marker")
    assert marked["saved"] is False and marked["reason"] == "duplicate"
    store = MemoryStore(db_path)
    try:
        assert store.set_pinned(original_id, False) is True
        _age(store, original_id, days=100)
    finally:
        store.close()
    assert len(run_expiry_pass()) == 1

    # A history re-scan replays the marker. Its source_id matches no
    # record (the original came from consolidation), but the replay
    # must still not append a fresh, pinned copy of the stale fact.
    replayed = long_memory.save_long_memory(
        note, source="marker", source_id="marker:replayed", replay=True
    )
    assert replayed["saved"] is False
    assert long_memory.load_long_memory_records() == []
    store = MemoryStore(db_path)
    try:
        all_records = store.records(include_inactive=True)
        assert len(all_records) == 1
        assert all_records[0]["status"] == "expired"
        assert not all_records[0]["pinned"]
    finally:
        store.close()


def test_projection_env_values_match_projection_semantics(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_expiry import expiry_enabled, run_expiry_pass
    from uagent.runtime.memory_store import MemoryStore
    from uagent.tools import long_memory

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    saved = long_memory.save_long_memory("判定を確認するメモ", source="tool")
    assert saved["saved"] is True
    store = MemoryStore(db_path)
    try:
        _age(store, str(saved["memory_id"]), days=100)
    finally:
        store.close()

    # Projection treats anything outside its true-list as disabled,
    # including an empty value; expiry must agree for every one of
    # these, or it would run while no use is being recorded.
    for value in ("", "disabled", "n", "f", "0", "false", "no", "off"):
        monkeypatch.setenv("UAGENT_MEMORY_PROJECTION", value)
        assert expiry_enabled() is False, value
        assert run_expiry_pass() == [], value
    store = MemoryStore(db_path)
    try:
        assert store.get(str(saved["memory_id"]))["status"] == "active"
    finally:
        store.close()
    for value in ("1", "true", "yes", "on"):
        monkeypatch.setenv("UAGENT_MEMORY_PROJECTION", value)
        assert expiry_enabled() is True, value


def test_restore_refused_when_the_fact_is_already_active_again(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_expiry import run_expiry_pass
    from uagent.runtime.memory_store import MemoryStore
    from uagent.tools import long_memory

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    note = "復元で重複させない事実"
    saved = long_memory.save_long_memory(note, source="tool")
    original_id = str(saved["memory_id"])
    store = MemoryStore(db_path)
    try:
        _age(store, original_id, days=100)
    finally:
        store.close()
    assert len(run_expiry_pass()) == 1
    again = long_memory.save_long_memory(note, source="tool")
    assert again["saved"] is True
    assert str(again["memory_id"]) != original_id

    # Restoring the expired original would leave two active copies.
    assert long_memory.restore_long_memory_by_id(original_id) is False
    records = long_memory.load_long_memory_records()
    assert [str(r["memory_id"]) for r in records] == [str(again["memory_id"])]


def test_duplicate_through_an_expired_source_still_honours_supersedes(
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
    assert save_consolidation_notes(["address is kyoto"]) == 1
    original_id = str(long_memory.load_long_memory_records()[0]["memory_id"])
    store = MemoryStore(db_path)
    try:
        _age(store, original_id, days=100)
    finally:
        store.close()
    assert len(run_expiry_pass()) == 1

    # The same fact is saved again under a new record, and an older
    # fact it replaces is still active.
    again = long_memory.save_long_memory("address is kyoto", source="tool")
    newer_id = str(again["memory_id"])
    osaka = long_memory.save_long_memory("address is osaka", source="tool")
    osaka_id = str(osaka["memory_id"])

    # Saving through the expired record's source resolves to the
    # live duplicate — and the supersedes_id it carries must still
    # retire the predecessor instead of being silently dropped.
    result = long_memory.save_long_memory(
        "address is kyoto",
        source="consolidation",
        source_id=consolidation_source_id("address is kyoto"),
        supersedes_id=osaka_id,
    )
    assert result["saved"] is False
    assert result["reason"] == "duplicate"
    assert result["memory_id"] == newer_id
    assert result["superseded_id"] == osaka_id
    notes = {str(r["note"]) for r in long_memory.load_long_memory_records()}
    assert notes == {"address is kyoto"}


def test_revival_carries_aliases(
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
    note = "勤務先は大阪の物流会社です"
    assert save_consolidation_notes([note]) == 1
    memory_id = str(long_memory.load_long_memory_records()[0]["memory_id"])
    store = MemoryStore(db_path)
    try:
        _age(store, memory_id, days=100)
    finally:
        store.close()
    assert len(run_expiry_pass()) == 1

    revived = long_memory.save_long_memory(
        note,
        source="consolidation",
        source_id=consolidation_source_id(note),
        aliases=["仕事は大阪の運送会社"],
    )
    assert revived["saved"] is True
    assert str(revived["memory_id"]) == memory_id
    records = long_memory.load_long_memory_records()
    assert records[0]["aliases"] == ["仕事は大阪の運送会社"]


def test_edited_expired_record_is_not_revived_by_its_old_source_id(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_expiry import run_expiry_pass
    from uagent.runtime.memory_store import MemoryStore
    from uagent.tools import long_memory

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    saved = long_memory.save_long_memory(
        "address is osaka", source="marker", source_id="marker:edit-1"
    )
    assert saved["saved"] is True
    original_id = str(saved["memory_id"])
    # The user edits the record: its content changes, its source_id
    # (derived from the original text) does not.
    assert long_memory.update_long_memory_by_id(original_id, "address is kyoto")[
        "saved"
    ]
    store = MemoryStore(db_path)
    try:
        assert store.set_pinned(original_id, False) is True
        _age(store, original_id, days=100)
    finally:
        store.close()
    assert len(run_expiry_pass()) == 1

    # Saving the original text again must save that text — not
    # revive the edited record, whose different content would come
    # back (pinned) while the requested text is stored nowhere.
    again = long_memory.save_long_memory(
        "address is osaka", source="marker", source_id="marker:edit-1"
    )
    assert again["saved"] is True
    assert str(again["memory_id"]) != original_id
    records = long_memory.load_long_memory_records()
    assert [str(r["note"]) for r in records] == ["address is osaka"]
    store = MemoryStore(db_path)
    try:
        edited = store.get(original_id)
        assert edited["status"] == "expired"
        assert edited["note"] == "address is kyoto"
    finally:
        store.close()


def test_edited_active_record_is_not_a_duplicate_of_its_old_source_id(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.tools import long_memory

    _use_sqlite(monkeypatch, repo_tmp_path)
    saved = long_memory.save_long_memory(
        "address is osaka", source="marker", source_id="marker:edit-2"
    )
    original_id = str(saved["memory_id"])
    assert long_memory.update_long_memory_by_id(original_id, "address is kyoto")[
        "saved"
    ]

    # Same stale source_id, different text from the record's current
    # content: not a duplicate — the requested text is saved as its
    # own record and the edited record stays untouched.
    again = long_memory.save_long_memory(
        "address is osaka", source="marker", source_id="marker:edit-2"
    )
    assert again["saved"] is True
    assert str(again["memory_id"]) != original_id
    notes = {str(r["note"]) for r in long_memory.load_long_memory_records()}
    assert notes == {"address is osaka", "address is kyoto"}


def test_replay_does_not_revive_an_expired_record(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_expiry import run_expiry_pass
    from uagent.runtime.memory_store import MemoryStore
    from uagent.tools import long_memory

    db_path = _use_sqlite(monkeypatch, repo_tmp_path)
    saved = long_memory.save_long_memory(
        "マーカーで保存した事実", source="marker", source_id="marker:test-1"
    )
    assert saved["saved"] is True
    memory_id = str(saved["memory_id"])
    # The user removes the pin, the record goes stale and expires.
    store = MemoryStore(db_path)
    try:
        assert store.set_pinned(memory_id, False) is True
        _age(store, memory_id, days=100)
    finally:
        store.close()
    assert len(run_expiry_pass()) == 1

    # A history re-scan replays the same marker: not fresh intent, so
    # the expired record stays expired.
    replayed = long_memory.save_long_memory(
        "マーカーで保存した事実",
        source="marker",
        source_id="marker:test-1",
        replay=True,
    )
    assert replayed["saved"] is False
    store = MemoryStore(db_path)
    try:
        assert store.get(memory_id)["status"] == "expired"
    finally:
        store.close()

    # A fresh marker save of the same fact does bring it back, pinned.
    fresh = long_memory.save_long_memory(
        "マーカーで保存した事実", source="marker", source_id="marker:test-1"
    )
    assert fresh["saved"] is True
    store = MemoryStore(db_path)
    try:
        record = store.get(memory_id)
        assert record["status"] == "active"
        assert record["pinned"]
    finally:
        store.close()
