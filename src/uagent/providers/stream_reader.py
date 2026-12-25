"""Read a provider stream without letting a silent provider block Stop."""

from __future__ import annotations

import queue
import threading
from contextvars import copy_context
from typing import Any, Iterator

from ..runtime.round_contracts import CancellationToken


def close_stream(stream: Any) -> None:
    """Close ``stream`` if it can be closed."""
    close = getattr(stream, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            pass


def read_in_thread(stream: Any, cancellation: CancellationToken) -> Iterator[Any]:
    """Yield the items of ``stream``; end at once when the round is cancelled.

    A provider can be silent for a long time between two items. The thread that
    is left waiting then closes the stream at the next one.
    """
    from ..llm_helpers import _LLM_CALL_ABANDONED

    items: queue.SimpleQueue[tuple[str, Any]] = queue.SimpleQueue()
    abandoned = threading.Event()

    def read() -> None:
        # Code that the stream itself runs can see that nobody waits any more.
        _LLM_CALL_ABANDONED.set(abandoned)
        try:
            for item in stream:
                if abandoned.is_set():
                    break
                items.put(("item", item))
            items.put(("end", None))
        except BaseException as exc:
            items.put(("error", exc))
        finally:
            close_stream(stream)

    threading.Thread(
        target=copy_context().run, args=(read,), daemon=True, name="uagent-llm-stream"
    ).start()
    try:
        while True:
            try:
                kind, value = items.get(timeout=0.05)
            except queue.Empty:
                if cancellation.is_cancelled():
                    return
                continue
            if kind == "end":
                return
            if kind == "error":
                raise value
            yield value
    finally:
        abandoned.set()


def read_until_cancelled(stream: Any, cancellation: CancellationToken) -> Iterator[Any]:
    """``read_in_thread``, with a last None for a reader that checks for Stop."""
    yield from read_in_thread(stream, cancellation)
    if cancellation.is_cancelled():
        yield None


__all__ = ["close_stream", "read_in_thread", "read_until_cancelled"]
