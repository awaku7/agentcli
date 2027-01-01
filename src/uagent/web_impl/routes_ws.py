"""WebSocket endpoint (split from web.py)."""

from __future__ import annotations

import asyncio
import json
import threading
from uuid import uuid4

from fastapi import WebSocket, WebSocketDisconnect
from ..i18n import _, reset_contextvar_locale, set_contextvar_locale
from .. import core
from ..providers import util_providers as providers
from ..runtime.identity_context import (
    IdentityConfigurationError,
    IdentityResolutionError,
)
from ..runtime.observability.trusted_ingress import (
    call_with_trusted_ingress,
    trusted_ingress_carrier_for_request,
)
from ..runtime.usage_report import bind_usage_report
from ..runtime.web_origin_policy import validate_websocket_origin
from .. import util_tools as tools_util
from ..util_cmd_session import (
    bind_session_selection_context,
    guard_room_session_command,
)
from ..tools.pybitchat_shared import forward_to_mesh, is_chat_mode
from .agent_worker import run_agent_worker
from ..uagent_llm import _bound_auto_unload_state
from .process_workers import bind_room_auto_pilot
from .connection_identity import resolve_web_connection
from .app import app
from .helpers import _load_input_history
from .history import (
    _bootstrap_room_on_connect,
    _restore_private_room_session,
)
from .io import _web_server_log
from .pending_messages import PendingMessage
from .upload_staging import own_uploads
from .rooms import (
    _broadcast_modes_all,
    _handle_mode_command,
    _rebuild_history_display_message,
    web_manager,
)


def _request_room_interrupt(room) -> bool:
    """Only the current foreground room may stop the process-wide worker."""
    if web_manager.room_worker_pool is not None:
        return web_manager.room_worker_pool.interrupt(room)
    # Hold ownership stable through flag publication: worker cleanup/startup
    # uses the same lock when clearing or replacing worker_room.
    with web_manager.active_room_lock:
        if web_manager.worker_room is not room:
            return False
        ask_pending = bool(getattr(room, "human_ask_pending", False))
        if ask_pending:
            room.human_ask_cancelled = True
            room.human_ask_result = ""
            room.human_ask_sync_event.set()
        if not getattr(core, "status_busy", False) and not ask_pending:
            if not getattr(room, "human_ask_cancelled", False):
                return False
        with core.interrupt_lock:
            core.interrupt_requested = True
        return True


def _keep_pending_message(
    room, connection, carrier, text, attachments, client_message_id
) -> bool:
    """Keep a message that arrives during a turn; False if it can start one."""
    principal_id = connection.identity.principal_id

    def run() -> None:
        project_path = room.base_dir
        call_with_trusted_ingress(
            carrier,
            run_agent_worker,
            room,
            text,
            attachments,
            project_path=project_path,
            # Checks the sign-in and the access to the room again.
            turn_context=connection.make_turn(
                project_path=project_path,
                session_id=str(
                    getattr(room, "session_id", "")
                    or getattr(core, "session_id", "")
                    or ""
                ),
            ),
            identity_context=connection.identity,
            client_message_id=client_message_id,
            steerable=True,
            wait_for_room=True,
        )

    starter = room.turn_principal_id
    return room.pending_messages.add(
        PendingMessage(
            client_message_id or uuid4().hex,
            str(text or ""),
            list(attachments or []),
            principal_id,
            run,
        ),
        # Another person's words must not pass for those of the one who asked.
        may_join=starter is not None
        and (_is_local_trusted() or starter == principal_id),
    )


def _withdraw_pending_message(room, connection, websocket, payload) -> None:
    """Take a waiting message back for editing, or keep it for the next turn."""
    loop = asyncio.get_running_loop()

    def give_back(message: PendingMessage) -> None:
        event = {
            "type": "pending_message_returned",
            "text": message.text,
            "attachments": message.attachments,
        }
        asyncio.run_coroutine_threadsafe(websocket.send_json(event), loop)

    room.pending_messages.withdraw(
        str(payload.get("id") or ""),
        None if _is_local_trusted() else connection.identity.principal_id,
        give_back if payload.get("edit") else None,
    )


def _is_local_trusted() -> bool:
    return getattr(web_manager, "execution_profile", "remote") == "local_trusted"


