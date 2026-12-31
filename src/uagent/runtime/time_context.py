"""Tell the model when each user message was sent, and after how long a break.

The time travels as a ``_uagent_time`` record next to the message content and
becomes text only in the copy that goes to the provider
(``project_messages_for_provider``). So the content that is shown, searched and
remembered stays what the user wrote. The record is written once and never
recomputed: earlier messages are sent unchanged, and prompt caches keep working.

Off unless ``UAGENT_TIME_CONTEXT`` is on. When off, nothing is recorded and
records from earlier are not sent.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from ..env_utils import env_get

TIME_KEY = "_uagent_time"
# A shorter break says nothing about whether earlier results are still current.
MIN_SHOWN_GAP_SEC = 300
_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")

GUIDANCE = """\
## Time
- A line that starts with [time] before a user message was added by the program. \
It says when the message was sent and, after a break, how long after the previous \
turn ended. The user did not write it; do not imitate it in your answers.
- After a long break, files, git state, running processes and outside facts from \
earlier in the conversation may have changed. Check them again before you rely on \
them.
- For the exact current time, call get_current_time."""


def time_context_enabled() -> bool:
    value = str(env_get("UAGENT_TIME_CONTEXT", "0") or "0").strip().lower()
    return value in {"1", "true", "yes", "on"}


def _session_id(core: Any) -> str:
    return str(
        getattr(core, "_session_store_active_id", "")
        or getattr(core, "session_id", "")
        or ""
    )


def note_turn_ended(core: Any, *, now: float | None = None) -> None:
    """Remember when a turn ended, however it ended. Best-effort."""
    if not time_context_enabled():
        return
    ended_at = datetime.now(timezone.utc).timestamp() if now is None else float(now)
    session_id = _session_id(core)
    try:
        ends = getattr(core, "_turn_ends", None)
        if not isinstance(ends, dict):
            ends = core._turn_ends = {}
        ends[session_id] = ended_at
    except Exception:
        pass
    try:
        core.session_store.note_turn_ended(session_id, ended_at)
    except Exception:
        # No session store, or it cannot be written now.
        pass


def _last_turn_end(core: Any) -> float | None:
    session_id = _session_id(core)
    try:
        ended_at = core.session_store.turn_ended_at(session_id)
        if ended_at is not None:
            return float(ended_at)
    except Exception:
        pass
    ends = getattr(core, "_turn_ends", None)
    return ends.get(session_id) if isinstance(ends, dict) else None


def stamp_user_time(
    message: dict[str, Any],
    core: Any,
    *,
    remote: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Record the time on a user message; call it before the message is logged.

    A Web user's message is recorded in the zone of their browser. A remote
    peer's message without one is recorded in UTC, so that this machine's time
    zone does not reach a conversation the peer can read. ``remote`` is for
    peers without an identity of their own; a turn that is bound to an identity
    other than the local user's is recognised here.
    """
    if not time_context_enabled() or TIME_KEY in message:
        return message
    from .identity_context import current_turn_is_local
    from .turn_time_zone import turn_time_zone

    zone = turn_time_zone()
    remote = remote or not current_turn_is_local()
    local = (now or datetime.now(timezone.utc)).astimezone(zone)
    hidden = remote and zone is None
    offset = timedelta(0) if hidden else (local.utcoffset() or timedelta(0))
    ended_at = _last_turn_end(core)
    gap = None if ended_at is None else int(local.timestamp() - ended_at)
    message[TIME_KEY] = {
        "at": local.astimezone(timezone.utc).isoformat(timespec="seconds"),
        "offset_min": int(offset.total_seconds() // 60),
        # The clock may have been set back.
        "gap_sec": gap if gap is not None and gap >= 0 else None,
    }
    if remote:
        message[TIME_KEY]["remote"] = True
    return message


def last_user_message_is_remote(messages: list[dict[str, Any]]) -> bool:
    """Whether a message the program adds for the user continues a remote turn."""
    for message in reversed(messages):
        record = message.get(TIME_KEY) if isinstance(message, dict) else None
        if isinstance(record, dict):
            return record.get("remote") is True
    return False


def stamp_turn_message(messages: list[dict[str, Any]], core: Any) -> None:
    """Stamp the message that starts a turn if its entry point did not."""
    for message in reversed(messages):
        role = message.get("role") if isinstance(message, dict) else None
        if role == "system":
            continue
        if role == "user" and not message.get("_uagent_internal"):
            stamp_user_time(message, core, remote=last_user_message_is_remote(messages))
        return


def _duration(seconds: int) -> str:
    minutes = seconds // 60
    days, hours, minutes = minutes // 1440, minutes // 60 % 24, minutes % 60
    if days:
        return f"{days}d {hours}h"
    return f"{hours}h {minutes}m" if hours else f"{minutes}m"


def time_text(message: Any) -> str:
    """The line for the model, or "" when there is none to send."""
    record = message.get(TIME_KEY) if isinstance(message, dict) else None
    if not isinstance(record, dict) or not time_context_enabled():
        return ""
    try:
        offset = int(record.get("offset_min") or 0)
        zone = timezone(timedelta(minutes=offset))
        when = datetime.fromisoformat(str(record["at"])).astimezone(zone)
        gap = record.get("gap_sec")
        text = (
            f"[time] {when:%Y-%m-%d %H:%M} "
            f"{when.isoformat()[-6:] if offset else 'UTC'} "
            f"({_WEEKDAYS[when.weekday()]})"
        )
        if gap is not None and int(gap) >= MIN_SHOWN_GAP_SEC:
            text += f"; {_duration(int(gap))} since the previous turn ended"
        return text
    except (KeyError, TypeError, ValueError, OverflowError):
        return ""


def with_time_text(content: Any, message: dict[str, Any]) -> Any:
    """A user message's content with its time line in front."""
    text = time_text(message)
    if not text:
        return content
    if isinstance(content, list):
        return [{"type": "text", "text": text}, *content]
    return f"{text}\n{content or ''}"


def add_time_guidance(projected: list[dict[str, Any]]) -> None:
    """Explain the time lines in the system prompt of a request copy."""
    for message in projected:
        if message.get("role") != "system":
            return
        if isinstance(message.get("content"), str):
            message["content"] = f"{message['content']}\n\n{GUIDANCE}"
            return


def with_time_guidance(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The messages as requests explain them, for a cache made from a history."""
    if not any(time_text(message) for message in messages):
        return messages
    explained = [
        dict(message) if message.get("role") == "system" else message
        for message in messages
    ]
    add_time_guidance(explained)
    return explained


__all__ = [
    "GUIDANCE",
    "TIME_KEY",
    "add_time_guidance",
    "last_user_message_is_remote",
    "note_turn_ended",
    "stamp_turn_message",
    "stamp_user_time",
    "time_context_enabled",
    "time_text",
    "with_time_guidance",
    "with_time_text",
]
