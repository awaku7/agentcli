"""Web room and manager objects (split from web.py)."""

from __future__ import annotations

import asyncio
import collections
from contextvars import ContextVar
from datetime import datetime
import json
import os
import re
import threading
import time
from typing import Any, Callable, Optional
from uuid import uuid4

from fastapi import WebSocket
from ..i18n import _, set_thread_lang
from .. import core
from ..env_utils import env_get
from ..core_impl.display import usage_display_enabled
from ..runtime import runtime_init as _runtime_init
from ..runtime.interrupted_reply import interrupted_reply_for_display
from ..runtime.message_text import content_text
from ..runtime.steering import SteeringInbox
from ..runtime.token_ledger import TokenLedger, TokenUsage
from ..runtime.usage_report import UsageReport
from ..runtime.room_access import private_room_idle_ttl_seconds
from ..runtime.sub_agent_job_access import register_web_job_runtime_resolver
from ..runtime.identity_context import (
    IdentityConfigurationError,
    IdentityResolutionError,
)
from ..welcome import get_welcome_message
from .. import util_tools as tools_util
from .helpers import (
    _enrich_message_attachments,
    _load_input_history,
    _split_uploads,
)
from .pending_messages import RoomPendingMessages


def _prepare_display_message(
    msg: dict[str, Any], base_dir: str | None = None
) -> dict[str, Any]:
    display_msg = _enrich_message_attachments(msg, base_dir)
    display_msg["role"] = msg.get("role")
    raw_content = msg.get("content", "")
    if isinstance(raw_content, list):
        text_parts = []
        for part in raw_content:
            if isinstance(part, dict) and part.get("type") == "text":
                text_parts.append(str(part.get("text", "")))
        display_msg["content"] = " ".join(text_parts)
    else:
        display_msg["content"] = raw_content
    if msg.get("role") == "assistant":
        display_msg["content"] = interrupted_reply_for_display(display_msg["content"])
    if msg.get("role") == "user" and isinstance(display_msg["content"], str):
        typed, uploads = _split_uploads(display_msg["content"], base_dir)
        if uploads:
            display_msg["content"], display_msg["attachments"] = typed, uploads
    display_msg["name"] = msg.get("name")
    # Raw tool_calls carry unmasked arguments and are never rendered
    # (the UI shows the masked trace messages instead); they must not
    # leave the server in a display payload. _enrich_message_attachments
    # shallow-copies the source message, so drop the key explicitly.
    display_msg.pop("tool_calls", None)
    display_msg["saved_path"] = msg.get("saved_path")
    display_msg["saved_files"] = msg.get("saved_files")
    if msg.get("reasoning_content"):
        display_msg["reasoning_content"] = msg.get("reasoning_content")
    _apply_tool_result_outcome(display_msg, msg)
    display_msg["timestamp"] = datetime.now().isoformat()
    return display_msg


def _tool_result_ok(content: Any) -> bool | None:
    """Best-effort outcome of a tool result, from its envelope JSON.

    Standard tools return ``{"ok": bool, ...}`` (optionally behind an
    ``[INFO]`` line, the same defensive parse as
    ``util_image.present_cli_tool_result``). Oversized results arrive
    in the ContextResultManager projection form instead; their outcome
    is recovered from the preview (see ``_projected_result_ok``).
    Returns None when the content carries no envelope, so
    non-standard results stay uncolored.
    """
    if not isinstance(content, str):
        return None
    text = content.strip()
    # External-data tools (search_web, fetch_url, ...) have their
    # result wrapped in external-content isolation markers by
    # llm_flow_helpers before it is logged, so the envelope sits
    # inside the wrapper. Unwrap on this display-only path before
    # inspecting it; the stored/LLM-facing content is untouched.
    try:
        from ..llm_flow_helpers import _unwrap_external_content

        text = _unwrap_external_content(text).strip()
    except Exception:
        pass
    parsed: Any = None
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        head, separator, tail = text.partition("\n")
        if separator and head.lstrip().startswith("[INFO]"):
            try:
                parsed = json.loads(tail)
            except (TypeError, ValueError):
                parsed = None
    if isinstance(parsed, dict) and isinstance(parsed.get("ok"), bool):
        return bool(parsed["ok"])
    # Oversized results are stored in the ContextResultManager
    # projection form instead of the raw envelope; recover the outcome
    # from the projection's preview when it demonstrably carries it.
    if _PROJECTED_RESULT_HEADER in text:
        return _projected_result_ok(text)
    return None


_PROJECTED_RESULT_HEADER = "[tool result projected by ContextResultManager]"

# A standard envelope re-serialized with sorted keys ends with its own
# outcome: the payload ("d") sorts first, so the final keys are "msg",
# then "ok", then the optional short "st" wire code, then the closing
# brace. Anchoring on that tail keeps the match structural -- a nested
# "ok" inside the payload can never sit in this position.
_PROJECTED_OK_TAIL = re.compile(r', "ok": (true|false)(?:, "st": "[a-z]+")?\}\s*$')


def _projected_result_ok(text: str) -> bool | None:
    """Recover the envelope outcome from a ContextResultManager projection.

    Oversized results are recorded as a header block plus a ``preview:``
    section holding the original value (see
    ``runtime.tool_result_manager._llm_projection``). The preview is
    either the complete re-serialized value (small results projected
    for their artifact reference), which parses as JSON outright, or a
    head/tail-bounded form whose tail still ends with the envelope's
    own ``ok`` -- every truncation layer between the manager and the
    stored message preserves the end of the text. Anything that does
    not demonstrably end with the envelope tail stays unknown.
    """
    lines = text.splitlines()
    try:
        header_index = lines.index(_PROJECTED_RESULT_HEADER)
    except ValueError:
        return None
    preview_index: int | None = None
    for index in range(header_index + 1, len(lines)):
        if lines[index] == "preview:":
            preview_index = index
            break
    if preview_index is None:
        return None
    preview = "\n".join(lines[preview_index + 1 :]).strip()
    if not preview:
        return None
    try:
        parsed = json.loads(preview)
    except (TypeError, ValueError):
        parsed = None
    if isinstance(parsed, dict) and isinstance(parsed.get("ok"), bool):
        return bool(parsed["ok"])
    match = _PROJECTED_OK_TAIL.search(preview)
    if match:
        return match.group(1) == "true"
    return None


