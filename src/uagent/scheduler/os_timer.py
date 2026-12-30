"""Run a fired OS timer in the conversation that set it.

The OS starts a separate CLI process for the timer. When no process has that
conversation open, the run continues it; otherwise it keeps the new
conversation of its own process.
"""

from __future__ import annotations

import os
import time
from typing import Any

from .delivery import timer_line, timer_turn_text

# How long a timer waits for another one that runs in the same conversation.
_TIMER_WAIT_SEC = 600.0
_TIMER_POLL_SEC = 1.0


def _claim_conversation(store: Any, session_id: str) -> bool:
    """Take the conversation; wait for a timer in it, but not for a person."""
    from ..runtime.session_store_presence import KIND_TIMER

    deadline = time.monotonic() + _TIMER_WAIT_SEC
    while not store.claim_session_for_timer(session_id):
        holders = store.open_session_kinds(session_id)
        if holders - {KIND_TIMER} or time.monotonic() >= deadline:
            return False
        time.sleep(_TIMER_POLL_SEC)
    return True


def resume_timer_conversation(
    core: Any, store: Any, messages: list[dict[str, Any]], session_id: str
) -> bool:
    """Replace this process's new conversation with the one that set the timer.

    Returns False, with nothing changed, when that conversation is open
    elsewhere, is gone, or cannot be restored.
    """
    target = str(session_id or "").strip()
    backend = os.environ.get("UAGENT_SESSION_BACKEND", "sqlite").strip().lower()
    if not target or store is None or backend != "sqlite":
        return False
    from ..runtime.session_restore import bind_session
    from ..util_cmd_session import _restore_sqlite_session_context

    fresh_id = str(getattr(core, "session_id", "") or "")
    try:
        row = store.get_session(target)
        # A Web identity's conversation is not the local user's to continue.
        if row.get("principal_id") or row.get("room_id"):
            return False
        if not _claim_conversation(store, target):
            return False
    except Exception:
        return False

    workdir = os.getcwd()
    try:
        # Read only now: the timer waited for may have added to it.
        restored = _restore_sqlite_session_context(
            target, store.list_messages(target), core=core, store=store
        )
    except Exception:
        restored = None
    # The timer runs where it was set, also when the conversation has moved on.
    # The model is told about the difference before its next request.
    os.chdir(workdir)
    if not restored:
        bind_session(core, fresh_id, store)
        return False
    messages[:] = restored
    if fresh_id and fresh_id != target:
        try:
            store.delete_session(fresh_id)
        except Exception:
            pass
    return True


def os_timer_turn_text(
    timer: dict[str, Any], prompt: str, *, resumed: bool
) -> tuple[str, str]:
    """The line to show and the turn input for a fired OS timer."""
    event = {
        "text": prompt,
        "schedule_at": timer.get("due_at"),
        "schedule_created_at": timer.get("created_at"),
        "session_id": timer.get("session_id") if resumed else "",
    }
    return timer_line(event), timer_turn_text(event)


__all__ = ["os_timer_turn_text", "resume_timer_conversation"]
