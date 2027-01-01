"""Messages that a room received during a turn and has not used yet.

A message sent during a response joins it at its next step
(``runtime/steering.py``). One that cannot join, or that the response did not
take, runs as the next turn. The list lives with the room in the server process;
the turn may run in a child process, which takes the messages over its pipe.
"""

from __future__ import annotations

import asyncio
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from ..runtime.steering import SteeringItem

# More than anyone types during one response; a limit for a faulty client.
MAX_PENDING = 20


@dataclass(eq=False)
class PendingMessage:
    message_id: str
    text: str
    attachments: list[dict[str, Any]]
    principal_id: str
    # Run the message as a turn of its own; returns when the turn has ended.
    run: Callable[[], None]
    # Waits for the next step of the running response.
    joins: bool = False
    # Called with the message once it may be edited.
    give_back: Callable[[PendingMessage], None] | None = None
    # In the in-process worker's inbox; a child process keeps its own.
    item: SteeringItem | None = None


class RoomPendingMessages:
    def __init__(self, room: Any) -> None:
        self._room = room
        self._lock = threading.Lock()
        self._messages: list[PendingMessage] = []
        self._draining = False

    def __bool__(self) -> bool:
        return bool(self._messages)

    def snapshot(self) -> list[dict[str, Any]]:
        """What the browser shows; file paths stay on the server."""
        with self._lock:
            return [
                {
                    "id": message.message_id,
                    "text": message.text,
                    "files": [
                        str(item.get("name") or "") for item in message.attachments
                    ],
                    "joins": message.joins,
                }
                for message in self._messages
            ]

    def add(self, message: PendingMessage, *, may_join: bool) -> bool:
        """Keep a message that cannot start a turn now.

        Returns False when the room is free (or its list is full): the caller then
        starts the turn itself.
        """
        with self._lock:
            waiting = self._room.worker_lock.locked() or bool(self._messages)
            if not waiting or len(self._messages) >= MAX_PENDING:
                return False
            # It must not overtake a message that waits for its own turn.
            message.joins = (
                may_join
                and not message.attachments
                and all(other.joins for other in self._messages)
            )
            self._messages.append(message)
            start = not self._draining
            self._draining = True
        if message.joins and not self._offer(message):
            self.report(message.message_id, "returned")
        else:
            self._publish()
        if start:
            threading.Thread(
                target=self._drain,
                name=f"uag-web-pending-{str(self._room.room_id)[:8]}",
                daemon=True,
            ).start()
        return True

    def withdraw(
        self,
        message_id: str,
        principal_id: str | None,
        give_back: Callable[[PendingMessage], None] | None = None,
    ) -> None:
        """Keep a message from joining the response.

        With ``give_back`` it is removed and handed over for editing, otherwise it
        waits for the next turn, and so do the later ones: they must not overtake
        it. ``principal_id`` None stands for anyone.
        """
        with self._lock:
            message = self._find(message_id)
            if message is None or principal_id not in (None, message.principal_id):
                return
            message.give_back = give_back
            targets = [message]
            if give_back is None:
                index = self._messages.index(message)
                targets += [
                    later for later in self._messages[index + 1 :] if later.joins
                ]
        # The newest first: the response may take the rest at any moment.
        for target in reversed(targets):
            self._withdraw(target)

    def _withdraw(self, message: PendingMessage) -> None:
        item = message.item
        if not message.joins:
            self.report(message.message_id, "withdrawn")
        elif item is not None:
            if self._room.steering_inbox.withdraw(item):
                self.report(message.message_id, "withdrawn")
        else:
            # The child reports it, unless the response has taken it meanwhile.
            self._send({"type": "unsteer", "id": message.message_id})

    def report(self, message_id: str, state: str) -> None:
        """Note what became of a message: taken, returned or withdrawn."""
        with self._lock:
            message = self._find(message_id)
            if message is None:
                return
            message.joins = False
            message.item = None
            give_back = message.give_back
            if state == "taken" or give_back is not None:
                self._messages.remove(message)
        self._publish()
        if state != "taken" and give_back is not None:
            give_back(message)

    def _find(self, message_id: str) -> PendingMessage | None:
        return next(
            (item for item in self._messages if item.message_id == message_id), None
        )

    def _offer(self, message: PendingMessage) -> bool:
        message_id = message.message_id
        if self._pool() is not None:
            return self._send({"type": "steer", "id": message_id, "text": message.text})
        item = self._room.steering_inbox.offer(
            message.text,
            on_taken=lambda _item: self.report(message_id, "taken"),
            on_returned=lambda _item: self.report(message_id, "returned"),
        )
        message.item = item
        return item is not None

    def _pool(self) -> Any:
        from .rooms import web_manager

        return web_manager.room_worker_pool

    def _send(self, value: dict[str, Any]) -> bool:
        pool = self._pool()
        return pool is not None and pool.steer(self._room, value)

    def _publish(self) -> None:
        room = self._room
        if room.loop is not None:
            event = {"type": "pending_messages", "messages": self.snapshot()}
            asyncio.run_coroutine_threadsafe(room.broadcast(event), room.loop)

    def _drain(self) -> None:
        """Run what is left as turns of its own, one after the other."""
        while True:
            pool = self._pool()
            if pool is not None and pool.closed:
                return
            with self._lock:
                if not self._messages:
                    self._draining = False
                    return
                # Checked under the lock: a message that joins was added while the
                # room was busy, so its turn has ended now.
                message = None
                if not self._room.worker_lock.locked():
                    message = self._messages.pop(0)
                    for other in self._messages:
                        other.joins = False
                        other.item = None
            if message is None:
                time.sleep(0.1)
                continue
            self._publish()
            if message.give_back is not None:
                # Asked for while the turn was ending.
                message.give_back(message)
                continue
            try:
                message.run()
            except Exception as exc:
                # For example, the sender has lost access to the room.
                from .io import _web_server_log

                _web_server_log(
                    f"[web-pending] room={str(self._room.room_id)[:8]} "
                    f"{type(exc).__name__}"
                )


__all__ = ["MAX_PENDING", "PendingMessage", "RoomPendingMessages"]
