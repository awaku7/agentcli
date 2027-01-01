from __future__ import annotations

from pathlib import Path

import pytest


def _use_jsonl(monkeypatch: pytest.MonkeyPatch, tmp: Path) -> None:
    monkeypatch.setenv("UAGENT_MEMORY_BACKEND", "jsonl")
    monkeypatch.setenv("UAGENT_MEMORY_FILE", str(tmp / "mem.jsonl"))


def _use_sqlite(monkeypatch: pytest.MonkeyPatch, tmp: Path) -> None:
    monkeypatch.setenv("UAGENT_MEMORY_BACKEND", "sqlite")
    monkeypatch.setenv("UAGENT_MEMORY_DB", str(tmp / "memory.sqlite3"))


@pytest.mark.parametrize("backend", ["jsonl", "sqlite"])
def test_save_duplicate_and_secret_screening(
    backend: str, repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.tools import long_memory

    if backend == "jsonl":
        _use_jsonl(monkeypatch, repo_tmp_path)
    else:
        _use_sqlite(monkeypatch, repo_tmp_path)

    first = long_memory.save_long_memory("テストは pytest を使う", source="tool")
    assert first["saved"] is True
    assert first["memory_id"]

    again = long_memory.save_long_memory("テストは pytest を使う", source="tool")
    assert again["saved"] is False
    assert again["reason"] == "duplicate"
    assert again["memory_id"] == first["memory_id"]

    secret = long_memory.save_long_memory("api_key = sk-1234567890abcdefghij")
    assert secret["saved"] is False
    assert secret["reason"] == "secret"

    labelled = long_memory.save_long_memory("本番の password: hunter2")
    assert labelled["saved"] is False
    assert labelled["reason"] == "secret"

    mention_only = long_memory.save_long_memory("パスワードは保存しない方針")
    assert mention_only["saved"] is True

    too_long = long_memory.save_long_memory("あ" * (long_memory.NOTE_MAX_CHARS + 1))
    assert too_long["saved"] is False
    assert too_long["reason"] == "too_long"

    records = long_memory.load_long_memory_records()
    saved_notes = [str(r.get("note") or "") for r in records]
    assert "テストは pytest を使う" in saved_notes
    tool_records = [
        r for r in records if str(r.get("note")) == "テストは pytest を使う"
    ]
    assert tool_records[0].get("source") == "tool"


@pytest.mark.parametrize("backend", ["jsonl", "sqlite"])
def test_tool_save_queues_user_notice(
    backend: str, repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.tools import long_memory

    if backend == "jsonl":
        _use_jsonl(monkeypatch, repo_tmp_path)
    else:
        _use_sqlite(monkeypatch, repo_tmp_path)

    long_memory.pop_pending_tool_save_notices()
    saved = long_memory.save_long_memory("通知テストのメモ", source="tool")
    assert saved["saved"] is True
    assert long_memory.pop_pending_tool_save_notices() == ["通知テストのメモ"]
    assert long_memory.pop_pending_tool_save_notices() == []

    # Refused saves queue nothing.
    again = long_memory.save_long_memory("通知テストのメモ", source="tool")
    assert again["saved"] is False
    assert long_memory.pop_pending_tool_save_notices() == []

    # Other sources have their own notice channels.
    other = long_memory.save_long_memory("統合処理のメモ", source="consolidation")
    assert other["saved"] is True
    assert long_memory.pop_pending_tool_save_notices() == []


def test_tool_save_notice_scoped_to_saving_identity(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.identity_context import TurnContext, bind_turn_context
    from uagent.tools import long_memory

    _use_jsonl(monkeypatch, repo_tmp_path)
    long_memory.pop_pending_tool_save_notices()

    def _turn(principal: str, room: str) -> TurnContext:
        return TurnContext(
            principal_id=principal,
            room_id=room,
            project_id="demo",
            session_id="s1",
            entry_point="web",
            authenticated=True,
            authn_kind="oidc",
            server_bound_project=True,
        )

    with bind_turn_context(_turn("alice", "room-1")):
        assert long_memory.save_long_memory("アリスのメモ", source="tool")["saved"]

    # Neither a local drain nor another room may surface the notice.
    assert long_memory.pop_pending_tool_save_notices() == []
    with bind_turn_context(_turn("bob", "room-2")):
        assert long_memory.pop_pending_tool_save_notices() == []
    with bind_turn_context(_turn("alice", "room-1")):
        assert long_memory.pop_pending_tool_save_notices() == ["アリスのメモ"]


@pytest.mark.parametrize("backend", ["jsonl", "sqlite"])
def test_save_source_id_is_idempotent_even_after_delete(
    backend: str, repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.tools import long_memory

    if backend == "jsonl":
        _use_jsonl(monkeypatch, repo_tmp_path)
    else:
        _use_sqlite(monkeypatch, repo_tmp_path)

    first = long_memory.save_long_memory(
        "マーカー由来のメモ", source="marker", source_id="msg-1"
    )
    assert first["saved"] is True

    dup = long_memory.save_long_memory(
        "マーカー由来のメモ", source="marker", source_id="msg-1"
    )
    assert dup["saved"] is False
    assert dup["reason"] == "duplicate"

    assert long_memory.delete_long_memory_by_id(first["memory_id"]) is True

    # Re-saving a deliberately forgotten note via the same origin must not
    # resurrect it.
    zombie = long_memory.save_long_memory(
        "マーカー由来のメモ", source="marker", source_id="msg-1"
    )
    assert zombie["saved"] is False
    assert zombie["reason"] == "deleted"
    assert long_memory.load_long_memory_records() == []


@pytest.mark.parametrize("backend", ["jsonl", "sqlite"])
def test_update_and_tombstone_restore_cycle(
    backend: str, repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.tools import long_memory

    if backend == "jsonl":
        _use_jsonl(monkeypatch, repo_tmp_path)
    else:
        _use_sqlite(monkeypatch, repo_tmp_path)

    saved = long_memory.save_long_memory("勤務先はA社", source="tool")
    memory_id = saved["memory_id"]

    updated = long_memory.update_long_memory_by_id(memory_id, "勤務先はB社")
    assert updated["saved"] is True
    record = long_memory.find_long_memory_by_id(memory_id)
    assert record is not None
    assert record["note"] == "勤務先はB社"

    assert long_memory.delete_long_memory_by_id(memory_id) is True
    assert long_memory.find_long_memory_by_id(memory_id) is None
    assert long_memory.load_long_memory_records() == []
    # Deleting twice is a no-op failure, not an error.
    assert long_memory.delete_long_memory_by_id(memory_id) is False

    assert long_memory.restore_long_memory_by_id(memory_id) is True
    record = long_memory.find_long_memory_by_id(memory_id)
    assert record is not None
    assert record["note"] == "勤務先はB社"


def test_delete_entry_by_index_tombstones(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_store import open_memory_store
    from uagent.tools import long_memory

    _use_sqlite(monkeypatch, repo_tmp_path)
    long_memory.save_long_memory("残すメモ", source="tool")
    long_memory.save_long_memory("消すメモ", source="tool")

    assert long_memory.delete_long_memory_entry(1) is True
    notes = [str(r.get("note")) for r in long_memory.load_long_memory_records()]
    assert notes == ["残すメモ"]

    store = open_memory_store(str(repo_tmp_path / "memory.sqlite3"))
    try:
        all_records = store.records(include_inactive=True)
    finally:
        store.close()
    statuses = {str(r.get("note")): str(r.get("status")) for r in all_records}
    assert statuses["消すメモ"] == "deleted"
    assert statuses["残すメモ"] == "active"


def test_memory_tools_end_to_end_jsonl(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.tools.add_long_memory_tool import run_tool as add_tool
    from uagent.tools.delete_long_memory_tool import run_tool as delete_tool
    from uagent.tools.get_long_memory_tool import run_tool as get_tool
    from uagent.tools.update_long_memory_tool import run_tool as update_tool

    _use_jsonl(monkeypatch, repo_tmp_path)

    add_tool({"note": "好きな色は青"})
    records_text = get_tool({})
    assert "好きな色は青" in records_text

    from uagent.tools import long_memory

    memory_id = long_memory.load_long_memory_records()[0]["memory_id"]

    dup = add_tool({"note": "好きな色は青"})
    assert "already" in dup or "既に" in dup

    update_tool({"memory_id": memory_id, "note": "好きな色は緑"})
    assert "好きな色は緑" in get_tool({})

    missing = update_tool({"memory_id": "nope", "note": "x"})
    assert "error" in missing

    deleted = delete_tool({"memory_id": memory_id})
    assert "forgotten" in deleted or "忘れ" in deleted
    assert "好きな色は緑" not in get_tool({})

    missing_delete = delete_tool({"memory_id": memory_id})
    assert "error" in missing_delete


def test_tool_save_opt_out_switch(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.tools import long_memory
    from uagent.tools.add_long_memory_tool import is_loadable

    _use_jsonl(monkeypatch, repo_tmp_path)
    monkeypatch.delenv("UAGENT_MEMORY_TOOL_SAVE", raising=False)
    monkeypatch.delenv("UAGENT_MEMORY", raising=False)
    assert long_memory.tool_save_enabled() is True
    assert is_loadable() is True

    monkeypatch.setenv("UAGENT_MEMORY_TOOL_SAVE", "0")
    assert long_memory.tool_save_enabled() is False
    assert is_loadable() is False

    monkeypatch.setenv("UAGENT_MEMORY_TOOL_SAVE", "1")
    monkeypatch.setenv("UAGENT_MEMORY", "0")
    assert long_memory.tool_save_enabled() is False


def test_marker_extraction_rules() -> None:
    from uagent.runtime.memory_marker import extract_memory_marker

    assert extract_memory_marker("remember: use pytest") == "use pytest"
    assert extract_memory_marker("Remember: use pytest") == "use pytest"
    assert extract_memory_marker("記憶：日本語で答える") == "日本語で答える"
    assert extract_memory_marker("please remember: use pytest") is None
    assert extract_memory_marker("remember:") is None
    assert extract_memory_marker("ordinary request") is None


def test_marker_notice_scoped_to_saving_identity(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.identity_context import TurnContext, bind_turn_context
    from uagent.runtime.session_store import SessionStore

    _use_jsonl(monkeypatch, repo_tmp_path)
    store = SessionStore(repo_tmp_path / "sessions.sqlite3")
    session = store.create_session(project="agentcli", entry_point="web")

    def _turn(principal: str, room: str) -> TurnContext:
        return TurnContext(
            principal_id=principal,
            room_id=room,
            project_id="demo",
            session_id="s1",
            entry_point="web",
            authenticated=True,
            authn_kind="local",
            server_bound_project=True,
        )

    with bind_turn_context(_turn("alice", "room-1")):
        store.append_message(session.session_id, "user", "remember: アリスの覚え書き")

    # The shared store must not hand the notice to another identity.
    assert store.drain_memory_notices() == []
    with bind_turn_context(_turn("bob", "room-2")):
        assert store.drain_memory_notices() == []
    with bind_turn_context(_turn("alice", "room-1")):
        notices = store.drain_memory_notices()
    assert len(notices) == 1
    assert "アリスの覚え書き" in notices[0]
    store.close()


def test_marker_save_via_store_and_replace_idempotency(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.session_store import SessionStore
    from uagent.tools import long_memory

    _use_jsonl(monkeypatch, repo_tmp_path)
    store = SessionStore(repo_tmp_path / "sessions.sqlite3")
    session = store.create_session(project="agentcli", entry_point="cli")

    store.append_message(session.session_id, "user", "remember: 返事は日本語で")
    records = long_memory.load_long_memory_records()
    assert [str(r.get("note")) for r in records] == ["返事は日本語で"]
    assert records[0].get("source") == "marker"
    assert len(store.drain_memory_notices()) == 1

    # Rewriting the same history must not duplicate the note or re-notify.
    store.replace_messages(
        session.session_id,
        [
            {"role": "user", "content": "remember: 返事は日本語で"},
            {"role": "assistant", "content": "はい"},
        ],
    )
    assert len(long_memory.load_long_memory_records()) == 1
    assert store.drain_memory_notices() == []

    # After the note is forgotten, a history rewrite must not resurrect it.
    memory_id = str(records[0].get("memory_id"))
    assert long_memory.delete_long_memory_by_id(memory_id) is True
    store.replace_messages(
        session.session_id,
        [
            {"role": "user", "content": "remember: 返事は日本語で"},
            {"role": "assistant", "content": "はい"},
        ],
    )
    assert long_memory.load_long_memory_records() == []
    store.close()


def test_marker_opt_out_switch(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.memory_marker import marker_enabled, save_memory_marker

    _use_jsonl(monkeypatch, repo_tmp_path)
    monkeypatch.setenv("UAGENT_MEMORY_MARKER", "0")
    assert marker_enabled() is False
    assert save_memory_marker("remember: x") is None

    monkeypatch.setenv("UAGENT_MEMORY_MARKER", "1")
    monkeypatch.setenv("UAGENT_MEMORY", "0")
    assert marker_enabled() is False


@pytest.mark.parametrize("backend", ["jsonl", "sqlite"])
def test_marker_duplicate_binds_provenance_so_forget_sticks(
    backend: str, repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A note first saved through the tool, then repeated as a marker: the
    # duplicate rejection must still record the marker's source_id, or a
    # later history rewrite would resurrect the note after it is deleted.
    from uagent.runtime.memory_marker import marker_source_id
    from uagent.tools import long_memory

    if backend == "jsonl":
        _use_jsonl(monkeypatch, repo_tmp_path)
    else:
        _use_sqlite(monkeypatch, repo_tmp_path)

    note = "返事は日本語で"
    source_id = marker_source_id(note)
    first = long_memory.save_long_memory(note, source="tool")
    assert first["saved"] is True

    dup = long_memory.save_long_memory(note, source="marker", source_id=source_id)
    assert dup["saved"] is False
    assert dup["reason"] == "duplicate"

    assert long_memory.delete_long_memory_by_id(first["memory_id"]) is True

    replay = long_memory.save_long_memory(note, source="marker", source_id=source_id)
    assert replay["saved"] is False
    assert replay["reason"] == "deleted"
    assert long_memory.load_long_memory_records() == []


@pytest.mark.parametrize("backend", ["jsonl", "sqlite"])
def test_duplicate_detection_is_scoped_by_project(
    backend: str, repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.tools import long_memory

    if backend == "jsonl":
        _use_jsonl(monkeypatch, repo_tmp_path)
    else:
        _use_sqlite(monkeypatch, repo_tmp_path)

    p1 = long_memory.save_long_memory("use pytest", source="tool", project="p1")
    assert p1["saved"] is True
    p2 = long_memory.save_long_memory("use pytest", source="tool", project="p2")
    assert p2["saved"] is True
    assert p2["memory_id"] != p1["memory_id"]

    again = long_memory.save_long_memory("use pytest", source="tool", project="p1")
    assert again["saved"] is False
    assert again["reason"] == "duplicate"
    assert again["memory_id"] == p1["memory_id"]
    assert len(long_memory.load_long_memory_records()) == 2


@pytest.mark.parametrize("backend", ["jsonl", "sqlite"])
def test_background_save_cannot_resurrect_forgotten_note(
    backend: str, repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.tools import long_memory

    if backend == "jsonl":
        _use_jsonl(monkeypatch, repo_tmp_path)
    else:
        _use_sqlite(monkeypatch, repo_tmp_path)

    first = long_memory.save_long_memory("住所は京都市", source="tool")
    assert first["saved"] is True
    assert long_memory.delete_long_memory_by_id(first["memory_id"]) is True

    # A background re-learn from old logs must not bring the note back,
    # even under a fresh source_id.
    relearn = long_memory.save_long_memory(
        "住所は京都市", source="consolidation", source_id="consolidation:other"
    )
    assert relearn["saved"] is False
    assert relearn["reason"] == "deleted"
    assert long_memory.load_long_memory_records() == []

    # A fresh in-conversation save is new intent, not a re-learn.
    restated = long_memory.save_long_memory("住所は京都市", source="tool")
    assert restated["saved"] is True


@pytest.mark.parametrize("backend", ["jsonl", "sqlite"])
def test_replay_save_cannot_resurrect_forgotten_note(
    backend: str, repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.tools import long_memory

    if backend == "jsonl":
        _use_jsonl(monkeypatch, repo_tmp_path)
    else:
        _use_sqlite(monkeypatch, repo_tmp_path)

    first = long_memory.save_long_memory(
        "好物は抹茶", source="consolidation", source_id="consolidation:x"
    )
    assert first["saved"] is True
    # The identical marker is only a duplicate: the record keeps the
    # consolidation source_id, so the marker leaves no provenance that
    # a later tombstone could be matched against.
    dup = long_memory.save_long_memory("好物は抹茶", source="marker", source_id="mk:1")
    assert dup["reason"] == "duplicate"
    assert long_memory.delete_long_memory_by_id(first["memory_id"]) is True

    # A history-rewrite replay of that marker must stay forgotten.
    replay = long_memory.save_long_memory(
        "好物は抹茶", source="marker", source_id="mk:1", replay=True
    )
    assert replay["saved"] is False
    assert replay["reason"] == "deleted"
    assert long_memory.load_long_memory_records() == []

    # The same marker as a new message is fresh intent and saves.
    fresh = long_memory.save_long_memory(
        "好物は抹茶", source="marker", source_id="mk:1"
    )
    assert fresh["saved"] is True


def test_forgotten_note_keys_exclude_scoped_rows(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Scoped (Web) tombstones carry an owner_id; the local forget
    # boundary must only contain local tombstones.
    import time as _time

    from uagent.runtime.memory_store import open_memory_store
    from uagent.tools import long_memory

    _use_sqlite(monkeypatch, repo_tmp_path)
    saved = long_memory.save_long_memory("ローカルの忘却メモ", source="tool")
    assert saved["saved"] is True
    assert long_memory.delete_long_memory_by_id(saved["memory_id"]) is True

    store = open_memory_store(str(repo_tmp_path / "memory.sqlite3"))
    try:
        now = _time.time()
        store.db.execute(
            "INSERT INTO memories(memory_id, created_at, updated_at, note, "
            "owner, owner_id, project, audience_type, audience_id, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'personal', ?, 'deleted')",
            (
                "scopedtombstone1",
                now,
                now,
                "スコープ側の忘却メモ",
                "alice",
                "alice",
                "demo",
                "alice",
            ),
        )
        store.db.commit()
    finally:
        store.close()

    keys = long_memory.forgotten_note_keys()
    assert long_memory.note_key_for("ローカルの忘却メモ") in keys
    assert long_memory.note_key_for("スコープ側の忘却メモ") not in keys


def test_profile_items_matching_forgotten_notes_are_dropped(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.profile_manager import _drop_forgotten_profile_items
    from uagent.tools import long_memory

    _use_jsonl(monkeypatch, repo_tmp_path)
    saved = long_memory.save_long_memory("テストは pytest を使う", source="tool")
    assert saved["saved"] is True
    assert long_memory.delete_long_memory_by_id(saved["memory_id"]) is True

    profile = _drop_forgotten_profile_items(
        {
            "preferences": ["テストは pytest を使う", "エディタは vim を使う"],
            "constraints": ["テストは pytest を使う"],
        }
    )
    assert profile["preferences"] == ["エディタは vim を使う"]
    assert profile["constraints"] == []


def test_profile_forget_filter_does_not_apply_to_web_principals(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The forget boundary is built from the LOCAL store's tombstones;
    # it must not filter a Web principal's profile learning.
    from uagent.profile_manager import _drop_forgotten_profile_items
    from uagent.tools import long_memory

    _use_jsonl(monkeypatch, repo_tmp_path)
    saved = long_memory.save_long_memory("テストは pytest を使う", source="tool")
    assert saved["saved"] is True
    assert long_memory.delete_long_memory_by_id(saved["memory_id"]) is True

    profile = {"preferences": ["テストは pytest を使う"], "constraints": []}
    assert _drop_forgotten_profile_items(profile, "alice")["preferences"] == [
        "テストは pytest を使う"
    ]
    assert _drop_forgotten_profile_items(profile)["preferences"] == []


def test_scoped_marker_dedup_ignores_granted_notes(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A note shared with the principal through a read grant is readable
    # but is not the principal's own record: it must not block the
    # principal's own marker save of the same text.
    from uagent.runtime.identity_context import TurnContext, bind_turn_context
    from uagent.runtime.memory_access import MemoryAccessContext, ScopedMemoryStore
    from uagent.runtime.memory_store import open_memory_store
    from uagent.runtime.session_store import SessionStore

    _use_sqlite(monkeypatch, repo_tmp_path)
    memory_store = open_memory_store(str(repo_tmp_path / "memory.sqlite3"))
    try:
        bob = ScopedMemoryStore(
            memory_store,
            MemoryAccessContext(
                principal_id="bob",
                project_id="demo",
                authenticated=True,
                private_session=True,
            ),
        )
        bob_record = bob.append("会議は月曜10時")
        bob.share(str(bob_record["memory_id"]), "alice", expected_revision=1)
    finally:
        memory_store.close()

    store = SessionStore(repo_tmp_path / "sessions.sqlite3")
    session = store.create_session(project="demo", entry_point="web")
    turn = TurnContext(
        principal_id="alice",
        room_id="room-1",
        project_id="demo",
        session_id=session.session_id,
        entry_point="web",
        authenticated=True,
        authn_kind="oidc",
        private_session=True,
        server_bound_project=True,
    )
    with bind_turn_context(turn):
        store.append_message(session.session_id, "user", "remember: 会議は月曜10時")
    store.close()

    memory_store = open_memory_store(str(repo_tmp_path / "memory.sqlite3"))
    try:
        rows = memory_store.db.execute(
            "SELECT owner_id, note FROM memories WHERE note = '会議は月曜10時'"
        ).fetchall()
    finally:
        memory_store.close()
    assert {str(dict(row)["owner_id"]) for row in rows} == {"bob", "alice"}


def test_marker_not_saved_for_non_local_web_turn(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Marker saves land in the legacy unscoped store (owner = the
    # server's OS login), so an authenticated non-local Web turn must
    # not trigger one; the local identity still saves as before.
    from uagent.runtime.identity_context import TurnContext, bind_turn_context
    from uagent.runtime.memory_marker import save_memory_marker
    from uagent.runtime.session_store import SessionStore
    from uagent.tools import long_memory

    _use_jsonl(monkeypatch, repo_tmp_path)
    store = SessionStore(repo_tmp_path / "sessions.sqlite3")
    session = store.create_session(project="demo", entry_point="web")

    web_turn = TurnContext(
        principal_id="alice",
        room_id="room-1",
        project_id="demo",
        session_id=session.session_id,
        entry_point="web",
        authenticated=True,
        authn_kind="oidc",
        server_bound_project=True,
    )
    with bind_turn_context(web_turn):
        assert save_memory_marker("remember: リモートからのメモ") is None
        store.append_message(session.session_id, "user", "remember: リモートからのメモ")
    assert long_memory.load_long_memory_records() == []

    local_turn = TurnContext(
        principal_id="local",
        room_id="",
        project_id="demo",
        session_id=session.session_id,
        entry_point="web",
        authenticated=True,
        authn_kind="local",
    )
    with bind_turn_context(local_turn):
        store.append_message(session.session_id, "user", "remember: ローカルのメモ")
    records = long_memory.load_long_memory_records()
    assert [str(r.get("note")) for r in records] == ["ローカルのメモ"]
    store.close()


def test_marker_saved_to_scoped_memory_for_private_web_turn(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A non-local Web principal in a private session saves markers into
    # their own scoped personal memory — never into the local owner's
    # unscoped records.
    from uagent.runtime.identity_context import TurnContext, bind_turn_context
    from uagent.runtime.memory_access import MemoryAccessContext, ScopedMemoryStore
    from uagent.runtime.memory_store import open_memory_store
    from uagent.runtime.session_store import SessionStore
    from uagent.tools import long_memory

    _use_sqlite(monkeypatch, repo_tmp_path)
    store = SessionStore(repo_tmp_path / "sessions.sqlite3")
    session = store.create_session(project="demo", entry_point="web")

    def _turn(private: bool) -> TurnContext:
        return TurnContext(
            principal_id="alice",
            room_id="room-1",
            project_id="demo",
            session_id=session.session_id,
            entry_point="web",
            authenticated=True,
            authn_kind="oidc",
            private_session=private,
            server_bound_project=True,
        )

    def _scoped_rows() -> list[dict]:
        memory_store = open_memory_store(str(repo_tmp_path / "memory.sqlite3"))
        try:
            rows = memory_store.db.execute(
                "SELECT note, owner, owner_id, audience_type, status "
                "FROM memories WHERE owner_id = 'alice'"
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            memory_store.close()

    with bind_turn_context(_turn(private=True)):
        store.append_message(session.session_id, "user", "remember: 会議は月曜10時")
        # A duplicate marker in the same scope saves nothing new.
        store.append_message(session.session_id, "user", "remember: 会議は月曜10時")
    rows = _scoped_rows()
    assert len(rows) == 1
    assert rows[0]["note"] == "会議は月曜10時"
    assert rows[0]["audience_type"] == "personal"
    assert rows[0]["status"] == "active"

    # The scoped store forgets by hard deletion (its own semantics):
    # the row is gone, and a later marker saves afresh, exactly like
    # re-stating the fact. The local forget boundary is unaffected.
    memory_store = open_memory_store(str(repo_tmp_path / "memory.sqlite3"))
    try:
        scoped = ScopedMemoryStore(
            memory_store,
            MemoryAccessContext(
                principal_id="alice",
                project_id="demo",
                authenticated=True,
                private_session=True,
            ),
        )
        record = scoped.records()[0]
        scoped.forget(str(record["memory_id"]), expected_revision=1)
    finally:
        memory_store.close()
    assert _scoped_rows() == []
    with bind_turn_context(_turn(private=True)):
        store.append_message(session.session_id, "user", "remember: 会議は月曜10時")
    rows = _scoped_rows()
    assert len(rows) == 1
    assert rows[0]["status"] == "active"

    # A room (non-private) turn has no personal store to write to.
    with bind_turn_context(_turn(private=False)):
        store.append_message(session.session_id, "user", "remember: 部屋のメモ")
    assert all(r["note"] != "部屋のメモ" for r in _scoped_rows())
    assert long_memory.forgotten_note_keys() == set()
    store.close()


@pytest.mark.parametrize("backend", ["jsonl", "sqlite"])
def test_source_id_match_is_scoped_to_project(
    backend: str, repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A source_id identifies one origin within one owner/project scope:
    # the same marked text in another project is a different note, not
    # a replay of the first project's (possibly forgotten) record.
    from uagent.tools import long_memory

    if backend == "jsonl":
        _use_jsonl(monkeypatch, repo_tmp_path)
    else:
        _use_sqlite(monkeypatch, repo_tmp_path)

    first = long_memory.save_long_memory(
        "同じ文面のメモ", project="proj-a", source="marker", source_id="marker:abc"
    )
    assert first["saved"] is True
    assert long_memory.delete_long_memory_by_id(first["memory_id"]) is True

    again_a = long_memory.save_long_memory(
        "同じ文面のメモ", project="proj-a", source="marker", source_id="marker:abc"
    )
    assert again_a["saved"] is False
    assert again_a["reason"] == "deleted"

    in_b = long_memory.save_long_memory(
        "同じ文面のメモ", project="proj-b", source="marker", source_id="marker:abc"
    )
    assert in_b["saved"] is True


def test_scoped_marker_not_resurrected_by_history_rewrite(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The scoped store forgets by hard deletion, so a history rewrite
    # must not re-fire the marker save: there is no tombstone left to
    # block the re-scan.
    from uagent.runtime.identity_context import TurnContext, bind_turn_context
    from uagent.runtime.memory_access import MemoryAccessContext, ScopedMemoryStore
    from uagent.runtime.memory_store import open_memory_store
    from uagent.runtime.session_store import SessionStore

    _use_sqlite(monkeypatch, repo_tmp_path)
    store = SessionStore(repo_tmp_path / "sessions.sqlite3")
    session = store.create_session(project="demo", entry_point="web")
    turn = TurnContext(
        principal_id="alice",
        room_id="room-1",
        project_id="demo",
        session_id=session.session_id,
        entry_point="web",
        authenticated=True,
        authn_kind="oidc",
        private_session=True,
        server_bound_project=True,
    )

    def _scoped_notes() -> list[str]:
        memory_store = open_memory_store(str(repo_tmp_path / "memory.sqlite3"))
        try:
            rows = memory_store.db.execute(
                "SELECT note FROM memories WHERE owner_id = 'alice'"
            ).fetchall()
            return [str(dict(row)["note"]) for row in rows]
        finally:
            memory_store.close()

    with bind_turn_context(turn):
        store.append_message(session.session_id, "user", "remember: 会議は月曜10時")
    assert _scoped_notes() == ["会議は月曜10時"]

    memory_store = open_memory_store(str(repo_tmp_path / "memory.sqlite3"))
    try:
        scoped = ScopedMemoryStore(
            memory_store,
            MemoryAccessContext(
                principal_id="alice",
                project_id="demo",
                authenticated=True,
                private_session=True,
            ),
        )
        record = scoped.records()[0]
        scoped.forget(str(record["memory_id"]), expected_revision=1)
    finally:
        memory_store.close()
    assert _scoped_notes() == []

    with bind_turn_context(turn):
        store.replace_messages(
            session.session_id,
            [{"role": "user", "content": "remember: 会議は月曜10時"}],
        )
    assert _scoped_notes() == []
    store.close()


@pytest.mark.parametrize("backend", ["jsonl", "sqlite"])
def test_duplicate_detection_keeps_meaningful_punctuation(
    backend: str, repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.tools import long_memory

    if backend == "jsonl":
        _use_jsonl(monkeypatch, repo_tmp_path)
    else:
        _use_sqlite(monkeypatch, repo_tmp_path)

    first = long_memory.save_long_memory("Do not delete /tmp/a-b", source="tool")
    assert first["saved"] is True
    # Differing only in punctuation inside the text: a different note.
    second = long_memory.save_long_memory("Do not delete /tmp/ab", source="tool")
    assert second["saved"] is True
    assert second["memory_id"] != first["memory_id"]

    # Trailing sentence punctuation alone still counts as a duplicate.
    note = long_memory.save_long_memory("返事は日本語で", source="tool")
    assert note["saved"] is True
    dotted = long_memory.save_long_memory("返事は日本語で。", source="tool")
    assert dotted["saved"] is False
    assert dotted["reason"] == "duplicate"
    assert dotted["memory_id"] == note["memory_id"]
    assert len(long_memory.load_long_memory_records()) == 3


def test_legacy_jsonl_records_stay_editable_by_index(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from uagent.tools import long_memory

    _use_jsonl(monkeypatch, repo_tmp_path)
    memory_file = repo_tmp_path / "mem.jsonl"
    memory_file.write_text(
        json.dumps({"ts": 1700000000.0, "note": "古いメモ1"})
        + "\n"
        + json.dumps({"ts": 1700000100.0, "note": "古いメモ2"})
        + "\n",
        encoding="utf-8",
    )

    assert long_memory.update_long_memory_entry(1, "書き換えたメモ2") is True
    records = long_memory.load_long_memory_records()
    assert [str(r.get("note")) for r in records] == ["古いメモ1", "書き換えたメモ2"]
    assert str(records[1].get("memory_id") or "").startswith("legacy-jsonl-")

    assert long_memory.delete_long_memory_entry(0) is True
    records = long_memory.load_long_memory_records()
    assert [str(r.get("note")) for r in records] == ["書き換えたメモ2"]
    deleted = long_memory.list_deleted_long_memory_records()
    assert [str(r.get("note")) for r in deleted] == ["古いメモ1"]


def test_tool_save_notice_queue_is_bounded(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.tools import long_memory

    _use_jsonl(monkeypatch, repo_tmp_path)
    long_memory.pop_pending_tool_save_notices()
    monkeypatch.setattr(long_memory, "_MAX_PENDING_TOOL_SAVE_NOTICES", 3)
    for index in range(5):
        long_memory._queue_tool_save_notice(f"メモ {index}")
    # The oldest notices are dropped; the newest are kept in order.
    assert long_memory.pop_pending_tool_save_notices() == [
        "メモ 2",
        "メモ 3",
        "メモ 4",
    ]


def test_tool_save_notice_queue_survives_concurrent_drains(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from uagent.runtime.identity_context import TurnContext, bind_turn_context
    from uagent.tools import long_memory

    _use_jsonl(monkeypatch, repo_tmp_path)
    long_memory.pop_pending_tool_save_notices()
    monkeypatch.setattr(long_memory, "_MAX_PENDING_TOOL_SAVE_NOTICES", 100000)
    web_turn = TurnContext(
        principal_id="alice",
        room_id="room-1",
        project_id="demo",
        session_id="s1",
        entry_point="web",
        authenticated=True,
        authn_kind="oidc",
        server_bound_project=True,
    )
    per_thread = 500
    writers = 4
    stop = threading.Event()

    def _write(worker: int) -> None:
        for index in range(per_thread):
            long_memory._queue_tool_save_notice(f"{worker}-{index}")

    def _drain_other_room() -> None:
        # Another room keeps draining its own (empty) share while the
        # local writers queue: no local notice may be lost.
        with bind_turn_context(web_turn):
            while not stop.is_set():
                long_memory.pop_pending_tool_save_notices()

    drainer = threading.Thread(target=_drain_other_room)
    drainer.start()
    threads = [threading.Thread(target=_write, args=(w,)) for w in range(writers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    stop.set()
    drainer.join()
    assert len(long_memory.pop_pending_tool_save_notices()) == per_thread * writers


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("覚えておいて、git push は確認してから", "git push は確認してから"),
        ("覚えて：日本語で答える", "日本語で答える"),
        ("覚えておいてね、締切は金曜", "締切は金曜"),
        ("覚えといて\u3000会議は火曜", "会議は火曜"),
        ("覚えておいてください、本番は触らない", "本番は触らない"),
        ("Remember that tests run with pytest", "tests run with pytest"),
        ("please remember that CI is slow", "CI is slow"),
        # Questions and look-alikes are not requests to remember.
        ("覚えてる？", None),
        ("覚えていますか", None),
        ("覚えて、昨日のバグ直したよね？", None),
        ("覚えておいて", None),
        ("覚えてよ", None),
        ("remember that bug we fixed?", None),
        ("remembering things", None),
        ("今日のこと覚えておいて、あとで聞く", None),
        # A bare "please remember:" keeps its no-marker meaning.
        ("please remember: use pytest", None),
    ],
)
def test_natural_remember_phrases(content: str, expected: str | None) -> None:
    from uagent.runtime.memory_marker import extract_memory_marker

    assert extract_memory_marker(content) == expected


def test_natural_phrase_matching_ignores_the_ui_locale(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uagent.runtime.memory_marker import extract_memory_marker

    for lang in ("en", "ja", "fr"):
        monkeypatch.setenv("UAGENT_LANG", lang)
        monkeypatch.setenv("LANG", f"{lang}.UTF-8")
        assert extract_memory_marker("覚えて：締切は金曜") == "締切は金曜"
        assert extract_memory_marker("remember that CI is slow") == "CI is slow"


def test_natural_phrase_saves_immediately_through_the_store(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.session_store import SessionStore
    from uagent.tools import long_memory

    _use_jsonl(monkeypatch, repo_tmp_path)
    store = SessionStore(repo_tmp_path / "sessions.sqlite3")
    session = store.create_session(project="agentcli", entry_point="cli")
    store.append_message(session.session_id, "user", "覚えておいて、締切は金曜")
    notes = [str(r.get("note")) for r in long_memory.load_long_memory_records()]
    assert "締切は金曜" in notes
    notices = store.drain_memory_notices()
    assert len(notices) == 1 and "締切は金曜" in notices[0]
    store.close()


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        # 覚える in its request forms: テ-form chains judged by the
        # Janome conjugation shapes, not by string patterns.
        ("締切は金曜を覚えておいてください", "締切は金曜"),
        ("締切は金曜を覚えておいてね", "締切は金曜"),
        ("締切は金曜を覚えておいて", "締切は金曜"),
        ("締切は金曜を覚えといてね", "締切は金曜"),
        ("締切は金曜を覚えといて", "締切は金曜"),
        ("締切は金曜を覚えてください", "締切は金曜"),
        ("締切は金曜を覚えてね", "締切は金曜"),
        ("締切は金曜を覚えて", "締切は金曜"),
        ("会議の日程を覚えておいてくださいね", "会議の日程"),
        # A manner adverb between the を and the verb carries no
        # content of its own, so the note still saves.
        ("パスワードをしっかり覚えておいて", "パスワード"),
        # 記憶する (サ変) in its request forms.
        ("締切は金曜を記憶してください", "締切は金曜"),
        ("締切は金曜を記憶して", "締切は金曜"),
        ("締切は金曜を記憶しておいて", "締切は金曜"),
        # 忘れる only in its 〜ないで form.
        ("締切は金曜を忘れないでください", "締切は金曜"),
        ("締切は金曜を忘れないで", "締切は金曜"),
        ("締切は金曜を忘れないでね", "締切は金曜"),
        # A trailing 。 is fine, and only the closing sentence of a
        # multi-sentence message is judged.
        ("締切は金曜を覚えておいて。", "締切は金曜"),
        ("明日は雨らしい。締切は金曜を覚えておいて", "締切は金曜"),
        ("明日は雨らしい。締切は金曜を覚えておいて。", "締切は金曜"),
        # The note is what precedes the を the verb governs, even
        # when an earlier を belongs to another verb inside the note.
        ("AをBに渡すことを覚えておいて", "AをBに渡すこと"),
        # Punctuation inside a URL or another literal run is not a
        # sentence boundary: the note keeps the whole literal.
        (
            "検索URLはhttps://example.com/?q=pythonを覚えておいて",
            "検索URLはhttps://example.com/?q=python",
        ),
        ("パスワードはa?bを覚えておいて", "パスワードはa?b"),
        # Punctuation inside brackets is not a sentence boundary
        # either: the note keeps the whole quotation.
        ("「何時？」という質問を覚えておいて", "「何時？」という質問"),
        ("合言葉は「開け！ゴマ」を覚えておいて", "合言葉は「開け！ゴマ」"),
        # Brackets are recognised by Unicode punctuation category,
        # not by an enumerated list of pairs: every bracket kind
        # keeps the punctuation inside it.
        ("合言葉は【開け！ゴマ】を覚えておいて", "合言葉は【開け！ゴマ】"),
        ("合言葉は[Hello! world]を覚えておいて", "合言葉は[Hello! world]"),
        ("合言葉は〈開け！ゴマ〉を覚えておいて", "合言葉は〈開け！ゴマ〉"),
        # A bracket that never closes fails the message the same way.
        ("合言葉は【開け！ゴマを覚えておいて", None),
        # Quotation marks count the same way: “” are Pi/Pf and
        # ‘’ are Pi/Pf, not Ps/Pe, so the punctuation inside them
        # is not a sentence boundary either.
        ("合言葉は“Hello! world”を覚えておいて", "合言葉は“Hello! world”"),
        ("合言葉は‘開け！ゴマ’を覚えておいて", "合言葉は‘開け！ゴマ’"),
        # A quotation mark that never closes fails the message too.
        ("合言葉は“Helloを覚えておいて", None),
        # The same holds inside ASCII double quotes: the ! and the
        # space after it are part of the quoted literal.
        ('合言葉は"Hello! world"を覚えておいて', '合言葉は"Hello! world"'),
        ('合言葉は"開け！ゴマ"を覚えておいて', '合言葉は"開け！ゴマ"'),
        # A quote that never closes leaves the note unbalanced, so
        # the cut-off fragment is not saved.
        ('合言葉は"Helloを覚えておいて', None),
        # One delimiter rule covers Markdown code spans too: the
        # punctuation inside backticks is part of the literal, not
        # a sentence boundary.
        (
            "挨拶は`Hello! wonderful world`を覚えておいて",
            "挨拶は`Hello! wonderful world`",
        ),
        ("合言葉は`開け。ゴマ`を覚えておいて", "合言葉は`開け。ゴマ`"),
        # A code span that never closes leaves a delimiter open, so
        # the cut-off fragment is not saved either.
        ("合言葉は`Helloを覚えておいて", None),
        # A request that only points at earlier context carries no
        # content in its own sentence, so the marker never saves
        # it — not even when the content sits in the sentences
        # before it. The sentence right before the request is not
        # always what the request points at (it can be a greeting,
        # a reaction, or a lead-in to what follows), and joining
        # sentences risks changing the content itself, so resolving
        # the reference is left to the agent's memory tools.
        ("これを覚えておいて", None),
        ("私の誕生日は5月3日です。それを覚えておいて", None),
        ("住所は大阪だよ。これを覚えておいて", None),
        ("住所は大阪です。この情報を覚えておいて", None),
        (
            "内線は03-1234\n5678は予備\nこれを覚えておいて",
            None,
        ),
        (
            "誕生日: 5/3\n住所: 大阪\nこれを覚えておいて",
            None,
        ),
        ("ありがとう。これを覚えておいて", None),
        ("なるほど、わかりやすい！この内容を覚えておいて", None),
        ("これとそれ。これを覚えておいて", None),
        ("締切は金曜？これを覚えておいて", None),
        # The pointing check is structural, not a list of words: a
        # bare noun phrase carrying a demonstrative (a pronoun of
        # the こそあど series, or この/その/あの/どの plus a noun)
        # is reference only, whatever noun the demonstrative carries.
        ("このことを覚えておいて", None),
        ("そのことを覚えておいて", None),
        ("この内容を覚えておいて", None),
        ("この情報を覚えておいて", None),
        ("この会話を覚えておいて", None),
        ("これ全部を覚えておいて", None),
        ("これらのことを覚えておいて", None),
        ("ここまでの内容を覚えておいて", None),
        ("、これを覚えておいて", None),
        ("じゃあこれを覚えておいて", None),
        # A phrase with no demonstrative is an ordinary note under
        # the structural rule, even when it sounds like pointing:
        # the word lists that used to catch these are gone, so the
        # rule stays predictable instead of growing a word at a time.
        ("上の内容を覚えておいてください", "上の内容"),
        ("以下の内容を覚えておいて", "以下の内容"),
        ("以下のことを覚えておいて", "以下のこと"),
        ("上記を覚えておいて", "上記"),
        ("上記の内容を覚えておいて", "上記の内容"),
        ("さっきの話を覚えておいて", "さっきの話"),
        ("今言ったことを覚えておいて", "今言ったこと"),
        ("今のことを覚えておいて", "今のこと"),
        ("次のことを覚えておいて", "次のこと"),
        ("あと、これも含めて全部を覚えておいて", "あと、これも含めて全部"),
        (
            "住所は大阪。電話は06-1234。両方を覚えておいてください。",
            "両方",
        ),
        ("これとそれ。両方を覚えておいてください", "両方"),
        # A pointing word next to a real content word still saves.
        ("この店は月曜休みを覚えておいて", "この店は月曜休み"),
        ("さっきの店は月曜休みを覚えておいて", "さっきの店は月曜休み"),
        ("今言った締切は金曜を覚えておいて", "今言った締切は金曜"),
        # Dictionary-form statements are the user talking, not asking.
        ("締切は金曜を覚える", None),
        ("締切は金曜を記憶する", None),
        ("締切は金曜を覚えます", None),
        ("締切は金曜を記憶します", None),
        ("締切は金曜を覚えている", None),
        ("締切は金曜を覚えておく", None),
        ("締切は金曜を覚えてほしい", None),
        # くださる in its 基本形 is a statement about what someone
        # does, not the imperative ください: it must not match even
        # though the base form is the same.
        ("先生は私の名前を覚えてくださる", None),
        ("締切は金曜を覚えてくださる", None),
        ("締切は金曜を忘れないでくださる", None),
        # 忘れる outside 〜ないで: a plain negative statement, and
        # the テ-form, which asks for the note to be forgotten.
        ("締切は金曜を忘れる", None),
        ("締切は金曜を忘れない", None),
        ("締切は金曜を忘れて", None),
        ("締切は金曜を忘れておいて", None),
        # Questions never match.
        ("締切は金曜を覚えてる？", None),
        ("締切は金曜を覚えておいて？", None),
        # The imperative must close the message: a clause or another
        # sentence after it makes it a mention in passing.
        ("締切は金曜を覚えておいて、あとで確認する", None),
        ("締切は金曜を覚えておいて。あとで確認する", None),
        # The を here belongs to かけた; the closing 覚えておいて
        # has no object of its own.
        ("鍵をかけたか覚えておいて", None),
        # A complement after the を (XをYと覚える) is part of what
        # must be remembered: keeping only the text before the を
        # would pin a truncated note, so these do not save here and
        # are left to the agent's memory tools.
        ("私の誕生日を5月3日と覚えておいて", None),
        ("締切を金曜と覚えておいて", None),
        ("締切を金曜と記憶しておいて", None),
        ("名前をタロウと覚えておいてください", None),
        # No object at all.
        ("覚えておいて", None),
        ("を覚えておいて", None),
    ],
)
def test_janome_sentence_final_remember_phrases(
    content: str, expected: str | None
) -> None:
    from uagent.runtime.memory_marker import extract_memory_marker

    assert extract_memory_marker(content) == expected


def test_janome_sentence_final_phrase_saves_immediately_through_the_store(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.session_store import SessionStore
    from uagent.tools import long_memory

    _use_jsonl(monkeypatch, repo_tmp_path)
    store = SessionStore(repo_tmp_path / "sessions.sqlite3")
    session = store.create_session(project="agentcli", entry_point="cli")
    store.append_message(session.session_id, "user", "締切は金曜を覚えておいて")
    records = long_memory.load_long_memory_records()
    marked = [r for r in records if str(r.get("note")) == "締切は金曜"]
    assert len(marked) == 1
    assert marked[0].get("source") == "marker"
    notices = store.drain_memory_notices()
    assert len(notices) == 1 and "締切は金曜" in notices[0]
    store.close()


def test_janome_sentence_final_phrase_is_not_saved_on_history_replay(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A sentence-final request written before this shape existed was
    # never saved at write time. A history rewrite re-scans old
    # messages, and that re-scan must not save it then: the agent may
    # have saved a paraphrase that the user has since forgotten, and
    # the rewrite would otherwise bring the content back, pinned.
    from uagent.runtime.memory_marker import save_memory_marker
    from uagent.runtime.session_store import SessionStore
    from uagent.tools import long_memory

    _use_jsonl(monkeypatch, repo_tmp_path)
    assert (
        save_memory_marker("締切は金曜を覚えておいて", allow_scoped=False, replay=True)
        is None
    )
    store = SessionStore(repo_tmp_path / "sessions.sqlite3")
    session = store.create_session(project="agentcli", entry_point="cli")
    store.replace_messages(
        session.session_id,
        [{"role": "user", "content": "締切は金曜を覚えておいて"}],
    )
    assert long_memory.load_long_memory_records() == []
    assert store.drain_memory_notices() == []
    # The same text written as a new message is fresh intent and saves.
    store.append_message(session.session_id, "user", "締切は金曜を覚えておいて")
    assert [str(r.get("note")) for r in long_memory.load_long_memory_records()] == [
        "締切は金曜"
    ]
    store.close()
