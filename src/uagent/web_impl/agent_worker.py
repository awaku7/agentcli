"""Web agent worker loop (split from web.py)."""

from __future__ import annotations

import asyncio
from contextlib import nullcontext
from dataclasses import replace as dataclass_replace
import os
import time
import traceback
from typing import Any, Optional

from ..i18n import (
    _,
    reset_contextvar_locale,
    set_contextvar_locale,
    set_thread_lang,
)
from .. import core
from ..env_utils import env_get
from .. import util_tools as tools_util
from ..util_cmd_session import bind_room_session_runtime
from ..providers import util_providers as providers
from .. import uagent_llm as llm_util
from ..runtime.llm_error_log import capture_llm_errors
from ..runtime.logging_setup import log_event
from ..runtime.usage_report import bind_usage_report
from ..runtime.execution import lifecycle_execution
from ..runtime.turn_context_runtime import (
    call_with_resolved_turn_context,
    resolved_turn_context,
)
from ..runtime.session_store import project_id_from_path
from ..runtime.identity_context import (
    IdentityContext,
    IdentityResolutionError,
    TurnContext,
    bind_turn_context,
    call_with_turn_context,
    resolve_identity_mode,
)
from ..runtime.round_outcome import project_round_outcome, round_outcome_event
from ..runtime.memory_projection import memory_projection_access_is_current
from ..runtime.steering import make_steering_message
from ..runtime.time_context import stamp_user_time
from ..image_session import build_image_session_message
from ..llm_helpers import LLMWaitInterrupted
from .helpers import _save_input_history
from .history import _ensure_room_history_initialized
from .io import _web_server_log
from .rooms import (
    WebRoom,
    _thread_ctx,
    reset_context_web_room,
    set_context_web_room,
    web_manager,
)


def _ensure_public_room_session(room: WebRoom, store: Any, project_path: str) -> str:
    """Give each public Web room its own durable compaction source window."""
    if room.session_id:
        saved = store.get_session(room.session_id)
        saved_room = str(saved.get("room_id") or "")
        if saved_room and saved_room != room.room_id:
            raise IdentityResolutionError("Web room session is bound to another room")
        return room.session_id

    session = store.create_session(
        project=project_id_from_path(project_path),
        project_path=project_path,
        entry_point="web",
    )
    from ..runtime.agent_state import AgentStateManager

    room.session_id = session.session_id
    room.responses_state = {}
    room.tool_context = {}
    room.agent_state_manager = AgentStateManager()
    room.mcp_request_generation = 0
    return room.session_id


def _web_turn_authorization_valid(
    room: WebRoom,
    turn_context: TurnContext | None,
    identity_context: IdentityContext | None,
    project_path: str | None,
) -> bool:
    """Re-check the authenticated Web recipient and project binding at dispatch."""
    if (
        turn_context is None
        or identity_context is None
        or not identity_context.authenticated
        or turn_context.entry_point != "web"
        or turn_context.room_id != room.room_id
        or turn_context.principal_id != identity_context.principal_id
    ):
        return False
    try:
        from .connection_identity import require_room_access

        live_project_id, private_session = require_room_access(
            identity_context, room.room_id, touch_activity=False
        )
        if private_session is not turn_context.private_session:
            return False
        if turn_context.server_bound_project:
            if live_project_id != turn_context.project_id:
                return False
        elif live_project_id and live_project_id != turn_context.project_id:
            return False
        elif not live_project_id and project_path:
            if project_id_from_path(project_path) != turn_context.project_id:
                return False

        # In the in-process worker, also revalidate the live auth session and
        # connection-bound Room access. Spawned workers have no auth cookies;
        # the durable membership/project check above remains authoritative.
        lock = getattr(room, "_lifecycle_lock", None)
        if lock is None:
            connections = tuple(getattr(room, "_connection_contexts", {}).values())
        else:
            with lock:
                connections = tuple(getattr(room, "_connection_contexts", {}).values())
        matching = [
            item
            for item in connections
            if getattr(getattr(item, "identity", None), "principal_id", None)
            == turn_context.principal_id
        ]
        if connections and not matching:
            return False
        for connection in matching:
            current_identity = connection.revalidate_identity()
            if (
                not current_identity.authenticated
                or current_identity.principal_id != turn_context.principal_id
            ):
                return False
            connection.validate_room_access(touch_activity=False)
        return True
    except Exception:
        return False


