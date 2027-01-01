"""User messages that join a running turn ("steering").

A host opens the inbox around a turn whose user may steer it. Its input side
offers messages from another thread, and the round loop takes them after the
results of a round's tool calls, before the next request. What the turn did not
take goes back to the host, which sends it as the next turn.
"""

from __future__ import annotations

import threading
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Callable, Iterator, Optional

from .time_context import TIME_KEY, stamp_user_time

PrepareMessage = Callable[[str, list[dict[str, Any]]], Optional[dict[str, Any]]]


class SteeringItem:
    """One offered message. Exactly one of its callbacks runs, at most once."""

    __slots__ = ("text", "token", "on_taken", "on_returned")

    def __init__(
        self,
        text: str,
        token: Any,
        on_taken: Callable[[SteeringItem], None] | None,
        on_returned: Callable[[SteeringItem], None] | None,
    ) -> None:
        self.text = text
        # Belongs to the host (the marker of the line on the screen).
        self.token = token
        self.on_taken = on_taken
        self.on_returned = on_returned


def _notify(
    callback: Callable[[SteeringItem], None] | None, item: SteeringItem
) -> None:
    if callback is None:
        return
    try:
        callback(item)
    except Exception:
        # The display must not break the turn.
        pass


class SteeringInbox:
    """Messages waiting for the next step of the running turn."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: deque[SteeringItem] = deque()
        self._open = False

    def offer(
        self,
        text: str,
        *,
        token: Any = None,
        on_taken: Callable[[SteeringItem], None] | None = None,
        on_returned: Callable[[SteeringItem], None] | None = None,
    ) -> SteeringItem | None:
        """Add a message, or return None when no turn takes any."""
        item = SteeringItem(text, token, on_taken, on_returned)
        with self._lock:
            if not self._open:
                return None
            self._items.append(item)
        return item

    def withdraw(self, item: SteeringItem) -> bool:
        """Take a message back; False when it has already left the inbox."""
        with self._lock:
            try:
                self._items.remove(item)
            except ValueError:
                return False
        return True

    def _drain(self) -> list[SteeringItem]:
        with self._lock:
            items = list(self._items)
            self._items.clear()
        return items

    def take(self) -> list[SteeringItem]:
        """Remove every message for the running turn, oldest first."""
        items = self._drain()
        for item in items:
            _notify(item.on_taken, item)
        return items

    def return_all(self) -> None:
        """Give every message back to the host, oldest first."""
        for item in self._drain():
            _notify(item.on_returned, item)

    @contextmanager
    def turn(self, prepare: PrepareMessage) -> Iterator[None]:
        """Accept messages while the turn in this context runs.

        ``prepare`` makes the history message from the text, or returns None
        when the message must not be sent.
        """
        reset = _TURN.set((self, prepare))
        with self._lock:
            self._open = True
        try:
            yield
        finally:
            with self._lock:
                self._open = False
            _TURN.reset(reset)
            self.return_all()


# Context-local: other turns in the process (A2A, for example) do not see it.
_TURN: ContextVar[tuple[SteeringInbox, PrepareMessage] | None] = ContextVar(
    "uagent_steering_turn", default=None
)


def make_steering_message(
    text: str,
    messages: list[dict[str, Any]],
    core: Any,
    *,
    run_hook: Callable[..., Any] | None = None,
    on_block: Callable[[str], None] = print,
) -> dict[str, Any] | None:
    """Make the history message of a text that joins the running turn.

    It goes the way of the message that starts a turn, except that a file named
    in it is not offered for sending: the question would stop the turn. The model
    reads such a file with its tools. ``run_hook`` calls a hook function in the
    host's context, and ``on_block`` shows why a hook refused the text.
    """
    try:
        from ..hooks_engine import (
            collect_hook_block_decision,
            fire_user_prompt_submit,
            inject_hook_context,
        )

        if run_hook is None:
            results = fire_user_prompt_submit(text)
        else:
            results = run_hook(fire_user_prompt_submit, text)
        block = collect_hook_block_decision(results)
        if block is not None:
            reason = (block.get("reason") or "").strip()
            on_block(reason or "Blocked by UserPromptSubmit hook.")
            return None
        if inject_hook_context(
            messages, results, event_name="UserPromptSubmit", replace_event=True
        ):
            # The cached request holds the earlier system messages.
            core._gemini_cache_needs_refresh = True
    except Exception:
        pass
    message: dict[str, Any] = {"role": "user", "content": text}
    stamp_user_time(message, core)
    if TIME_KEY in message:
        # There was no pause: the turn is still running.
        message[TIME_KEY]["gap_sec"] = None
    return message


def add_steering_messages(messages: list[dict[str, Any]], core: Any) -> int:
    """Append the waiting messages to the history; return how many were added.

    Call it only when every tool call in the history has its result.
    """
    turn = _TURN.get()
    if turn is None:
        return 0
    inbox, prepare = turn
    added = 0
    for item in inbox.take():
        try:
            message = prepare(item.text, messages)
        except Exception:
            # The user's words are worth more than what goes with them.
            message = {"role": "user", "content": item.text}
        if message is None:
            continue
        messages.append(message)
        core.log_message(message)
        added += 1
    return added


__all__ = [
    "SteeringInbox",
    "SteeringItem",
    "add_steering_messages",
    "make_steering_message",
]
