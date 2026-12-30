"""A fired timer reaches the conversation that set it, and says what it is."""

from __future__ import annotations

import queue
from datetime import timedelta
from types import SimpleNamespace

import pytest

from uagent.scheduler import (
    ScheduleItem,
    SchedulerRunStore,
    SchedulerService,
    SchedulerStore,
    delivery,
    format_iso_datetime,
    pending_timer_notice_lines,
    utc_now,
)


@pytest.fixture(autouse=True)
def _no_held_timers(monkeypatch):
    monkeypatch.setattr(delivery, "_held", [])


def _host(session_id="session-a"):
    return SimpleNamespace(session_id=session_id, _session_store_active_id=session_id)


def _event(**changes):
    return {
        "kind": "timer",
        "text": "check the build",
        "schedule_id": "timer-1",
        "schedule_at": "2026-12-30T00:30:00Z",
        "schedule_created_at": "2026-12-30T00:00:00Z",
        "run_id": "run-1",
        "session_id": "session-a",
        **changes,
    }


def _store_with_timer(tmp_path, owner="instance-a"):
    store = SchedulerStore(tmp_path / "schedules.sqlite3")
    store.add_item(
        ScheduleItem(
            id="timer-1",
            type="once",
            at=format_iso_datetime(utc_now() - timedelta(seconds=1)),
            llm_prompt="check the build",
            owner_instance_id=owner,
            session_id="session-a",
        )
    )
    return store


def test_fired_timer_is_not_a_user_event(tmp_path):
    events = queue.Queue()
    SchedulerService(
        events,
        store=_store_with_timer(tmp_path),
        run_store=SchedulerRunStore(tmp_path / "runs.sqlite3"),
        instance_id="instance-a",
    )._fire_due_items()

    event = events.get_nowait()
    assert event["kind"] == "timer"
    assert event["session_id"] == "session-a"
    assert event["schedule_created_at"]
    assert delivery.is_timer_event(event)


@pytest.mark.parametrize(
    ("event", "expected"),
    [
        (_event(), True),
        # Stored by a version that sent timers as user events.
        (_event(kind="user"), True),
        ({"kind": "user", "text": "hello"}, False),
        # A background command's completion notice, relabelled by the loops.
        ({"kind": "timer", "text": "exec finished"}, False),
        (_event(kind="schedule_notice"), False),
        (_event(kind="scheduled_direct"), False),
    ],
)
def test_is_timer_event(event, expected):
    assert delivery.is_timer_event(event) is expected


def test_turn_text_says_it_is_a_timer():
    text = delivery.timer_turn_text(_event())
    assert text.startswith("[Timer]")
    assert "not a new message from the user" in text
    assert "Set at: 2026-" in text and "Due at: 2026-" in text
    assert text.endswith("Request:\ncheck the build")
    assert "earlier conversation" not in text
    assert "earlier conversation" in delivery.timer_turn_text(_event(session_id=""))


@pytest.mark.parametrize(
    ("session_id", "host"),
    [
        ("session-a", _host()),
        ("", _host("session-b")),
        ("session-a", _host("")),
        ("session-a", SimpleNamespace(session_id="session-a")),
    ],
)
def test_timer_runs_unless_it_belongs_elsewhere(session_id, host):
    event = _event(session_id=session_id)
    assert not delivery.hold_timer_for_other_session(event, host)
    assert delivery.take_held_timer(host) is None


def test_timer_waits_for_its_conversation(capsys):
    first, second = _event(), _event(schedule_id="timer-2", text="second")
    other = _host("session-b")
    assert delivery.hold_timer_for_other_session(first, other)
    assert delivery.hold_timer_for_other_session(second, other)
    printed = capsys.readouterr().out
    assert ":load session-a" in printed
    assert "check the build" in printed

    assert delivery.take_held_timer(other) is None
    assert delivery.take_held_timer(_host()) == first
    assert delivery.take_held_timer(_host()) == second
    assert delivery.take_held_timer(_host()) is None


def test_held_timer_is_reported_and_cancelled_at_exit(tmp_path, monkeypatch):
    runs = SchedulerRunStore(tmp_path / "runs.sqlite3")
    run = runs.create("timer-1")
    monkeypatch.setattr(
        "uagent.scheduler.run_store.SchedulerRunStore", lambda *args: runs
    )
    delivery.hold_timer_for_other_session(_event(run_id=run.run_id), _host("session-b"))

    held = delivery.discard_held_timers()
    lines = pending_timer_notice_lines(
        SchedulerStore(tmp_path / "schedules.sqlite3"), "instance-a", held=held
    )

    assert len(lines) == 2
    assert "1" in lines[0]
    assert "check the build" in lines[1]
    assert runs.get(run.run_id).status == "cancelled"
    assert delivery.discard_held_timers() == []


def test_timers_taken_over_from_a_dead_process_run_in_the_new_conversation(tmp_path):
    store = _store_with_timer(tmp_path, owner="old")
    store.reclaim_orphaned_instance("old", "new")
    assert store.get_item("timer-1").session_id == ""

    events = queue.Queue()
    SchedulerService(
        events,
        store=store,
        run_store=SchedulerRunStore(tmp_path / "runs.sqlite3"),
        instance_id="new",
    )._fire_due_items()
    event = events.get_nowait()
    assert not delivery.hold_timer_for_other_session(event, _host("session-b"))


def test_pending_events_taken_over_lose_their_session(tmp_path):
    store = _store_with_timer(tmp_path, owner="old")
    store.claim_due_items("old", utc_now())
    store.finalize_claim_with_events("timer-1", "old", None, [_event()])
    store.reclaim_orphaned_instance("old", "new")
    assert store.list_events("pending")[0]["payload"]["session_id"] == ""
