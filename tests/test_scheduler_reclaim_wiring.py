"""Startup reclaim wiring: dead owners move, unrecorded owners are dropped.

The scheduler store is shared by every UAG process using the same
state directory. At CLI/GUI scheduler startup, timers whose owner
process is confirmed dead through the process registry are reclaimed
by the new process; owners with no registry record cannot be
confirmed dead and are deleted immediately (the user's decision);
live owners are never touched.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
from datetime import timedelta

import psutil
import pytest

from uagent.runtime import process_registry
from uagent.runtime.process_identity import process_start_key
from uagent.scheduler import (
    SCHEDULE_TYPE_ONCE,
    SCHEDULE_TYPE_PERIODIC,
    ScheduleItem,
    SchedulerStore,
    format_iso_datetime,
    prune_scheduler_owner_records,
    reclaim_orphaned_timers,
    scheduler_instance_id,
    start_background_scheduler,
    stop_background_scheduler,
    utc_now,
)
from uagent.scheduler.service import print_reclaimed_timer_notice

_NEW = "instance-new"
_DEAD = "instance-dead"
_LIVE = "instance-live"
_GHOST = "instance-ghost"


def _item(
    item_id: str,
    *,
    owner: str,
    type: str = SCHEDULE_TYPE_ONCE,
    minutes: int = 30,
    message: str = "timer message",
) -> ScheduleItem:
    return ScheduleItem(
        id=item_id,
        type=type,
        at=format_iso_datetime(utc_now() + timedelta(minutes=minutes)),
        message=message,
        owner_instance_id=owner,
        interval_sec=60 if type == SCHEDULE_TYPE_PERIODIC else 0,
    )


def _write_record(
    tmp_path, scheduler_id: str, pid: int, create_time: float, start_key: str = ""
) -> None:
    directory = tmp_path / "scheduler_owners"
    directory.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": 1,
        "scheduler_instance_id": scheduler_id,
        "pid": pid,
        "create_time": create_time,
        "start_key": start_key,
        "schedules_key": process_registry.schedules_key(tmp_path / "schedules.sqlite3"),
        "exited": False,
    }
    (directory / f"{scheduler_id}.json").write_text(
        json.dumps(payload), encoding="utf-8"
    )


def _write_registry_only(tmp_path, pid: int, create_time: float) -> None:
    """The record of a UAG version that predates owner records."""
    directory = tmp_path / "process_registry"
    directory.mkdir(parents=True, exist_ok=True)
    name = f"{pid}-{int(create_time * 1_000_000)}-cli.json"
    (directory / name).write_text("{}", encoding="utf-8")


def _dead_process_identity() -> tuple[int, float]:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    create_time = psutil.Process(proc.pid).create_time()
    proc.wait()
    return proc.pid, create_time


def _live_process_identity() -> tuple[int, float]:
    return os.getpid(), psutil.Process(os.getpid()).create_time()


def _registry_at_tmp(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(process_registry, "get_state_dir", lambda: tmp_path)


def _pending_event_for(store: SchedulerStore, item: ScheduleItem) -> None:
    """Fire *item* once so a pending outbox event targets its owner."""
    due = store.claim_due_items(item.owner_instance_id, utc_now())
    assert [entry.id for entry, _ in due] == [item.id]
    assert store.finalize_claim_with_events(
        item.id,
        item.owner_instance_id,
        None,
        [{"run_id": f"run-{item.id}", "kind": "user", "text": "fired"}],
    )


def test_record_carries_scheduler_instance_id_and_is_found(tmp_path, monkeypatch):
    _registry_at_tmp(tmp_path, monkeypatch)
    with process_registry.tracked_process("cli"):
        record = process_registry.find_scheduler_owner_record(scheduler_instance_id())
        assert record is not None
        assert record["pid"] == os.getpid()
        assert process_registry.process_record_is_alive(record)
    assert process_registry.find_scheduler_owner_record("instance-unknown") is None


def test_dead_owner_timers_reclaimed_at_startup_pass(tmp_path, monkeypatch):
    _registry_at_tmp(tmp_path, monkeypatch)
    pid, create_time = _dead_process_identity()
    _write_record(tmp_path, _DEAD, pid, create_time)

    store = SchedulerStore(tmp_path / "schedules.sqlite3")
    store.add_item(_item("dead-once", owner=_DEAD, message="future reminder"))
    store.add_item(
        _item(
            "dead-periodic",
            owner=_DEAD,
            type=SCHEDULE_TYPE_PERIODIC,
            message="periodic reminder",
        )
    )

    reclaimed = reclaim_orphaned_timers(store, _NEW)

    assert [item.id for item in reclaimed] == ["dead-once", "dead-periodic"]
    assert store.get_item("dead-once").owner_instance_id == _NEW
    assert store.get_item("dead-periodic").owner_instance_id == _NEW


def test_dead_owner_pending_event_reclaimed_at_startup_pass(tmp_path, monkeypatch):
    _registry_at_tmp(tmp_path, monkeypatch)
    pid, create_time = _dead_process_identity()
    _write_record(tmp_path, _DEAD, pid, create_time)

    store = SchedulerStore(tmp_path / "schedules.sqlite3")
    fired = _item("dead-fired", owner=_DEAD, minutes=-1)
    store.add_item(fired)
    _pending_event_for(store, fired)

    reclaim_orphaned_timers(store, _NEW)

    pending = store.list_events("pending")
    assert len(pending) == 1
    assert pending[0]["target_instance_id"] == _NEW
    assert pending[0]["payload"]["reclaimed_from_instance_id"] == _DEAD


def test_normal_shutdown_owner_reclaimed(tmp_path, monkeypatch):
    _registry_at_tmp(tmp_path, monkeypatch)
    monkeypatch.setenv("UAGENT_SCHEDULES_FILE", str(tmp_path / "schedules.sqlite3"))
    owner = scheduler_instance_id()
    process_registry.activate_tracking("cli")
    store = SchedulerStore(tmp_path / "schedules.sqlite3")
    try:
        store.add_item(_item("shutdown-once", owner=owner, message="after restart"))
    finally:
        process_registry.clear_tracking("cli")
    # The live record is gone (the Admin view), but the normal exit
    # left the owner record marked as exited, so the owner is confirmed
    # dead: its timer must be reclaimed, not deleted as an unrecorded
    # owner's would.
    assert list((tmp_path / "process_registry").glob("*.json")) == []
    assert process_registry.scheduler_owner_confirmed_dead(owner) is True

    reclaimed = reclaim_orphaned_timers(store, _NEW)

    assert [item.id for item in reclaimed] == ["shutdown-once"]
    assert store.get_item("shutdown-once").owner_instance_id == _NEW
    # The evidence is consumed once the owner has been dealt with.
    assert process_registry.scheduler_owner_confirmed_dead(owner) is None


def test_inaccessible_owner_left_untouched(tmp_path, monkeypatch):
    _registry_at_tmp(tmp_path, monkeypatch)
    pid, create_time = _live_process_identity()
    _write_record(tmp_path, _LIVE, pid, create_time)

    class _Inaccessible:
        def __init__(self, pid):
            self._pid = pid

        def create_time(self):
            raise psutil.AccessDenied(pid=self._pid)

    monkeypatch.setattr(process_registry.psutil, "Process", _Inaccessible)

    store = SchedulerStore(tmp_path / "schedules.sqlite3")
    store.add_item(_item("inaccessible-once", owner=_LIVE))

    reclaimed = reclaim_orphaned_timers(store, _NEW)

    # Inspection failure confirms neither life nor death: the owner
    # is neither reclaimed nor deleted as unrecorded.
    assert reclaimed == []
    assert store.get_item("inaccessible-once").owner_instance_id == _LIVE


def test_damaged_owner_record_only_affects_its_owner(tmp_path, monkeypatch):
    _registry_at_tmp(tmp_path, monkeypatch)
    pid, create_time = _dead_process_identity()
    _write_record(tmp_path, _DEAD, pid, create_time)
    (tmp_path / "scheduler_owners" / f"{_LIVE}.json").write_text("{", encoding="utf-8")
    events: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        "uagent.runtime.logging_setup.log_event",
        lambda code, **fields: events.append((code, fields)),
    )

    store = SchedulerStore(tmp_path / "schedules.sqlite3")
    store.add_item(_item("damaged-once", owner=_LIVE))
    store.add_item(_item("dead-once", owner=_DEAD))
    store.add_item(_item("ghost-once", owner=_GHOST))

    with pytest.raises(process_registry._RegistryScanError):
        process_registry.scheduler_owner_confirmed_dead(_LIVE)

    reclaimed = reclaim_orphaned_timers(store, _NEW)

    # No verdict for the owner whose record is damaged, and the skip is
    # logged; every other owner is still handled.
    assert store.get_item("damaged-once").owner_instance_id == _LIVE
    assert [item.id for item in reclaimed] == ["dead-once"]
    assert store.get_item("ghost-once") is None
    assert [code for code, _ in events] == ["scheduler.reclaim_skipped"]


def test_unlistable_registry_keeps_unrecorded_owner(tmp_path, monkeypatch):
    _registry_at_tmp(tmp_path, monkeypatch)

    def _deny_scandir(path):
        raise PermissionError("cannot list")

    # Path.glob would swallow this error and report an empty
    # directory; the evidence scan must surface it instead.
    monkeypatch.setattr(process_registry.os, "scandir", _deny_scandir)

    store = SchedulerStore(tmp_path / "schedules.sqlite3")
    store.add_item(_item("unlistable-once", owner=_GHOST))

    with pytest.raises(process_registry._RegistryScanError):
        process_registry.scheduler_owner_confirmed_dead(_GHOST)

    assert reclaim_orphaned_timers(store, _NEW) == []
    assert store.get_item("unlistable-once").owner_instance_id == _GHOST


def test_running_older_version_keeps_unrecorded_timers(tmp_path, monkeypatch):
    # UAG up to 0.8.33 registers its process but writes no owner record.
    # While one runs, an unrecorded owner may be that very process.
    _registry_at_tmp(tmp_path, monkeypatch)
    older = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
    store = SchedulerStore(tmp_path / "schedules.sqlite3")
    store.add_item(_item("older-once", owner=_GHOST))
    try:
        _write_registry_only(
            tmp_path, older.pid, psutil.Process(older.pid).create_time()
        )
        reclaim_orphaned_timers(store, _NEW)
        assert store.get_item("older-once").owner_instance_id == _GHOST
    finally:
        older.communicate(b"\n")

    reclaim_orphaned_timers(store, _NEW)
    assert store.get_item("older-once") is None


def test_recorded_live_process_does_not_shield_unrecorded_owner(tmp_path, monkeypatch):
    _registry_at_tmp(tmp_path, monkeypatch)
    other = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
    try:
        create_time = psutil.Process(other.pid).create_time()
        _write_registry_only(tmp_path, other.pid, create_time)
        _write_record(tmp_path, _LIVE, other.pid, create_time)
        assert process_registry.scheduler_owner_confirmed_dead(_GHOST) is None
    finally:
        other.communicate(b"\n")


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux start key")
def test_clock_correction_does_not_kill_live_owner(tmp_path, monkeypatch):
    # On Linux create_time() moves with the wall clock; the same process
    # then reports another creation time than the one recorded.
    _registry_at_tmp(tmp_path, monkeypatch)
    pid, create_time = _live_process_identity()
    _write_record(tmp_path, _LIVE, pid, create_time - 7200.0, process_start_key(pid))

    store = SchedulerStore(tmp_path / "schedules.sqlite3")
    store.add_item(_item("live-once", owner=_LIVE))

    assert reclaim_orphaned_timers(store, _NEW) == []
    assert store.get_item("live-once").owner_instance_id == _LIVE

    # Another boot (or another start) is a different process run, even
    # when the reported creation time happens to match.
    _write_record(tmp_path, _LIVE, pid, create_time, "linux:other-boot:1")
    assert process_registry.scheduler_owner_confirmed_dead(_LIVE) is True


def test_unneeded_owner_records_are_pruned(tmp_path, monkeypatch):
    _registry_at_tmp(tmp_path, monkeypatch)
    pid, create_time = _dead_process_identity()
    _write_record(tmp_path, _DEAD, pid, create_time)
    _write_record(tmp_path, "instance-dead-timer", pid, create_time)
    _write_record(tmp_path, _LIVE, *_live_process_identity())
    store = SchedulerStore(tmp_path / "schedules.sqlite3")
    store.add_item(_item("waiting-once", owner="instance-dead-timer"))

    assert prune_scheduler_owner_records(store) == 1
    # Kept: an owner that still has a timer, and a running process.
    assert process_registry.list_scheduler_owner_record_ids() == [
        "instance-dead-timer",
        _LIVE,
    ]


def test_other_schedules_file_keeps_owner_evidence(tmp_path, monkeypatch):
    # UAGENT_SCHEDULES_FILE can differ between runs that share a state
    # directory; a run on file B cannot see the owner's timers in file A.
    _registry_at_tmp(tmp_path, monkeypatch)
    pid, create_time = _dead_process_identity()
    _write_record(tmp_path, _DEAD, pid, create_time)
    store_a = SchedulerStore(tmp_path / "schedules.sqlite3")
    store_a.add_item(_item("a-once", owner=_DEAD))

    reclaim_orphaned_timers(SchedulerStore(tmp_path / "other.sqlite3"), "instance-b")

    reclaimed = reclaim_orphaned_timers(store_a, _NEW)
    assert [item.id for item in reclaimed] == ["a-once"]


def test_exited_process_record_is_pruned_by_the_default_store(tmp_path, monkeypatch):
    _registry_at_tmp(tmp_path, monkeypatch)
    monkeypatch.setenv("UAGENT_SCHEDULES_FILE", str(tmp_path / "configured.json"))
    with process_registry.tracked_process("cli"):
        assert prune_scheduler_owner_records() == 0
    assert prune_scheduler_owner_records() == 1
    assert process_registry.list_scheduler_owner_record_ids() == []


def test_live_owner_timers_untouched(tmp_path, monkeypatch):
    _registry_at_tmp(tmp_path, monkeypatch)
    pid, create_time = _live_process_identity()
    _write_record(tmp_path, _LIVE, pid, create_time)

    store = SchedulerStore(tmp_path / "schedules.sqlite3")
    store.add_item(_item("live-once", owner=_LIVE))

    reclaimed = reclaim_orphaned_timers(store, _NEW)

    assert reclaimed == []
    assert store.get_item("live-once").owner_instance_id == _LIVE


def test_recycled_pid_does_not_count_as_alive(tmp_path, monkeypatch):
    _registry_at_tmp(tmp_path, monkeypatch)
    pid, create_time = _live_process_identity()
    # Same live pid, but the record's creation time is far in the past:
    # the recorded process is gone and the pid was recycled.
    _write_record(tmp_path, _DEAD, pid, create_time - 100_000.0)

    store = SchedulerStore(tmp_path / "schedules.sqlite3")
    store.add_item(_item("reused-once", owner=_DEAD))

    reclaimed = reclaim_orphaned_timers(store, _NEW)

    assert [item.id for item in reclaimed] == ["reused-once"]
    assert store.get_item("reused-once").owner_instance_id == _NEW


def test_unrecorded_owner_deleted_immediately(tmp_path, monkeypatch):
    _registry_at_tmp(tmp_path, monkeypatch)

    store = SchedulerStore(tmp_path / "schedules.sqlite3")
    store.add_item(_item("ghost-once", owner=_GHOST))
    store.add_item(_item("ghost-periodic", owner=_GHOST, type=SCHEDULE_TYPE_PERIODIC))
    fired = _item("ghost-fired", owner=_GHOST, minutes=-1)
    store.add_item(fired)
    _pending_event_for(store, fired)
    store.add_item(_item("unowned", owner=""))
    store.add_item(_item("own", owner=_NEW))

    reclaimed = reclaim_orphaned_timers(store, _NEW)

    assert reclaimed == []
    assert store.get_item("ghost-once") is None
    assert store.get_item("ghost-periodic") is None
    assert store.list_events("pending") == []
    # Unowned items are claimable by anyone and are not orphans; the new
    # instance's own items are untouched as well.
    assert store.get_item("unowned") is not None
    assert store.get_item("own") is not None


def test_expired_once_of_dead_owner_discarded_not_reclaimed(tmp_path, monkeypatch):
    _registry_at_tmp(tmp_path, monkeypatch)
    pid, create_time = _dead_process_identity()
    _write_record(tmp_path, _DEAD, pid, create_time)

    store = SchedulerStore(tmp_path / "schedules.sqlite3")
    store.add_item(_item("dead-expired", owner=_DEAD, minutes=-5))
    store.add_item(_item("dead-future", owner=_DEAD, minutes=30))

    reclaimed = reclaim_orphaned_timers(store, _NEW)

    assert [item.id for item in reclaimed] == ["dead-future"]
    assert store.get_item("dead-expired") is None
    assert store.get_item("dead-future").owner_instance_id == _NEW


def test_discard_expired_once_items_deletes_bound_pending_events(tmp_path):
    store = SchedulerStore(tmp_path / "schedules.sqlite3")
    expired = _item("expired", owner=_DEAD, minutes=-5)
    store.add_item(expired)
    due = store.claim_due_items(_DEAD, utc_now())
    assert [entry.id for entry, _ in due] == ["expired"]
    # Keep the schedule row (periodic-style finalize) so the pending
    # event stays bound to a still-existing expired one-shot.
    assert store.finalize_claim_with_events(
        expired.id,
        _DEAD,
        format_iso_datetime(utc_now() - timedelta(minutes=5)),
        [{"run_id": "run-expired", "kind": "user", "text": "fired"}],
    )
    assert len(store.list_events("pending")) == 1

    result = store.discard_expired_once_items(_DEAD, utc_now())

    assert result == {"schedules": 1, "events": 1}
    assert store.get_item("expired") is None
    assert store.list_events("pending") == []


def test_pass_fenced_to_local_turn(tmp_path, monkeypatch):
    _registry_at_tmp(tmp_path, monkeypatch)
    pid, create_time = _dead_process_identity()
    _write_record(tmp_path, _DEAD, pid, create_time)
    monkeypatch.setattr(
        "uagent.runtime.identity_context.current_turn_is_local",
        lambda: False,
    )

    store = SchedulerStore(tmp_path / "schedules.sqlite3")
    store.add_item(_item("dead-once", owner=_DEAD))
    store.add_item(_item("ghost-once", owner=_GHOST))

    reclaimed = reclaim_orphaned_timers(store, _NEW)

    assert reclaimed == []
    assert store.get_item("dead-once").owner_instance_id == _DEAD
    assert store.get_item("ghost-once") is not None


def test_startup_notice_lists_reclaimed_timers(tmp_path, monkeypatch, capsys):
    _registry_at_tmp(tmp_path, monkeypatch)
    pid, create_time = _dead_process_identity()
    _write_record(tmp_path, _DEAD, pid, create_time)

    store = SchedulerStore(tmp_path / "schedules.sqlite3")
    store.add_item(_item("dead-once", owner=_DEAD, message="reclaimed reminder"))

    lines = print_reclaimed_timer_notice(store, _NEW)

    assert "1 timer(s) reclaimed from the previous session" in lines[0]
    assert any("reclaimed reminder" in line for line in lines)
    assert capsys.readouterr().out == "".join(f"{line}\n" for line in lines)


def test_start_background_scheduler_runs_reclaim_pass(tmp_path, monkeypatch, capsys):
    _registry_at_tmp(tmp_path, monkeypatch)
    pid, create_time = _dead_process_identity()
    _write_record(tmp_path, _DEAD, pid, create_time)

    store = SchedulerStore(tmp_path / "schedules.sqlite3")
    store.add_item(
        _item(
            "dead-periodic",
            owner=_DEAD,
            type=SCHEDULE_TYPE_PERIODIC,
            message="periodic reminder",
        )
    )

    start_background_scheduler(queue.Queue(), store=store)
    try:
        item = store.get_item("dead-periodic")
        assert item is not None
        assert item.owner_instance_id == scheduler_instance_id()
        out = capsys.readouterr().out
        assert "1 timer(s) reclaimed from the previous session" in out
        assert "periodic reminder" in out
    finally:
        stop_background_scheduler()
