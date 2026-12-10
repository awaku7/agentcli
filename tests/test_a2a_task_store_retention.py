"""Retention sweeps and explicit context deletion in the A2A task store.

Design: docs/unimplemented/A2A_TASK_STORE_RETENTION_DESIGN.md (R1, R3,
R7). Every behavior is checked against both store implementations.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import datetime, timezone

import pytest

from uagent.a2a.task_store import (
    InMemoryTaskStore,
    SQLiteTaskStore,
    TaskRecord,
    TaskRuntime,
    TaskStatus,
)

SUCCEEDED = TaskStatus.SUCCEEDED.value
FAILED = TaskStatus.FAILED.value
IN_PROGRESS = TaskStatus.IN_PROGRESS.value
CANCEL_REQUESTED = TaskStatus.CANCEL_REQUESTED.value

CUTOFF = datetime(2026, 6, 1, tzinfo=timezone.utc)
OLD = "2026-01-01T00:00:00.000000Z"
OLDER = "2025-12-01T00:00:00.000000Z"
RECENT = "2026-07-01T00:00:00.000000Z"


@pytest.fixture(params=["memory", "sqlite"])
def store(request, tmp_path):
    if request.param == "memory":
        return InMemoryTaskStore()
    return SQLiteTaskStore(str(tmp_path / "tasks.sqlite3"))


def _task(
    task_id: str, context_id: str | None, *, at: str, status: str = SUCCEEDED
) -> TaskRecord:
    message: dict = {"role": "ROLE_USER", "parts": [{"text": task_id}]}
    if context_id is not None:
        message["contextId"] = context_id
    return TaskRecord(
        id=task_id, created_at=at, updated_at=at, status=status, input_message=message
    )


def _ids(store) -> set[str]:
    return {rec.id for rec in store.list(limit=1000)}


# --- prune_contexts ----------------------------------------------------


def test_prune_removes_an_old_context_whole(store) -> None:
    store.create(_task("a1", "A", at=OLDER))
    store.create(_task("a2", "A", at=OLD, status=FAILED))
    store.create(_task("b1", "B", at=RECENT))

    result = store.prune_contexts(CUTOFF)

    assert _ids(store) == {"b1"}
    assert (result.contexts, result.tasks) == (1, 2)
    assert (result.oldest_activity, result.newest_activity) == (OLD, OLD)


def test_prune_keeps_a_context_with_one_recent_task_whole(store) -> None:
    # The old turns stay too: a conversation is complete or gone.
    store.create(_task("a1", "A", at=OLDER))
    store.create(_task("a2", "A", at=OLD))
    store.create(_task("a3", "A", at=RECENT))

    result = store.prune_contexts(CUTOFF)

    assert _ids(store) == {"a1", "a2", "a3"}
    assert (result.contexts, result.tasks) == (0, 0)
    assert result.oldest_activity is None


@pytest.mark.parametrize("active", [IN_PROGRESS, CANCEL_REQUESTED])
def test_prune_never_touches_a_context_with_an_active_task(store, active) -> None:
    store.create(_task("a1", "A", at=OLDER))
    store.create(_task("a2", "A", at=OLD, status=active))

    result = store.prune_contexts(CUTOFF)

    assert _ids(store) == {"a1", "a2"}
    assert result.tasks == 0


def test_prune_judges_tasks_without_a_context_on_their_own(store) -> None:
    store.create(_task("old", None, at=OLD))
    store.create(_task("new", None, at=RECENT))
    store.create(_task("busy", None, at=OLD, status=IN_PROGRESS))

    result = store.prune_contexts(CUTOFF)

    assert _ids(store) == {"new", "busy"}
    assert (result.contexts, result.tasks) == (0, 1)
    assert result.oldest_activity == OLD


def test_prune_dry_run_reports_without_deleting(store) -> None:
    store.create(_task("a1", "A", at=OLDER))
    store.create(_task("b1", "B", at=OLD))
    store.create(_task("c1", "C", at=RECENT))

    preview = store.prune_contexts(CUTOFF, dry_run=True)

    assert _ids(store) == {"a1", "b1", "c1"}
    assert (preview.contexts, preview.tasks) == (2, 2)
    assert (preview.oldest_activity, preview.newest_activity) == (OLDER, OLD)
    # The real sweep deletes exactly what the dry run reported.
    assert store.prune_contexts(CUTOFF) == preview
    assert _ids(store) == {"c1"}


def test_prune_twice_deletes_nothing_more(store) -> None:
    store.create(_task("a1", "A", at=OLD))
    store.create(_task("b1", "B", at=RECENT))

    store.prune_contexts(CUTOFF)
    again = store.prune_contexts(CUTOFF)

    assert (again.contexts, again.tasks) == (0, 0)
    assert _ids(store) == {"b1"}


def test_prune_uses_last_activity_not_creation(store) -> None:
    # Created long ago, but its status changed recently.
    rec = _task("a1", "A", at=OLDER)
    rec.updated_at = RECENT
    store.create(rec)

    store.prune_contexts(CUTOFF)

    assert _ids(store) == {"a1"}


def test_prune_removes_legacy_second_precision_records(store) -> None:
    store.create(_task("legacy", "L", at="2026-01-01T00:00:00Z"))

    result = store.prune_contexts(CUTOFF)

    assert result.tasks == 1
    assert _ids(store) == set()


def test_prune_leaves_history_of_kept_contexts_readable(store) -> None:
    store.create(_task("a1", "A", at=OLD))
    store.create(_task("b1", "B", at=OLD))
    store.create(_task("b2", "B", at=RECENT))

    store.prune_contexts(CUTOFF)

    assert store.context_turns_page("A") is None
    turns, _ = store.context_turns_page("B")
    assert [rec.id for rec in turns] == ["b1", "b2"]


def test_prune_drops_runtime_handles_of_deleted_tasks(store) -> None:
    store.create(_task("a1", "A", at=OLD))
    store.register_runtime("a1", TaskRuntime())

    store.prune_contexts(CUTOFF)

    assert store.runtime("a1") is None


# --- delete_context -------------------------------------------------------


def test_delete_context_removes_only_that_context(store) -> None:
    store.create(_task("a1", "A", at=OLD))
    store.create(_task("a2", "A", at=RECENT, status=FAILED))
    store.create(_task("b1", "B", at=OLD))

    assert store.delete_context("A") == "deleted"
    assert _ids(store) == {"b1"}


def test_delete_context_unknown_is_missing(store) -> None:
    store.create(_task("a1", "A", at=OLD))

    assert store.delete_context("nope") == "missing"
    assert store.delete_context("") == "missing"
    assert _ids(store) == {"a1"}


@pytest.mark.parametrize("active", [IN_PROGRESS, CANCEL_REQUESTED])
def test_delete_context_refuses_while_a_task_is_active(store, active) -> None:
    store.create(_task("a1", "A", at=OLD))
    store.create(_task("a2", "A", at=RECENT, status=active))

    assert store.delete_context("A") == "active"
    assert _ids(store) == {"a1", "a2"}


# --- SQLite specifics -------------------------------------------------------


def test_sqlite_prune_rechecks_inside_its_transaction(tmp_path) -> None:
    # Another writer (here a second connection; in practice another
    # process sharing the file) adds a fresh turn to an old context
    # while the sweep waits for the write lock. The sweep must see it
    # and keep the context.
    path = str(tmp_path / "tasks.sqlite3")
    store = SQLiteTaskStore(path)
    store.create(_task("a1", "A", at=OLD))

    writer = sqlite3.connect(path, isolation_level=None, timeout=10)
    writer.execute("BEGIN IMMEDIATE")
    writer.execute(
        "INSERT INTO tasks (id, created_at, updated_at, status, input_message) "
        "VALUES (?, ?, ?, ?, ?)",
        (
            "a2",
            RECENT,
            RECENT,
            SUCCEEDED,
            json.dumps({"contextId": "A", "parts": [{"text": "late"}]}),
        ),
    )
    outcome: dict = {}
    sweeper = threading.Thread(
        target=lambda: outcome.update(result=store.prune_contexts(CUTOFF))
    )
    sweeper.start()
    time.sleep(0.3)  # the sweep is now blocked on the writer's lock
    assert sweeper.is_alive()
    writer.execute("COMMIT")
    writer.close()
    sweeper.join(timeout=15)

    assert outcome["result"].tasks == 0
    assert _ids(store) == {"a1", "a2"}


def test_sqlite_vacuum_keeps_remaining_rows(tmp_path) -> None:
    store = SQLiteTaskStore(str(tmp_path / "tasks.sqlite3"))
    for i in range(50):
        store.create(_task(f"old{i}", f"O{i}", at=OLD))
    store.create(_task("keep", "K", at=RECENT))
    store.prune_contexts(CUTOFF)

    store.vacuum()

    assert _ids(store) == {"keep"}
