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
def test_save_refuses_what_session_redaction_masks(
    backend: str, repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The memory screen is the session redaction rule, on every path.

    Forms that redact_sensitive masks out of conversation records
    (labelled assignments, bearer tokens, connection-string
    passwords, Japanese labels) must be refused as secrets here too;
    they used to slip through the narrower memory-only check.
    """
    from uagent.runtime.memory_consolidation import save_consolidation_notes
    from uagent.tools import long_memory

    if backend == "jsonl":
        _use_jsonl(monkeypatch, repo_tmp_path)
    else:
        _use_sqlite(monkeypatch, repo_tmp_path)

    refused = [
        "deploy token = abcdef123456",
        "Authorization: Bearer abcdef1234567890",
        "postgres://bob:pa55word@db/x",
        "パスワード: hunter2secret",
        "暗証番号: 1234",
    ]
    for note in refused:
        result = long_memory.save_long_memory(note, source="tool")
        assert result["saved"] is False, note
        assert result["reason"] == "secret", note
        # The consolidation path shares the same checked save.
        assert save_consolidation_notes([note]) == 0, note

    # A value-free mention still saves, on both paths.
    mention = long_memory.save_long_memory("トークンの更新は毎月1日", source="tool")
    assert mention["saved"] is True
    assert save_consolidation_notes(["会議は毎週月曜10時から"]) == 1

    saved_notes = [
        str(r.get("note") or "") for r in long_memory.load_long_memory_records()
    ]
    for note in refused:
        assert note not in saved_notes


@pytest.mark.parametrize("backend", ["jsonl", "sqlite"])
def test_append_long_memory_refuses_secrets(
    backend: str, repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The legacy append entry point is a write surface too.

    The Web and AG-UI local memory endpoints and
    ``MemoryManager.remember`` go through it, so it refuses secrets
    itself instead of relying on each caller to check first.
    """
    from uagent.tools import long_memory

    if backend == "jsonl":
        _use_jsonl(monkeypatch, repo_tmp_path)
    else:
        _use_sqlite(monkeypatch, repo_tmp_path)

    assert long_memory.append_long_memory("postgres://bob:pa55word@db/x") is False
    assert long_memory.append_long_memory("ordinary note") is True
    saved_notes = [
        str(r.get("note") or "") for r in long_memory.load_long_memory_records()
    ]
    assert saved_notes == ["ordinary note"]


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

    # A mechanical re-fire of the same origin (a history rewrite passes
    # replay=True) must not resurrect a deliberately forgotten note. A
    # fresh statement is a different case: see
    # test_marker_resay_after_delete_saves_as_new_record.
    zombie = long_memory.save_long_memory(
        "マーカー由来のメモ", source="marker", source_id="msg-1", replay=True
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

    # The rewrite re-scan passes replay=True; that is what keeps the
    # forgotten note forgotten here. The same marker as a new message
    # (no replay flag) is fresh intent and saves again — see
    # test_marker_resay_after_delete_saves_as_new_record.
    replay = long_memory.save_long_memory(
        note, source="marker", source_id=source_id, replay=True
    )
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


@pytest.mark.parametrize("backend", ["jsonl", "sqlite"])
def test_marker_resay_after_delete_saves_as_new_record(
    backend: str, repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The note was saved by a marker, so the tombstone carries the
    # marker's own content-derived source_id. Re-stating the same text
    # as a new message is fresh intent: it saves as a NEW record that
    # does not inherit the tombstone's source_id, while the tombstone
    # keeps blocking replays and background re-learning.
    from uagent.runtime.memory_marker import marker_source_id
    from uagent.tools import long_memory

    if backend == "jsonl":
        _use_jsonl(monkeypatch, repo_tmp_path)
    else:
        _use_sqlite(monkeypatch, repo_tmp_path)

    note = "勤務先は大阪市"
    source_id = marker_source_id(note)
    first = long_memory.save_long_memory(note, source="marker", source_id=source_id)
    assert first["saved"] is True
    assert long_memory.delete_long_memory_by_id(first["memory_id"]) is True

    replay = long_memory.save_long_memory(
        note, source="marker", source_id=source_id, replay=True
    )
    assert replay["saved"] is False
    assert replay["reason"] == "deleted"
    assert long_memory.load_long_memory_records() == []

    fresh = long_memory.save_long_memory(note, source="marker", source_id=source_id)
    assert fresh["saved"] is True
    assert fresh["memory_id"] != first["memory_id"]

    records = long_memory.load_long_memory_records()
    assert len(records) == 1
    record = records[0]
    assert str(record.get("note")) == note
    assert record.get("source") == "marker"
    assert record.get("pinned")
    # The used source_id stays with the tombstone; the new record
    # must not reuse it.
    assert str(record.get("source_id") or "") != source_id
    assert not str(record.get("source_id") or "")

    # The tombstone still fences the old statement: another replay is
    # refused, and a background re-learn of the same text is refused
    # with it (the live record is the fresh one, not a resurrection).
    replay2 = long_memory.save_long_memory(
        note, source="marker", source_id=source_id, replay=True
    )
    assert replay2["saved"] is False
    assert replay2["reason"] == "deleted"
    relearn = long_memory.save_long_memory(
        note, source="consolidation", source_id="consolidation:resay"
    )
    assert relearn["saved"] is False
    assert relearn["reason"] == "deleted"
    assert len(long_memory.load_long_memory_records()) == 1


@pytest.mark.parametrize("backend", ["jsonl", "sqlite"])
def test_marker_resay_after_supersede_saves_as_new_record(
    backend: str, repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The note was saved by a marker, then a tool save replaced it
    # with a correction, leaving the marker record superseded.
    # Re-stating the original text as a new message is still fresh
    # intent: a deliberate re-statement outranks the earlier
    # correction, so it saves as a NEW record, and the correction
    # stays active alongside it. The superseded record keeps
    # blocking replays and background re-learning of the old
    # statement.
    from uagent.runtime.memory_marker import marker_source_id
    from uagent.tools import long_memory

    if backend == "jsonl":
        _use_jsonl(monkeypatch, repo_tmp_path)
    else:
        _use_sqlite(monkeypatch, repo_tmp_path)

    note = "勤務先は大阪市"
    source_id = marker_source_id(note)
    first = long_memory.save_long_memory(note, source="marker", source_id=source_id)
    assert first["saved"] is True

    correction = long_memory.save_long_memory(
        "勤務先は京都市", source="tool", supersedes_id=first["memory_id"]
    )
    assert correction["saved"] is True
    assert correction["superseded_id"] == first["memory_id"]
    active_notes = {
        str(record.get("note") or "")
        for record in long_memory.load_long_memory_records()
    }
    assert active_notes == {"勤務先は京都市"}

    # A replay of the old marker still stops at the superseded
    # record, and so does a background re-learn of the replaced text.
    replay = long_memory.save_long_memory(
        note, source="marker", source_id=source_id, replay=True
    )
    assert replay["saved"] is False
    assert replay["reason"] == "deleted"
    relearn = long_memory.save_long_memory(
        note, source="consolidation", source_id="consolidation:resay"
    )
    assert relearn["saved"] is False
    assert relearn["reason"] == "deleted"
    assert len(long_memory.load_long_memory_records()) == 1

    # The fresh re-statement saves as a new record that does not
    # inherit the superseded record's source_id; the correction that
    # replaced it is not retired by the re-statement.
    fresh = long_memory.save_long_memory(note, source="marker", source_id=source_id)
    assert fresh["saved"] is True
    assert fresh["memory_id"] != first["memory_id"]
    assert fresh["memory_id"] != correction["memory_id"]

    records = long_memory.load_long_memory_records()
    assert len(records) == 2
    by_id = {str(record.get("memory_id") or ""): record for record in records}
    assert set(by_id) == {fresh["memory_id"], correction["memory_id"]}
    record = by_id[fresh["memory_id"]]
    assert str(record.get("note")) == note
    assert record.get("source") == "marker"
    assert record.get("pinned")
    assert not str(record.get("source_id") or "")

    # The superseded record still fences the old statement: another
    # replay is refused even though the text is live again.
    replay2 = long_memory.save_long_memory(
        note, source="marker", source_id=source_id, replay=True
    )
    assert replay2["saved"] is False
    assert replay2["reason"] == "deleted"
    assert len(long_memory.load_long_memory_records()) == 2


def test_marker_resay_via_store_after_forget(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.session_store import SessionStore
    from uagent.tools import long_memory

    _use_jsonl(monkeypatch, repo_tmp_path)
    store = SessionStore(repo_tmp_path / "sessions.sqlite3")
    session = store.create_session(project="agentcli", entry_point="cli")

    store.append_message(session.session_id, "user", "remember: 返事は日本語で")
    records = long_memory.load_long_memory_records()
    assert len(records) == 1
    first_id = str(records[0].get("memory_id"))
    assert len(store.drain_memory_notices()) == 1

    assert long_memory.delete_long_memory_by_id(first_id) is True

    # A history rewrite neither resurrects the note nor notifies.
    store.replace_messages(
        session.session_id,
        [
            {"role": "user", "content": "remember: 返事は日本語で"},
            {"role": "assistant", "content": "はい"},
        ],
    )
    assert long_memory.load_long_memory_records() == []
    assert store.drain_memory_notices() == []

    # The same marker written as a new message saves again, as a new
    # record, and the save is announced like any marker save.
    store.append_message(session.session_id, "user", "remember: 返事は日本語で")
    records = long_memory.load_long_memory_records()
    assert len(records) == 1
    assert str(records[0].get("memory_id")) != first_id
    notices = store.drain_memory_notices()
    assert len(notices) == 1
    assert "返事は日本語で" in notices[0]
    store.close()


def test_marker_refusal_notices_for_fresh_markers(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime.session_store import SessionStore
    from uagent.tools import long_memory

    _use_jsonl(monkeypatch, repo_tmp_path)
    store = SessionStore(repo_tmp_path / "sessions.sqlite3")
    session = store.create_session(project="agentcli", entry_point="cli")

    # A screened marker (the note looks like a secret) is refused with
    # a one-line reason instead of staying silent.
    store.append_message(
        session.session_id,
        "user",
        "remember: api_key = sk-1234567890abcdefghij",
    )
    assert long_memory.load_long_memory_records() == []
    notices = store.drain_memory_notices()
    assert len(notices) == 1
    assert "not saved" in notices[0] or "保存しませんでした" in notices[0]
    assert "sk-1234567890abcdefghij" not in notices[0]
    assert "api_key" not in notices[0]

    # A too-long marker that also carries a credential is refused as
    # too long (length is checked first), and its notice must not
    # echo the credential either.
    store.append_message(
        session.session_id,
        "user",
        "remember: api_key = sk-1234567890abcdefghij " + "a" * 1100,
    )
    assert long_memory.load_long_memory_records() == []
    notices = store.drain_memory_notices()
    assert len(notices) == 1
    assert "not saved" in notices[0] or "保存しませんでした" in notices[0]
    assert "sk-1234567890abcdefghij" not in notices[0]

    # A bare credential shape (no label) is also masked in the notice.
    store.append_message(
        session.session_id,
        "user",
        "remember: ghp_1234567890abcdefghij1234",
    )
    assert long_memory.load_long_memory_records() == []
    notices = store.drain_memory_notices()
    assert len(notices) == 1
    assert "ghp_1234567890abcdefghij1234" not in notices[0]

    # A repeated marker is announced as already saved, not saved twice
    # and not silently dropped.
    store.append_message(session.session_id, "user", "remember: 色は青")
    assert len(store.drain_memory_notices()) == 1
    store.append_message(session.session_id, "user", "remember: 色は青")
    assert len(long_memory.load_long_memory_records()) == 1
    notices = store.drain_memory_notices()
    assert len(notices) == 1
    assert "already saved" in notices[0] or "既に保存" in notices[0]
    store.close()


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

    # Within the same project the tombstone still blocks a replay of
    # the forgotten record (a fresh statement in that project would
    # save again — the scope question here is the other project).
    again_a = long_memory.save_long_memory(
        "同じ文面のメモ",
        project="proj-a",
        source="marker",
        source_id="marker:abc",
        replay=True,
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


def test_add_long_memory_description_instructs_explicit_remember_requests() -> None:
    from uagent.tools.add_long_memory_tool import TOOL_SPEC

    description = TOOL_SPEC["function"]["description"]
    assert "call this tool in the same turn" in description
    assert "standalone sentence" in description
    assert "ask the user instead of saving" in description
    assert "Never save secrets, even when asked" in description
    note = TOOL_SPEC["function"]["parameters"]["properties"]["note"]["description"]
    assert "language of the conversation" in note
    assert "standalone sentence" in note


def test_add_long_memory_translations_carry_remember_instructions() -> None:
    import json

    import uagent.tools.add_long_memory_tool as tool_module

    data = json.loads(
        Path(tool_module.__file__).with_suffix(".json").read_text(encoding="utf-8")
    )
    assert len(data) == 37
    for locale, block in data.items():
        # Every locale carries the explicit-request instruction (the
        # language-neutral "remember that ..." example is part of it)
        # and a non-empty standalone-note description.
        assert "remember that" in block["tool.description"], locale
        assert block["param.note.description"], locale
    assert "その場でこのツールを呼んで" in data["ja"]["tool.description"]
    assert "独立した文" in data["ja"]["param.note.description"]


def test_consolidation_prompt_prioritizes_explicit_remember_requests() -> None:
    from uagent.runtime.memory_consolidation import _EXTRACTION_PROMPT

    assert "explicitly asked for something to be remembered" in _EXTRACTION_PROMPT
    assert "prioritize that content" in _EXTRACTION_PROMPT


def test_system_prompt_carries_the_remember_instruction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The add_long_memory description is not visible on the first turn
    # (the tool is not initially loaded), so the trigger instruction
    # also lives in the system prompt, and leaves it when the save
    # tools are opted out.
    from uagent.core_impl import prompt

    line = "save it in the same turn with add_long_memory"
    assert line in prompt.get_system_prompt()
    monkeypatch.setenv("UAGENT_SYSTEM_PROMPT", "full")
    assert line in prompt.get_system_prompt()
    monkeypatch.setenv("UAGENT_MEMORY_TOOL_SAVE", "0")
    assert line not in prompt.get_system_prompt()
    monkeypatch.delenv("UAGENT_MEMORY_TOOL_SAVE")
    # Sandboxed sessions hide the tool and tool_load, so the
    # instruction leaves the prompt there too.
    monkeypatch.setattr(prompt._core, "_sandbox_enabled", True, raising=False)
    assert line not in prompt.get_system_prompt()
    monkeypatch.setattr(prompt._core, "_sandbox_enabled", False, raising=False)
    # Embedded mode has no tool_load either; the instruction stays
    # only when the tool was enabled with --enable-tool.
    monkeypatch.setenv("UAGENT_EMBEDDED", "1")
    assert line not in prompt.get_system_prompt()
    from uagent.tools._tool_load_util import pin_tool, unpin_tool

    pin_tool("add_long_memory", reason="test")
    try:
        assert line in prompt.get_system_prompt()
    finally:
        unpin_tool("add_long_memory")


def test_every_language_keeps_the_remember_hint_on_one_line() -> None:
    from gettext import GNUTranslations

    import uagent

    locales = Path(uagent.__file__).parent / "locales"
    files = list(locales.glob("*/LC_MESSAGES/uag.mo"))
    assert len(files) == 38
    for path in files:
        with path.open("rb") as file:
            catalog = GNUTranslations(file)
        (message,) = [
            text
            for text in catalog._catalog.values()
            if isinstance(text, str)
            and "add_long_memory" in text
            and "tool_load" in text
        ]
        assert message.startswith("- ") and message.count("\n") == 1, path
