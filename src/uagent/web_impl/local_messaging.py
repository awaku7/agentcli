"""Principal- and room-scoped local messaging adapter for Web rooms."""

from __future__ import annotations

import atexit
import queue
import sqlite3
import threading
from typing import Any
from uuid import uuid4

from ..i18n import _
from ..runtime.local_messaging import (
    OUTCOME_COMPLETED,
    OUTCOME_FAILED,
    OUTCOME_INTERRUPTED,
    OUTCOME_REJECTED,
    LocalMessageRuntime,
    current_process_key,
    external_message_text,
    local_messaging_enabled,
    outcome_for_round_reason,
    reply_notice,
    reply_turn_text,
    request_turn_text,
    safe_message_preview,
    start_host_local_messaging,
    stop_host_local_messaging,
)

# Bounded wait/start cycles for one delivered work request. The Web worker
# refuses a turn when the room lock is already taken, so a request that
# loses the race between the adapter's idle wait and the worker's lock
# acquisition is retried instead of dropped; after this many attempts the
# room gets a visible failure notice (the sender was already told the
# request was accepted, so it must never vanish silently).
_REQUEST_DELIVERY_ATTEMPTS = 3

# Startup/shutdown serialization for one room. start_web_local_messaging
# checks for an existing adapter and then publishes a new one, and
# start_host_local_messaging does the same for the runtime; neither
# check-and-publish is atomic, so two WebSocket connections for the same
# room arriving together could each build an adapter/runtime and leak the
# one that loses the assignment race (its endpoint and delivery thread
# would keep running after the room is retired). A per-room lock, created
# under a module-level guard, makes the check and the publication atomic.
_START_LOCKS_GUARD = threading.Lock()


def _room_start_lock(room: Any) -> threading.Lock:
    lock = getattr(room, "_local_messaging_start_lock", None)
    if lock is None:
        with _START_LOCKS_GUARD:
            lock = getattr(room, "_local_messaging_start_lock", None)
            if lock is None:
                lock = threading.Lock()
                room._local_messaging_start_lock = lock
    return lock


def _room_project_scope(room: Any, connection: Any) -> str:
    make_turn = getattr(connection, "make_turn", None)
    if callable(make_turn):
        turn = make_turn(
            project_path=str(getattr(room, "base_dir", "") or ""),
            session_id=str(getattr(room, "session_id", "") or ""),
        )
        project_id = str(getattr(turn, "project_id", "") or "")
        if project_id:
            return project_id
    project_id = str(
        getattr(connection, "project_id", "") or getattr(room, "project_id", "") or ""
    )
    if project_id:
        return project_id
    from ..runtime.session_store import project_id_from_path

    return project_id_from_path(str(getattr(room, "base_dir", "") or ""))