def _human_ask_response_is_authorized(room, principal_id: str) -> bool:
    """Only the principal whose turn opened the prompt may answer in Remote Web."""
    if _is_local_trusted():
        return True
    lock = getattr(room, "_lifecycle_lock", None)
    if lock is None:
        expected = str(getattr(room, "_human_ask_expected_principal_id", "") or "")
    else:
        with lock:
            expected = str(getattr(room, "_human_ask_expected_principal_id", "") or "")
    return bool(expected and expected == str(principal_id or ""))


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    try:
        validate_websocket_origin(websocket)
    except (IdentityConfigurationError, IdentityResolutionError):
        await websocket.close(code=1008)
        return

    room_id = websocket.query_params.get("room")
    ws_lang = (websocket.query_params.get("lang") or "").lower().strip()
    if ws_lang not in ("ja", "en", "ar"):
        ws_lang = "en"
    if not room_id:
        # require explicit room for safety
        await websocket.close(code=1008)
        return
    try:
        connection = resolve_web_connection(websocket, room_id)
    except (IdentityConfigurationError, IdentityResolutionError):
        await websocket.close(code=1008)
        return
    trusted_trace_carrier = trusted_ingress_carrier_for_request(websocket)
    room, room_created = web_manager.get_or_create_room(room_id)
    if connection.session_id:
        room.session_id = connection.session_id
    room.private_session = connection.private_session
    room.project_id = connection.project_id
    try:
        room.lang = ws_lang
    except Exception:
        pass
    try:
        session_store = getattr(core, "session_store", None)
        if connection.private_session and session_store is not None:
            _restore_private_room_session(
                room,
                store=session_store,
                principal_id=connection.identity.principal_id,
            )
        await room.connect(websocket, connection)
    except (IdentityConfigurationError, IdentityResolutionError):
        if room_created:
            await asyncio.to_thread(web_manager.discard_if_idle, room_id, room)
        await websocket.close(code=1008)
        return
    except Exception:
        room.disconnect(websocket)
        if room_created:
            await asyncio.to_thread(web_manager.discard_if_idle, room_id, room)
        raise
    room.loop = asyncio.get_event_loop()
    # Ask AGENTS.md / init history immediately (no user message required).
    bootstrap_project_path = room.base_dir
    bootstrap_turn_context = connection.make_turn(
        project_path=bootstrap_project_path,
        session_id=str(
            getattr(room, "session_id", "") or getattr(core, "session_id", "") or ""
        ),
    )
    _bootstrap_room_on_connect(
        room,
        turn_context=bootstrap_turn_context,
        identity_context=connection.identity,
    )
    if connection.private_session:
        # Not gated on room_created: the private-room API endpoint creates
        # the room via get_room() before the first WebSocket connect, so a
        # room_created gate would never start local messaging for those
        # rooms. start_web_local_messaging is idempotent and serialized
        # per room (an existing adapter just gets its connection handle
        # refreshed).
        from ..runtime.local_messaging import local_messaging_enabled

        if local_messaging_enabled():
            try:
                from .local_messaging import start_web_local_messaging

                await asyncio.to_thread(start_web_local_messaging, room, connection)
            except Exception as exc:
                _web_server_log(
                    "[local-messaging] Web endpoint startup failed: "
                    f"{type(exc).__name__}: {exc}"
                )

    try:
        while True:
            data = await websocket.receive_text()
            payload = json.loads(data)
            try:
                connection.validate_authentication_configuration()
                connection.validate_room_access()
            except (IdentityConfigurationError, IdentityResolutionError):
                await websocket.close(code=1008)
                return

            if payload.get("type") == "user_input":
                if getattr(room, "_bootstrap_started", False):
                    # Localize with the UI language the frontend passed on
                    # connect (the `lang` query parameter), through the
                    # server display catalog — same pattern as /api/commands
                    # in routes_api.py. room.lang is clamped to ja/en/ar for
                    # the worker, so read the raw parameter here.
                    locale_token = set_contextvar_locale(
                        websocket.query_params.get("lang")
                    )
                    try:
                        startup_message = _(
                            "Startup initialization is still in progress. Please wait before sending a message."
                        )
                    finally:
                        reset_contextvar_locale(locale_token)
                    room.add_message(
                        {
                            "role": "assistant",
                            "content": startup_message,
                        }
                    )
                    continue
                user_text = payload.get("text")
                # Text typed in the chat box is always a user message.
                # Mode commands must arrive through the separate command channel.
                forward_to_mesh(str(user_text or ""))
                if is_chat_mode() == "on":
                    continue
                worker_dir = room.base_dir
                client_message_id = payload.get("client_message_id")
                if (
                    not isinstance(client_message_id, str)
                    or len(client_message_id) > 64
                ):
                    client_message_id = ""
                attachments = own_uploads(payload.get("attachments"), room)
                if _keep_pending_message(
                    room,
                    connection,
                    trusted_trace_carrier,
                    user_text,
                    attachments,
                    client_message_id,
                ):
                    continue
                threading.Thread(
                    target=call_with_trusted_ingress,
                    args=(
                        trusted_trace_carrier,
                        run_agent_worker,
                        room,
                        user_text,
                        attachments,
                    ),
                    kwargs={
                        "project_path": worker_dir,
                        "turn_context": connection.make_turn(
                            project_path=worker_dir,
                            session_id=str(
                                getattr(room, "session_id", "")
                                or getattr(core, "session_id", "")
                                or ""
                            ),
                        ),
                        "identity_context": connection.identity,
                        "client_message_id": client_message_id,
                        "steerable": True,
                    },
                    daemon=True,
                ).start()

            elif payload.get("type") == "command":
                cmd_text = str(payload.get("text") or "").strip()
                command_name = (
                    cmd_text.lstrip(":").strip().split(maxsplit=1)[0].lower()
                    if cmd_text.lstrip(":").strip()
                    else ""
                )
                if (
                    room.private_session or connection.identity.authn_kind != "local"
                ) and command_name in {
                    "load",
                    "cont",
                    "logs",
                    "sessions",
                }:
                    room.add_message(
                        {
                            "role": "assistant",
                            "content": "Session history commands are disabled for authenticated Web rooms.",
                        }
                    )
                    continue
                from .command_policy import web_command_denial

                denial = web_command_denial(
                    cmd_text,
                    execution_profile=getattr(
                        web_manager, "execution_profile", "remote"
                    ),
                    sandbox_enabled=bool(
                        getattr(web_manager, "sandbox_enabled", False)
                    ),
                )
                if denial:
                    room.add_message(
                        {"role": "assistant", "content": f"[DENIED] {denial}"}
                    )
                    continue
                if _handle_mode_command(cmd_text):
                    continue
                # Route all other :commands through handle_command()
                try:
                    _cmd_line = cmd_text if cmd_text.startswith(":") else f":{cmd_text}"
                    # :cd -> room.set_base_dir() (room-scoped, no os.chdir())
                    if _cmd_line.lstrip(":").strip().startswith("cd"):
                        _cd_arg = _cmd_line.lstrip(":").strip()[3:].strip()
                        try:
                            with guard_room_session_command(room, "load"):
                                room.set_base_dir(_cd_arg or ".")
                            room.persist_cwd_marker(
                                getattr(core, "session_store", None)
                            )
                        except Exception as _cd_e:
                            room.add_message(
                                {
                                    "role": "assistant",
                                    "content": _("[Error] :cd failed: %(err)s")
                                    % {"err": _cd_e},
                                }
                            )
                        continue
                    _wc_client, _wc_depname = None, ""
                    if command_name != "otel":
                        try:
                            _wc_pname, _wc_client, _wc_depname = providers.make_client(
                                core
                            )
                        except Exception:
                            pass
                    import io as _io
                    import sys as _sys

                    _capture = _io.StringIO()
                    _old_stdout = _sys.stdout
                    try:
                        _sys.stdout = _capture
                        with guard_room_session_command(
                            room,
                            command_name,
                            serialize_all=web_manager.room_worker_pool is not None,
                        ):
                            with (
                                bind_session_selection_context(room),
                                bind_usage_report(room.usage_report()),
                            ):
                                with bind_room_auto_pilot(
                                    room,
                                    enabled=web_manager.room_worker_pool is not None,
                                ):
                                    with _bound_auto_unload_state(room):
                                        _result = tools_util.handle_command(
                                            _cmd_line,
                                            room.history,
                                            _wc_client,
                                            _wc_depname,
                                            core=core,
                                        )
                    finally:
                        _sys.stdout = _old_stdout
                    # :load replaces the server-side history. Refresh the
                    # browser instead of appending a second copy to it.
                    if _cmd_line.lstrip().lower().startswith(":load"):
                        locale_token = set_contextvar_locale(
                            websocket.query_params.get("lang")
                        )
                        try:
                            loaded_display = [
                                _rebuild_history_display_message(
                                    _message, room.base_dir
                                )
                                for _message in room.history
                                if isinstance(_message, dict)
                            ]
                        finally:
                            reset_contextvar_locale(locale_token)
                        room.messages = loaded_display
                        await room.broadcast(
                            {
                                "type": "init",
                                "messages": loaded_display,
                                "input_history": (
                                    []
                                    if room.private_session
                                    else _load_input_history()
                                ),
                                "status": room.status,
                                "room_id": room.room_id,
                            }
                        )
                    _output = _capture.getvalue().strip()
                    if (
                        isinstance(_result, tools_util.CommandResult)
                        and _result.run_llm
                    ):
                        worker_dir = room.base_dir
                        threading.Thread(
                            target=call_with_trusted_ingress,
                            args=(
                                trusted_trace_carrier,
                                run_agent_worker,
                                room,
                                _result.prompt,
                                None,
                            ),
                            kwargs={
                                "project_path": worker_dir,
                                "turn_context": connection.make_turn(
                                    project_path=worker_dir,
                                    session_id=str(
                                        getattr(room, "session_id", "")
                                        or getattr(core, "session_id", "")
                                        or ""
                                    ),
                                ),
                                "identity_context": connection.identity,
                                "steerable": True,
                            },
                            daemon=True,
                        ).start()
                    elif _output:
                        room.add_message(
                            {
                                "role": "assistant",
                                "content": _output,
                            }
                        )
                except Exception as _e:
                    room.add_message(
                        {
                            "role": "assistant",
                            "content": _("[Command Error] %(err)s") % {"err": _e},
                        }
                    )

            elif payload.get("type") == "set_modes":
                r = payload.get("reasoning")
                v = payload.get("verbosity")
                try:
                    if r is not None:
                        tools_util.apply_reasoning_arg(str(r))
                except Exception:
                    pass
                try:
                    if v is not None:
                        tools_util.apply_verbosity_arg(str(v))
                except Exception:
                    pass
                _broadcast_modes_all()

            elif payload.get("type") == "pending_withdraw":
                _withdraw_pending_message(room, connection, websocket, payload)

            elif payload.get("type") == "interrupt":
                from uagent import core as _core

                try:
                    _web_server_log(
                        f"[web-interrupt] room={str(room.room_id)[:8]} "
                        f"core_busy={bool(getattr(_core, 'status_busy', False))} "
                        f"ask_pending={bool(getattr(room, 'human_ask_pending', False))} "
                        f"label={getattr(_core, 'status_label', '')}"
                    )
                except Exception:
                    pass

                if not _request_room_interrupt(room):
                    continue
                try:
                    if room.loop:
                        asyncio.run_coroutine_threadsafe(
                            room.broadcast(
                                {
                                    "type": "log",
                                    "content": "[INTERRUPT] Stop requested by user.",
                                }
                            ),
                            room.loop,
                        )
                except Exception:
                    pass

            elif payload.get("type") == "human_ask_response":
                if not getattr(room, "human_ask_pending", False):
                    try:
                        _web_server_log(
                            f"[web-ask] drop late response room={str(room.room_id)[:8]}"
                        )
                    except Exception:
                        pass
                    continue
                if not _human_ask_response_is_authorized(
                    room, connection.identity.principal_id
                ):
                    try:
                        _web_server_log(
                            f"[web-ask] reject non-initiator room={str(room.room_id)[:8]}"
                        )
                    except Exception:
                        pass
                    continue
                pool = web_manager.room_worker_pool
                if pool is not None and not getattr(room, "human_ask_job_id", ""):
                    pool.answer(room, payload.get("text", ""))
                    with room._lifecycle_lock:
                        room._human_ask_expected_principal_id = ""
                room.human_ask_pending = False
                room.human_ask_cancelled = False
                room.human_ask_result = payload.get("text", "")
                try:
                    _web_server_log(
                        f"[web-ask] response room={str(room.room_id)[:8]} "
                        f"len={len(str(room.human_ask_result or ''))}"
                    )
                except Exception:
                    pass
                room.human_ask_sync_event.set()

                try:
                    is_pw = bool(payload.get("is_password", False))
                    display = "[SECRET]" if is_pw else room.human_ask_result
                    if room.loop:
                        asyncio.run_coroutine_threadsafe(
                            room.broadcast(
                                {"type": "log", "content": f"[REPLY] > {display}"}
                            ),
                            room.loop,
                        )
                except Exception:
                    pass

    except WebSocketDisconnect:
        pass
    finally:
        room.disconnect(websocket)
        if connection.private_session:
            try:
                connection.validate_room_access(touch_activity=True)
            except (IdentityConfigurationError, IdentityResolutionError):
                pass
