"""End a turn that waits for an answer, so that a session switch can follow.

The worker handles one event at a time. While a turn waits in ``human_ask``, a
queued session switch would not run until the user answered. Free of Qt for testing.
"""

from __future__ import annotations

from typing import Any

# Set by the window, cleared by the worker. Guarded by ``core.interrupt_lock``.
_leaving = False


def _stop_turn(core: Any) -> None:
    with core.interrupt_lock:
        if not _leaving:
            return
        core.interrupt_requested = True
    with core.auto_pilot_exit_lock:
        if core.auto_pilot_active:
            core.auto_pilot_exit_requested = True


def leave_turn_if_asking(core: Any) -> bool:
    """Cancel the open question and stop its turn. False if there is none."""
    global _leaving
    with core.human_ask_lock:
        if not core.human_ask_active or core.human_ask_queue is None:
            return False
        # Before the answer, which lets the worker go on.
        with core.interrupt_lock:
            _leaving = True
    keep_leaving(core)
    return True


def keep_leaving(core: Any) -> None:
    """Call regularly: the turn may ask again or drop the stop before it ends."""
    if not _leaving:
        return
    _stop_turn(core)
    with core.human_ask_lock:
        # Checked again: the next event may have begun and asked its own question.
        if _leaving and core.human_ask_active and core.human_ask_queue is not None:
            # A confirmation reads this as "no": leaving approves nothing.
            core.human_ask_queue.put("cancel")


def turn_left(core: Any) -> None:
    """Call when the worker takes its next event: the turn has ended."""
    global _leaving
    with core.interrupt_lock:
        if not _leaving:
            return
        _leaving = False
        core.interrupt_requested = False
    with core.auto_pilot_exit_lock:
        core.auto_pilot_exit_requested = False
