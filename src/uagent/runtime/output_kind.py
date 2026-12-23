"""What the text being printed is, for hosts that render kinds differently.

Code that prints an answer, reasoning, a tool trace or a user message does so inside
``output_kind(...)``. Terminals ignore it; the GUI reads it where it captures stdout.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

_KIND: ContextVar[str] = ContextVar("uagent_output_kind", default="output")


@contextmanager
def output_kind(kind: str) -> Iterator[None]:
    token = _KIND.set(kind)
    try:
        yield
    finally:
        _KIND.reset(token)


def current_output_kind() -> str:
    return _KIND.get()