def _apply_tool_result_outcome(
    display_msg: dict[str, Any], msg: dict[str, Any]
) -> None:
    """Copy the tool-result marker and outcome onto a display copy.

    Only role="tool" messages carrying a tool_call_id are results;
    the masked pre-execution trace messages have none and stay
    untouched. Applied wherever a display copy is built -- live
    delivery and history rebuilds alike -- so the outcome survives
    reconnect replay and :load, where the display fields are derived
    again from the stored history message. Elapsed time cannot be
    recovered from history; it stays live-only and is attached
    separately by ``WebRoom._enrich_tool_result_display``.
    """
    if msg.get("role") != "tool" or not msg.get("tool_call_id"):
        return
    display_msg["tool_call_id"] = msg.get("tool_call_id")
    display_msg["tool_result"] = True
    ok = _tool_result_ok(msg.get("content"))
    if ok is not None:
        display_msg["tool_ok"] = ok


def _rebuild_history_display_message(
    message: dict[str, Any], base_dir: str | None = None
) -> dict[str, Any]:
    """Build the display copy for a stored history message.

    Used when the browser is (re)shown a conversation from history
    (the reconnect snapshot and :load): only display fields are
    carried over, and a tool result's outcome is re-derived from its
    content so its color survives the rebuild.
    """
    content = message.get("content", "")
    if isinstance(content, list) or message.get("role") == "user":
        # The browser shows a string; a message with images is a list of parts.
        content = content_text(content)
    if message.get("role") == "assistant":
        content = interrupted_reply_for_display(content)
    attachments = message.get("attachments")
    if message.get("role") == "user" and isinstance(content, str):
        content, uploads = _split_uploads(content, base_dir)
        attachments = uploads or attachments
    display_msg = _enrich_message_attachments(
        {
            "role": message.get("role"),
            "content": content,
            "name": message.get("name"),
            # No "tool_calls": raw unmasked arguments never leave the
            # server in a display payload (see _prepare_display_message).
            "attachments": attachments,
            "saved_path": message.get("saved_path"),
            "saved_files": message.get("saved_files"),
            "timestamp": datetime.now().isoformat(),
        },
        base_dir,
    )
    _apply_tool_result_outcome(display_msg, message)
    return display_msg


def _stop_room_local_messaging(room: Any) -> None:
    """Close a room's opted-in mailbox when its Web room is retired."""
    try:
        from .local_messaging import stop_web_local_messaging

        stop_web_local_messaging(room)
    except Exception:
        pass