class WebLocalMessagingAdapter:
    """Deliver confirmed messages only to this authenticated private room."""

    def __init__(
        self,
        room: Any,
        principal_id: str,
        project_id: str,
        connection: Any = None,
    ) -> None:
        self.room = room
        self.principal_id = str(principal_id)
        self.project_id = str(project_id or "")
        # The room's bound connection, kept so a delivered work request can
        # revalidate the identity at delivery time via connection.make_turn
        # (which re-resolves the OIDC session and room access and raises
        # when the binding is no longer valid).
        self.connection = connection
        self.events: queue.Queue[dict[str, Any]] = queue.Queue()
        self._stop = threading.Event()
        self._ask_cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self.runtime: LocalMessageRuntime | None = None

    def start(self) -> list[dict[str, Any]]:
        if not local_messaging_enabled():
            raise RuntimeError("UAGENT_LOCAL_MESSAGING must be enabled by the server")
        if not bool(getattr(self.room, "private_session", False)):
            raise RuntimeError("Web local messaging is available only in private rooms")
        endpoint_id = f"web:{current_process_key()}:{uuid4().hex}"
        self.runtime, peers = start_host_local_messaging(
            self.room,
            self.events,
            entrypoint="web",
            endpoint_id=endpoint_id,
            principal_id=self.principal_id,
            room_id=str(self.room.room_id),
            project_id=self.project_id,
            receive_messages=True,
            announce_peers=True,
            status_provider=self._room_status,
            deliver_requests=True,
        )
        self._thread = threading.Thread(
            target=self._run,
            name=f"uag-web-local-messaging-{str(self.room.room_id)[:8]}",
            daemon=True,
        )
        self._thread.start()
        return peers

    def stop(self) -> None:
        self._stop.set()
        self._ask_cancel.set()
        try:
            atexit.unregister(self.stop)
        except Exception:
            pass
        stop_host_local_messaging(self.room)
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        self.runtime = None

    def list_peers(self) -> list[dict[str, Any]]:
        return self.runtime.list_peers() if self.runtime is not None else []

    def _room_status(self) -> str:
        """Cheap busy/idle report from the room's worker lock.

        A held worker lock means a run is in progress in this room.
        """
        lock = getattr(self.room, "worker_lock", None)
        try:
            if lock is not None and lock.locked():
                return _("Busy")
        except Exception:
            pass
        return _("Idle")

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                event = self.events.get(timeout=0.25)
            except queue.Empty:
                continue
            try:
                self._handle_event(event)
            except Exception as exc:
                try:
                    self.room.add_message(
                        {
                            "role": "assistant",
                            "content": (
                                _("[LOCAL] Web messaging event failed: %(error_type)s.")
                                % {"error_type": type(exc).__name__}
                            ),
                        }
                    )
                except Exception:
                    pass

    def _handle_event(self, event: dict[str, Any]) -> None:
        kind = event.get("kind")
        if kind == "local_agent_started":
            peer = event.get("peer") or {}
            endpoint_id = str(peer.get("endpoint_id") or "")
            if self.runtime is None or not self.runtime.is_peer_active(endpoint_id):
                return
            self.room.add_message(
                {
                    "role": "assistant",
                    "content": (
                        _(
                            "[LOCAL] Another UAG peer is online: %(entrypoint)s (PID %(pid)s)."
                        )
                        % {
                            "entrypoint": safe_message_preview(
                                str(peer.get("entrypoint") or "UAG")
                            ),
                            "pid": peer.get("pid", "?"),
                        }
                    ),
                }
            )
            return
        if kind == "local_request_received":
            message = event.get("message")
            if isinstance(message, dict):
                self._deliver_request(message)
            return
        if kind == "local_reply_received":
            message = event.get("message")
            if isinstance(message, dict):
                self._deliver_reply(message)
            return
        if kind != "local_status_received":
            return
        message = event.get("message")
        if not isinstance(message, dict):
            return
        if not self._wait_for_room_idle():
            return
        self.room.add_message(
            {
                "role": "assistant",
                "content": external_message_text(
                    str(message.get("sender_endpoint_id") or "peer"),
                    str(message.get("body") or ""),
                ),
            }
        )

    def _wait_for_room_idle(self) -> bool:
        """Wait until no turn is running in the room; False when stopping."""
        lock = getattr(self.room, "worker_lock", None)
        if lock is None:
            return not self._stop.is_set()
        while not self._stop.is_set() and lock.locked():
            self._stop.wait(0.1)
        return not self._stop.is_set()

    @staticmethod
    def _turn_result(
        text: str, messages: list[Any], reason: str = ""
    ) -> tuple[str, str]:
        """(outcome, answer) of the last turn whose user message is ``text``.

        ``reason`` is how the worker says the turn ended early.
        """
        if reason == "blocked":
            return OUTCOME_REJECTED, ""
        ended = outcome_for_round_reason(reason)
        if ended:
            return ended, ""
        from ..util_mode import extract_last_assistant_text

        added: list[dict[str, Any]] = []
        closed = False
        for item in messages:
            if not isinstance(item, dict):
                continue
            role = item.get("role")
            if role == "user":
                if item.get("content") == text:
                    # An identical earlier request is not this one.
                    added, closed = [item], False
                elif item.get("_uagent_turn_start"):
                    # The room lock is free again by now, so another turn may
                    # already have started: its answer is not this one's.
                    closed = True
            elif not added or closed or item.get("_uagent_ui_only"):
                continue
            elif role == "tool":
                # Text before a tool call is not the final answer (the room's
                # copies do not keep the tool_calls that would show it).
                added = added[:1]
            else:
                added.append(item)
        answer = extract_last_assistant_text(added) or ""
        # The worker reports these in the room as assistant messages.
        if answer.startswith("[INTERRUPT]"):
            return OUTCOME_INTERRUPTED, ""
        if not answer or answer.startswith(("[FATAL]", "[ERROR]")):
            return OUTCOME_FAILED, ""
        return OUTCOME_COMPLETED, answer

    def _reply(self, message: dict[str, Any], outcome: str, text: str = "") -> None:
        runtime = self.runtime
        if runtime is None:
            return
        try:
            runtime.reply_to_request(message, text=text, outcome=outcome)
        except (OSError, sqlite3.Error):
            pass

    def _delivered_turn_count(self, text: str) -> int:
        """Count room messages that are a delivered turn's user input.

        run_agent_worker records a started turn's user message in the room
        with the exact input text, while a turn refused because the room
        was busy leaves only its [WARN] notice. Comparing the count across
        a start attempt tells the adapter whether its request actually ran.
        """
        messages = getattr(self.room, "messages", None)
        if not isinstance(messages, list):
            return 0
        return sum(
            1
            for item in messages
            if isinstance(item, dict)
            and item.get("role") == "user"
            and item.get("content") == text
        )

    def _post_delivery_failure(self, sender: str) -> None:
        try:
            self.room.add_message(
                {
                    "role": "assistant",
                    "content": _(
                        "[LOCAL] The work request from %(sender)s could not be delivered."
                    )
                    % {"sender": safe_message_preview(sender)},
                }
            )
        except Exception:
            pass

    def _deliver_request(self, message: dict[str, Any]) -> None:
        """Run a peer work request as a new turn in this room.

        The runtime already decided the request accepted, so delivery must
        not lose it silently: the room's bound identity is revalidated at
        delivery time, a busy room is awaited instead of refused, a turn
        lost to the worker's busy race is retried a bounded number of
        times, and any final failure is posted to the room as a visible
        [LOCAL] notice. A sender that expects a reply gets the turn's answer
        or the failure.
        """
        text = request_turn_text(message)
        shown = self._deliver_turn(text)
        if shown is not None:
            self._reply(message, *self._turn_result(text, *shown))
        elif not self._stop.is_set():
            self._post_delivery_failure(
                str(message.get("sender_endpoint_id") or "peer")
            )
            self._reply(message, OUTCOME_REJECTED)

    def _deliver_reply(self, message: dict[str, Any]) -> None:
        """Run the reply to this room's own request as a new turn."""
        shown = self._deliver_turn(reply_turn_text(message))
        if shown is None and not self._stop.is_set():
            # The turn could not start: the reply must still be seen.
            self.room.add_message(
                {"role": "assistant", "content": reply_notice(message)}
            )

    def _deliver_turn(self, text: str) -> tuple[list[Any], str] | None:
        """Run ``text`` as a turn; what _start_request_turn returns, or None
        when it never ran."""
        connection = self.connection
        make_turn = getattr(connection, "make_turn", None)
        if connection is None or not callable(make_turn):
            return None
        project_path = str(getattr(self.room, "base_dir", "") or "")
        session_id = str(getattr(self.room, "session_id", "") or "")
        for _attempt in range(_REQUEST_DELIVERY_ATTEMPTS):
            if self._stop.is_set() or not self._wait_for_room_idle():
                return None
            # Revalidate at the moment of delivery, not when the message
            # arrived: make_turn re-resolves the OIDC session and room
            # access and raises when the binding is no longer valid, so a
            # stale connection fails closed here instead of running a turn.
            try:
                turn_context = make_turn(
                    project_path=project_path, session_id=session_id
                )
            except Exception:
                return None
            before = self._delivered_turn_count(text)
            shown = self._start_request_turn(
                text,
                project_path=project_path,
                turn_context=turn_context,
                identity_context=getattr(connection, "identity", None),
            )
            if self._delivered_turn_count(text) > before:
                return shown
        return None

    def _start_request_turn(
        self,
        text: str,
        *,
        project_path: str,
        turn_context: Any,
        identity_context: Any,
    ) -> tuple[list[Any], str]:
        """Start one worker turn for a delivered request and wait for it.

        Returns the room's messages and the turn's end reason as the worker
        returned, before a turn started by someone else can change them.

        Mirrors the routes_ws user-message path: a fresh thread running
        run_agent_worker under call_with_trusted_ingress. A local peer
        message has no inbound HTTP request, so the carrier is empty (no
        trace context is inherited), the same result
        trusted_ingress_carrier_for_request gives for an untrusted peer.
        Worker exceptions are swallowed here; the caller decides whether
        delivery happened by watching the room's messages.
        """
        from ..runtime.observability.trusted_ingress import (
            SingleUseTrustedIngressCarrier,
            call_with_trusted_ingress,
        )
        from .agent_worker import run_agent_worker

        shown: list[Any] = []
        reasons: list[str] = []
        outcome_box: list = []
        # A worker that dies returns no reason: an older one must not remain.
        self.room.last_turn_reason = ""

        def _target() -> None:
            try:
                call_with_trusted_ingress(
                    SingleUseTrustedIngressCarrier(),
                    run_agent_worker,
                    self.room,
                    text,
                    project_path=project_path,
                    turn_context=turn_context,
                    identity_context=identity_context,
                    turn_outcome=outcome_box,
                )
            except Exception:
                pass
            if outcome_box:
                # Captured by the worker before it released the room lock:
                # a next turn cannot have overwritten these yet.
                reason, messages = outcome_box[-1]
                shown.extend(messages)
                reasons.append(reason)
            else:
                # The worker died or refused the turn before capturing:
                # fall back to the shared room state.
                shown.extend(getattr(self.room, "messages", None) or [])
                reasons.append(str(getattr(self.room, "last_turn_reason", "") or ""))

        thread = threading.Thread(
            target=_target,
            name=f"uag-web-local-request-{str(self.room.room_id)[:8]}",
            daemon=True,
        )
        thread.start()
        thread.join()
        return shown, "".join(reasons)


