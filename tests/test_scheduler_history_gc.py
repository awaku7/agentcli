from __future__ import annotations

import os
import queue
import sqlite3
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

from uagent.scheduler import (
    SCHEDULE_TYPE_ONCE,
    ScheduleItem,
    SchedulerRunStore,
    SchedulerService,
    SchedulerStore,
    format_iso_datetime,
    utc_now,
)

_OLD = format_iso_datetime(utc_now() - timedelta(days=365))
_RECENT = format_iso_datetime(utc_now() - timedelta(days=1))


def _insert_event(
    store: SchedulerStore,
    event_key: str,
    *,
    status: str,
    created_at: str,
    target_instance_id: str = "",
) -> None:
    db = sqlite3.connect(str(store.path))
    try:
        db.execute(
            "INSERT INTO scheduler_events (event_key,schedule_id,run_id,"
            "target_instance_id,payload,status,attempt_count,available_at,"
            "claim_owner,claim_until,last_error,created_at,delivered_at) "
            "VALUES (?,?,?,?,?,?,0,0,'',0,'',?,'')",
            (
                event_key,
                "sched-1",
                event_key,
                target_instance_id,
                "{}",
                status,
                created_at,
            ),
        )
        db.commit()
    finally:
        db.close()


def _make_run(
    runs: SchedulerRunStore,
    key: str,
    *,
    status: str,
    finished_at: str = "",
    created_at: str = "",
):
    run = runs.create("sched-1", idempotency_key=key)
    changes: dict = {"status": status}
    if finished_at:
        changes["finished_at"] = finished_at
    if created_at:
        changes["created_at"] = created_at
    return runs.update(run.run_id, **changes)


def test_prune_terminal_events_deletes_only_old_terminal_rows(tmp_path):
    store = SchedulerStore(tmp_path / "schedules.sqlite3")
    _insert_event(store, "old-delivered", status="delivered", created_at=_OLD)
    _insert_event(store, "old-invalid", status="invalid", created_at=_OLD)
    _insert_event(store, "recent-delivered", status="delivered", created_at=_RECENT)
    # Pending rows are the reclaim flow's input, however old or orphaned
    # their target instance looks: pruning must never touch them.
    _insert_event(
        store,
        "old-pending",
        status="pending",
        created_at=_OLD,
        target_instance_id="gone-instance",
    )

    removed = store.prune_terminal_events(30)

    assert removed == 2
    remaining = {event["event_key"] for event in store.list_events()}
    assert remaining == {"recent-delivered", "old-pending"}


def test_prune_terminal_events_retention_zero_disables(tmp_path):
    store = SchedulerStore(tmp_path / "schedules.sqlite3")
    _insert_event(store, "old-delivered", status="delivered", created_at=_OLD)

    assert store.prune_terminal_events(0) == 0
    assert len(store.list_events()) == 1


def test_prune_terminal_runs_deletes_only_old_terminal_runs(tmp_path):
    runs = SchedulerRunStore(tmp_path / "runs.json")
    for status in ("success", "failed", "timeout", "cancelled"):
        _make_run(
            runs, f"old-{status}", status=status, finished_at=_OLD, created_at=_OLD
        )
    recent = _make_run(
        runs, "recent-success", status="success", finished_at=_RECENT, created_at=_OLD
    )
    # Non-terminal runs are never pruned: a queued run stays reachable
    # through its pending outbox event, and a running run's takeover is
    # part of the reclaim design, not of history pruning.
    queued = _make_run(runs, "old-queued", status="queued", created_at=_OLD)
    running = _make_run(
        runs, "old-running", status="running", finished_at="", created_at=_OLD
    )

    removed = runs.prune_terminal_runs(30)

    assert removed == 4
    remaining = {run.run_id for run in runs.list(limit=100)}
    assert remaining == {recent.run_id, queued.run_id, running.run_id}


