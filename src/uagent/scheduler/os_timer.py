"""Run a fired OS timer in the conversation that set it.

The OS starts a separate CLI process for the timer. When a CLI or GUI process
has that conversation open, the timer is handed to it. When none has, this
process continues the conversation. Otherwise it keeps its own, new one.
"""

from __future__ import annotations

import os
import time
from typing import Any
from uuid import uuid4

from .delivery import timer_line, timer_turn_text
from .models import ScheduleItem, format_iso_datetime, parse_iso_datetime, utc_now

# How long a timer waits for another one that runs in the same conversation.
_TIMER_WAIT_SEC = 600.0
_TIMER_POLL_SEC = 1.0


# How long to wait for the process that has the conversation open. Its scheduler
# looks for due timers twice a second, also while the model is working.
_DELIVERY_WAIT_SEC = 10.0
_DELIVERY_POLL_SEC = 0.2


def _open_conversation_owner(session_id: str) -> str:
    """The scheduler instance of the process that has a conversation open."""
    from ..runtime.process_registry import scheduler_instance_of_process
    from ..runtime.session_store import SessionStore
    from ..runtime.session_store_presence import KIND_INTERACTIVE

    store = SessionStore.from_environment()
    if store is None:
        return ""
    try:
        holders = store.open_session_holders(session_id)
    finally:
        store.close()
    for pid, kind in holders:
        if kind == KIND_INTERACTIVE:
            owner = scheduler_instance_of_process(pid)
            if owner:
                return owner
    return ""


def deliver_to_open_conversation(
    timer: dict[str, Any], prompt: str, required_tools: list[str] | None = None
) -> bool:
    """Hand a fired OS timer to the process that has its conversation open.

    The timer becomes a due timer of that process, which then treats it like
    one of its own. Returns False when this process has to run it: exactly one
    of the two gets it, because firing it and taking it back both need its row.
    """
    from .store import SchedulerStore

    session_id = str(timer.get("session_id") or "").strip()
    if not session_id or not prompt.strip():
        return False
    if timer.get("cwd"):
        # That process stays where the user has moved it since.
        prompt += (
            f"\n\nThis timer was set in the folder {timer['cwd']}. Relative paths in "
            "the request are relative to that folder, also when the current folder "
            "is another one now."
        )
    try:
        owner = _open_conversation_owner(session_id)
        if not owner:
            return False
        now = format_iso_datetime(utc_now())
        due_at = str(timer.get("due_at") or "") or now
        store = SchedulerStore()
        item = store.add_item(
            ScheduleItem(
                id=str(uuid4()),
                type="once",
                # The OS may start the job a moment early.
                at=min(format_iso_datetime(parse_iso_datetime(due_at)), now),
                llm_prompt=prompt,
                required_tools=list(required_tools or []),
                owner_instance_id=owner,
                session_id=session_id,
                created_at=str(timer.get("created_at") or ""),
            )
        )
    except Exception:
        return False
    deadline = time.monotonic() + _DELIVERY_WAIT_SEC
    while time.monotonic() < deadline:
        time.sleep(_DELIVERY_POLL_SEC)
        try:
            if store.get_item(item.id) is None:
                return True
        except Exception:
            continue
    try:
        return not store.delete_item(item.id)
    except Exception:
        # It stays stored for that process; running it here could repeat it.
        return True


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


__all__ = [
    "deliver_to_open_conversation",
    "os_timer_turn_text",
    "resume_timer_conversation",
]
