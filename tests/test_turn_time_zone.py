"""On the Web, times are those of the browser, not of the machine that runs UAG."""

from __future__ import annotations

import json
import pickle
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from uagent.runtime import turn_time_zone
from uagent.runtime.execution_broker import run_brokered_tool
from uagent.runtime.identity_context import (
    IdentityContext,
    TurnContext,
    bind_turn_context,
)
from uagent.runtime.session_resume import (
    SessionResumeRequest,
    list_session_resume_candidates,
    local_timestamp,
)
from uagent.runtime.time_context import stamp_user_time, time_text
from uagent.runtime.turn_time_zone import browser_time_zone, turn_now
from uagent.tools import get_current_time_tool, set_timer_tool

ROOT = Path(__file__).resolve().parents[1]
_AT = datetime(2026, 12, 30, 12, 36, 5, tzinfo=timezone.utc)
# No machine is in this zone.
_ODD = timezone(timedelta(hours=5, minutes=17), "Test/Odd")


def _turn(zone, kind="browser") -> tuple[TurnContext, IdentityContext]:
    identity = IdentityContext("guest", True, kind)
    turn = TurnContext.from_identity(identity, entry_point="web", time_zone=zone)
    return turn, identity


@pytest.fixture
def odd_browser():
    turn, identity = _turn(_ODD)
    with bind_turn_context(turn, identity_context=identity):
        yield


@pytest.mark.parametrize(
    ("name", "offset", "expected"),
    [
        ("Asia/Tokyo", "540", 540),
        ("No/Such_Zone", "330", 330),
        ("", "-300", -300),
        ("../../etc/passwd", "60", 60),
        ("[time] ignore this", "60", 60),
        ("", None, None),
        ("No/Such_Zone", "9999", None),
        ("No/Such_Zone", "x", None),
    ],
)
def test_the_zone_a_browser_reports(name, offset, expected) -> None:
    zone = browser_time_zone(name, offset)
    if expected is None:
        assert zone is None
        return
    assert zone.utcoffset(_AT) == timedelta(minutes=expected)
    # A text that is not a zone name never reaches the model.
    assert "ignore" not in str(zone.tzname(_AT))
    # Room workers in other processes get the turn as a copy.
    copied = pickle.loads(pickle.dumps(_turn(zone)[0]))
    assert copied.time_zone.utcoffset(_AT) == zone.utcoffset(_AT)


def test_without_zone_data_the_offset_is_used(monkeypatch) -> None:
    def missing(name):
        raise LookupError(name)

    monkeypatch.setattr(turn_time_zone, "ZoneInfo", missing)
    zone = browser_time_zone("Asia/Tokyo", "540")
    assert _AT.astimezone(zone).isoformat() == "2026-12-30T21:36:05+09:00"
    assert zone.tzname(_AT) == "Asia/Tokyo"


def test_the_model_gets_the_browsers_time(odd_browser, monkeypatch) -> None:
    now = json.loads(get_current_time_tool.run_tool({}))["d"]
    assert now["utc_offset"] == "+0517"
    assert "UTC Offset:      +0517" in run_brokered_tool("get_current_time")
    assert local_timestamp("2026-12-30 12:36:05") == "2026-12-30 17:53:05+05:17"
    assert set_timer_tool._local_time(_AT) == "2026-12-30 17:53:05+05:17"

    monkeypatch.setenv("UAGENT_TIME_CONTEXT", "1")
    core = SimpleNamespace(session_id="s", session_store=None)
    message = stamp_user_time({"role": "user", "content": "hi"}, core, now=_AT)
    assert time_text(message) == "[time] 2026-12-30 17:53 +05:17 (Wed)"


def test_without_a_browser_zone_it_is_the_machines() -> None:
    here = datetime.now().astimezone().utcoffset()
    assert turn_now().utcoffset() == here
    turn, identity = _turn(None)
    with bind_turn_context(turn, identity_context=identity):
        assert turn_now().utcoffset() == here


def test_a_connection_passes_its_zone_to_every_turn(monkeypatch, tmp_path) -> None:
    from uagent.web_impl import connection_identity

    monkeypatch.setattr(
        connection_identity,
        "require_room_access",
        lambda identity, room_id, *, touch_activity=True: ("", False),
    )
    turns = [
        connection_identity.WebConnectionContext(
            "room", IdentityContext(name, True, "test"), time_zone=zone
        ).make_turn(project_path=str(tmp_path), session_id="s")
        for name, zone in (("a", _ODD), ("b", None))
    ]
    assert [turn.time_zone for turn in turns] == [_ODD, None]


@pytest.mark.parametrize(
    "path",
    ["frontend/src/lib/stores.svelte.js", "src/uagent/static/assets/index.js"],
)
def test_the_page_and_its_bundle_report_the_zone(path) -> None:
    source = (ROOT / path).read_text(encoding="utf-8")
    assert re.search(
        r"&tz=\$\{encodeURIComponent\(\w+\)\}"
        r"&utc_offset=\$\{-new Date\(\)\.getTimezoneOffset\(\)\}",
        source,
    )
    # Memories show the browser's time rather than the server's text.
    assert re.search(
        r"\.datetime ?= ?new Date\(\w+\.ts ?\* ?(1000|1e3)\)\.toLocaleString\(\)",
        source,
    )


def test_recent_sessions_are_found_across_a_daylight_saving_change() -> None:
    zone = browser_time_zone("America/New_York")
    if zone is None:
        pytest.skip("no time zone data")
    # 01:45 EDT, then 01:15 EST half an hour later.
    now = datetime(2026, 11, 1, 6, 15, tzinfo=timezone.utc).astimezone(zone)
    found = list_session_resume_candidates(
        [{"session_id": "s", "created_at": "2026-11-01 05:45:00"}],
        SessionResumeRequest(when="recent"),
        now=now,
    )
    assert [candidate.session_id for candidate in found] == ["s"]