def test_prune_terminal_runs_does_not_lose_concurrent_process_create(tmp_path):
    # Regression (Codex P1 on PR #833): the runs file is shared by every
    # UAG process on the same state directory, and _LOCK is only a
    # threading lock. A sibling process creating a run between prune's
    # read and write was silently erased by prune's stale snapshot.
    # The sibling here is a real subprocess whose create lands exactly
    # in that window: with the cross-process lock it blocks until the
    # prune finishes and then appends; without it, it completes inside
    # the window and its run is overwritten.
    import uagent

    runs_path = tmp_path / "runs.json"
    runs = SchedulerRunStore(runs_path)
    _make_run(runs, "old-success", status="success", finished_at=_OLD)

    src_dir = Path(uagent.__file__).resolve().parent.parent
    script = (
        "from uagent.scheduler import SchedulerRunStore;"
        f"SchedulerRunStore({str(runs_path)!r})"
        ".create('sched-1', idempotency_key='sibling')"
    )
    procs: list[subprocess.Popen] = []
    original_read = runs._read

    def hooked_read():
        result = original_read()
        if not procs:
            env = dict(os.environ, PYTHONPATH=str(src_dir))
            proc = subprocess.Popen([sys.executable, "-c", script], env=env)
            procs.append(proc)
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass
        return result

    runs._read = hooked_read  # type: ignore[method-assign]
    try:
        removed = runs.prune_terminal_runs(30)
    finally:
        runs._read = original_read  # type: ignore[method-assign]

    assert removed == 1
    assert procs and procs[0].wait(timeout=30) == 0
    remaining = {run.idempotency_key for run in runs.list(limit=100)}
    assert remaining == {"sibling"}


def test_prune_terminal_runs_retention_zero_disables(tmp_path):
    runs = SchedulerRunStore(tmp_path / "runs.json")
    _make_run(runs, "old-success", status="success", finished_at=_OLD)

    assert runs.prune_terminal_runs(0) == 0
    assert len(runs.list()) == 1


def test_service_poll_prunes_history_but_never_owned_schedules(tmp_path):
    store = SchedulerStore(tmp_path / "schedules.sqlite3")
    runs = SchedulerRunStore(tmp_path / "runs.json")
    _insert_event(store, "old-delivered", status="delivered", created_at=_OLD)
    _make_run(runs, "old-success", status="success", finished_at=_OLD)
    # An overdue one-shot timer owned by another (possibly live, possibly
    # gone) process: the poll must not claim it and pruning must not
    # delete it. Whether it is reclaimed or collected belongs to the
    # reclaim-at-attach design.
    store.add_item(
        ScheduleItem(
            id="owned-by-other",
            type=SCHEDULE_TYPE_ONCE,
            at=_RECENT,
            message="not ours",
            owner_instance_id="other-instance",
            created_at=_OLD,
            updated_at=_OLD,
        )
    )

    service = SchedulerService(
        queue.Queue(),
        store=store,
        run_store=runs,
        instance_id="this-instance",
        poll_interval_s=0.1,
    )
    service._fire_due_items()

    assert store.list_events() == []
    assert runs.list() == []
    assert store.get_item("owned-by-other") is not None


def test_scheduler_retention_days_env_parsing(monkeypatch):
    from uagent.scheduler.service import _scheduler_retention_days

    monkeypatch.delenv("UAGENT_SCHEDULER_RETENTION_DAYS", raising=False)
    assert _scheduler_retention_days() == 30
    monkeypatch.setenv("UAGENT_SCHEDULER_RETENTION_DAYS", "7")
    assert _scheduler_retention_days() == 7
    monkeypatch.setenv("UAGENT_SCHEDULER_RETENTION_DAYS", "0")
    assert _scheduler_retention_days() == 0
    monkeypatch.setenv("UAGENT_SCHEDULER_RETENTION_DAYS", "junk")
    assert _scheduler_retention_days() == 30
    monkeypatch.setenv("UAGENT_SCHEDULER_RETENTION_DAYS", "-3")
    assert _scheduler_retention_days() == 30
