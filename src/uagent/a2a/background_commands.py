"""Background commands of an A2A conversation, and the news of their end.

A command started with ``background: true`` can outlive the run that started
it, while a run's event stream and model turns end with it. So the commands
belong to the conversation (contextId, the AG-UI threadId): what a run did not
live to hear waits for the conversation's next run.
"""

from __future__ import annotations

from collections import OrderedDict, deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
import threading
from typing import Any

# News nobody collects must not pile up.
_MAX_WAITING = 32
_MAX_CONVERSATIONS = 256

Listener = Callable[[dict[str, Any]], None]


class BackgroundCommands:
    """The commands of one conversation; a sink for ``exec_background``."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running: dict[str, dict[str, str]] = {}
        self._for_model: deque[dict[str, Any]] = deque(maxlen=_MAX_WAITING)
        self._for_client: deque[dict[str, Any]] = deque(maxlen=_MAX_WAITING)
        # One per active run: runs of one conversation can overlap.
        self._listeners: list[Listener] = []
        self.users = 0

    @property
    def empty(self) -> bool:
        with self._lock:
            return not (self._running or self._for_model or self._for_client)

    # -- called by exec_background ---------------------------------------

    def started(self, exec_id: str, tool: str, label: str) -> None:
        with self._lock:
            self._running[exec_id] = {"exec_id": exec_id, "tool": tool, "label": label}

    def finished(self, notice: dict[str, Any]) -> None:
        with self._lock:
            self._running.pop(str(notice.get("exec_id") or ""), None)
            # Whoever stopped a command knows that it ended.
            if notice.get("state") != "killed":
                self._for_model.append(notice)
            for listener in self._listeners:
                listener(notice)
            if not self._listeners:
                self._for_client.append(notice)

    # -- called by the run -----------------------------------------------

    def attach(self, listener: Listener) -> None:
        """Send the client's news to ``listener``, beginning with what waits."""
        with self._lock:
            self._listeners.append(listener)
            while self._for_client:
                listener(self._for_client.popleft())

    def detach(self, listener: Listener) -> list[dict[str, str]]:
        """Stop using ``listener``; return the commands still running."""
        with self._lock:
            if listener in self._listeners:
                self._listeners.remove(listener)
            return [dict(command) for command in self._running.values()]

    def take_model_text(self) -> str:
        """Text about finished commands the model does not know about yet."""
        from ..cli_impl.exec_notices import format_exec_notice_prompt
        from ..tools.exec_background import claim_notice_llm_delivery

        with self._lock:
            notices = list(self._for_model)
            self._for_model.clear()
        claimed = [claim_notice_llm_delivery(notice) for notice in notices]
        return "\n\n".join(
            format_exec_notice_prompt(notice) for notice in claimed if notice
        )


class ConversationCommands:
    """Finds the :class:`BackgroundCommands` of a conversation."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: OrderedDict[str, BackgroundCommands] = OrderedDict()

    @contextmanager
    def use(self, context_id: str) -> Iterator[BackgroundCommands]:
        with self._lock:
            commands = self._items.setdefault(context_id, BackgroundCommands())
            self._items.move_to_end(context_id)
            commands.users += 1
        try:
            yield commands
        finally:
            with self._lock:
                commands.users -= 1
                self._drop_unneeded()

    def _drop_unneeded(self) -> None:
        excess = len(self._items) - _MAX_CONVERSATIONS
        for context_id, commands in list(self._items.items()):
            if commands.users:
                continue
            if commands.empty or excess > 0:
                del self._items[context_id]
                excess -= 1


__all__ = ["BackgroundCommands", "ConversationCommands"]