class WebRoom:
    def __init__(self, room_id: str):
        self.room_id = room_id
        # Distinguish successive in-memory Room lifetimes that reuse the same ID.
        self._sandbox_scope_generation = uuid4().hex
        # Replaced with a fresh token whenever this room's skills are
        # cleared in the server process (``:skills clear`` or a session
        # switch).  It travels with the room state so a pooled worker
        # can drop skill registrations it made directly in an earlier
        # turn (an in-turn ``skills_load`` leaves no history message
        # for turn-start reconciliation to notice missing); see
        # ``skill_history.apply_skill_reset_generation``.
        self.skill_reset_generation: str = ""
        # Transferable snapshot of the skills a worker registered
        # directly for this room (an in-turn ``skills_load`` inserts
        # no history message for a replacement worker to reconcile
        # from).  The worker refreshes it at the end of every turn
        # and restores from it at the next turn's start
        # (``skill_history``'s ``active_skill_snapshot`` /
        # ``restore_active_skill_snapshot``); a host-side skill
        # reset empties it together with the reset token above.
        self.skill_activation_snapshot: list = []
        # High-water mark of the skill-activation sequence for this
        # room (see ``skill_history.next_skill_activation_seq``).
        # Allocation raises it in whichever process holds the room,
        # and it travels with the room state to the workers and back,
        # so the server and its workers draw activation stamps for
        # this room from one lineage instead of each process counting
        # from zero.
        self.skill_activation_seq: int = 0
        self.session_id: str = ""
        # Token counts of this room's conversation, and the last event that
        # showed them, for browsers that connect later.
        self.token_ledger = TokenLedger()
        self.token_usage: dict[str, Any] = {}
        self.private_session: bool = False
        self.project_id: str = ""
        self.base_dir: str = os.getcwd()
        self.lang: str = "en"

        self.active_connections: list[WebSocket] = []
        self._connection_contexts: dict[int, Any] = {}
        self._lifecycle_lock = threading.Lock()
        self._pending_replays: dict[int, list[dict[str, Any]]] = {}
        self._bootstrapping_connections: set[int] = set()
        self._retiring = False
        self._ended_streams: set[str] = set()
        self._activity_lock = threading.Lock()
        self.last_activity = time.monotonic()
        self.messages: list[dict[str, Any]] = []  # UI display
        self.status: dict[str, Any] = {"busy": False, "label": "IDLE", "workdir": ""}
        self.current_tool: str = ""
        self._active_tool_calls: dict[str, str] = {}
        # Monotonic start times of traced tool calls, per tool name.
        # web_tool_trace records one entry per call; the matching result
        # pops the oldest (FIFO) so its display copy can carry the
        # elapsed time.
        self._tool_call_starts: dict[str, collections.deque] = {}

        # history for LLM
        self.history: list[dict[str, Any]] = []
        self.history_initialized = False
        self.pending_initial_prompt = ""
        self.portable_history: list[dict[str, Any]] = []
        self.image_session: Optional[dict[str, Any]] = None

        # human_ask sync (room-scoped)
        # Web UI has one confirmation slot/modal per room, so concurrent asks
        # must be serialized within the room while different rooms stay parallel.
        self.human_ask_lock = threading.RLock()
        self.human_ask_sync_event = threading.Event()
        self.human_ask_result = ""
        self.human_ask_is_password = False
        self.human_ask_pending = False
        self.human_ask_message = ""
        self.human_ask_choices: list[str] = []
        self.human_ask_job_id = ""
        self.human_ask_cancelled = False
        # Trusted principal for the currently pending confirmation. This stays
        # in the parent Room and is never serialized to browser clients.
        self._human_ask_expected_principal_id = ""

        # per-room worker serialization (avoid history/tool collisions)
        self.worker_lock = threading.Lock()
        # Messages sent during a turn. The inbox belongs to the process that runs
        # the turn, the list to the server.
        self.steering_inbox = SteeringInbox()
        self.pending_messages = RoomPendingMessages(self)
        # Who may add to the running turn; None when nobody may.
        self.turn_principal_id: str | None = None

        # event loop for run_coroutine_threadsafe
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        # Server-owned sandbox scope for this Room. Never sent to clients.
        self._sandbox_scope_lock = threading.Lock()
        self._sandbox_scope: Any | None = None

    def current_sandbox_scope(self) -> Any | None:
        with self._sandbox_scope_lock:
            return self._sandbox_scope

    def sandbox_scope_generation(self) -> str:
        with self._sandbox_scope_lock:
            return self._sandbox_scope_generation

    def _detach_sandbox_scope(
        self,
        expected_scope: Any | None = None,
        *,
        before_detach: Callable[[Any], Callable[[], None] | None],
    ) -> tuple[Any | None, Callable[[], None] | None]:
        """Fence a scope before detaching it and rotate its binding generation."""
        with self._sandbox_scope_lock:
            if expected_scope is not None and self._sandbox_scope != expected_scope:
                return None, None
            scope = self._sandbox_scope
            if scope is None:
                return None, None
            cleanup = before_detach(scope)
            self._sandbox_scope = None
            self._sandbox_scope_generation = uuid4().hex
            return scope, cleanup

    def _begin_connection(self, websocket: WebSocket) -> None:
        """Reserve the Room for a connection before the first await."""
        with self._lifecycle_lock:
            if self._retiring:
                raise IdentityResolutionError("Web Room is being retired")
            self._bootstrapping_connections.add(id(websocket))

    def reserve_retirement_if_idle(self) -> bool:
        """Atomically prevent reconnects after confirming no connection is active."""
        with self._lifecycle_lock:
            if (
                self._retiring
                or self.active_connections
                or self._bootstrapping_connections
            ):
                return False
            self._retiring = True
            return True

    def touch(self) -> None:
        with self._activity_lock:
            self.last_activity = time.monotonic()

    def set_base_dir(self, path: str) -> None:
        """Change this room's base directory. Does NOT call os.chdir()."""
        expanded = os.path.expandvars(os.path.expanduser(path))
        resolved = os.path.abspath(expanded)
        if not os.path.isdir(resolved):
            raise NotADirectoryError(f"Not a directory: {resolved}")
        old = self.base_dir
        self.base_dir = resolved
        # Notify connected clients
        try:
            if self.loop:
                asyncio.run_coroutine_threadsafe(
                    self.broadcast(
                        {
                            "type": "status",
                            "status": {
                                "busy": self.status.get("busy", False),
                                "label": self.status.get("label", "IDLE"),
                                "workdir": resolved,
                            },
                        }
                    ),
                    self.loop,
                )
        except Exception:
            pass
        print(
            _("[cd] workdir changed: %(old)s -> %(new)s")
            % {"old": old, "new": resolved}
        )

    def persist_cwd_marker(self, store: Any) -> None:
        """Record the current base_dir as this session's final workdir.

        Appends the same ``[CWD]`` system marker a CLI ``:cd`` logs, so
        the session store's final-workdir index follows Web directory
        changes too. Best effort: without a store or a durable session
        there is nothing to persist to.
        """
        if store is None or not self.session_id:
            return
        try:
            from ..util_message import _format_cwd_system_content

            content = _format_cwd_system_content(event="cd", path=self.base_dir)
        except Exception:
            return
        marker = {"role": "system", "content": content}
        try:
            store.append_message(self.session_id, "system", content)
        except Exception:
            pass
        try:
            self.messages.append(marker)
        except Exception:
            pass
        # The model history is what a later history rewrite persists
        # from; without the marker there, the rewrite would restore
        # the original directory as the session's final workdir. The
        # marker goes last: final-workdir resolution takes the LAST
        # marker in the history, and a loaded history can already
        # carry older markers after user turns.
        try:
            self.history.append(marker)
        except Exception:
            pass

    async def connect(self, websocket: WebSocket, connection_context: Any = None):
        set_thread_lang(getattr(self, "lang", "en"))
        try:
            self._begin_connection(websocket)
            await self._validate_connection_context(websocket, connection_context)
            await websocket.accept()
            self.touch()
            welcome_added = False

            _v = (env_get("UAGENT_WEB_VERBOSE") or "").strip().lower()
            web_verbose = _v in ("1", "true", "yes", "on")
            background_jobs = []
            try:
                from .sub_agent_jobs import web_job_owner

                manager = getattr(web_manager, "sub_agent_job_manager", None)
                owner = web_job_owner(self, self.session_id or str(core.session_id))
                if manager is not None and owner is not None:
                    background_jobs = manager.summary(owner=owner)
            except Exception:
                background_jobs = []

            # Per-room startup/welcome message (shown once per room)
            # Show it in the chat pane as an assistant message.
            if not getattr(self, "welcome_shown", False):
                try:
                    banner = _runtime_init.build_startup_banner(
                        core=core,
                        workdir=self.base_dir,
                        workdir_source=_("(room: %(id)s)") % {"id": self.room_id[:8]},
                    )
                except Exception:
                    banner = ""

                try:
                    # The browser renders the branded SVG in its header.
                    # Do not send the terminal ASCII masthead as chat content.
                    welcome_text = get_welcome_message(include_ascii=False)
                except Exception:
                    welcome_text = ""

                welcome_msg = welcome_text or ""
                if banner:
                    welcome_msg = welcome_msg + "\n" + banner

                if welcome_msg.strip():
                    welcome_added = True
                    welcome_display = _enrich_message_attachments(
                        {"role": "assistant", "content": welcome_msg}
                    )
                    welcome_display["role"] = "assistant"
                    welcome_display["content"] = welcome_msg
                    welcome_display["timestamp"] = datetime.now().isoformat()
                    with self._lifecycle_lock:
                        self.messages.append(welcome_display)

                try:
                    setattr(self, "welcome_shown", True)
                except Exception:
                    pass

            # Bootstrap input history from persisted file
            input_history = [] if self.private_session else _load_input_history()
            await self._validate_connection_context(websocket, connection_context)
            # Select and copy the initial message source under the same lock
            # that establishes replay. Work starting afterward is buffered.
            with self._lifecycle_lock:
                self._pending_replays[id(websocket)] = []
                use_history = (
                    not welcome_added
                    and self.history
                    and not getattr(self, "_process_turn_active", False)
                    and self.history
                    is not getattr(self, "_process_stale_history", None)
                )
                if use_history:
                    try:
                        message_snapshot = [dict(message) for message in self.history]
                    except Exception:
                        use_history = False
                        message_snapshot = [dict(message) for message in self.messages]
                else:
                    message_snapshot = [dict(message) for message in self.messages]
                stream_snapshot = [
                    (stream_id, content, stream_id in self._ended_streams)
                    for stream_id, content in getattr(
                        self, "_partial_streams", {}
                    ).items()
                ]
            if use_history:
                try:
                    msgs = [
                        _rebuild_history_display_message(message, self.base_dir)
                        for message in message_snapshot
                    ]
                except Exception:
                    # Never fall back to the raw history copies: their
                    # tool_calls carry unmasked arguments. The snapshot
                    # entries are copies, so stripping them is safe.
                    for snapshot_msg in message_snapshot:
                        snapshot_msg.pop("tool_calls", None)
                    msgs = message_snapshot
            else:
                msgs = message_snapshot
            await websocket.send_json(
                {
                    "type": "init",
                    "messages": msgs,
                    "input_history": input_history,
                    "status": self.status,
                    "current_tool": self.current_tool,
                    "pending_messages": self.pending_messages.snapshot(),
                    "token_usage": self.token_usage,
                    "modes": {
                        "reasoning": tools_util.get_reasoning_mode(),
                        "verbosity": tools_util.get_verbosity_mode(),
                        "display_reasoning": tools_util.get_display_reasoning(),
                    },
                    "web_verbose": web_verbose,
                    "room_id": self.room_id,
                    "project_id": self.project_id,
                    "private_session": self.private_session,
                    "background_jobs": background_jobs,
                    "authn_kind": getattr(
                        getattr(connection_context, "identity", None),
                        "authn_kind",
                        "local",
                    ),
                }
            )
            # Rehydrate live streams after init resets browser stream state.
            for stream_id, content, ended in stream_snapshot:
                await self._validate_connection_context(websocket, connection_context)
                await websocket.send_json(
                    {"type": "assistant_stream_start", "id": stream_id}
                )
                await websocket.send_json(
                    {
                        "type": "assistant_stream_replace",
                        "id": stream_id,
                        "content": content,
                    }
                )
                if ended:
                    await websocket.send_json(
                        {"type": "assistant_stream_end", "id": stream_id}
                    )
            # Restore pending human_ask modal after reconnect.
            if getattr(self, "human_ask_pending", False):
                try:
                    await self._validate_connection_context(
                        websocket, connection_context
                    )
                    await websocket.send_json(
                        {
                            "type": "human_ask",
                            "message": getattr(self, "human_ask_message", "") or "",
                            "choices": list(
                                getattr(self, "human_ask_choices", []) or []
                            ),
                            "is_password": bool(
                                getattr(self, "human_ask_is_password", False)
                            ),
                            "job_id": str(getattr(self, "human_ask_job_id", "") or ""),
                        }
                    )
                except Exception:
                    pass
            # Drain queued broadcasts before atomically activating this socket.
            while True:
                with self._lifecycle_lock:
                    pending = self._pending_replays.get(id(websocket), [])
                    if not pending:
                        self._pending_replays.pop(id(websocket), None)
                        self._bootstrapping_connections.discard(id(websocket))
                        self.active_connections.append(websocket)
                        if connection_context is not None:
                            self._connection_contexts[id(websocket)] = (
                                connection_context
                            )
                        break
                    self._pending_replays[id(websocket)] = []
                for event in pending:
                    await websocket.send_json(event)
        finally:
            with self._lifecycle_lock:
                self._pending_replays.pop(id(websocket), None)
                self._bootstrapping_connections.discard(id(websocket))
            set_thread_lang(None)

    async def _validate_connection_context(
        self, websocket: WebSocket, connection_context: Any
    ) -> None:
        if connection_context is None:
            return
        try:
            connection_context.validate_authentication_configuration()
            validate_room_access = getattr(
                connection_context, "validate_room_access", None
            )
            if callable(validate_room_access):
                validate_room_access(touch_activity=False)
        except (IdentityConfigurationError, IdentityResolutionError):
            self.disconnect(websocket)
            try:
                await websocket.close(code=1008)
            except Exception:
                pass
            raise

    def disconnect(self, websocket: WebSocket):
        with self._lifecycle_lock:
            if websocket in self.active_connections:
                self.active_connections.remove(websocket)
            self._connection_contexts.pop(id(websocket), None)
            self._pending_replays.pop(id(websocket), None)
            self._bootstrapping_connections.discard(id(websocket))
        self.touch()

    async def broadcast(self, data: dict[str, Any], *, _connections=None):
        if _connections is None:
            with self._lifecycle_lock:
                for queue in self._pending_replays.values():
                    queue.append(data.copy())
                connections = list(self.active_connections)
        else:
            connections = _connections
        for connection in connections:
            connection_context = self._connection_contexts.get(id(connection))
            if connection_context is not None:
                try:
                    await self._validate_connection_context(
                        connection, connection_context
                    )
                except (IdentityConfigurationError, IdentityResolutionError):
                    continue
            try:
                await connection.send_json(data)
            except Exception:
                self.disconnect(connection)

    def _publish_tool_activity(self, name: str) -> None:
        """Broadcast only the active tool name, never arguments or results."""
        if self.loop:
            asyncio.run_coroutine_threadsafe(
                self.broadcast({"type": "tool_activity", "name": name}), self.loop
            )

    def begin_tool(self, name: str) -> str:
        """Track parallel tool calls without displaying multiple progress rows."""
        call_id = uuid4().hex
        safe_name = " ".join(str(name or "").split())[:64]
        with self._lifecycle_lock:
            self._active_tool_calls[call_id] = safe_name
            if self.current_tool != safe_name:
                self.current_tool = safe_name
                self._publish_tool_activity(safe_name)
        return call_id

    def end_tool(self, call_id: str) -> None:
        """Clear the badge only when the final parallel tool has finished."""
        with self._lifecycle_lock:
            if call_id not in self._active_tool_calls:
                return
            self._active_tool_calls.pop(call_id)
            name = next(reversed(self._active_tool_calls.values()), "")
            if self.current_tool != name:
                self.current_tool = name
                self._publish_tool_activity(name)

    def set_status(self, busy: bool, label: str = ""):
        self.touch()
        if not busy:
            # A tool can reset the status while another parallel tool remains
            # active. Only the turn-level final IDLE may clear tool activity.
            with self._lifecycle_lock:
                if self._active_tool_calls:
                    return
        workdir = self.base_dir
        try:
            label = core.normalize_status_label(busy, label)
        except Exception:
            pass

        self.status = {
            "busy": busy,
            "label": label or ("BUSY" if busy else "IDLE"),
            "workdir": workdir,
        }
        if not busy:
            with self._lifecycle_lock:
                self._active_tool_calls.clear()
                if self.current_tool:
                    self.current_tool = ""
                    self._publish_tool_activity("")
        if self.loop:
            asyncio.run_coroutine_threadsafe(
                self.broadcast({"type": "status", "status": self.status}), self.loop
            )

    def usage_report(self) -> UsageReport:
        """Bind this around everything that changes the room's token counts."""
        return UsageReport(
            self._publish_token_usage,
            ledger=self.token_ledger,
            session_id=lambda: str(self.session_id or ""),
        )

    def _publish_token_usage(self, usage: TokenUsage) -> bool:
        shown = usage_display_enabled()
        text, short = usage.lines() if shown else ("", "")
        event = {"text": text, "short": short}
        if shown:
            event.update(usage.to_dict())
        self.token_usage = event
        if self.loop:
            asyncio.run_coroutine_threadsafe(
                self.broadcast({"type": "token_usage", "token_usage": event}),
                self.loop,
            )
        return shown

    def note_tool_call_start(self, name: str) -> None:
        """Record a tool call's start so its result can show elapsed time.

        Called from the pre-execution trace hook (``web_tool_trace``).
        Starts are queued per tool name and consumed FIFO by results;
        at most 64 stay pending per name, the oldest dropped beyond that.
        """
        try:
            key = str(name or "")
            with self._lifecycle_lock:
                starts = self._tool_call_starts.get(key)
                if starts is None:
                    starts = collections.deque(maxlen=64)
                    self._tool_call_starts[key] = starts
                starts.append(time.monotonic())
        except Exception:
            pass

    def _enrich_tool_result_display(
        self, msg: dict[str, Any], display_msg: dict[str, Any]
    ) -> None:
        """Attach outcome/elapsed display fields to a real tool result.

        Only role="tool" messages carrying a tool_call_id are results;
        the masked pre-execution trace messages have none and stay
        untouched. Fields land on the display copy only, never on the
        caller's dict. Display-only: any failure here is swallowed so
        message delivery can never break.
        """
        try:
            if msg.get("role") != "tool" or not msg.get("tool_call_id"):
                return
            _apply_tool_result_outcome(display_msg, msg)
            name = str(msg.get("name") or "")
            started: float | None = None
            with self._lifecycle_lock:
                starts = self._tool_call_starts.get(name)
                if starts:
                    started = starts.popleft()
            # Prefer the duration measured at the call's own
            # completion (recorded by tools.run_tool via
            # note_tool_finished): a result message is only delivered
            # after its whole parallel batch finishes and after any
            # later serial processing, so timing until add_message
            # would charge a call for other calls' execution time.
            # The name-keyed start above is still consumed to keep
            # that queue in step, and remains the fallback when the
            # executor recorded no timing for this call id.
            elapsed: float | None = None
            try:
                from ..tools._trace import pop_tool_call_elapsed

                elapsed = pop_tool_call_elapsed(str(msg.get("tool_call_id") or ""))
            except Exception:
                elapsed = None
            if elapsed is not None:
                display_msg["tool_elapsed_seconds"] = elapsed
            elif started is not None:
                display_msg["tool_elapsed_seconds"] = max(
                    0.0, time.monotonic() - started
                )
        except Exception:
            pass

    def add_message(self, msg: dict[str, Any]):
        self.touch()
        display_msg = _prepare_display_message(msg, self.base_dir)
        self._enrich_tool_result_display(msg, display_msg)
        with self._lifecycle_lock:
            self.messages.append(display_msg)
            event = {"type": "message", "message": display_msg}
            for queue in self._pending_replays.values():
                queue.append(event.copy())
            recipients = tuple(self.active_connections)
        if self.loop:
            asyncio.run_coroutine_threadsafe(
                self.broadcast(event, _connections=recipients), self.loop
            )

    def recover_partial_streams(self, error_message: str) -> list[str]:
        """Persist crashed stream text atomically with the reconnect snapshot."""
        self.touch()
        with self._lifecycle_lock:
            streams = list(getattr(self, "_partial_streams", {}).items())
            ended_streams = set(self._ended_streams)
            recovered = [
                content
                for _, content in streams
                if content
                and not any(
                    message.get("role") == "assistant"
                    and message.get("content") == content
                    for message in self.messages
                )
            ]
            self._partial_streams.clear()
            self._ended_streams.clear()
            display_messages = [
                _prepare_display_message(
                    {"role": "assistant", "content": content}, self.base_dir
                )
                for content in recovered
            ]
            recovered_events = [
                {"type": "message", "message": message} for message in display_messages
            ]
            for display_msg in display_messages:
                self.messages.append(display_msg)
            error_msg = _prepare_display_message(
                {"role": "assistant", "content": error_message}, self.base_dir
            )
            self.messages.append(error_msg)
            error_event = {"type": "message", "message": error_msg}
            ended_events = [
                {"type": "assistant_stream_end", "id": stream_id}
                for stream_id, _ in streams
                if stream_id not in ended_streams
            ]
            for queue in self._pending_replays.values():
                queue.extend(event.copy() for event in ended_events)
                # The reconnect snapshot already contains the stream text.
                # Replay its termination and the error, not a duplicate message.
                queue.append(error_event.copy())
            recipients = tuple(self.active_connections)
        events = [*ended_events, *recovered_events, error_event]
        if self.loop:
            for event in events:
                asyncio.run_coroutine_threadsafe(
                    self.broadcast(event, _connections=recipients), self.loop
                )
        return recovered


