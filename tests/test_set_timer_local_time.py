"""set_timer tells due times in the user's time zone, not in UTC."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from uagent.scheduler import ScheduleItem
from uagent.tools import set_timer_tool

_DUE = datetime(2026, 12, 30, 7, 5, tzinfo=timezone.utc)
_LOCAL = _DUE.astimezone().isoformat(sep=" ", timespec="seconds")


def test_os_timer_shows_the_local_due_time(monkeypatch):
    monkeypatch.setattr(set_timer_tool, "utc_now", lambda: _DUE)
    monkeypatch.setattr(
        set_timer_tool,
        "create_os_schedule",
        lambda **kwargs: {"ok": True, "job_name": "job", "raw_output": ""},
    )
    shown = json.loads(set_timer_tool._run_create_os(0, "m", "check", []))["msg"]
    assert _LOCAL in shown
    assert not re.search(r"\d\dZ", shown)


def test_list_shows_the_local_due_time(monkeypatch):
    item = ScheduleItem(id="timer-1", type="once", at="2026-12-30T07:05:00Z")

    class Store:
        def list_items(self):
            return [item]

    monkeypatch.setattr(set_timer_tool, "SchedulerStore", Store)
    monkeypatch.setattr(set_timer_tool, "list_os_schedules", list)
    result = json.loads(set_timer_tool._run_list())
    assert _LOCAL in result["msg"]
    assert result["d"]["internal"][0]["at"] == _LOCAL
    # It stays in UTC where it is stored.
    assert item.at == "2026-12-30T07:05:00Z"
