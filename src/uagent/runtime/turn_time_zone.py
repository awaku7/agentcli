"""The time zone that the person of the current turn reads times in.

A browser may be in another zone than the machine that runs UAG, so a Web turn
carries the zone its connection reported. Without one (CLI, GUI, an older page)
times are in the zone of this machine.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any
from zoneinfo import ZoneInfo

from .identity_context import get_current_turn_context

_ZONE_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_+\-/]{0,63}")
_MAX_OFFSET_MIN = 14 * 60


def browser_time_zone(name: Any, offset_min: Any = None) -> tzinfo | None:
    """The zone a browser reported, or None when it cannot be used.

    Python has no zone data of its own on Windows; the browser's current offset
    from UTC stands in for a zone that cannot be found by its name.
    """
    text = str(name or "").strip()
    if not _ZONE_NAME.fullmatch(text):
        text = ""
    if text:
        try:
            return ZoneInfo(text)
        except Exception:
            pass
    try:
        minutes = int(str(offset_min))
    except ValueError:
        return None
    if abs(minutes) > _MAX_OFFSET_MIN:
        return None
    offset = timedelta(minutes=minutes)
    return timezone(offset, text) if text else timezone(offset)


def turn_time_zone() -> tzinfo | None:
    """The zone of the current turn's browser, if it has one."""
    return getattr(get_current_turn_context(), "time_zone", None)


def as_turn_time(when: datetime) -> datetime:
    """An aware time in the current turn's zone, else in this machine's."""
    return when.astimezone(turn_time_zone())


def turn_now() -> datetime:
    return as_turn_time(datetime.now(timezone.utc))


__all__ = ["as_turn_time", "browser_time_zone", "turn_now", "turn_time_zone"]