def start_web_local_messaging(
    room: Any, connection: Any
) -> tuple[WebLocalMessagingAdapter, list[dict[str, Any]]]:
    # Serialized per room: the existing-adapter check below and the
    # publication at the end must be atomic against a concurrent connect
    # for the same room (see _room_start_lock).
    with _room_start_lock(room):
        return _start_web_local_messaging(room, connection)


def _start_web_local_messaging(
    room: Any, connection: Any
) -> tuple[WebLocalMessagingAdapter, list[dict[str, Any]]]:
    project_scope = _room_project_scope(room, connection)
    current = getattr(room, "_local_messaging_adapter", None)
    if current is not None and current.runtime is not None:
        if (
            current.principal_id != str(connection.identity.principal_id)
            or current.project_id != project_scope
        ):
            raise RuntimeError(
                "This room has an endpoint bound to another identity/project; "
                "turn messaging off before re-enabling it"
            )
        # Same principal/project: keep the freshest connection handle so
        # request delivery revalidates through the live session.
        current.connection = connection
        return current, current.list_peers()
    if not bool(getattr(room, "private_session", False)):
        raise RuntimeError("Local messaging requires a private Web room")
    connection.validate_authentication_configuration()
    connection.validate_room_access(touch_activity=False)
    adapter = WebLocalMessagingAdapter(
        room,
        str(connection.identity.principal_id),
        project_scope,
        connection=connection,
    )
    peers = adapter.start()
    room._local_messaging_adapter = adapter
    atexit.register(adapter.stop)
    return adapter, peers


