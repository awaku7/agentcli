"""Background command completion notices for pooled Web room workers.

A command that outlives its foreground slice keeps running in the worker
process bound to its room. The worker reports the end of the command over its
pipe, also between turns; the server shows it in the room and lets the model
continue in a new turn, or with the next message when the person who started
the command is no longer connected.
"""

from __future__ import annotations

import sys
import threading
import time
from collections.abc import Callable
from typing import Any

# A turn can lose the race for a room that just became idle.
_TURN_ATTEMPTS = 3


class WorkerNoticeRelay:
    """Worker side: post each finished command to the server exactly once.

    Notices of a running turn wait for its end: the model may still read the
    result itself with ``exec_poll``, and then needs no notice.
    """

    def __init__(self, connection: Any) -> None:
        self._connection = connection
        # Also serializes every other message of this worker.
        self.lock = threading.Lock()
        self._turn_active = False
        self._principal_id = ""
        self._starters: dict[str, str] = {}
        self._held: list[dict[str, Any]] = []
        self._posted: set[str] = set()

    def __call__(self, notice: dict[str, Any]) -> None:
        with self.lock:
            if self._turn_active:
                self._held.append(notice)
            else:
                self._post(notice)

    def _post(self, notice: dict[str, Any]) -> None:
        from ..tools.exec_background import claim_notice_llm_delivery

        exec_id = str(notice.get("exec_id") or "")
        self._posted.add(exec_id)
        claimed = claim_notice_llm_delivery(notice)
        self._connection.send(
            {
                "exec_notice": dict(claimed or notice),
                "for_model": claimed is not None,
                "principal_id": self._starters.pop(exec_id, self._principal_id),
            }
        )

    def begin_turn(self, principal_id: str) -> None:
        with self.lock:
            self._turn_active = True
            self._principal_id = principal_id

    def end_turn(self) -> None:
        """Post held notices, then end the turn for the server.

        ``background`` is the number of notices still to come, exact because
        posting and counting share the lock.
        """
        from ..tools.exec_background import list_exec_ids

        with self.lock:
            held, self._held = self._held, []
            for notice in held:
                self._post(notice)
            waiting = [i for i in list_exec_ids() if i not in self._posted]
            for exec_id in waiting:
                self._starters.setdefault(exec_id, self._principal_id)
            self._turn_active = False
            self._connection.send({"turn_complete": True, "background": len(waiting)})


def stop_worker_commands() -> None:
    """Stop this worker's background commands; nothing could control them later."""
    module = sys.modules.get("uagent.tools.exec_background")
    if module is not None:
        try:
            module.kill_all_background()
        except Exception:
            pass


def _pending(room: Any) -> list[dict[str, Any]]:
    pending = getattr(room, "_exec_notices_pending", None)
    if pending is None:
        pending = room._exec_notices_pending = []
    return pending


def has_pending_notices(room: Any) -> bool:
    with room._lifecycle_lock:
        return bool(_pending(room))


def take_notice_text(room: Any) -> str:
    """Model-facing text of the notices waiting for this room's next turn."""
    from ..cli_impl.exec_notices import format_exec_notice_prompt
    from ..tools.exec_background import notice_targets_other_session

    with room._lifecycle_lock:
        pending = _pending(room)
        taken = [item["exec_notice"] for item in pending]
        pending.clear()
    return "\n\n".join(
        format_exec_notice_prompt(notice)
        for notice in taken
        # The room moved on to another conversation: showing it was enough.
        if not notice_targets_other_session(notice, getattr(room, "session_id", None))
    )


def deliver_exec_notices(
    room: Any, items: list[dict[str, Any]], stopped: Callable[[], bool]
) -> None:
    """Show finished commands in the room and hand them to the model."""
    from ..cli_impl.exec_notices import format_exec_notice
    from ..i18n import reset_contextvar_locale, set_contextvar_locale

    for item in items:
        # Language is set per message: this thread belongs to no request.
        token = set_contextvar_locale(getattr(room, "lang", "") or None)
        try:
            content = format_exec_notice(item["exec_notice"])
        finally:
            reset_contextvar_locale(token)
        room.add_message({"role": "assistant", "content": content})
    waiting = [item for item in items if item.get("for_model")]
    if not waiting:
        return
    with room._lifecycle_lock:
        _pending(room).extend(waiting)
    threading.Thread(
        target=_run_notice_turn,
        args=(room, stopped),
        name=f"uag-web-exec-notice-{str(room.room_id)[:8]}",
        daemon=True,
    ).start()


def _starter_connection(room: Any) -> Any | None:
    """A live connection of the person whose turn started the command."""
    with room._lifecycle_lock:
        pending = _pending(room)
        principal_id = str(pending[0].get("principal_id") or "") if pending else ""
        connections = tuple(getattr(room, "_connection_contexts", {}).values())
    for connection in connections:
        identity = getattr(connection, "identity", None)
        if principal_id and getattr(identity, "principal_id", None) == principal_id:
            return connection
    return None


def _run_notice_turn(room: Any, stopped: Callable[[], bool]) -> None:
    """Continue the conversation once the room is idle.

    Without a live connection of the starter there is no identity to run as;
    the notice then waits for the next message in the room.
    """
    from .. import core
    from ..runtime.observability.trusted_ingress import (
        SingleUseTrustedIngressCarrier,
        call_with_trusted_ingress,
    )
    from .agent_worker import run_agent_worker

    for _attempt in range(_TURN_ATTEMPTS):
        while room.worker_lock.locked():
            if stopped():
                return
            time.sleep(0.2)
        connection = _starter_connection(room)
        if connection is None or stopped():
            return
        project_path = room.base_dir
        try:
            # Checks the sign-in and the access to the room again.
            turn_context = connection.make_turn(
                project_path=project_path,
                session_id=str(
                    getattr(room, "session_id", "")
                    or getattr(core, "session_id", "")
                    or ""
                ),
            )
            call_with_trusted_ingress(
                SingleUseTrustedIngressCarrier(),
                run_agent_worker,
                room,
                "",
                project_path=project_path,
                turn_context=turn_context,
                identity_context=connection.identity,
                notice_turn=True,
            )
        except Exception:
            return


__all__ = [
    "WorkerNoticeRelay",
    "deliver_exec_notices",
    "has_pending_notices",
    "stop_worker_commands",
    "take_notice_text",
]