def _web_turn_execution_context(
    room: WebRoom,
    turn_context: TurnContext | None,
    identity_context: IdentityContext | None,
    project_path: str | None,
    *,
    sandbox_scope_override: Any | None = None,
):
    """Construct the trusted execution binding for one complete Web turn."""
    from ..runtime.execution_broker import (
        SecurityProfile,
        execution_profile,
        trusted_web_scope,
    )

    profile = (
        SecurityProfile.LOCAL_TRUSTED
        if getattr(web_manager, "execution_profile", "remote") == "local_trusted"
        else SecurityProfile.REMOTE
    )
    sandbox_enabled = bool(getattr(web_manager, "sandbox_enabled", False))
    scope = None
    if profile is SecurityProfile.REMOTE:
        trusted_scope = trusted_web_scope(turn_context, room.room_id)
        if sandbox_enabled:
            # Remote Sandbox scopes combine the authenticated principal with
            # the server-owned Room incarnation; client room IDs alone are not
            # sufficient to reuse a workspace after a Room is recreated.
            if trusted_scope is None:
                raise IdentityResolutionError(
                    "remote Web Sandbox requires an authenticated Room context"
                )
            generation_getter = getattr(room, "sandbox_scope_generation", None)
            room_generation = (
                generation_getter()
                if callable(generation_getter)
                else str(getattr(room, "_sandbox_scope_generation", "") or "")
            )
            if not room_generation.strip():
                raise IdentityResolutionError(
                    "remote Web Sandbox requires a server-bound Room generation"
                )
            if sandbox_scope_override is not None:
                from ..runtime.execution_broker import TrustedSandboxScope

                if (
                    not isinstance(sandbox_scope_override, TrustedSandboxScope)
                    or sandbox_scope_override.deployment_id != "web"
                    or sandbox_scope_override.scope_kind != "web-room"
                    or sandbox_scope_override.principal_id != trusted_scope.principal_id
                    or sandbox_scope_override.project_id != trusted_scope.project_id
                    or sandbox_scope_override.binding_generation != room_generation
                ):
                    raise IdentityResolutionError(
                        "remote Web Sandbox scope does not match the trusted Room turn"
                    )
                scope = sandbox_scope_override
            else:
                from ..runtime.mxc_backend import local_web_room_scope

                scope = local_web_room_scope(
                    principal_id=trusted_scope.principal_id,
                    project_id=trusted_scope.project_id,
                    room_id=trusted_scope.scope_id,
                    room_generation=room_generation,
                )
        else:
            scope = trusted_scope
    elif sandbox_enabled:
        # Local Sandbox scopes are derived only from the connection-bound,
        # server-created turn and Room, never from browser payloads.
        if (
            turn_context is None
            or identity_context is None
            or not identity_context.authenticated
            or identity_context.authn_kind not in {"local", "browser"}
            or turn_context.entry_point != "web"
            or turn_context.room_id != str(room.room_id)
            or turn_context.principal_id != identity_context.principal_id
        ):
            raise IdentityResolutionError(
                "local Web Sandbox requires a trusted local Room turn context"
            )
        generation_getter = getattr(room, "sandbox_scope_generation", None)
        room_generation = (
            generation_getter()
            if callable(generation_getter)
            else str(getattr(room, "_sandbox_scope_generation", "") or "")
        )
        if not room_generation.strip():
            raise IdentityResolutionError(
                "local Web Sandbox requires a trusted local Room turn context"
            )
        if sandbox_scope_override is not None:
            from ..runtime.execution_broker import TrustedSandboxScope

            if (
                not isinstance(sandbox_scope_override, TrustedSandboxScope)
                or sandbox_scope_override.deployment_id != "web"
                or sandbox_scope_override.scope_kind != "web-room"
                or sandbox_scope_override.principal_id != turn_context.principal_id
                or sandbox_scope_override.project_id != turn_context.project_id
                or sandbox_scope_override.binding_generation != room_generation
            ):
                raise IdentityResolutionError(
                    "local Web Sandbox scope does not match the trusted Room turn"
                )
            scope = sandbox_scope_override
        else:
            from ..runtime.mxc_backend import local_web_room_scope

            scope = local_web_room_scope(
                principal_id=turn_context.principal_id,
                project_id=turn_context.project_id,
                room_id=turn_context.room_id,
                room_generation=room_generation,
            )
    authorization_check = None
    if profile is SecurityProfile.REMOTE or (
        profile is SecurityProfile.LOCAL_TRUSTED and sandbox_enabled
    ):

        def revalidate_authorization() -> bool:
            valid = _web_turn_authorization_valid(
                room, turn_context, identity_context, project_path
            )
            if (
                not valid
                and profile is SecurityProfile.LOCAL_TRUSTED
                and sandbox_enabled
                and scope is not None
            ):
                web_manager.release_room_sandbox_scope(room, expected_scope=scope)
            return valid

        authorization_check = revalidate_authorization
    return execution_profile(
        profile,
        sandbox_enabled=bool(getattr(web_manager, "sandbox_enabled", False)),
        scope=scope,
        authorization_check=authorization_check,
    )


def _show_failed_request(
    room: WebRoom, host: Any, sent: dict[str, Any], errors: list[str]
) -> None:
    """Say in the chat why the model did not answer.

    The console output with the reason only reaches the log panel, which is
    closed at first.
    """
    if getattr(host, "_last_round_reason", "") != "error":
        return
    reason = errors[-1] if errors else _("Input exceeds the context window.")
    room.add_message({"role": "assistant", "content": f"[LLM Error] {reason}"})
    content = sent.get("content")
    if isinstance(content, list) and "image" in reason.lower():
        # The provider refused the picture. Kept in the history, it would make
        # every later request fail as well; the text still names its path.
        sent["content"] = [
            part
            for part in content
            if not (isinstance(part, dict) and part.get("type") == "image_url")
        ]


