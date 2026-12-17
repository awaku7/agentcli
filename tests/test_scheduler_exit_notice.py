from __future__ import annotations

from datetime import timedelta
import queue

import pytest

from uagent.scheduler import (
    SCHEDULE_TYPE_ONCE,
    SCHEDULE_TYPE_PERIODIC,
    ScheduleItem,
    SchedulerStore,
    format_iso_datetime,
    pending_owned_timers,
    print_pending_timer_notice,
    scheduler_instance_id,
    start_background_scheduler,
    stop_background_scheduler,
    utc_now,
)

_OWNER = "instance-self"
_OTHER = "instance-other"


def _item(
    item_id: str,
    *,
    owner: str = _OWNER,
    type: str = SCHEDULE_TYPE_ONCE,
    enabled: bool = True,
    message: str = "timer message",
    minutes: int = 30,
) -> ScheduleItem:
    return ScheduleItem(
        id=item_id,
        type=type,
        at=format_iso_datetime(utc_now() + timedelta(minutes=minutes)),
        message=message,
        owner_instance_id=owner,
        enabled=enabled,
    )


def _store(tmp_path) -> SchedulerStore:
    return SchedulerStore(tmp_path / "schedules.json")


def test_pending_owned_timers_counts_only_own_enabled_once_items(tmp_path):
    store = _store(tmp_path)
    store.add_item(_item("own-pending"))
    store.add_item(_item("other-owner", owner=_OTHER))
    store.add_item(_item("unowned", owner=""))
    store.add_item(_item("own-disabled", enabled=False))
    store.add_item(_item("own-periodic", type=SCHEDULE_TYPE_PERIODIC))

    pending = pending_owned_timers(store, _OWNER)

    assert [item.id for item in pending] == ["own-pending"]


def test_pending_owned_timers_empty_owner_counts_nothing(tmp_path):
    store = _store(tmp_path)
    store.add_item(_item("unowned", owner=""))

    assert pending_owned_timers(store, "") == []


def test_fired_timer_is_no_longer_counted(tmp_path):
    store = _store(tmp_path)
    store.add_item(_item("own-pending"))
    # A fired one-shot item is deleted from the store by finalize_claim.
    store.delete_item("own-pending")

    assert pending_owned_timers(store, _OWNER) == []


def test_notice_prints_own_pending_timers(tmp_path, capsys):
    store = _store(tmp_path)
    store.add_item(_item("own-1", message="first timer"))
    store.add_item(_item("own-2", message="second timer"))
    store.add_item(_item("other-1", owner=_OTHER, message="not ours"))

    print_pending_timer_notice(store, _OWNER)

    out = capsys.readouterr().out
    assert "2 pending timer(s)" in out
    assert "first timer" in out
    assert "second timer" in out
    assert "not ours" not in out


def test_notice_silent_when_nothing_pending(tmp_path, capsys):
    store = _store(tmp_path)
    store.add_item(_item("other-1", owner=_OTHER))
    store.add_item(_item("own-disabled", enabled=False))

    print_pending_timer_notice(store, _OWNER)

    assert capsys.readouterr().out == ""


def test_stop_background_scheduler_prints_notice(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("UAGENT_SCHEDULES_FILE", str(tmp_path / "schedules.json"))
    store = SchedulerStore()
    store.add_item(
        _item("exit-own", owner=scheduler_instance_id(), message="shutdown timer")
    )
    store.add_item(_item("exit-other", owner=_OTHER, message="someone else"))

    start_background_scheduler(queue.Queue(), store=store)
    try:
        stop_background_scheduler()
    finally:
        # A second stop with no runtime must stay silent and harmless.
        stop_background_scheduler()

    out = capsys.readouterr().out
    assert "1 pending timer(s)" in out
    assert "shutdown timer" in out
    assert "someone else" not in out


def test_stop_background_scheduler_silent_without_pending(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("UAGENT_SCHEDULES_FILE", str(tmp_path / "schedules.json"))
    store = SchedulerStore()

    start_background_scheduler(queue.Queue(), store=store)
    try:
        stop_background_scheduler()
    finally:
        stop_background_scheduler()

    assert capsys.readouterr().out == ""


@pytest.fixture(autouse=True)
def _ensure_scheduler_stopped():
    yield
    stop_background_scheduler()
