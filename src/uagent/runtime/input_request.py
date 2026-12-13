"""Turn-ending input requests (A2A ``TASK_STATE_INPUT_REQUIRED``).

An A2A task has no local user: the party that can answer a question is
the client that sent the task. When a turn runs inside
:func:`collect_input_request`, ``human_ask`` does not wait for a reply.
It records the question here and the round loop ends the turn after
that round; the server then puts the task in the input-required state
with the question, and the client's next message on the task is the
answer, replayed to the model as the next user message.

The slot is bound through a context variable, so it reaches the tool
threads (tools run with the caller's context) and only the turn that
bound it sees it: AG-UI runs and the CLI keep their own ``human_ask``
behaviour.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Iterator, Optional


@dataclass(frozen=True)
class InputRequest:
    """A question for the requester."""

    message: str
    choices: tuple[str, ...] = ()


@dataclass
class InputRequestSlot:
    """Holds at most one question per turn (the first one asked wins)."""

    request: Optional[InputRequest] = None
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def offer(self, request: InputRequest) -> bool:
        """Record ``request`` unless a question is already pending."""
        with self._lock:
            if self.request is not None:
                return False
            self.request = request
            return True


_SLOT: ContextVar[Optional[InputRequestSlot]] = ContextVar(
    "uagent_input_request_slot", default=None
)


@contextmanager
def collect_input_request(slot: InputRequestSlot) -> Iterator[InputRequestSlot]:
    """Route ``human_ask`` questions of the current turn into ``slot``."""
    token = _SLOT.set(slot)
    try:
        yield slot
    finally:
        _SLOT.reset(token)


def current_slot() -> Optional[InputRequestSlot]:
    """The slot bound for this turn, or None outside an A2A task turn."""
    return _SLOT.get()


def input_requested() -> bool:
    """Whether this turn asked the requester a question (and must end)."""
    slot = _SLOT.get()
    return slot is not None and slot.request is not None
