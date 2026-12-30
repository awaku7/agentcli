"""An OS timer reaches the process that has its conversation open."""

from __future__ import annotations

import os
import queue

import pytest

from uagent import util_cmd_session
from uagent.runtime import process_registry
from uagent.scheduler import (
    SchedulerRunStore,
    SchedulerService,
    SchedulerStore,
    os_timer,
)
from uagent.scheduler.delivery import timer_line, timer_turn_text

_TIMER = {
    "session_id": "session-a",
    "created_at": "2026-12-30T00:00:00+00:00",
    "due_at": "2026-12-30T01:00:00+00:00",
}


@pytest.fixture
def schedules(tmp_path, monkeypatch):
    path = tmp_path / "schedules.json"
    monkeypatch.setenv("UAGENT_SCHEDULES_FILE", str(path))
    monkeypatch.setattr(os_timer, "_open_conversation_owner", lambda _id: "open-uag")
    return SchedulerStore()


def _on_poll(monkeypatch, action):
    monkeypatch.setattr(os_timer.time, "sleep", lambda _seconds: action())


def test_open_process_receives_the_timer_as_its_own(schedules, tmp_path, monkeypatch):
    events = queue.Queue()
    service = SchedulerService(
        events,
        store=schedules,
        run_store=SchedulerRunStore(tmp_path / "runs.sqlite3"),
        instance_id="open-uag",
    )
    _on_poll(monkeypatch, service._fire_due_items)
    prompt = "x" * 5000

    assert os_timer.deliver_to_open_conversation(_TIMER, prompt, ["read_file"])

    event = events.get_nowait()
    assert events.empty()
    assert event["kind"] == "timer"
    assert event["session_id"] == "session-a"
    assert event["text"] == prompt
    assert event["schedule_at"] == "2026-12-30T01:00:00Z"
    assert "Set at: 2026" in timer_turn_text(event)
    run = SchedulerRunStore(tmp_path / "runs.sqlite3").get(event["run_id"])
    assert run.metadata["required_tools"] == ["read_file"]


def test_receiving_process_is_told_the_folder(schedules, monkeypatch):
    prompts = []

    def take():
        for item in schedules.list_items():
            prompts.append(item.llm_prompt)
            schedules.delete_item(item.id)

    _on_poll(monkeypatch, take)
    timer = {**_TIMER, "cwd": "/work/project-a"}
    assert os_timer.deliver_to_open_conversation(timer, "read notes.txt")
    assert prompts[0].startswith("read notes.txt\n")
    assert "/work/project-a" in prompts[0]
    # The line on the screen shows only what the timer asks for.
    assert timer_line({"text": prompts[0]}).endswith(": read notes.txt")


def test_timer_nobody_takes_is_taken_back(schedules, monkeypatch):
    monkeypatch.setattr(os_timer, "_DELIVERY_WAIT_SEC", 0.0)
    assert not os_timer.deliver_to_open_conversation(_TIMER, "check")
    assert schedules.list_items() == []


def test_timer_taken_at_the_last_moment_is_not_run_twice(schedules, monkeypatch):
    monkeypatch.setattr(os_timer, "_DELIVERY_WAIT_SEC", 0.0)
    delete_item = SchedulerStore.delete_item

    def taken_first(self, schedule_id):
        delete_item(self, schedule_id)
        return delete_item(self, schedule_id)

    monkeypatch.setattr(SchedulerStore, "delete_item", taken_first)
    assert os_timer.deliver_to_open_conversation(_TIMER, "check")


def test_early_job_is_due_at_once(schedules, monkeypatch):
    seen = []

    def take():
        items = schedules.list_items()
        seen.extend(item.due() for item in items)
        for item in items:
            schedules.delete_item(item.id)

    _on_poll(monkeypatch, take)
    timer = {**_TIMER, "due_at": "2126-01-01T00:00:00+00:00"}
    assert os_timer.deliver_to_open_conversation(timer, "check")
    assert seen == [True]


def test_nothing_is_stored_without_an_open_conversation(schedules, monkeypatch):
    monkeypatch.setattr(os_timer, "_open_conversation_owner", lambda _id: "")
    assert not os_timer.deliver_to_open_conversation(_TIMER, "check")
    assert not os_timer.deliver_to_open_conversation({}, "check")
    assert schedules.list_items() == []


def test_owner_of_a_running_process(tmp_path, monkeypatch):
    from uagent.scheduler import scheduler_instance_id

    monkeypatch.setattr(process_registry, "get_state_dir", lambda: tmp_path)
    find = process_registry.scheduler_instance_of_process
    assert find(os.getpid()) == ""
    with process_registry.tracked_process("cli"):
        assert find(os.getpid()) == scheduler_instance_id()
        assert find(os.getpid() + 1) == ""
        monkeypatch.setenv("UAGENT_SCHEDULES_FILE", str(tmp_path / "other.json"))
        assert find(os.getpid()) == ""
        monkeypatch.delenv("UAGENT_SCHEDULES_FILE")
    # It has exited: a timer stored for it would not run.
    assert find(os.getpid()) == ""


def test_load_tells_how_many_timers_ran(capsys):
    def user(text):
        return {"role": "user", "content": text}

    show = util_cmd_session._print_timers_since_last_message
    timer = user(timer_turn_text({"text": "check"}))
    show(
        [timer, user("hello"), {"role": "assistant", "content": "hi"}], prefix="[load]"
    )
    assert capsys.readouterr().out == ""
    show(
        [user("hello"), timer, {"role": "assistant", "content": "ok"}, timer],
        prefix="[load]",
    )
    assert capsys.readouterr().out.rstrip().endswith("2")


def test_set_timer_records_where_the_user_is(tmp_path, monkeypatch):
    from uagent.tools import set_timer_tool

    seen = {}
    monkeypatch.setenv("UAGENT_WORKDIR", str(tmp_path / "configured"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        set_timer_tool,
        "create_os_schedule",
        lambda **kwargs: seen.update(kwargs) or {"ok": True, "job_name": "job"},
    )
    set_timer_tool._run_create_os(60, "m", "check", [])
    assert os.path.samefile(seen["cwd"], tmp_path)
    assert seen["workdir"] == str(tmp_path / "configured")