def run_agent_worker(
    room: WebRoom,
    user_input: str,
    attachments: Optional[list[dict[str, Any]]] = None,
    *,
    turn_context: TurnContext | None = None,
    identity_context: IdentityContext | None = None,
    project_path: str | None = None,
    sandbox_scope_override: Any | None = None,
    client_message_id: str = "",
    host_note: str = "",
    notice_turn: bool = False,
    turn_outcome: list | None = None,
    steerable: bool = False,
    wait_for_room: bool = False,
):
    """Run one user turn for a room.

    Lock/status contract:
    - room.worker_lock: per-room serialization (non-blocking acquire)
    - global_worker_lock: process-wide cwd/tool safety
    - room status QUEUED is set while waiting; BUSY after both locks are held
    - finally always clears room/core status and releases locks

    ``host_note`` goes to the model ahead of the input, but is not shown as
    the person's message. ``notice_turn`` marks a turn the server starts only
    to pass on waiting background command notices. A ``steerable`` turn takes the
    messages that its person sends meanwhile. ``wait_for_room`` waits for a turn
    that runs already instead of refusing this one.
    """

    if turn_context is None and resolve_identity_mode() != "local":
        raise IdentityResolutionError("Web worker requires connection identity")
    if turn_context is not None:
        if turn_context.entry_point != "web" or turn_context.room_id != room.room_id:
            raise IdentityResolutionError("Web turn room mismatch")
        if identity_context is None or not identity_context.authenticated:
            raise IdentityResolutionError("Web turn requires authenticated identity")
        if (
            turn_context.principal_id != identity_context.principal_id
            or turn_context.authenticated != identity_context.authenticated
            or turn_context.authn_kind != identity_context.authn_kind
        ):
            raise IdentityResolutionError("Web identity/turn mismatch")
        if not project_path or (
            not turn_context.server_bound_project
            and turn_context.project_id != project_id_from_path(project_path)
        ):
            raise IdentityResolutionError("Web turn project mismatch")

    pool = web_manager.room_worker_pool
    if pool is not None:
        return pool.run(
            room,
            user_input,
            attachments,
            turn_context=turn_context,
            identity_context=identity_context,
            project_path=project_path,
            client_message_id=client_message_id,
            notice_turn=notice_turn,
            turn_outcome=turn_outcome,
            steerable=steerable,
            wait_for_room=wait_for_room,
        )
    if notice_turn:
        # Only pooled room workers report background commands.
        return

    # Web turns run in a fresh thread per message; rebind this room's
    # auto-unload counters so a tool's idle history survives across turns.
    llm_util._bind_auto_unload_state(room)

    def _run_web_turn(fn, *args, **kwargs):
        fn = bind_usage_report(room.usage_report())(fn)
        if turn_context is not None:
            return call_with_turn_context(
                turn_context, fn, *args, identity_context=identity_context, **kwargs
            )
        # Legacy direct worker calls use the selected resolver; non-local modes
        # fail closed because no authenticated connection was supplied.
        return call_with_resolved_turn_context(
            fn,
            *args,
            entry_point="web",
            room_id=str(getattr(room, "room_id", "") or ""),
            project_path=str(getattr(room, "base_dir", "") or os.getcwd()),
            session_id=str(room.session_id or getattr(core, "session_id", "") or ""),
            **kwargs,
        )

    # Construct the trusted execution profile before taking worker locks so a
    # context/import failure cannot strand a room reservation.
    _web_execution_context = _web_turn_execution_context(
        room,
        turn_context,
        identity_context,
        project_path,
        sandbox_scope_override=sandbox_scope_override,
    )

    # Ensure logs/status go to this room (thread-local). Parallel tool workers
    # inherit room via tools.run_tool wrapper (see init_web).
    _thread_ctx.room = room
    set_thread_lang(getattr(room, "lang", "en"))
    log_event(
        "web.room.task.started",
        room_id=getattr(room, "room_id", ""),
        locale=getattr(room, "lang", "en"),
    )

    # Serialize per-room runs to avoid history/tool collisions
    if not room.worker_lock.acquire(blocking=wait_for_room):
        room.add_message(
            {
                "role": "assistant",
                "content": _(
                    "[WARN] Another task is already running in this room. Please retry after it completes."
                ),
            }
        )
        try:
            set_thread_lang(None)
        except Exception:
            pass
        _thread_ctx.room = None
        return

    room.turn_principal_id = (
        str(getattr(turn_context, "principal_id", "") or "") if steerable else None
    )
    room_context_token = set_context_web_room(room)
    locale_context_token = set_contextvar_locale(getattr(room, "lang", "en"))

    acquired_global = False
    _orig_cwd = None
    _orig_log_message = None
    _orig_active_session_id = None
    _had_active_session_id = False
    _private_callback_state = None
    _room_session_runtime = None
    # The history message carrying this turn's natively routed PDFs; they
    # are dropped from it when the turn ends (see below).
    _turn_native_msg: dict[str, Any] | None = None
    llm_errors: list[str] = []
    # Bind the trusted startup profile for the entire Turn, including hooks,
    # tool loading checks and direct Computer Use dispatch.
    _web_execution_context_entered = False

    try:
        _web_execution_context.__enter__()
        _web_execution_context_entered = True
        from ..runtime.execution_broker import (
            SecurityProfile,
            current_profile,
            current_sandbox_enabled,
            current_scope,
        )

        if (
            current_profile() is SecurityProfile.LOCAL_TRUSTED
            and current_sandbox_enabled()
        ):
            sandbox_scope = current_scope()
            if sandbox_scope is not None:
                web_manager.bind_sandbox_scope(room, sandbox_scope)
        # With the sandbox on, the Room's tools only see its isolated
        # workspace: copy this turn's uploads in, after the scope is bound
        # (activated) above (in-process runs; a process worker's parent
        # has already done it and the worker's RPC manager cannot stage).
        try:
            from ..runtime.execution_broker import (
                current_sandbox_enabled as _sandbox_on,
                current_scope as _turn_scope,
            )
            from ..runtime.mxc_backend import current_session_manager
            from .upload_staging import stage_room_uploads

            if attachments and _sandbox_on():
                attachments = stage_room_uploads(
                    attachments,
                    room=room,
                    manager=current_session_manager(),
                    scope=_turn_scope(),
                )
        except Exception:
            pass
        # A queued turn already owns this room's lock. Expose that reservation
        # so clients do not mistake it for an idle room and submit another turn.
        room.set_status(True, "QUEUED")
        web_manager.global_worker_lock.acquire()
        acquired_global = True
        # Capture and mutate process-wide state only while holding its lock.
        _orig_cwd = os.getcwd()
        _orig_log_message = getattr(core, "log_message", None)
        try:
            os.chdir(project_path if turn_context is not None else room.base_dir)
        except Exception:
            pass
        _had_active_session_id = hasattr(core, "_session_store_active_id")
        _orig_active_session_id = getattr(core, "_session_store_active_id", None)
        session_store = getattr(core, "session_store", None)
        if session_store is not None and not (
            turn_context is not None and turn_context.private_session
        ):
            # Each public Web room owns an isolated durable session, including
            # its compaction sources. Keep #232 room runtime restore intact.
            bound_session_id = _ensure_public_room_session(
                room,
                session_store,
                project_path if turn_context is not None else room.base_dir,
            )
            if turn_context is not None:
                turn_context = dataclass_replace(
                    turn_context, session_id=bound_session_id
                )
        if turn_context is not None and turn_context.private_session:
            # A private Web room owns a separate durable session identity. The
            # process-wide worker lock makes this compatibility binding safe.
            core._session_store_active_id = turn_context.session_id
            # Tool callbacks are process-wide too: bind them to the
            # private session (as bind_room_session_runtime does for
            # public rooms) so callback-based consumers such as
            # record_tool_error do not record under the startup
            # session. Restored in the finally block below.
            try:
                from ..tools.context import get_callbacks

                _callbacks = get_callbacks()
                _private_callback_state = (
                    _callbacks.session_id,
                    _callbacks.session_store,
                )
                _callbacks.session_id = turn_context.session_id
                _callbacks.session_store = session_store
            except Exception:
                _private_callback_state = None
        elif getattr(room, "session_id", None):
            _room_session_runtime = bind_room_session_runtime(core, room)
            _room_session_runtime.__enter__()

        with web_manager.active_room_lock:
            web_manager.active_room = room
            web_manager.worker_room = room

        # Suppress CLI [STATE] before first status update (Windows WriteConsoleW
        # bypasses sys.stderr redirection and leaks to the server console).
        try:
            setattr(core, "_is_web", True)
        except Exception:
            pass

        room.set_status(True, "BUSY")
        try:
            # Keep core.status_busy in sync for interrupt / tool guards.
            # Call original directly to avoid recursive room.set_status.
            if web_manager.original_set_status:
                web_manager.original_set_status(True, "BUSY")
            else:
                core.status_busy = True
                core.status_label = "BUSY"
        except Exception:
            pass
        try:
            _web_server_log(
                f"[web-worker] start room={str(room.room_id)[:8]} busy=1 label=BUSY"
            )
        except Exception:
            pass

        # Streaming helpers for Web UI
        stream_state: dict[str, Any] = {
            "id": None,
            "active": False,
            "suppress_next_assistant_message": False,
            "memory_invalidated": False,
        }
        displayed_assistant_message_ids: set[int] = set()
        try:
            core._memory_projection_invalidated = False
        except Exception:
            pass

        def _memory_projection_is_current() -> bool:
            if stream_state.get("memory_invalidated"):
                return False
            snapshot = getattr(core, "memory_projection_snapshot", None)
            if memory_projection_access_is_current(snapshot, core):
                return True
            stream_state["memory_invalidated"] = True
            try:
                core._memory_projection_invalidated = True
                with core.interrupt_lock:
                    core.interrupt_requested = True
            except Exception:
                pass
            return False

        def _web_stream_send(payload: dict[str, Any]) -> None:
            stream_types = {
                "assistant_stream_start",
                "assistant_stream_delta",
                "assistant_stream_replace",
                "assistant_stream_end",
                "reasoning",
            }
            if (
                payload.get("type") in stream_types
                and not _memory_projection_is_current()
            ):
                return
            try:
                if room.loop:
                    asyncio.run_coroutine_threadsafe(room.broadcast(payload), room.loop)
            except Exception:
                pass

        def _emit_round_outcome() -> None:
            outcome = project_round_outcome(
                getattr(core, "_last_round_outcome", {}) or {}
            )
            if not outcome:
                return
            payload = round_outcome_event(outcome)
            _web_stream_send(payload)
            try:
                room.status["round_outcome"] = dict(outcome)
            except Exception:
                pass

        def _stream_start() -> str:
            sid = f"asst_{int(time.time() * 1000)}"
            stream_state["id"] = sid
            stream_state["active"] = True
            stream_state["suppress_next_assistant_message"] = True
            _web_stream_send({"type": "assistant_stream_start", "id": sid})
            return sid

        def _stream_delta(delta: str, *, reasoning: bool = False) -> None:
            if not delta:
                return
            if not stream_state.get("active"):
                _stream_start()
            if reasoning:
                _web_stream_send({"type": "reasoning", "content": delta})
            else:
                _web_stream_send(
                    {
                        "type": "assistant_stream_delta",
                        "id": stream_state.get("id"),
                        "delta": delta,
                    }
                )

        def _stream_replace(content: str) -> None:
            if not stream_state.get("active"):
                _stream_start()
            _web_stream_send(
                {
                    "type": "assistant_stream_replace",
                    "id": stream_state.get("id"),
                    "content": content,
                }
            )

        def _stream_end() -> None:
            if stream_state.get("active"):
                _web_stream_send(
                    {"type": "assistant_stream_end", "id": stream_state.get("id")}
                )
            stream_state["active"] = False
            stream_state["suppress_next_assistant_message"] = False

        # Patch core.log_message during this worker run so streaming deltas can go to WebSocket.
        _orig_log_message = getattr(core, "log_message", None)

        turn_start_shown = False

        def _patched_log_message(msg: dict[str, Any]) -> None:
            nonlocal client_message_id, turn_start_shown
            try:
                from ..llm_helpers import is_abandoned_stream_output

                if is_abandoned_stream_output(msg):
                    # Late output of a stopped call must not reach this room
                    # (it may already be streaming the next turn).
                    return
            except Exception:
                pass
            try:
                if (
                    isinstance(msg, dict)
                    and msg.get("type") == "assistant_reasoning_delta"
                ):
                    _stream_delta(str(msg.get("delta") or ""), reasoning=True)
                    return
                if (
                    isinstance(msg, dict)
                    and msg.get("type") == "assistant_stream_delta"
                ):
                    _stream_delta(str(msg.get("delta") or ""))
                    return
                if (
                    isinstance(msg, dict)
                    and msg.get("type") == "assistant_stream_replace"
                ):
                    _stream_replace(str(msg.get("content") or ""))
                    return
                if isinstance(msg, dict) and msg.get("type") == "assistant_stream_end":
                    _stream_end()
                    return
                if (
                    isinstance(msg, dict)
                    and msg.get("type") == "assistant_stream_interrupted"
                ):
                    _stream_end()
                    return
            except Exception:
                pass
            if callable(_orig_log_message):
                try:
                    _orig_log_message(msg)
                except Exception:
                    pass
            try:
                if isinstance(msg, dict):
                    role = msg.get("role")
                    # UI-only assistant (e.g. empty-no-tool WARN) must be visible in Web,
                    # but must not enter room.history (model prompt).
                    if role == "assistant" and msg.get("_uagent_ui_only"):
                        room.add_message(dict(msg))
                    elif (
                        role == "assistant"
                        and not msg.get("_uagent_internal")
                        and any(message is msg for message in room.history)
                        and _memory_projection_is_current()
                    ):
                        # Assistant messages are appended to history before they
                        # are logged. Display them at that point, rather than
                        # appending the whole assistant history after live tool
                        # results at the end of the turn. Otherwise reasoning
                        # and tool-call messages appear below the results they
                        # actually preceded.
                        room.add_message(dict(msg))
                        displayed_assistant_message_ids.add(id(msg))
                    elif role in ("user", "tool") and not msg.get("_uagent_internal"):
                        display_msg = dict(msg)
                        if role == "user" and host_note:
                            shown = msg.get("content")
                            if isinstance(shown, str):
                                shown = shown.removeprefix(host_note).lstrip("\n")
                                if not shown:
                                    return
                                display_msg["content"] = shown
                        if role == "user" and client_message_id:
                            # Keep the correlation marker out of persisted core
                            # logs; it is only for replacing the browser's echo.
                            display_msg["client_message_id"] = client_message_id
                            client_message_id = ""
                        if role == "user" and not turn_start_shown:
                            # Later user messages of a turn are the round
                            # loop's own (a tool's follow-up, a nudge).
                            turn_start_shown = True
                            display_msg["_uagent_turn_start"] = True
                        room.add_message(display_msg)
            except Exception:
                pass

        try:
            if callable(_orig_log_message):
                setattr(core, "log_message", _patched_log_message)
        except Exception:
            pass

        try:
            if not (env_get("UAGENT_PROVIDER") or "").strip():
                room.add_message(
                    {
                        "role": "assistant",
                        "content": _(
                            "[FATAL] Environment variable UAGENT_PROVIDER is not set.\nPlease check environment variables when starting the web server."
                        ),
                    }
                )
                return

            provider_name, client, depname = providers.make_client(core)

            typed_input = str(user_input or "")
            user_input = "\n\n".join(p for p in (host_note, typed_input) if p)
            attachment_lines: list[str] = []
            clean_attachments: list[dict[str, Any]] = []
            for att in attachments or []:
                if not isinstance(att, dict):
                    continue
                item = dict(att)
                path = str(
                    item.get("saved_path")
                    or item.get("path")
                    or item.get("file_path")
                    or ""
                ).strip()
                if not path:
                    continue
                name = str(item.get("name") or os.path.basename(path) or path).strip()
                mime = (
                    str(
                        item.get("mime")
                        or item.get("content_type")
                        or item.get("type")
                        or ""
                    )
                    .lower()
                    .strip()
                )
                is_image = mime.startswith("image/") or mime == "image"
                # Shared routing (attachment_routing) for every attachment:
                # one routed to the path is marked so no adapter sends it
                # natively (the Gemini reader looks at every attachment).
                from ..attachment_routing import (
                    KIND_DOCUMENT,
                    NATIVE,
                    media_kind,
                    needs_page_count,
                    pdf_page_count,
                    route_attachment,
                )

                try:
                    file_size = os.path.getsize(path)
                except OSError:
                    file_size = 0
                if not is_image and mime and "/" in mime:
                    # A document's bytes become the data URL if it goes
                    # natively; a PDF's pages are counted (an adapter may
                    # cap them).
                    pdf_bytes: bytes | None = None
                    page_count: int | None = None
                    if (
                        media_kind(mime) == KIND_DOCUMENT
                        and file_size <= 32 * 1024 * 1024
                    ):
                        try:
                            with open(path, "rb") as handle:
                                pdf_bytes = handle.read()
                            if needs_page_count(mime):
                                page_count = pdf_page_count(pdf_bytes)
                        except OSError:
                            pdf_bytes = None
                    if (
                        route_attachment(
                            media_type=mime,
                            size=file_size,
                            provider=str(provider_name or ""),
                            model=str(depname or "") or None,
                            page_count=page_count,
                        )
                        != NATIVE
                    ):
                        item["native"] = False
                    elif pdf_bytes is not None and not item.get("data_url"):
                        import base64

                        if page_count is not None:
                            # Adapters budget pages across the request.
                            item["pages"] = page_count
                        item["data_url"] = (
                            f"data:{mime.lower()};base64,"
                            + base64.b64encode(pdf_bytes).decode("ascii")
                        )
                if is_image:
                    # Shared routing (attachment_routing): an image goes as an
                    # image part only when the provider and model take it;
                    # otherwise it is given by path like any other file.
                    is_image = (
                        route_attachment(
                            media_type=mime if "/" in mime else "image/unknown",
                            size=file_size,
                            provider=str(provider_name or ""),
                            model=str(depname or "") or None,
                        )
                        == NATIVE
                    )
                    if not is_image:
                        # By path only: no image bytes for any adapter.
                        item["native"] = False
                        item.pop("data_url", None)
                is_video = (
                    mime.startswith("video/") and os.path.getsize(path) <= 50_000_000
                )
                label = os.path.basename(name) or os.path.basename(path) or path
                # A sandboxed Room's tools read the workspace copy.
                shown_path = str(item.get("workspace_path") or path)
                if is_image:
                    attachment_lines.append(
                        _("[Attached Image] %(name)s") % {"name": label}
                    )
                    attachment_lines.append(
                        _("[Image Path] %(path)s") % {"path": shown_path}
                    )
                    item["type"] = "image"
                else:
                    attachment_lines.extend(
                        [
                            _("[Attached File] %(name)s") % {"name": label},
                            _("[File Path] %(path)s") % {"path": shown_path},
                        ]
                    )
                    item["type"] = "file"
                item["saved_path"] = path
                if mime:
                    item["mime"] = mime
                # Ensure data_url is set for images if missing
                if is_image and not item.get("data_url"):
                    try:
                        item["data_url"] = tools_util.image_file_to_data_url(path)
                    except Exception:
                        pass
                if is_video and not item.get("data_url"):
                    try:
                        item["data_url"] = tools_util.media_file_to_data_url(
                            path, max_bytes=50_000_000
                        )
                    except Exception:
                        item["type"] = "file"
                clean_attachments.append(item)

            # Build multimodal content for images and guarded llama.cpp videos.
            has_image = any(
                att.get("type") == "image" for att in (clean_attachments or [])
            )
            has_video = provider_name == "llama_cpp" and any(
                att.get("type") == "video" and att.get("data_url")
                for att in (clean_attachments or [])
            )
            if has_image or has_video:
                # Use multimodal format (Chat Completions standard image_url)
                # Name every attachment here too: a model that sees an image still
                # needs its path to edit it with a tool.
                text_part = user_input
                if attachment_lines:
                    text_part = (
                        (text_part.rstrip() + "\n\n") if text_part.strip() else ""
                    ) + "\n".join(attachment_lines)
                parts: list[dict[str, Any]] = (
                    [{"type": "text", "text": text_part}] if text_part.strip() else []
                )
                for att in clean_attachments or []:
                    data_url = att.get("data_url")
                    if data_url and att.get("type") == "image":
                        parts.append(
                            {
                                "type": "image_url",
                                "image_url": {"url": data_url},
                            }
                        )
                    elif (
                        data_url
                        and att.get("type") == "video"
                        and provider_name == "llama_cpp"
                    ):
                        parts.append(
                            {
                                "type": "input_video",
                                "input_video": {"url": data_url},
                            }
                        )
                user_msg = {"role": "user", "content": parts}
            else:
                # Fallback: text-only with attachment lines
                prompt_text = user_input
                if attachment_lines:
                    prompt_text = (
                        (prompt_text.rstrip() + "\n\n") if prompt_text.strip() else ""
                    ) + "\n".join(attachment_lines)
                user_msg = {"role": "user", "content": prompt_text}

            if turn_context is not None:
                user_msg["actor_id"] = turn_context.principal_id
                session_store = getattr(core, "session_store", None)
                bind_identity = getattr(session_store, "bind_identity_context", None)
                if callable(bind_identity):
                    bind_identity(
                        str(
                            getattr(core, "_session_store_active_id", "")
                            or turn_context.session_id
                        ),
                        principal_id=turn_context.principal_id,
                        room_id=turn_context.room_id,
                    )

            if clean_attachments:
                user_msg["attachments"] = clean_attachments
            # The turn identity is only bound for the LLM rounds
            # below, but message logging has identity-scoped side
            # effects (a marker save queues its notice under the
            # current turn's scope). Bind the turn around the initial
            # log too, so the notice is queued under the same scope
            # the assistant-log drain will use.
            if turn_context is not None:
                _log_scope = bind_turn_context(
                    turn_context, identity_context=identity_context
                )
            else:
                _log_scope = nullcontext()
            with _log_scope:
                stamp_user_time(user_msg, core)
                core.log_message(user_msg)

            # History/instructions may already be initialized on websocket connect.
            _ensure_room_history_initialized(room)

            # A Web turn may run in a worker process that never saw
            # the parent process's :skills activation (active-skill
            # registrations are process-local and do not travel with
            # the room state). The history is the one activation
            # record that does cross, so re-derive this room's active
            # skills from it before any hook can fire for this turn.
            # A :skills clear or session switch in the parent only
            # changed the room's reset token: apply it first so this
            # process also drops registrations the cleared history no
            # longer backs (an in-turn skills_load made directly here
            # leaves no message whose absence reconciliation could
            # notice). Best-effort: a reconcile failure must not break
            # the turn.
            try:
                from ..tools.skill_history import (
                    apply_skill_reset_generation,
                    reconcile_active_skills_from_messages,
                    restore_active_skill_snapshot,
                )

                apply_skill_reset_generation(
                    getattr(room, "skill_reset_generation", "")
                )
                # Direct registrations (an in-turn ``skills_load``)
                # leave no history message for reconciliation, so
                # they travel as the room's activation snapshot
                # instead: restore them before reconciliation, which
                # adopts any the history also backs.  The owner is
                # spelled out because the turn context is not bound
                # yet at this point of the dispatch.
                if room.room_id:
                    restore_active_skill_snapshot(
                        getattr(room, "skill_activation_snapshot", []),
                        owner=f"web-room:{room.room_id}",
                    )
                reconcile_active_skills_from_messages(room.history)
            except Exception:
                pass

            # UserPromptSubmit: stdin JSON + optional block (skip LLM turn)
            try:
                from ..hooks_engine import (
                    fire_user_prompt_submit,
                    inject_hook_context,
                    collect_hook_block_decision,
                )

                # Skill hooks are owner-scoped, and the turn identity
                # is only bound for the LLM rounds below. Bind it (or a
                # resolved one for legacy local calls) around this
                # dispatch as well, so the owner resolver sees this
                # room instead of falling back to the default owner and
                # silently skipping the room's skill hooks.
                if turn_context is not None:
                    _ups_scope = bind_turn_context(
                        turn_context, identity_context=identity_context
                    )
                else:
                    _ups_scope = resolved_turn_context(
                        entry_point="web",
                        room_id=str(getattr(room, "room_id", "") or ""),
                        project_path=str(getattr(room, "base_dir", "") or os.getcwd()),
                        session_id=str(
                            room.session_id or getattr(core, "session_id", "") or ""
                        ),
                    )
                with _ups_scope:
                    _ups_results = fire_user_prompt_submit(user_input)
                    _ups_block = collect_hook_block_decision(_ups_results)
                    if _ups_block is not None:
                        _reason = (_ups_block.get("reason") or "").strip()
                        if not _reason:
                            _reason = "Blocked by UserPromptSubmit hook."
                        # Shown like an answer, but no model ran.
                        room.last_turn_reason = "blocked"
                        room.add_message({"role": "assistant", "content": _reason})
                        return
                    inject_hook_context(
                        room.history,
                        _ups_results,
                        event_name="UserPromptSubmit",
                        replace_event=True,
                    )
            except Exception:
                pass

            # Strip attachments from user_msg before saving to history to avoid
            # accumulating large data_urls that cause API context overflow on subsequent turns.
            history_msg = dict(user_msg)
            history_msg.pop("attachments", None)
            # Except the documents and videos routed natively for this turn
            # (PDFs to Claude, Office files to OpenAI's Responses API, MP4s
            # to Gemini, ...): the model request is built from room.history,
            # so they ride this turn's message and are dropped when the turn
            # ends, not kept for later turns.
            from ..attachment_routing import turn_native_attachment

            turn_native = [
                kept
                for kept in map(
                    turn_native_attachment, user_msg.get("attachments") or []
                )
                if kept is not None
            ]
            if turn_native:
                history_msg["attachments"] = turn_native
                _turn_native_msg = history_msg
            room.history.append(history_msg)
            if not room.private_session:
                _save_input_history(typed_input)
            room.image_session = build_image_session_message(room.history, depname)

            # Inject Generative UI instructions into the system prompt for Web mode
            generative_ui_prompt = _("""

    ## Generative UI (Artifacts) Instructions
    When the user asks for a UI, dashboard, interactive tool, or visualization:
    1. Write a complete, self-contained HTML page inside a single ```html code block.
    2. Use Tailwind CSS utility classes for styling and Lucide Icons or FontAwesome for icons. Do not include a Tailwind <script> tag or any CDN link; the preview environment supplies the Tailwind runtime automatically.
    3. Include interactive JavaScript (e.g., Chart.js for charts, or simple state management).
    4. Do not split the code into multiple blocks; keep it in one unified ```html block.
    """)
            if room.history and room.history[0].get("role") == "system":
                sys_content = room.history[0].get("content") or ""
                if "Generative UI (Artifacts) Instructions" not in sys_content:
                    room.history[0]["content"] = sys_content + generative_ui_prompt
            else:
                room.history.insert(
                    0, {"role": "system", "content": generative_ui_prompt.strip()}
                )

            # Track history length before LLM round to sync new messages to room after
            _before_hist_len = len(room.history)

            def _on_lifecycle(snapshot) -> None:
                payload = {
                    "type": "lifecycle",
                    "status": snapshot.status.value,
                    "updated_at": snapshot.updated_at,
                }
                _web_stream_send(payload)
                try:
                    room.set_status(
                        snapshot.status.value
                        not in {"COMPLETED", "FAILED", "CANCELLED", "TIMEOUT"},
                        snapshot.status.value,
                    )
                except Exception:
                    pass

            def _prepare_steering_message(text, history):
                message = make_steering_message(
                    text,
                    history,
                    core,
                    on_block=lambda reason: room.add_message(
                        {"role": "assistant", "content": reason}
                    ),
                )
                if message is None:
                    return None
                if turn_context is not None:
                    message["actor_id"] = turn_context.principal_id
                if not room.private_session:
                    _save_input_history(text)
                return message

            def _steerable_rounds(*args, **kwargs):
                with room.steering_inbox.turn(_prepare_steering_message):
                    return llm_util.run_llm_rounds(*args, **kwargs)

            # WebSocket threads receive identity as an argument, not through
            # inherited ContextVars. Bind it before opening the canonical span.
            identity_scope = (
                bind_turn_context(turn_context, identity_context=identity_context)
                if turn_context is not None
                else nullcontext()
            )
            with (
                identity_scope,
                lifecycle_execution(
                    cancel_exceptions=(LLMWaitInterrupted,),
                    on_transition=_on_lifecycle,
                    turn_context=turn_context,
                ) as lifecycle,
                capture_llm_errors() as llm_errors,
            ):
                try:
                    room.agent_lifecycle = lifecycle
                except Exception:
                    pass
                _run_web_turn(
                    _steerable_rounds if steerable else llm_util.run_llm_rounds,
                    provider_name,
                    client,
                    depname,
                    room.history,
                    core=core,
                    make_client_fn=providers.make_client,
                    append_result_to_outfile_fn=tools_util.append_result_to_outfile,
                    try_open_images_from_text_fn=tools_util.try_open_images_from_text,
                )
                _emit_round_outcome()
                if getattr(core, "_memory_projection_invalidated", False):
                    # Do not retain or display output produced from a revoked
                    # projection, and do not enter an auto-pilot continuation.
                    del room.history[_before_hist_len:]
                else:
                    # Auto-pilot loop
                    if core.auto_pilot_active:
                        _run_web_turn(
                            tools_util._run_auto_pilot_loop,
                            provider_name,
                            client,
                            depname,
                            room.history,
                            core=core,
                            make_client_fn=providers.make_client,
                            append_result_to_outfile_fn=tools_util.append_result_to_outfile,
                            try_open_images_from_text_fn=tools_util.try_open_images_from_text,
                        )
                    _emit_round_outcome()
                room.last_turn_reason = str(
                    getattr(core, "_last_round_reason", "") or ""
                )
            # Sync new assistant messages missed due to skip_log_when_web in _append_assistant_message.
            if not getattr(core, "_memory_projection_invalidated", False):
                for m in room.history[_before_hist_len:]:
                    if (
                        isinstance(m, dict)
                        and m.get("role") == "assistant"
                        and id(m) not in displayed_assistant_message_ids
                    ):
                        room.add_message(dict(m))
                _show_failed_request(room, core, history_msg, llm_errors)

        except LLMWaitInterrupted:
            # Clean Stop during blocking LLM wait: no FATAL banner.
            try:
                with core.interrupt_lock:
                    core.interrupt_requested = False
            except Exception:
                pass
            try:
                room.add_message(
                    {
                        "role": "assistant",
                        "content": "[INTERRUPT] Stopped by user.",
                    }
                )
            except Exception:
                pass
        except BaseException as e:
            err = repr(e)
            tb = ""
            try:
                tb = traceback.format_exc()
            except Exception:
                tb = ""

            msg = _("[FATAL] Web worker error.\n%(err)s") % {"err": err}
            if (
                isinstance(e, (SystemExit, ValueError))
                and not (env_get("UAGENT_PROVIDER") or "").strip()
            ):
                msg = _(
                    "[FATAL] Environment variable UAGENT_PROVIDER is not set.\nPlease check environment variables when starting the web server."
                )
            if tb and tb != "NoneType: None\n":
                msg = msg + "\n\n" + tb

            room.add_message({"role": "assistant", "content": msg})

    finally:
        if _turn_native_msg is not None:
            # This turn's native files are not kept in the history.
            _turn_native_msg.pop("attachments", None)
        if _web_execution_context_entered:
            try:
                _web_execution_context.__exit__(None, None, None)
            except Exception:
                pass
        log_event("web.room.task.completed", room_id=getattr(room, "room_id", ""))
        # Refresh the room's transferable snapshot of this room's
        # direct skill registrations (an in-turn ``skills_load``
        # leaves no history message), so a replacement worker can
        # restore them at its first turn instead of losing the
        # skill's pins and hooks with this worker.  The owner is
        # spelled out for the same reason as at turn start.
        try:
            if room.room_id:
                from ..tools.skill_history import active_skill_snapshot

                room.skill_activation_snapshot = active_skill_snapshot(
                    owner=f"web-room:{room.room_id}"
                )
        except Exception:
            pass
        # Best-effort cleanup; never let one failure skip lock release / IDLE.
        try:
            if callable(_orig_log_message):
                setattr(core, "log_message", _orig_log_message)
        except Exception:
            pass

        try:
            room.set_status(False, "IDLE")
        except Exception:
            pass
        try:
            _web_server_log(
                f"[web-worker] end room={str(room.room_id)[:8]} busy=0 label=IDLE"
            )
        except Exception:
            pass

        # Always clear core busy even if room broadcast failed.
        # Call original directly (not core.set_status=web_set_status) to avoid
        # re-broadcast races after active_room is cleared.
        try:
            if web_manager.original_set_status:
                web_manager.original_set_status(False, "")
            else:
                core.status_busy = False
                core.status_label = ""
        except Exception:
            try:
                core.status_busy = False
                core.status_label = ""
            except Exception:
                pass

        # Unblock any leftover human_ask waiter for this room.
        try:
            room.human_ask_pending = False
            room.human_ask_cancelled = True
            room.human_ask_sync_event.set()
        except Exception:
            pass
        # End any open assistant stream so the UI does not stay mid-stream.
        try:
            _stream_end()
        except Exception:
            pass

        try:
            with web_manager.active_room_lock:
                if web_manager.active_room is room:
                    web_manager.active_room = None
                if web_manager.worker_room is room:
                    web_manager.worker_room = None
        except Exception:
            pass

        try:
            if acquired_global and _orig_cwd is not None:
                os.chdir(_orig_cwd)
        except Exception:
            pass

        if (
            acquired_global
            and turn_context is not None
            and turn_context.private_session
        ):
            try:
                if _had_active_session_id:
                    core._session_store_active_id = _orig_active_session_id
                elif hasattr(core, "_session_store_active_id"):
                    delattr(core, "_session_store_active_id")
            except Exception:
                pass
            if _private_callback_state is not None:
                try:
                    from ..tools.context import get_callbacks

                    _callbacks = get_callbacks()
                    (
                        _callbacks.session_id,
                        _callbacks.session_store,
                    ) = _private_callback_state
                except Exception:
                    pass

        if _room_session_runtime is not None:
            _room_session_runtime.__exit__(None, None, None)

        if acquired_global:
            try:
                web_manager.global_worker_lock.release()
            except Exception:
                pass

        # Capture the turn outcome while this worker still holds the room
        # reservation: once worker_lock is released, a next turn can start
        # and overwrite last_turn_reason / messages before the caller reads
        # them.
        if turn_outcome is not None:
            try:
                turn_outcome.append(
                    (
                        str(getattr(room, "last_turn_reason", "") or ""),
                        list(getattr(room, "messages", None) or []),
                    )
                )
            except Exception:
                pass

        try:
            room.worker_lock.release()
        except Exception:
            pass

        try:
            reset_contextvar_locale(locale_context_token)
        except Exception:
            pass
        try:
            reset_context_web_room(room_context_token)
        except Exception:
            pass
        try:
            set_thread_lang(None)
        except Exception:
            pass

        _thread_ctx.room = None
