"""Retention wiring on the A2A server: setting, sweeps, one-shot prune.

Design: docs/archive/A2A_TASK_STORE_RETENTION_DESIGN.md (R2, R4,
R5). Store-level behavior lives in test_a2a_task_store_retention.py.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from uagent.a2a import server
from uagent.a2a.task_store import (
    InMemoryTaskStore,
    SQLiteTaskStore,
    TaskRecord,
    TaskStatus,
)

OLD = "2026-01-01T00:00:00.000000Z"


def _recent() -> str:
    return (
        (datetime.now(timezone.utc) - timedelta(days=1))
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z")
    )


def _task(task_id: str, context_id: str, at: str, status: str = "") -> TaskRecord:
    return TaskRecord(
        id=task_id,
        created_at=at,
        updated_at=at,
        status=status or TaskStatus.SUCCEEDED.value,
        input_message={"contextId": context_id, "parts": [{"text": task_id}]},
    )


async def _allow_auth():
    return {"subject": "test"}


def _build(monkeypatch, store, *, recover_tasks: bool):
    monkeypatch.setattr(server, "require_bearer_auth", _allow_auth)
    monkeypatch.setattr(server, "_build_task_store", lambda: store)
    return server.build_app(
        credential_store=object(),
        sandbox_required=False,
        recover_tasks=recover_tasks,
    )


# --- UAGENT_TASK_STORE_RETENTION_DAYS ----------------------------------------


@pytest.mark.parametrize(
    "value,expected",
    [(None, 30), ("", 30), ("7", 7), (" 90 ", 90), ("0", 0), ("abc", 30), ("-3", 30)],
)
def test_retention_days_setting(monkeypatch, value, expected) -> None:
    if value is None:
        monkeypatch.delenv("UAGENT_TASK_STORE_RETENTION_DAYS", raising=False)
    else:
        monkeypatch.setenv("UAGENT_TASK_STORE_RETENTION_DAYS", value)

    assert server._task_store_retention_days() == expected


def test_sweep_with_zero_days_is_a_no_op() -> None:
    store = InMemoryTaskStore()
    store.create(_task("a", "A", OLD))

    assert server._sweep_task_store(store, 0, trigger="test") is None
    assert store.get("a") is not None


# --- start-up sweep ------------------------------------------------------------


def test_serving_app_sweeps_old_conversations_at_startup(monkeypatch) -> None:
    monkeypatch.delenv("UAGENT_TASK_STORE_RETENTION_DAYS", raising=False)
    store = InMemoryTaskStore()
    store.create(_task("old", "OLD", OLD))
    store.create(_task("new", "NEW", _recent()))

    _build(monkeypatch, store, recover_tasks=True)

    assert store.get("old") is None
    assert store.get("new") is not None


def test_startup_sweep_keeps_tasks_recovery_just_failed(monkeypatch) -> None:
    # Recovery runs first: an old task interrupted by the restart becomes
    # FAILED with a fresh updated_at, so the sweep sees recent activity.
    monkeypatch.delenv("UAGENT_TASK_STORE_RETENTION_DAYS", raising=False)
    store = InMemoryTaskStore()
    store.create(_task("stuck", "S", OLD, TaskStatus.IN_PROGRESS.value))

    _build(monkeypatch, store, recover_tasks=True)

    rec = store.get("stuck")
    assert rec is not None
    assert rec.status == TaskStatus.FAILED.value


def test_startup_sweep_respects_retention_zero(monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_TASK_STORE_RETENTION_DAYS", "0")
    store = InMemoryTaskStore()
    store.create(_task("old", "OLD", OLD))

    _build(monkeypatch, store, recover_tasks=True)

    assert store.get("old") is not None


def test_apps_built_without_recovery_do_not_sweep(monkeypatch) -> None:
    # Tests and embedders build the app without recover_tasks: no sweep.
    store = InMemoryTaskStore()
    store.create(_task("old", "OLD", OLD))

    _build(monkeypatch, store, recover_tasks=False)

    assert store.get("old") is not None


def test_startup_sweep_failure_does_not_stop_the_server(monkeypatch) -> None:
    store = InMemoryTaskStore()

    def broken(*_args, **_kwargs):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(store, "prune_contexts", broken)

    app = _build(monkeypatch, store, recover_tasks=True)

    assert app is not None


# --- periodic sweep ---------------------------------------------------------------


def test_serving_app_sweeps_periodically(monkeypatch) -> None:
    monkeypatch.delenv("UAGENT_TASK_STORE_RETENTION_DAYS", raising=False)
    monkeypatch.setattr(server, "_TASK_STORE_SWEEP_INTERVAL_SEC", 0.05)
    store = InMemoryTaskStore()
    app = _build(monkeypatch, store, recover_tasks=True)

    with TestClient(app, headers={"A2A-Version": "1.0"}):
        # Written after start-up, so only the periodic sweep can remove it.
        store.create(_task("old", "OLD", OLD))
        store.create(_task("new", "NEW", _recent()))
        deadline = time.monotonic() + 5
        while store.get("old") is not None and time.monotonic() < deadline:
            time.sleep(0.05)

        assert store.get("old") is None
        assert store.get("new") is not None


def test_no_periodic_sweep_without_recovery(monkeypatch) -> None:
    monkeypatch.setattr(server, "_TASK_STORE_SWEEP_INTERVAL_SEC", 0.05)
    store = InMemoryTaskStore()
    app = _build(monkeypatch, store, recover_tasks=False)

    with TestClient(app, headers={"A2A-Version": "1.0"}):
        store.create(_task("old", "OLD", OLD))
        time.sleep(0.3)

        assert store.get("old") is not None


# --- uaga --prune-tasks --------------------------------------------------------------


@pytest.fixture()
def prune_env(monkeypatch, tmp_path):
    """Run main() for --prune-tasks without provider setup or serving."""
    monkeypatch.delenv("UAGENT_TASK_STORE", raising=False)
    monkeypatch.delenv("UAGENT_TASK_STORE_RETENTION_DAYS", raising=False)
    # main() writes host and port straight into os.environ; registering
    # them here makes monkeypatch restore them after the test.
    monkeypatch.setenv("UAGENT_A2A_HOST", "0.0.0.0")
    monkeypatch.setenv("UAGENT_A2A_PORT", "8765")
    path = tmp_path / "tasks.sqlite3"
    monkeypatch.setenv("UAGENT_TASK_STORE_PATH", str(path))
    monkeypatch.setattr(server, "reload_dotenv_custom", lambda: None)

    def must_not_run(*_args, **_kwargs):
        raise AssertionError("--prune-tasks must not validate providers or serve")

    monkeypatch.setattr(server, "validate_or_exit_startup_env", must_not_run)
    monkeypatch.setattr(server, "build_app", must_not_run)
    monkeypatch.setattr(server.uvicorn, "run", must_not_run)
    store = SQLiteTaskStore(str(path))
    store.create(_task("old", "OLD", OLD))
    store.create(_task("new", "NEW", _recent()))
    return store


def _main(*args: str) -> int:
    with pytest.raises(SystemExit) as exc:
        server.main(list(args))
    return int(exc.value.code or 0)


def test_prune_tasks_deletes_and_exits(prune_env, capsys) -> None:
    assert _main("--prune-tasks", "--port", "9123") == 0

    out = capsys.readouterr().out
    assert "1 conversation(s), 1 task(s)" in out
    assert prune_env.get("old") is None
    assert prune_env.get("new") is not None


def test_prune_tasks_dry_run_deletes_nothing(prune_env, capsys) -> None:
    assert _main("--prune-tasks", "--dry-run") == 0

    out = capsys.readouterr().out
    assert "Dry run" in out
    assert OLD in out  # the activity range, never message text
    assert prune_env.get("old") is not None


def test_prune_tasks_older_than_days_overrides_retention(prune_env) -> None:
    # The old task is under ten years old, so a 3650-day cutoff keeps it
    # although the 30-day default would remove it.
    assert _main("--prune-tasks", "--older-than-days", "3650") == 0

    assert prune_env.get("old") is not None


def test_prune_tasks_with_retention_disabled_needs_days(
    prune_env, monkeypatch, capsys
) -> None:
    monkeypatch.setenv("UAGENT_TASK_STORE_RETENTION_DAYS", "0")

    assert _main("--prune-tasks") == 2
    assert "--older-than-days" in capsys.readouterr().err
    assert prune_env.get("old") is not None

    assert _main("--prune-tasks", "--older-than-days", "30") == 0
    assert prune_env.get("old") is None


def test_prune_tasks_vacuum(prune_env, capsys) -> None:
    assert _main("--prune-tasks", "--vacuum") == 0

    assert "Compacted" in capsys.readouterr().out
    assert prune_env.get("new") is not None


def test_prune_tasks_on_a_memory_store_reports_nothing_to_do(
    prune_env, monkeypatch, capsys
) -> None:
    monkeypatch.setenv("UAGENT_TASK_STORE", "memory")

    assert _main("--prune-tasks") == 0
    assert "memory" in capsys.readouterr().out


def test_prune_tasks_uses_the_requested_port_without_fallback(
    prune_env, monkeypatch, tmp_path
) -> None:
    # With no explicit path, the file comes from host and port. A busy
    # port must not move the prune to another listener's file.
    monkeypatch.delenv("UAGENT_TASK_STORE_PATH")
    monkeypatch.setenv("UAGENT_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(
        server,
        "_pick_listen_port",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("no fallback")),
    )

    assert _main("--prune-tasks", "--host", "0.0.0.0", "--port", "9124") == 0

    assert (tmp_path / "state" / "a2a" / "tasks-9124.sqlite3").exists()


@pytest.mark.parametrize(
    "args",
    [["--dry-run"], ["--vacuum"], ["--older-than-days", "5"]],
)
def test_prune_options_require_prune_tasks(args) -> None:
    assert _main(*args) == 2


def test_older_than_days_must_be_positive() -> None:
    assert _main("--prune-tasks", "--older-than-days", "0") == 2


def test_default_state_path_is_unchanged_for_the_default_port(tmp_path) -> None:
    # Sanity: the retention work does not move the default file.
    assert Path(server._default_task_store_path(8765)).name == "tasks.sqlite3"
