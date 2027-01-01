"""Messages that the window has sent and the worker has not used yet.

A message sent during a response joins it at its next step
(``runtime/steering.py``). One that cannot join, or that the response did not
take, runs as the next turn. Free of Qt for testing.
"""

from __future__ import annotations

import os
import queue
import sys
import threading
from collections import deque
from dataclasses import dataclass
from typing import Any

from ..runtime.output_kind import output_kind
from ..runtime.steering import SteeringInbox, SteeringItem


def echo_user(text: str) -> None:
    """Show a message of the user in the output pane."""
    if text.strip():
        with output_kind("user"):
            sys.stdout.write(text.strip() + "\n")


@dataclass(eq=False)
class _Entry:
    event: dict[str, Any]
    shown: bool
    # Set while the message waits for the next step of the running response.
    item: SteeringItem | None = None


def _label(event: dict[str, Any]) -> str:
    names = [os.path.basename(path) for path in _attachments(event)]
    return " ".join([*str(event.get("text") or "").split(), *names])


def _attachments(event: dict[str, Any]) -> list[str]:
    return [*(event.get("images") or []), *(event.get("files") or [])]


class PendingMessages:
    """Shared by the window (input) and the worker (turns)."""

    def __init__(self) -> None:
        self.inbox = SteeringInbox()
        self._lock = threading.Lock()
        self._entries: list[_Entry] = []
        # Run before the event queue: they were sent before what is in it.
        self._front: deque[dict[str, Any]] = deque()

    # -- window ---------------------------------------------------------

    def send(
        self, events: queue.Queue, event: dict[str, Any], *, waiting: bool
    ) -> None:
        """Hand over an event. ``waiting``: a message sent during a response.

        Such a message appears in the output where it is used, not now.
        """
        entry = _Entry(event, shown=waiting)
        if waiting:
            event["echo"] = True
        with self._lock:
            # After a command (a new session, for example) or another message that
            # waits for its turn, this one must wait as well.
            if (
                waiting
                and not _attachments(event)
                and all(other.item is not None for other in self._entries)
            ):
                entry.item = self.inbox.offer(
                    event["text"],
                    token=entry,
                    on_taken=self._on_taken,
                    on_returned=self._on_returned,
                )
            self._entries.append(entry)
            if entry.item is None:
                events.put(event)

    def shown(self) -> list[tuple[str, bool]]:
        """The waiting messages as ``(text, joins the response)``, oldest first."""
        with self._lock:
            return [
                (_label(entry.event), entry.item is not None)
                for entry in self._entries
                if entry.shown
            ]

    def take_back(self) -> dict[str, Any] | None:
        """Withdraw the newest message that is not used yet."""
        with self._lock:
            for entry in reversed(self._entries):
                if not entry.shown:
                    continue
                if entry.item is not None and not self.inbox.withdraw(entry.item):
                    return None  # the response is taking it just now
                entry.event["withdrawn"] = True
                self._entries.remove(entry)
                return entry.event
        return None

    def wait_for_next_turn(self) -> None:
        """Let no message join the response any more."""
        with self._lock:
            for entry in self._entries:
                if entry.item is not None and self.inbox.withdraw(entry.item):
                    entry.item = None
                    self._front.append(entry.event)

    # -- worker ---------------------------------------------------------

    def next_event(self) -> dict[str, Any] | None:
        """A message that runs before the event queue, if any."""
        with self._lock:
            return self._front.popleft() if self._front else None

    def claim(self, event: dict[str, Any]) -> bool:
        """Call before using an event; False if it was taken back."""
        with self._lock:
            if event.get("withdrawn"):
                return False
            self._entries = [
                entry for entry in self._entries if entry.event is not event
            ]
        if event.get("kind") == "gui_user" and event.get("echo"):
            echo_user(event["text"])
        return True

    def _on_taken(self, item: SteeringItem) -> None:
        with self._lock:
            self._entries.remove(item.token)
        echo_user(item.text)

    def _on_returned(self, item: SteeringItem) -> None:
        with self._lock:
            item.token.item = None
            self._front.append(item.token.event)


PENDING = PendingMessages()