class WebManager:
    def __init__(self):
        self.rooms: dict[str, WebRoom] = {}
        self.global_worker_lock = threading.Lock()
        self.room_worker_pool = None
        self.rooms_lock = threading.Lock()
        # Room currently executing a worker. Used when thread-local room is
        # missing (e.g. parallel tool pool threads calling set_status).
        self.active_room: WebRoom | None = None
        self.active_room_lock = threading.Lock()
        # Foreground worker ownership; bootstrap may change active_room for
        # display routing, but must never change interrupt authorization.
        self.worker_room: WebRoom | None = None

        self.original_log_message = None
        self.original_set_status = None
        self.sub_agent_job_manager = None
        # The Web process owns Room scopes; one-turn workers only borrow them.
        self.sandbox_session_manager = None

    def broadcast_all(self, data: dict[str, Any]) -> None:
        # Best-effort broadcast to all active rooms
        try:
            with self.rooms_lock:
                rooms = list(self.rooms.values())
        except Exception:
            rooms = []

        for room in rooms:
            try:
                if room.loop:
                    asyncio.run_coroutine_threadsafe(room.broadcast(data), room.loop)
            except Exception:
                pass

    def get_or_create_room(self, room_id: str) -> tuple[WebRoom, bool]:
        with self.rooms_lock:
            if room_id not in self.rooms:
                self.rooms[room_id] = WebRoom(room_id)
                created = True
            else:
                created = False
            room = self.rooms[room_id]
            room.touch()
            return room, created

    def get_room(self, room_id: str) -> WebRoom:
        return self.get_or_create_room(room_id)[0]

    def bind_sandbox_scope(self, room: WebRoom, scope: Any) -> None:
        """Bind only the current trusted Web Room scope to the Web process."""
        if (
            getattr(scope, "deployment_id", None) != "web"
            or getattr(scope, "scope_kind", None) != "web-room"
            or not getattr(scope, "scope_id", "")
        ):
            raise ValueError("a trusted Web Room scope is required")
        generation = room.sandbox_scope_generation()
        if getattr(scope, "binding_generation", "") != generation:
            raise RuntimeError("stale Web Room sandbox scope generation")
        previous_scope = room.current_sandbox_scope()
        if previous_scope is not None and previous_scope != scope:
            jobs = self.sub_agent_job_manager
            if jobs is not None:
                running_for_room = getattr(jobs, "running_count_for_room", None)
                if not callable(running_for_room):
                    raise RuntimeError(
                        "cannot change a Room sandbox scope without checking its jobs"
                    )
                try:
                    if running_for_room(str(room.room_id)) > 0:
                        raise RuntimeError(
                            "cannot change a Room sandbox scope while jobs are running"
                        )
                except RuntimeError:
                    raise
                except Exception as exc:
                    raise RuntimeError(
                        "cannot verify background jobs before changing the Room sandbox scope"
                    ) from exc

        cleanups: list[Callable[[], None]] = []
        try:
            with room._sandbox_scope_lock:
                if room._sandbox_scope_generation != generation:
                    raise RuntimeError("Web Room sandbox scope changed during binding")
                previous = room._sandbox_scope
                if previous != previous_scope:
                    raise RuntimeError("Web Room sandbox scope changed during binding")
                manager = self.sandbox_session_manager
                if manager is not None and not callable(
                    getattr(manager, "activate_scope", None)
                ):
                    raise RuntimeError("sandbox manager cannot fence Web Room scopes")
                if previous != scope and previous is not None:
                    cleanup = self._revoke_sandbox_scope(previous)
                    if cleanup is not None:
                        cleanups.append(cleanup)
                try:
                    if manager is not None:
                        manager.activate_scope(scope)
                    room._sandbox_scope = scope
                except Exception:
                    room._sandbox_scope = None
                    room._sandbox_scope_generation = uuid4().hex
                    cleanup = self._revoke_sandbox_scope(scope)
                    if cleanup is not None:
                        cleanups.append(cleanup)
                    raise
        finally:
            for cleanup in cleanups:
                cleanup()

    def _revoke_sandbox_scope(self, scope: Any) -> Callable[[], None] | None:
        manager = self.sandbox_session_manager
        if manager is None:
            return None
        revoke_scope = getattr(manager, "revoke_scope", None)
        if not callable(revoke_scope):
            raise RuntimeError("sandbox manager cannot revoke Web Room scopes safely")
        return revoke_scope(scope)

    def _detach_room_sandbox_scope(
        self, room: WebRoom, expected_scope: Any | None = None
    ) -> tuple[Any | None, Callable[[], None] | None]:
        return room._detach_sandbox_scope(
            expected_scope, before_detach=self._revoke_sandbox_scope
        )

    def release_room_sandbox_scope(
        self, room: WebRoom, *, expected_scope: Any | None = None
    ) -> bool:
        scope, cleanup = self._detach_room_sandbox_scope(room, expected_scope)
        if scope is None:
            return False
        if cleanup is not None:
            cleanup()
        return True

    def release_sandbox_scopes(
        self,
        *,
        principal_id: str = "",
        project_id: str = "",
        room_id: str = "",
    ) -> int:
        """Revoke Room leases matching a trusted membership/binding change."""
        principal = str(principal_id or "").strip()
        project = str(project_id or "").strip()
        target_room = str(room_id or "").strip()
        if not any((principal, project, target_room)):
            raise ValueError("at least one sandbox scope filter is required")
        with self.rooms_lock:
            rooms = list(self.rooms.values())
        released = 0
        for room in rooms:
            if target_room and str(room.room_id) != target_room:
                continue
            scope = room.current_sandbox_scope()
            if scope is None:
                continue
            if principal and getattr(scope, "principal_id", None) != principal:
                continue
            if project and getattr(scope, "project_id", None) != project:
                continue
            if self.release_room_sandbox_scope(room, expected_scope=scope):
                released += 1
        return released

    def _close_sandbox_scope(self, scope: Any) -> None:
        cleanup = self._revoke_sandbox_scope(scope)
        if cleanup is not None:
            cleanup()

    def _reserve_room_retirement(
        self,
        room: WebRoom,
        *,
        idle_ttl_seconds: int | None = None,
        now: float | None = None,
    ) -> bool:
        """Reserve an idle Room through removal and lease cleanup."""
        if not room.worker_lock.acquire(blocking=False):
            return False
        reserved = False
        try:
            if self._room_is_active(room, worker_lock_held=True):
                return False
            if idle_ttl_seconds is not None:
                current = time.monotonic() if now is None else now
                with room._activity_lock:
                    if current - room.last_activity < idle_ttl_seconds:
                        return False
            if not room.reserve_retirement_if_idle():
                return False
            reserved = True
            return True
        finally:
            if not reserved:
                room.worker_lock.release()

    def _release_room_worker(self, room: WebRoom) -> None:
        pool = self.room_worker_pool
        if pool is not None:
            pool.release_room(room)

    def discard_if_idle(self, room_id: str, expected_room: WebRoom) -> bool:
        """Remove a just-created room if its connection was denied."""
        with self.rooms_lock:
            if self.rooms.get(room_id) is not expected_room:
                return False
            if not self._reserve_room_retirement(expected_room):
                return False
            self.rooms.pop(room_id, None)
            _scope, cleanup = self._detach_room_sandbox_scope(expected_room)
        self._release_room_worker(expected_room)
        try:
            _stop_room_local_messaging(expected_room)
            if cleanup is not None:
                cleanup()
        finally:
            expected_room.worker_lock.release()
        return True

    def discard_expired_private_room_if_idle(self, room_id: str) -> bool:
        """Forget cached room state only after its durable private binding expired."""
        with self.rooms_lock:
            room = self.rooms.get(room_id)
            if (
                room is None
                or not room.private_session
                or not self._reserve_room_retirement(room)
            ):
                return False
            self.rooms.pop(room_id, None)
            _scope, cleanup = self._detach_room_sandbox_scope(room)
        self._release_room_worker(room)
        try:
            _stop_room_local_messaging(room)
            if cleanup is not None:
                cleanup()
        finally:
            room.worker_lock.release()
        return True

    @staticmethod
    def idle_ttl_seconds() -> int:
        """Return the reconnect grace period before an idle room is evicted."""
        return private_room_idle_ttl_seconds()

    def _room_is_active(self, room: WebRoom, *, worker_lock_held: bool = False) -> bool:
        # The worker lock covers agent execution, streaming and human_ask waits.
        # Keep the explicit checks as defense in depth if worker/status contracts
        # change independently in the future.
        with room._lifecycle_lock:
            connected = bool(room.active_connections or room._bootstrapping_connections)
        active_jobs = False
        manager = getattr(self, "sub_agent_job_manager", None)
        if manager is not None:
            running_for_room = getattr(manager, "running_count_for_room", None)
            if not callable(running_for_room):
                active_jobs = True
            else:
                try:
                    active_jobs = running_for_room(str(room.room_id)) > 0
                except Exception:
                    # Unknown job state must keep the Room and Lease alive.
                    active_jobs = True
        # A command still running in the room's worker would be stopped with it.
        background = getattr(self.room_worker_pool, "background_count", None)
        if callable(background) and background(room) > 0:
            active_jobs = True
        return bool(
            connected
            or (not worker_lock_held and room.worker_lock.locked())
            or room.status.get("busy")
            or room.human_ask_pending
            or getattr(room, "pending_messages", None)
            or active_jobs
        )

    def evict_idle_rooms(
        self,
        *,
        idle_ttl_seconds: int | None = None,
        now: float | None = None,
        private_only: bool = True,
    ) -> list[str]:
        """Drop disconnected idle private rooms after their reconnect grace period."""
        ttl = max(
            0,
            int(
                self.idle_ttl_seconds()
                if idle_ttl_seconds is None
                else idle_ttl_seconds
            ),
        )
        current = time.monotonic() if now is None else now
        evicted: list[str] = []
        evicted_rooms: list[tuple[WebRoom, Callable[[], None] | None]] = []
        with self.rooms_lock:
            for room_id, room in list(self.rooms.items()):
                if private_only and not room.private_session:
                    continue
                if not self._reserve_room_retirement(
                    room, idle_ttl_seconds=ttl, now=current
                ):
                    continue
                self.rooms.pop(room_id, None)
                evicted.append(room_id)
                _scope, cleanup = self._detach_room_sandbox_scope(room)
                evicted_rooms.append((room, cleanup))
        for room, cleanup in evicted_rooms:
            self._release_room_worker(room)
            try:
                _stop_room_local_messaging(room)
                if cleanup is not None:
                    cleanup()
            finally:
                room.worker_lock.release()
        return evicted

    def release_idle_public_room_sandbox_scopes(
        self,
        *,
        idle_ttl_seconds: int | None = None,
        now: float | None = None,
    ) -> int:
        """Release idle public Room leases without discarding Room history."""
        ttl = max(
            0,
            int(
                self.idle_ttl_seconds()
                if idle_ttl_seconds is None
                else idle_ttl_seconds
            ),
        )
        current = time.monotonic() if now is None else now
        expired_scopes: list[tuple[WebRoom, Callable[[], None] | None]] = []
        with self.rooms_lock:
            for room in self.rooms.values():
                if room.private_session or not room.worker_lock.acquire(blocking=False):
                    continue
                reserved_for_cleanup = False
                try:
                    if self._room_is_active(room, worker_lock_held=True):
                        continue
                    with room._activity_lock:
                        idle_for = current - room.last_activity
                    if idle_for < ttl:
                        continue
                    scope = room.current_sandbox_scope()
                    if scope is None:
                        continue
                    _detached, cleanup = self._detach_room_sandbox_scope(
                        room, expected_scope=scope
                    )
                    if _detached is not None:
                        expired_scopes.append((room, cleanup))
                        reserved_for_cleanup = True
                finally:
                    if not reserved_for_cleanup:
                        room.worker_lock.release()
        for room, cleanup in expired_scopes:
            try:
                if cleanup is not None:
                    cleanup()
            finally:
                room.worker_lock.release()
        return len(expired_scopes)

    def active_room_ids(self) -> set[str]:
        """Return rooms that must not be expired from persistent storage."""
        with self.rooms_lock:
            rooms = list(self.rooms.items())
        return {room_id for room_id, room in rooms if self._room_is_active(room)}


