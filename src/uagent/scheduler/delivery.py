"""Hand a fired timer to the conversation that set it.

The CLI and GUI loops take fired timers from the event queue. A timer is not
something the user typed, and it belongs to the conversation in which it was
set: another conversation may be open by the time it fires.
"""

from __future__ import annotations

import threading
from typing import Any

from .models import parse_iso_datetime

# Fired timers waiting for their conversation to be opened again. They live as
# long as this process, like the timers it owns.
_held: list[dict[str, Any]] = []
_held_lock = threading.Lock()


TIMER_TEXT_PREFIX = "[Timer]"


def is_timer_event(event: Any) -> bool:
    """Whether a queue event is a fired timer that runs an LLM turn.

    An event stored by an older version still has the kind ``user``.
    """
    return (
        isinstance(event, dict)
        and event.get("kind") in ("timer", "user")
        and bool(event.get("schedule_id"))
    )


def _current_session_ids(host: Any) -> set[str]:
    values = (
        getattr(host, "_session_store_active_id", None),
        getattr(host, "session_id", None),
    )
    return {value for value in values if isinstance(value, str) and value}


def _targets_other_session(event: dict[str, Any], host: Any) -> bool:
    """Only a proven mismatch counts, as for background exec notices."""
    session_id = event.get("session_id")
    current = _current_session_ids(host)
    return bool(session_id and current) and session_id not in current


def _local_time(value: Any) -> str:
    try:
        when = parse_iso_datetime(str(value or "")).astimezone()
    except Exception:
        return ""
    return when.strftime("%Y-%m-%d %H:%M:%S")


def timer_label(event: dict[str, Any]) -> str:
    # Its first paragraph; what follows may be notes for the model.
    first = str(event.get("text") or "").strip().partition("\n\n")[0]
    return " ".join(first.split())[:80]


def timer_line(event: dict[str, Any]) -> str:
    """The line that shows a timer: when it was due and what it asks for."""
    from ..i18n import _

    return _("[timer] - %(at)s: %(label)s") % {
        "at": _local_time(event.get("schedule_at")) or "?",
        "label": timer_label(event),
    }


def timer_turn_text(event: dict[str, Any]) -> str:
    """The turn input for a fired timer, told apart from what the user types."""
    lines = [
        f"{TIMER_TEXT_PREFIX} A timer set earlier with set_timer has fired. This is "
        "not a new message from the user."
    ]
    times = [
        f"{name}: {when}"
        for name, when in (
            ("Set at", _local_time(event.get("schedule_created_at"))),
            ("Due at", _local_time(event.get("schedule_at"))),
        )
        if when
    ]
    if times:
        lines.append(", ".join(times) + " (local time)")
    if not event.get("session_id"):
        lines.append("It may have been set in an earlier conversation.")
    lines += ["Request:", str(event.get("text") or "")]
    return "\n".join(lines)


def hold_timer_for_other_session(event: dict[str, Any], host: Any) -> bool:
    """Keep a timer of another conversation and tell the user about it.

    Returns False when the timer may run in the conversation open now.
    """
    if not _targets_other_session(event, host):
        return False
    with _held_lock:
        _held.append(dict(event))
    from ..i18n import _

    print(
        _(
            "[timer] Held for another conversation. To run it, open that "
            "conversation with :load %(session)s"
        )
        % {"session": event["session_id"]}
    )
    print(timer_line(event))
    return True


def take_held_timer(host: Any) -> dict[str, Any] | None:
    """The oldest held timer of the conversation open now, or None."""
    current = _current_session_ids(host)
    with _held_lock:
        for index, event in enumerate(_held):
            if event.get("session_id") in current:
                return _held.pop(index)
    return None


def discard_held_timers() -> list[dict[str, Any]]:
    """Give up the timers still held when the process exits."""
    with _held_lock:
        events = list(_held)
        _held.clear()
    if events:
        from .run_store import SchedulerRunStore

        try:
            store = SchedulerRunStore()
        except Exception:
            return events
        for event in events:
            try:
                store.finish(
                    str(event.get("run_id") or ""),
                    status="cancelled",
                    error="its conversation was not opened before exit",
                )
            except Exception:
                continue
    return events


__all__ = [
    "TIMER_TEXT_PREFIX",
    "discard_held_timers",
    "hold_timer_for_other_session",
    "is_timer_event",
    "take_held_timer",
    "timer_line",
    "timer_turn_text",
]
