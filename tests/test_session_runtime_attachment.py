from __future__ import annotations

from types import SimpleNamespace

from uagent.i18n import _
from uagent.runtime.session_store import (
    SessionStoreError,
    attach_opt_in_session_store,
)
from uagent.tools.context import get_callbacks


def test_attach_opt_in_session_store_is_noop_when_disabled(monkeypatch, tmp_path):
    monkeypatch.setenv("UAGENT_SESSION_STORE", "0")
    core = SimpleNamespace(log_message=lambda message: None)

    store, session_id = attach_opt_in_session_store(
        core, project_path=tmp_path, entry_point="web"
    )
    assert store is None
    assert session_id is None
    assert not hasattr(core, "session_store")


def test_attach_opt_in_session_store_wraps_shared_log_callback(monkeypatch, tmp_path):
    monkeypatch.setenv("UAGENT_SESSION_STORE", "1")
    monkeypatch.setenv("UAGENT_SESSION_BACKEND", "dual")
    monkeypatch.setenv("UAGENT_SESSION_STORE_PATH", str(tmp_path / "sessions.sqlite3"))
    logged = []
    core = SimpleNamespace(log_message=logged.append)

    store, session_id = attach_opt_in_session_store(
        core, project_path=r"F:\\A\\agentcli", entry_point="web"
    )
    core.log_message({"role": "user", "content": "hello"})

    assert store is not None
    assert session_id
    assert logged
    assert store.list_messages(session_id)[0]["content"] == "hello"
    assert store.get_session(session_id)["project"] == "agentcli"
    store.close()
    assert get_callbacks().session_store is None
    assert get_callbacks().session_id is None


def test_attached_sqlite_callback_prints_memory_notices(monkeypatch, tmp_path, capsys):
    # Under the default sqlite session backend the plain log path
    # never runs, so the wrapped callback must print the pending
    # memory-save notices itself.
    monkeypatch.setenv("UAGENT_SESSION_STORE", "1")
    monkeypatch.setenv("UAGENT_SESSION_BACKEND", "sqlite")
    monkeypatch.setenv("UAGENT_SESSION_STORE_PATH", str(tmp_path / "sessions.sqlite3"))
    monkeypatch.setenv("UAGENT_MEMORY_BACKEND", "jsonl")
    monkeypatch.setenv("UAGENT_MEMORY_FILE", str(tmp_path / "mem.jsonl"))
    from uagent.tools import long_memory

    long_memory.pop_pending_tool_save_notices()
    assert long_memory.save_long_memory("添付経路のメモ", source="tool")["saved"]

    core = SimpleNamespace(log_message=lambda message: None)
    store, session_id = attach_opt_in_session_store(
        core, project_path=tmp_path, entry_point="cli"
    )
    core.log_message({"role": "user", "content": "remember: マーカーのメモ"})
    core.log_message({"role": "assistant", "content": "はい"})
    out = capsys.readouterr().out
    assert "添付経路のメモ" in out
    assert "マーカーのメモ" in out

    # Drained: a second assistant message prints nothing new.
    core.log_message({"role": "assistant", "content": "はい"})
    out = capsys.readouterr().out
    assert "添付経路のメモ" not in out
    assert "マーカーのメモ" not in out
    store.close()


def test_locked_session_write_does_not_abort_interactive_callback(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("UAGENT_SESSION_STORE", "1")
    monkeypatch.setenv("UAGENT_SESSION_BACKEND", "sqlite")
    monkeypatch.setenv("UAGENT_SESSION_STORE_PATH", str(tmp_path / "sessions.sqlite3"))
    core = SimpleNamespace(log_message=lambda message: None)

    store, session_id = attach_opt_in_session_store(
        core, project_path=tmp_path, entry_point="cli"
    )

    def locked_append(*_args, **_kwargs):
        raise SessionStoreError("session store operation failed: database is locked")

    store.append_message = locked_append
    core.log_message({"role": "user", "content": "first"})
    core.log_message({"role": "user", "content": "second"})

    assert core._session_store_write_disabled is True
    assert session_id
    store.close()


def test_tool_call_persistence_failure_does_not_abort_interactive_callback(
    monkeypatch, tmp_path, capsys
):
    monkeypatch.setenv("UAGENT_SESSION_STORE", "1")
    monkeypatch.setenv("UAGENT_SESSION_BACKEND", "sqlite")
    monkeypatch.setenv("UAGENT_SESSION_STORE_PATH", str(tmp_path / "sessions.sqlite3"))
    core = SimpleNamespace(log_message=lambda message: None)

    store, session_id = attach_opt_in_session_store(
        core, project_path=tmp_path, entry_point="cli"
    )

    def failing_record(*_args, **_kwargs):
        raise SessionStoreError("tool call ID belongs to another session")

    store.record_tool_call = failing_record
    core.log_message(
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call-1",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": "{}"},
                }
            ],
        }
    )
    core.log_message(
        {
            "role": "tool",
            "tool_call_id": "call-1",
            "name": "read_file",
            "content": "ok",
        }
    )

    assert core._session_store_write_disabled is True
    assert session_id
    prefix = _(
        "[sessions warn] Session persistence disabled for this run: %(error)s"
    ).split("%(error)s")[0]
    assert prefix in capsys.readouterr().out
    store.close()


def test_sqlite_backend_can_disable_jsonl_callback(monkeypatch, tmp_path):
    monkeypatch.setenv("UAGENT_SESSION_STORE", "1")
    monkeypatch.setenv("UAGENT_SESSION_BACKEND", "sqlite")
    monkeypatch.setenv("UAGENT_SESSION_STORE_PATH", str(tmp_path / "sessions.sqlite3"))
    logged = []
    core = SimpleNamespace(log_message=logged.append)

    store, session_id = attach_opt_in_session_store(
        core, project_path=tmp_path, entry_point="cli"
    )
    core.log_message(
        {"role": "assistant", "content": "answer", "response_id": "resp_1"}
    )

    assert logged == []
    assert store is not None
    assert store.list_messages(session_id)[0]["response_id"] == "resp_1"
    store.close()


def test_sqlite_backend_routes_messages_to_content_capture(monkeypatch, tmp_path):
    monkeypatch.setenv("UAGENT_SESSION_STORE", "1")
    monkeypatch.setenv("UAGENT_SESSION_BACKEND", "sqlite")
    monkeypatch.setenv("UAGENT_SESSION_STORE_PATH", str(tmp_path / "sessions.sqlite3"))
    captured = []
    monkeypatch.setattr(
        "uagent.runtime.observability.content_runtime.capture_logged_message",
        lambda message: captured.append(message) or True,
    )
    core = SimpleNamespace(log_message=lambda message: None)

    store, session_id = attach_opt_in_session_store(
        core, project_path=tmp_path, entry_point="cli"
    )
    message = {"role": "user", "content": "hello"}
    core.log_message(message)

    assert captured == [message]
    assert store is not None
    assert store.list_messages(session_id)[0]["content"] == "hello"
    store.close()