web_manager = WebManager()


def _broadcast_modes_all() -> None:
    try:
        web_manager.broadcast_all(
            {
                "type": "modes",
                "modes": {
                    "reasoning": tools_util.get_reasoning_mode(),
                    "verbosity": tools_util.get_verbosity_mode(),
                    "display_reasoning": tools_util.get_display_reasoning(),
                },
            }
        )
    except Exception:
        pass


def _handle_mode_command(text: str) -> bool:
    t = (text or "").strip()
    if not t.startswith(":"):
        return False

    body = t.lstrip(":").strip()
    if not body:
        return False

    parts = body.split(maxsplit=1)
    cmd = parts[0].strip().lower()
    arg = parts[1] if len(parts) > 1 else ""

    if cmd in ("r", "reasoning"):
        try:
            tools_util.apply_reasoning_arg(arg)
            _broadcast_modes_all()
        except Exception:
            pass
        return True

    if cmd in ("v", "verbosity"):
        try:
            tools_util.apply_verbosity_arg(arg)
            _broadcast_modes_all()
        except Exception:
            pass
        return True

    return False


_thread_ctx = threading.local()
_web_room_context: ContextVar[Any | None] = ContextVar(
    "uagent_web_room",
    default=None,
)


def set_context_web_room(room: WebRoom | None):
    return _web_room_context.set(room)


def reset_context_web_room(token) -> None:
    _web_room_context.reset(token)


def get_context_web_room() -> WebRoom | None:
    room = _web_room_context.get()
    return room if isinstance(room, WebRoom) else None


def _resolve_host_job_runtime(turn):
    from .sub_agent_jobs import get_web_job_runtime_context

    return get_web_job_runtime_context(turn)


# Register from the host; the common runtime never imports Web modules.
register_web_job_runtime_resolver(_resolve_host_job_runtime)
