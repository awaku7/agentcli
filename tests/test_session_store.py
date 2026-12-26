from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace

import pytest

import uagent.runtime.session_store as session_store_module

from uagent.runtime.session_store import (
    SessionStore,
    SessionStoreError,
    normalize_tool_call,
    project_id_from_path,
)


def test_env_opt_in_can_be_disabled_explicitly(monkeypatch, tmp_path):
    monkeypatch.setenv("UAGENT_SESSION_STORE", "0")
    monkeypatch.setenv("UAGENT_SESSION_STORE_PATH", str(tmp_path / "ignored.sqlite3"))

    assert SessionStore.from_environment() is None


def test_env_opt_in_uses_configured_path(monkeypatch, tmp_path):
    db_path = tmp_path / "configured.sqlite3"
    monkeypatch.setenv("UAGENT_SESSION_STORE", "1")
    monkeypatch.setenv("UAGENT_SESSION_STORE_PATH", str(db_path))

    store = SessionStore.from_environment()
    assert store is not None
    session = store.create_session(project="demo", entry_point="cli")
    assert db_path.exists()
    assert store.get_session(session.session_id)["session_id"] == session.session_id


def test_legacy_default_store_is_moved_to_uag(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    legacy = SessionStore(tmp_path / ".uagent" / "sessions.sqlite3")
    session = legacy.create_session(project="legacy", entry_point="test")
    legacy.close()
    monkeypatch.setenv("UAGENT_SESSION_STORE", "1")
    monkeypatch.delenv("UAGENT_SESSION_STORE_PATH", raising=False)

    store = SessionStore.from_environment()
    assert store is not None
    assert (tmp_path / ".uag" / "sessions.sqlite3").exists()
    assert not (tmp_path / ".uagent" / "sessions.sqlite3").exists()
    assert store.get_session(session.session_id)["project"] == "legacy"
    store.close()


def test_current_default_store_wins_and_legacy_is_removed(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    legacy = SessionStore(tmp_path / ".uagent" / "sessions.sqlite3")
    legacy.close()
    current = SessionStore(tmp_path / ".uag" / "sessions.sqlite3")
    current.close()
    monkeypatch.setenv("UAGENT_SESSION_STORE", "1")
    monkeypatch.delenv("UAGENT_SESSION_STORE_PATH", raising=False)

    store = SessionStore.from_environment()
    assert store is not None
    assert not (tmp_path / ".uagent" / "sessions.sqlite3").exists()
    assert (tmp_path / ".uag" / "sessions.sqlite3").exists()
    store.close()


def test_project_id_uses_workspace_directory_name():
    assert project_id_from_path(r"F:\KAIHATSU\agentcli") == "agentcli"
    assert project_id_from_path("/work/demo") == "demo"


def test_normalize_tool_call_supports_openai_and_flat_shapes():
    assert normalize_tool_call(
        {
            "id": "call-1",
            "function": {"name": "read_file", "arguments": '{"filename":"a"}'},
        }
    ) == ("call-1", "read_file", {"filename": "a"})
    assert normalize_tool_call(
        {"id": "call-2", "name": "search", "arguments": {"q": "x"}}
    ) == ("call-2", "search", {"q": "x"})


def test_same_project_name_keeps_distinct_project_keys(tmp_path):
    store = SessionStore(tmp_path / "sessions.sqlite3")
    first = store.create_session(
        project="agentcli", project_path=r"F:\A\agentcli", entry_point="cli"
    )
    second = store.create_session(
        project="agentcli", project_path=r"F:\B\agentcli", entry_point="cli"
    )

    assert first.project_key != second.project_key
    assert store.get_session(first.session_id)["project_path"] == r"F:\A\agentcli"


def test_create_session_has_unique_id_and_can_be_reopened(tmp_path):
    db_path = tmp_path / "sessions.sqlite3"
    store = SessionStore(db_path)

    first = store.create_session(project="demo", entry_point="cli")
    second = store.create_session(project="demo", entry_point="web")

    assert first.session_id != second.session_id
    assert store.get_session(first.session_id)["project"] == "demo"

    reopened = SessionStore(db_path)
    assert reopened.get_session(first.session_id)["entry_point"] == "cli"


def test_touch_session_preserves_created_at_and_updates_last_used_at(tmp_path):
    store = SessionStore(tmp_path / "sessions.sqlite3")
    session = store.create_session(project="demo", entry_point="cli")
    original_created = "2001-02-03 04:05:06"
    original_last_used = "2001-02-03 04:05:06"
    store._execute(
        "UPDATE sessions SET created_at = ?, last_used_at = ? WHERE session_id = ?",
        (original_created, original_last_used, session.session_id),
    )

    store.touch_session(session.session_id)

    row = store.get_session(session.session_id)
    assert row["created_at"] == original_created
    assert row["last_used_at"] != original_last_used


def test_identity_binding_is_stable_and_listable_by_principal(tmp_path):
    store = SessionStore(tmp_path / "sessions.sqlite3")
    alice = store.create_session(project="demo", entry_point="web")
    bob = store.create_session(project="demo", entry_point="web")

    store.bind_identity_context(
        alice.session_id, principal_id="alice", room_id="room-a"
    )
    store.bind_identity_context(bob.session_id, principal_id="bob", room_id="room-b")

    detail = store.get_session(alice.session_id)
    assert detail["principal_id"] == "alice"
    assert detail["room_id"] == "room-a"
    assert [row["session_id"] for row in store.list_sessions(principal_id="alice")] == [
        alice.session_id
    ]
    with pytest.raises(SessionStoreError, match="principal mismatch"):
        store.bind_identity_context(
            alice.session_id, principal_id="bob", room_id="room-a"
        )
    with pytest.raises(SessionStoreError, match="room mismatch"):
        store.bind_identity_context(
            alice.session_id, principal_id="alice", room_id="room-b"
        )


def test_list_sessions_orders_by_last_used_at(tmp_path):
    store = SessionStore(tmp_path / "sessions.sqlite3")
    first = store.create_session(project="demo", entry_point="cli")
    second = store.create_session(project="demo", entry_point="cli")
    store._execute(
        "UPDATE sessions SET created_at = ?, last_used_at = ? WHERE session_id = ?",
        ("2026-09-22 10:00:00", "2026-09-22 10:00:00", first.session_id),
    )
    store._execute(
        "UPDATE sessions SET created_at = ?, last_used_at = ? WHERE session_id = ?",
        ("2026-09-21 10:00:00", "2026-09-22 11:00:00", second.session_id),
    )

    rows = store.list_sessions()

    assert [row["session_id"] for row in rows[:2]] == [
        second.session_id,
        first.session_id,
    ]
    assert rows[0]["created_at"] == "2026-09-21 10:00:00"
    assert rows[0]["last_used_at"] == "2026-09-22 11:00:00"


def _two_sessions_a_older(store):
    ids = []
    for hour in (10, 11):
        session = store.create_session(project="demo", entry_point="cli")
        store.append_message(session.session_id, "user", f"hello {hour}")
        ids.append(session.session_id)
        store._execute(
            "UPDATE sessions SET last_used_at = ? WHERE session_id = ?",
            (f"2026-09-22 {hour}:00:00", session.session_id),
        )
    return ids


@pytest.mark.parametrize("role", ["user", "assistant", "tool"])
def test_a_turn_makes_its_session_the_most_recent(tmp_path, role):
    from uagent.runtime.session_command_service import SessionCommandService

    store = SessionStore(tmp_path / "sessions.sqlite3")
    older, newer = _two_sessions_a_older(store)
    store.append_message(older, role, "again")

    rows = store.list_sessions()

    assert [row["session_id"] for row in rows] == [older, newer]
    plan = SessionCommandService.plan_prune(rows, 1)
    assert [row["session_id"] for row in plan.candidates] == [newer]


def test_starting_uag_does_not_make_a_session_the_most_recent(tmp_path):
    store = SessionStore(tmp_path / "sessions.sqlite3")
    older, newer = _two_sessions_a_older(store)
    store.append_message(older, "system", "[CWD] startup: /tmp")
    assert [row["session_id"] for row in store.list_sessions()] == [newer, older]


def test_an_older_store_gets_the_time_of_the_last_turn_once(tmp_path):
    path = tmp_path / "sessions.sqlite3"
    store = SessionStore(path)
    talked, resumed = _two_sessions_a_older(store)
    store.append_message(talked, "system", "started")
    for role, session_id, when in (
        ("user", talked, "2026-09-22 12:00:00"),
        ("system", talked, "2026-09-22 15:00:00"),
        ("user", resumed, "2026-09-22 09:00:00"),
    ):
        store._execute(
            "UPDATE messages SET created_at = ? WHERE session_id = ? AND role = ?",
            (when, session_id, role),
        )
    store._execute(
        "UPDATE sessions SET last_used_at = ? WHERE session_id = ?",
        ("2026-09-22 10:00:00", talked),
    )
    store._execute("PRAGMA user_version = 1")

    store = SessionStore(path)
    # The last turn, not the system message; and never back in time.
    assert store.get_session(talked)["last_used_at"] == "2026-09-22 12:00:00"
    assert store.get_session(resumed)["last_used_at"] == "2026-09-22 11:00:00"

    store._execute(
        "UPDATE sessions SET last_used_at = ? WHERE session_id = ?",
        ("2026-09-22 10:00:00", talked),
    )
    store = SessionStore(path)
    assert store.get_session(talked)["last_used_at"] == "2026-09-22 10:00:00"


def test_list_sessions_exposes_latest_message_activity(tmp_path):
    store = SessionStore(tmp_path / "sessions.sqlite3")
    session = store.create_session(project="demo", entry_point="cli")
    store._execute(
        "UPDATE sessions SET created_at = ?, last_used_at = ? WHERE session_id = ?",
        ("2001-02-03 04:05:06", "2001-02-03 04:05:06", session.session_id),
    )
    store.append_message(session.session_id, "user", "work resumed much later")

    row = store.list_sessions()[0]

    assert row["created_at"] == "2001-02-03 04:05:06"
    assert row["last_activity_at"] > row["created_at"]


def test_legacy_session_schema_recovers_created_at_and_preserves_last_used(tmp_path):
    db_path = tmp_path / "legacy.sqlite3"
    connection = sqlite3.connect(db_path)
    connection.execute("""
        CREATE TABLE sessions (
            session_id TEXT PRIMARY KEY,
            project TEXT,
            project_key TEXT NOT NULL,
            project_path TEXT,
            entry_point TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """)
    connection.execute("""
        CREATE TABLE messages (
            message_id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            payload_json TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """)
    connection.execute(
        "INSERT INTO sessions(session_id, project, project_key, entry_point, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        ("legacy-1", "demo", "legacy-key", "cli", "2026-09-22 12:00:00"),
    )
    connection.execute(
        "INSERT INTO messages(session_id, role, content, created_at) VALUES (?, ?, ?, ?)",
        ("legacy-1", "user", "yesterday work", "2026-09-21 09:00:00"),
    )
    connection.commit()
    connection.close()

    store = SessionStore(db_path)

    row = store.get_session("legacy-1")
    assert row["created_at"] == "2026-09-21 09:00:00"
    assert row["last_used_at"] == "2026-09-22 12:00:00"


def test_legacy_session_schema_does_not_move_creation_forward(tmp_path):
    db_path = tmp_path / "legacy-untouched.sqlite3"
    connection = sqlite3.connect(db_path)
    connection.execute("""
        CREATE TABLE sessions (
            session_id TEXT PRIMARY KEY,
            project TEXT,
            project_key TEXT NOT NULL,
            project_path TEXT,
            entry_point TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """)
    connection.execute("""
        CREATE TABLE messages (
            message_id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            payload_json TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """)
    connection.execute(
        "INSERT INTO sessions(session_id, project, project_key, entry_point, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        ("legacy-2", "demo", "legacy-key", "cli", "2026-09-21 08:59:00"),
    )
    connection.execute(
        "INSERT INTO messages(session_id, role, content, created_at) VALUES (?, ?, ?, ?)",
        ("legacy-2", "user", "first message", "2026-09-21 09:00:00"),
    )
    connection.commit()
    connection.close()

    store = SessionStore(db_path)

    row = store.get_session("legacy-2")
    assert row["created_at"] == "2026-09-21 08:59:00"
    # The creation time stays; the last use is the last turn.
    assert row["last_used_at"] == "2026-09-21 09:00:00"


def test_execute_retries_transient_database_lock(monkeypatch, tmp_path):
    store = SessionStore(tmp_path / "sessions.sqlite3")
    calls = 0

    def execute(_sql, _parameters):
        nonlocal calls
        calls += 1
        if calls < 3:
            raise sqlite3.OperationalError("database is locked")
        return "ok"

    store._connection = SimpleNamespace(execute=execute)
    delays = []
    monkeypatch.setattr(session_store_module.time, "sleep", delays.append)

    assert store._execute("SELECT 1") == "ok"
    assert calls == 3
    assert delays == [0.25, 0.5]


def test_sqlite_runtime_pragmas_and_indexes_are_configured(tmp_path):
    store = SessionStore(tmp_path / "sessions.sqlite3")

    assert store._connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert store._connection.execute("PRAGMA synchronous").fetchone()[0] == 1
    assert store._connection.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
    assert store._connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    indexes = {
        row["name"]
        for row in store._connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index'"
        )
    }
    assert {
        "idx_sessions_last_used",
        "idx_sessions_project_last_used",
        "idx_messages_session_role_id",
        "idx_tool_calls_session_created",
        "idx_policy_decisions_session_id",
        "idx_context_decisions_session_id",
    } <= indexes


def test_replace_messages_is_atomic_on_mid_batch_failure(tmp_path, monkeypatch):
    store = SessionStore(tmp_path / "sessions.sqlite3")
    session = store.create_session(project="demo", entry_point="cli")
    store.append_message(session.session_id, "user", "original")

    original = store._append_message_unlocked
    calls = 0

    def fail_on_second(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("injected replace failure")
        return original(*args, **kwargs)

    monkeypatch.setattr(store, "_append_message_unlocked", fail_on_second)
    with pytest.raises(RuntimeError, match="injected replace failure"):
        store.replace_messages(
            session.session_id,
            [
                {"role": "user", "content": "new-one"},
                {"role": "assistant", "content": "new-two"},
            ],
        )

    assert store.list_messages(session.session_id) == [
        {"role": "user", "content": "original"}
    ]
    assert store.search("original")
    assert store.search("new-one") == []


def test_messages_are_returned_in_sequence(tmp_path):
    store = SessionStore(tmp_path / "sessions.sqlite3")
    session = store.create_session(project="demo", entry_point="cli")

    store.append_message(session.session_id, "user", "hello")
    store.append_message(session.session_id, "assistant", "world")

    messages = store.list_messages(session.session_id)
    assert [message["role"] for message in messages] == ["user", "assistant"]
    assert [message["content"] for message in messages] == ["hello", "world"]


def test_tool_call_can_be_recorded_and_duplicate_id_is_idempotent(tmp_path):
    store = SessionStore(tmp_path / "sessions.sqlite3")
    session = store.create_session(project="demo", entry_point="cli")

    first = store.record_tool_call(
        session.session_id,
        tool_name="read_file",
        args={"filename": "README.md"},
        result="ok",
        status="success",
        call_id="call-1",
    )
    second = store.record_tool_call(
        session.session_id,
        tool_name="read_file",
        args={"filename": "README.md"},
        result="changed result must not overwrite",
        status="failed",
        call_id="call-1",
    )

    assert first == second
    assert store.list_tool_calls(session.session_id)[0]["result"] == "ok"


def test_search_finds_messages_and_filters_by_project(tmp_path):
    store = SessionStore(tmp_path / "sessions.sqlite3")
    alpha = store.create_session(project="alpha", entry_point="cli")
    beta = store.create_session(project="beta", entry_point="cli")
    store.append_message(alpha.session_id, "user", "SQLite session search")
    store.append_message(beta.session_id, "user", "unrelated project")

    results = store.search("SQLite")
    assert [row["session_id"] for row in results] == [alpha.session_id]

    assert store.search("project", project="alpha") == []


def test_session_search_aggregates_before_session_result_limit(tmp_path):
    from uagent.runtime.session_command_service import SessionCommandService

    store = SessionStore(tmp_path / "sessions.sqlite3")
    busy = store.create_session(project="demo", entry_point="cli")
    sparse = store.create_session(project="demo", entry_point="cli")
    for index in range(30):
        store.append_message(busy.session_id, "user", f"needle busy {index}")
    store.append_message(sparse.session_id, "user", "needle sparse")

    results = SessionCommandService(store).search("needle")

    by_id = {result.row["session_id"]: result for result in results}
    assert set(by_id) == {busy.session_id, sparse.session_id}
    assert by_id[busy.session_id].matches == 30
    assert by_id[busy.session_id].hit_content == "needle busy 0"
    assert by_id[sparse.session_id].matches == 1


def test_session_search_excludes_system_context_before_aggregation(tmp_path):
    from uagent.runtime.session_command_service import SessionCommandService

    store = SessionStore(tmp_path / "sessions.sqlite3")
    session = store.create_session(project="demo", entry_point="cli")
    store.append_message(session.session_id, "system", "needle derived context")
    store.append_message(session.session_id, "user", "needle user message")

    results = SessionCommandService(store).search("needle")

    assert len(results) == 1
    assert results[0].matches == 1
    assert results[0].hit_content == "needle user message"


def test_session_search_limit_applies_to_sessions(tmp_path):
    from uagent.runtime.session_command_service import SessionCommandService

    store = SessionStore(tmp_path / "sessions.sqlite3")
    for _ in range(21):
        session = store.create_session(project="demo", entry_point="cli")
        store.append_message(session.session_id, "user", "needle")

    results = SessionCommandService(store).search("needle", limit=20)

    assert len(results) == 20


@pytest.mark.parametrize(
    ("query", "matching", "nonmatching"),
    [
        ("%", "literal % percent", "wildcard word"),
        ("_", "literal _ underscore", "literal x underscore"),
        ("!", "literal ! bang", "ordinary bang"),
        ("a_b", "a_b", "aXb"),
        ("100%", "100% complete", "1000 complete"),
    ],
)
def test_search_treats_like_wildcards_as_literals(
    tmp_path, query, matching, nonmatching
):
    store = SessionStore(tmp_path / "sessions.sqlite3")
    session = store.create_session(project="demo", entry_point="cli")
    store.append_message(session.session_id, "user", matching)
    store.append_message(session.session_id, "user", nonmatching)

    results = store.search(query)

    assert [row["content"] for row in results] == [matching]


def test_binary_fields_are_stripped_only_from_tool_message_content(tmp_path):
    store = SessionStore(tmp_path / "sessions.sqlite3")
    session = store.create_session(project="demo", entry_point="cli")
    content = json.dumps(
        {
            "image_b64": "example-payload",
            "question": "how do I parse this?",
            "api_key": "secret-dummy-value",
        }
    )

    for role in ("user", "assistant", "tool"):
        store.append_message(session.session_id, role, content)

    messages = {
        message["role"]: message for message in store.list_messages(session.session_id)
    }
    for role in ("user", "assistant"):
        stored = json.loads(messages[role]["content"])
        assert stored["image_b64"] == "example-payload"
        assert stored["question"] == "how do I parse this?"
        assert stored["api_key"] == "[REDACTED]"

    tool_content = json.loads(messages["tool"]["content"])
    assert tool_content["image_b64"].startswith("[binary payload omitted")
    assert tool_content["api_key"] == "[REDACTED]"


def test_literal_mask_marker_is_preserved_in_persisted_text(tmp_path):
    store = SessionStore(tmp_path / "sessions.sqlite3")
    session = store.create_session(project="demo", entry_point="cli")
    prose = "Markdown: ********"
    structured = json.dumps({"note": "********", "password": "hunter2"})

    store.append_message(session.session_id, "user", prose)
    store.append_message(session.session_id, "user", structured)

    contents = [
        message["content"] for message in store.list_messages(session.session_id)
    ]
    assert contents[0] == prose
    parsed = json.loads(contents[1])
    assert parsed["note"] == "********"
    assert parsed["password"] == "[REDACTED]"


def test_sensitive_values_are_redacted_before_storage(tmp_path):
    store = SessionStore(tmp_path / "sessions.sqlite3")
    session = store.create_session(project="demo", entry_point="cli")

    store.append_message(
        session.session_id,
        "user",
        "token=sk-secret-value password=hunter2 Cookie: session-cookie",
    )

    content = store.list_messages(session.session_id)[0]["content"]
    assert "sk-secret-value" not in content
    assert "hunter2" not in content
    assert "session-cookie" not in content
    assert "[REDACTED]" in content


def test_redaction_preserves_bearer_and_basic_prose_in_persisted_messages(tmp_path):
    store = SessionStore(tmp_path / "sessions.sqlite3")
    session = store.create_session(project="demo", entry_point="cli")
    prose = (
        "Bearer responsibilities are assigned here; "
        "Authorization: Basic authentication is described here."
    )
    credential = (
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.abc123_signature "
        "Authorization: Basic YTphYWFh\r\nHost: example"
    )

    store.append_message(session.session_id, "user", prose + " " + credential)

    content = store.list_messages(session.session_id)[0]["content"]
    assert prose in content
    assert "eyJhbGciOiJIUzI1NiJ9.abc123_signature" not in content
    assert "Authorization: Basic [REDACTED]\r\nHost: example" in content
    assert "[REDACTED]" in content


def test_tool_call_arguments_are_redacted_before_storage(tmp_path):
    store = SessionStore(tmp_path / "sessions.sqlite3")
    session = store.create_session(project="demo", entry_point="cli")

    store.record_tool_call(
        session.session_id,
        tool_name="http_request",
        args={
            "headers": {"Authorization": "Bearer secret-token"},
            "password": "hunter2",
            "nested": [{"api_key": "sk-secret-value"}],
        },
        result="ok",
        status="success",
    )

    args = store.list_tool_calls(session.session_id)[0]["args"]
    assert "secret-token" not in str(args)
    assert "hunter2" not in str(args)
    assert "sk-secret-value" not in str(args)
    assert "********" in str(args)


def test_policy_decisions_can_be_recorded_without_secrets(tmp_path):
    store = SessionStore(tmp_path / "sessions.sqlite3")
    session = store.create_session(project="demo", entry_point="cli")

    store.record_policy_decision(
        session.session_id,
        tool_name="http_request",
        decision="deny",
        args={"token": "secret-token"},
        reason="configured policy",
        tool_call_id="call-1",
    )

    rows = store.list_policy_decisions(session.session_id)
    assert rows[0]["decision"] == "deny"
    assert rows[0]["reason"] == "configured policy"
    assert "secret-token" not in str(rows[0]["args"])


def test_context_decisions_can_be_persisted_and_listed_without_secrets(tmp_path):
    store = SessionStore(tmp_path / "sessions.sqlite3")
    session = store.create_session(project="demo", entry_point="cli")

    count = store.record_context_decisions(
        session.session_id,
        [
            {
                "item_id": "result-1",
                "source": "tool_result",
                "section": "tool_results",
                "action": "COMPACT",
                "reason": "contains token=secret-value",
                "importance": 0.75,
                "original_chars": 100,
                "projected_chars": 40,
                "reference": "artifact://result-1",
            }
        ],
    )

    assert count == 1
    row = store.list_context_decisions(session.session_id)[0]
    assert row["item_id"] == "result-1"
    assert row["action"] == "COMPACT"
    assert row["importance"] == 0.75
    assert row["original_chars"] == 100
    assert "secret-value" not in str(row)


def test_unknown_session_and_invalid_tool_status_raise(tmp_path):
    store = SessionStore(tmp_path / "sessions.sqlite3")

    with pytest.raises(SessionStoreError):
        store.append_message("missing", "user", "text")

    session = store.create_session(project="demo", entry_point="cli")
    with pytest.raises(ValueError):
        store.record_tool_call(
            session.session_id,
            tool_name="x",
            args={},
            result="",
            status="unknown",
        )


def test_busy_database_is_reported_as_store_error(tmp_path, monkeypatch):
    db_path = tmp_path / "sessions.sqlite3"
    # The exclusive lock is held for the whole test, so both the SQLite busy
    # timeout and the lock-retry backoff only add latency. Shortening them
    # keeps the failure mode intact while removing ~22s of idle waiting.
    monkeypatch.setattr(session_store_module, "_SQLITE_LOCK_RETRY_DELAY", 0.001)
    store = SessionStore(db_path, busy_timeout_ms=50)
    lock = sqlite3.connect(db_path)
    lock.execute("BEGIN EXCLUSIVE")
    try:
        with pytest.raises(SessionStoreError):
            store.create_session(project="demo", entry_point="cli")
    finally:
        lock.rollback()
        lock.close()


def test_delete_session_removes_messages_and_search_rows(tmp_path):
    store = SessionStore(tmp_path / "sessions.sqlite3")
    session = store.create_session(project="demo", entry_point="cli")
    store.append_message(session.session_id, "user", "removable text")

    store.delete_session(session.session_id)

    assert store.list_sessions() == []
    assert store.search("removable") == []
    with pytest.raises(SessionStoreError):
        store.get_session(session.session_id)


def test_vacuum_reclaims_deleted_session_pages(tmp_path):
    store = SessionStore(tmp_path / "sessions.sqlite3")
    session = store.create_session(project="demo", entry_point="cli")
    store.append_message(session.session_id, "user", "x" * 10000)
    store.delete_session(session.session_id)
    store.vacuum()


def test_import_jsonl_is_idempotent_and_preserves_payload(tmp_path):
    source = tmp_path / "scheck_log_old.jsonl"
    source.write_text(
        json.dumps(
            {"role": "assistant", "content": "answer", "response_id": "resp_1"},
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    store = SessionStore(tmp_path / "sessions.sqlite3")

    first = store.import_jsonl(source, project="demo")
    second = store.import_jsonl(source, project="other")

    assert first.session_id == second.session_id
    assert store.list_sessions() and len(store.list_sessions()) == 1
    assert store.list_messages(first.session_id)[0]["response_id"] == "resp_1"


def _cwd_marker_content(path: str) -> str:
    return "[CWD] " + json.dumps({"event": "cd", "path": path})


def test_list_sessions_filters_by_final_workdir(tmp_path):
    store = SessionStore(tmp_path / "sessions.sqlite3")
    try:
        in_a = store.create_session(
            project="a", entry_point="cli", project_path="/work/a"
        )
        in_b = store.create_session(
            project="b", entry_point="cli", project_path="/work/b"
        )
        unknown = store.create_session(project="u", entry_point="cli")
        store.append_message(in_a.session_id, "user", "in a")
        store.append_message(in_b.session_id, "user", "in b")
        store.append_message(unknown.session_id, "user", "no workdir")

        assert [r["session_id"] for r in store.list_sessions(workdir="/work/a")] == [
            in_a.session_id
        ]
        # A trailing slash normalizes to the same directory.
        assert [r["session_id"] for r in store.list_sessions(workdir="/work/b/")] == [
            in_b.session_id
        ]
        # Parent directories and same-name directories do not match.
        assert store.list_sessions(workdir="/work") == []
        assert store.list_sessions(workdir="/other/b") == []
        # Unknown-workdir sessions never match a workdir filter.
        assert all(
            r["session_id"] != unknown.session_id
            for r in store.list_sessions(workdir="/work/a")
        )
        assert len(store.list_sessions()) == 3

        # A later [CWD] marker (a :cd) moves the session's final workdir.
        store.append_message(in_a.session_id, "system", _cwd_marker_content("/work/c"))
        assert store.list_sessions(workdir="/work/a") == []
        assert [r["session_id"] for r in store.list_sessions(workdir="/work/c")] == [
            in_a.session_id
        ]
        row = store.list_sessions(workdir="/work/c")[0]
        assert row["final_workdir"] == "/work/c"
    finally:
        store.close()


def test_list_sessions_workdir_limit_applies_after_filtering(tmp_path):
    store = SessionStore(tmp_path / "sessions.sqlite3")
    try:
        first_a = store.create_session(
            project="a1", entry_point="cli", project_path="/work/a"
        )
        second_a = store.create_session(
            project="a2", entry_point="cli", project_path="/work/a"
        )
        in_b = store.create_session(
            project="b", entry_point="cli", project_path="/work/b"
        )
        # Make the B session the most recently used overall.
        store.touch_session(first_a.session_id)
        store.touch_session(second_a.session_id)
        store.touch_session(in_b.session_id)

        rows = store.list_sessions(workdir="/work/a", limit=1)
        assert [r["session_id"] for r in rows] == [second_a.session_id]
    finally:
        store.close()


def test_final_workdir_backfilled_on_reopen(tmp_path):
    db_path = tmp_path / "sessions.sqlite3"
    store = SessionStore(db_path)
    moved = store.create_session(project="a", entry_point="cli", project_path="/work/a")
    store.append_message(moved.session_id, "system", _cwd_marker_content("/work/moved"))
    store.close()

    # Simulate a database recorded before final_workdir existed.
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE sessions SET final_workdir = NULL, final_workdir_key = NULL")
    conn.commit()
    conn.close()

    reopened = SessionStore(db_path)
    try:
        rows = reopened.list_sessions(workdir="/work/moved")
        assert [r["session_id"] for r in rows] == [moved.session_id]
        assert rows[0]["final_workdir"] == "/work/moved"
    finally:
        reopened.close()


def test_import_jsonl_resolves_recorded_workdir(tmp_path):
    store = SessionStore(tmp_path / "sessions.sqlite3")
    try:
        log = tmp_path / "scheck_log_20260102_000000.jsonl"
        records = [
            {
                "role": "system",
                "content": '[CWD] {"event": "cd", "path": "/work/imported"}',
            },
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "hi"},
            {"type": "session_metadata", "project_path": "/work/meta"},
        ]
        log.write_text("\n".join(json.dumps(r) for r in records), encoding="utf-8")
        session = store.import_jsonl(log)
        assert session is not None
        in_recorded = store.list_sessions(workdir="/work/imported")
        assert [s["session_id"] for s in in_recorded] == [session.session_id]
        in_logs_dir = store.list_sessions(workdir=str(tmp_path))
        assert in_logs_dir == []
    finally:
        store.close()


def test_replace_messages_preserves_stored_only_cwd_marker(tmp_path):
    store = SessionStore(tmp_path / "sessions.sqlite3")
    try:
        session = store.create_session(
            project="demo", project_path="/work/a", entry_point="test"
        )
        store.append_message(
            session.session_id,
            "system",
            '[CWD] {"event": "cd", "path": "/work/b"}',
        )
        history = [
            {
                "role": "system",
                "content": '[CWD] {"event": "start", "path": "/work/a"}',
            },
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "hello"},
        ]
        store.replace_messages(session.session_id, history)
        in_b = store.list_sessions(workdir="/work/b")
        assert [s["session_id"] for s in in_b] == [session.session_id]
    finally:
        store.close()


def test_replace_messages_keeps_stored_marker_authoritative_over_ordering(
    tmp_path,
):
    store = SessionStore(tmp_path / "sessions.sqlite3")
    try:
        session = store.create_session(
            project="demo", project_path="/work/a", entry_point="test"
        )
        # Stored history: :cd to /work/c was logged last.
        store.append_message(
            session.session_id,
            "system",
            '[CWD] {"event": "cd", "path": "/work/c"}',
        )
        # Replacement history carries the /work/c marker in its leading
        # system block but an older /work/b marker after a user turn;
        # last-marker resolution would pick /work/b.
        history = [
            {
                "role": "system",
                "content": '[CWD] {"event": "cd", "path": "/work/c"}',
            },
            {"role": "user", "content": "hi"},
            {
                "role": "system",
                "content": '[CWD] {"event": "cd", "path": "/work/b"}',
            },
            {"role": "assistant", "content": "hello"},
        ]
        store.replace_messages(session.session_id, history)
        in_c = store.list_sessions(workdir="/work/c")
        assert [s["session_id"] for s in in_c] == [session.session_id]
    finally:
        store.close()