def stop_web_local_messaging(room: Any) -> bool:
    # Same per-room lock as startup, so a stop cannot slip in between a
    # concurrent start's check and publication and leave a live adapter
    # behind on a retired room.
    with _room_start_lock(room):
        return _stop_web_local_messaging(room)


def _stop_web_local_messaging(room: Any) -> bool:
    adapter = getattr(room, "_local_messaging_adapter", None)
    if adapter is None:
        return False
    try:
        adapter.stop()
    finally:
        try:
            delattr(room, "_local_messaging_adapter")
        except Exception:
            pass
    return True


def web_local_messaging_status(room: Any, connection: Any) -> list[dict[str, Any]]:
    adapter = getattr(room, "_local_messaging_adapter", None)
    if adapter is None or adapter.principal_id != str(connection.identity.principal_id):
        return []
    if not bool(getattr(room, "private_session", False)):
        raise RuntimeError("Local messaging is available only in private Web rooms")
    connection.validate_authentication_configuration()
    connection.validate_room_access(touch_activity=False)
    if adapter.project_id != _room_project_scope(room, connection):
        raise RuntimeError("Room project changed; turn messaging off and on again")
    return adapter.list_peers()


__all__ = [
    "WebLocalMessagingAdapter",
    "start_web_local_messaging",
    "stop_web_local_messaging",
    "web_local_messaging_status",
]
