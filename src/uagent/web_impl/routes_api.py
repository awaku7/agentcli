"""Web API routes (split from web.py)."""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from uuid import uuid4

from fastapi import Request
from fastapi.responses import JSONResponse
from ..i18n import _
from .. import core
from ..providers import util_providers as providers
from .. import util_tools as tools_util
from ..tools import long_memory as _long_memory_mod
from .. import profile_manager as _profile_mod
from ..runtime.identity_context import (
    IdentityConfigurationError,
    IdentityResolutionError,
    create_identity_resolver,
)
from ..runtime.memory_access import (
    MemoryAccessContext,
    MemoryAccessError,
    ScopedMemoryStore,
)
from ..runtime.message_text import content_text
from ..runtime.session_store_keywords import session_title
from ..runtime.memory_store import MemoryStoreConflictError, open_memory_store
from ..runtime.session_store import SessionStoreError, project_id_from_path
from ..runtime.project_access import ProjectAccessPolicy, ProjectMemoryService
from ..runtime.project_context import PROJECT_CONTEXT_COOKIE, ProjectContextStore
from ..runtime.usage_report import bind_usage_report
from ..runtime.room_access import RoomAccessPolicy, RoomMemoryService
from ..auth.oidc_sessions import get_oidc_session_store
from ..env_utils import env_get
from ..util_cmd_session import RoomSessionBusyError, guard_room_session_command
from .agent_worker import run_agent_worker
from .process_workers import bind_room_auto_pilot
from .app import app
from .rooms import (
    _handle_mode_command,
    _rebuild_history_display_message,
    web_manager,
)


def _request_identity(request: Request):
    identity = create_identity_resolver().resolve(request)
    if not identity.authenticated:
        raise IdentityResolutionError("authenticated identity is required")
    return identity


def _browser_guest_project_id(identity) -> str:
    """Return the private synthetic Project assigned to one browser cookie."""
    if getattr(identity, "authn_kind", "") != "browser":
        return ""
    principal = str(getattr(identity, "principal_id", "") or "")
    prefix, separator, digest = principal.partition(":")
    if prefix != "browser" or not separator or len(digest) != 64:
        return ""
    if any(char not in "0123456789abcdef" for char in digest.lower()):
        return ""
    return f"browser-{digest.lower()}"


def _workspace_default_project(identity) -> str:
    """Resolve a default Project from the trusted Host, never browser input."""
    browser_project = _browser_guest_project_id(identity)
    if browser_project:
        return browser_project
    if identity.authn_kind in {"local", "oidc"}:
        return ""
    from ..runtime.memory_scope import resolve_server_workspace_project

    return resolve_server_workspace_project()


def _project_context_project(identity, request: Request, store=None) -> str:
    if getattr(identity, "authn_kind", "") == "browser":
        return ""
    token = str(request.cookies.get(PROJECT_CONTEXT_COOKIE) or "").strip()
    if not token or identity.authn_kind in {"local", "oidc"}:
        return ""
    owned_store = store is None
    active_store = store or _memory_store()
    try:
        return ProjectContextStore(active_store).resolve(token, identity) or ""
    finally:
        if owned_store:
            active_store.close()


def _project_id(value: str, request: Request | None = None) -> str:
    project = str(value or "").strip()
    if request is not None:
        identity = _request_identity(request)
        browser_project = _browser_guest_project_id(identity)
        if browser_project:
            if project and project != browser_project:
                raise MemoryAccessError("project is not bound to this browser session")
            return browser_project
    bound = str(env_get("UAGENT_MEMORY_PROJECT", "") or "").strip()
    if not bound and request is not None:
        token = str(request.cookies.get("uag_oidc_session") or "").strip()
        bound = get_oidc_session_store().project_id(token) or ""
        if not bound:
            identity = _request_identity(request)
            bound = _project_context_project(identity, request)
            if not bound:
                bound = _workspace_default_project(identity)
    if not bound:
        raise MemoryAccessError("server project binding is required")
    if not project:
        project = bound
    if project != bound:
        raise MemoryAccessError("project is not bound to this server context")
    return bound


def _memory_store():
    if not _long_memory_mod.is_sqlite_backend():
        raise RuntimeError("Memory V3 Web API requires SQLite memory")
    return open_memory_store(_long_memory_mod._sqlite_path())


def _cleanup_expired_private_rooms(*, now: float | None = None) -> list[str]:
    """Expire idle private rooms without interrupting connected or running work."""
    current = time.time() if now is None else now
    ttl = web_manager.idle_ttl_seconds()
    cutoff = current - ttl
    active_room_ids = web_manager.active_room_ids()
    store = _memory_store()
    removed: list[str] = []
    try:
        policy = RoomAccessPolicy(store)
        for active_room_id in active_room_ids:
            policy.touch_private_room(active_room_id, now=current)
        expired = policy.list_expired_private_rooms(cutoff=cutoff)
        session_store = getattr(core, "session_store", None)

        def delete_session(session_id: str) -> None:
            if session_store is None:
                return
            try:
                session_store.get_session(session_id)
            except SessionStoreError as exc:
                if str(exc).startswith("unknown session:"):
                    return
                raise
            session_store.delete_session(session_id)

        for record in expired:
            room_id = record["room_id"]
            if room_id in active_room_ids:
                continue
            try:
                if policy.delete_private_room_if_expired(
                    room_id,
                    session_id=record["session_id"],
                    cutoff=cutoff,
                    before_delete=delete_session,
                ):
                    removed.append(room_id)
                    web_manager.discard_expired_private_room_if_idle(room_id)
            except Exception:
                # A failed session deletion must leave the owner binding intact
                # so the next maintenance pass can safely retry.
                continue
        return removed
    finally:
        store.close()


async def _private_room_cleanup_loop() -> None:
    while True:
        try:
            if _long_memory_mod.is_sqlite_backend():
                await asyncio.to_thread(_cleanup_expired_private_rooms)
            else:
                await asyncio.to_thread(web_manager.evict_idle_rooms)
            await asyncio.to_thread(web_manager.release_idle_public_room_sandbox_scopes)
        except Exception:
            print("[WARN] Private Web room cleanup failed; it will be retried.")
        ttl = web_manager.idle_ttl_seconds()
        await asyncio.sleep(min(max(ttl // 4, 30), 300))


def _memory_error(exc: Exception) -> JSONResponse:
    if isinstance(exc, (IdentityConfigurationError, IdentityResolutionError)):
        status = 401
    elif isinstance(exc, MemoryAccessError):
        status = 403
    elif isinstance(exc, MemoryStoreConflictError):
        status = 409
    elif isinstance(exc, ValueError):
        status = 400
    else:
        status = 500
    return JSONResponse(status_code=status, content={"error": str(exc)})


def _legacy_local_only(request: Request) -> JSONResponse | None:
    try:
        identity = _request_identity(request)
    except Exception as exc:
        return _memory_error(exc)
    if identity.authn_kind != "local":
        return JSONResponse(
            status_code=403,
            content={"error": "legacy memory API is available only in local mode"},
        )
    return None


@app.get("/api/artifacts/cleanup/report")
async def artifact_cleanup_report():
    """Return a dry-run Artifact cleanup report for the active web session."""
    report_fn = getattr(core, "artifact_cleanup_report", None)
    if not callable(report_fn):
        return JSONResponse(
            status_code=409,
            content={"error": "Session store is not enabled."},
        )
    try:
        return report_fn()
    except Exception as exc:
        return JSONResponse(status_code=500, content={"error": str(exc)})


@app.post("/api/artifacts/cleanup")
async def artifact_cleanup(req: Request):
    """Return or execute guarded Artifact cleanup for the active web session."""
    body = await req.json()
    execute = bool(body.get("execute", False))
    if execute and body.get("confirm") != "DELETE":
        return JSONResponse(
            status_code=400,
            content={"error": "Set confirm to DELETE to execute cleanup."},
        )
    cleanup_fn = getattr(core, "artifact_cleanup", None)
    report_fn = getattr(core, "artifact_cleanup_report", None)
    fn = cleanup_fn if execute else report_fn
    if not callable(fn):
        return JSONResponse(
            status_code=409,
            content={"error": "Session store is not enabled."},
        )
    try:
        return fn(execute=True) if execute else fn()
    except Exception as exc:
        return JSONResponse(status_code=500, content={"error": str(exc)})


@app.get("/api/sandbox-status")
async def get_sandbox_status(request: Request):
    """Report Web server Sandbox initialization independently of rooms."""
    try:
        _request_identity(request)
    except Exception as exc:
        return _memory_error(exc)

    enabled = bool(getattr(web_manager, "sandbox_enabled", False))
    manager = getattr(web_manager, "sandbox_session_manager", None)
    state = "OFF" if not enabled else ("ON" if manager is not None else "UNKNOWN")
    return JSONResponse(
        content={"ok": True, "state": state},
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/tools-enabled")
async def get_tools_enabled():
    """Return whether tool sending to LLM is currently enabled."""
    return {"enabled": bool(getattr(core, "tools_enabled", True))}


def _refresh_room_skill_catalogs() -> None:
    """Drop or restore each room's skill catalog after a tool toggle.

    The catalog is only useful while tools are sent. A room whose catalog
    changed also drops its Responses continuation, so the next turn sends
    the changed system messages.
    """
    if getattr(web_manager, "sandbox_enabled", False):
        # Sandboxed rooms never carry a catalog (host skill roots).
        return
    try:
        from ..runtime.skills_catalog import refresh_catalog_in_messages

        with web_manager.rooms_lock:
            rooms = list(web_manager.rooms.values())
    except Exception:
        return
    for room in rooms:
        history = getattr(room, "history", None)
        if not isinstance(history, list):
            continue
        try:
            if not refresh_catalog_in_messages(
                history, getattr(room, "base_dir", None)
            ):
                continue
            state = getattr(room, "responses_state", None)
            if isinstance(state, dict):
                state.pop("previous_response_id", None)
                state.pop("active_response_id", None)
        except Exception:
            continue


@app.post("/api/tools-enabled")
async def set_tools_enabled(req: Request):
    """Toggle tool sending to LLM on/off. Only allowed when idle."""
    if bool(getattr(core, "status_busy", False)) or (
        web_manager.room_worker_pool is not None and web_manager.room_worker_pool.busy
    ):
        return JSONResponse(
            status_code=409,
            content={
                "error": "Cannot change tools-enabled while busy. Wait for the current task to complete."
            },
        )
    body = await req.json()
    enabled = bool(body.get("enabled", True))
    core.tools_enabled = enabled
    _refresh_room_skill_catalogs()
    state = "ON" if enabled else "OFF"
    return {
        "ok": True,
        "enabled": enabled,
        "message": f"Tool sending to LLM is now {state}",
    }


@app.get("/api/settings/catalog")
async def get_settings_catalog():
    """Return the UAGENT_* settings catalog for the settings tab.

    Metadata is derived from the code (see settings_catalog); secret
    values are never included, only whether a secret is set.
    """
    from .settings_catalog import build_catalog

    return {"ok": True, "settings": build_catalog()}


@app.post("/api/settings/catalog")
async def set_setting(req: Request):
    """Validate and store one UAGENT_* setting in .env.sec.

    The value is applied to the process environment and persisted via
    the same save path as the CLI ``:env set`` / ``:env save``
    commands; settings are consumed at startup, so the change takes
    effect on the next start. A ``null`` value unsets the setting.
    """
    from .settings_catalog import SettingValidationError, apply_setting

    try:
        body = await req.json()
    except Exception:
        return JSONResponse(status_code=400, content={"error": "Invalid JSON body."})
    if not isinstance(body, dict) or not isinstance(body.get("name"), str):
        return JSONResponse(
            status_code=400, content={"error": "A setting name is required."}
        )
    try:
        entry = apply_setting(body["name"], body.get("value"))
    except SettingValidationError as exc:
        return JSONResponse(status_code=400, content={"error": str(exc)})
    except Exception as exc:
        return JSONResponse(
            status_code=500,
            content={"error": f"Failed to save setting: {exc}"},
        )
    return {"ok": True, "setting": entry}


def _private_room_project(store, identity, room_id: str) -> str:
    room_id = str(room_id or "").strip()
    room_policy = RoomAccessPolicy(store)
    if not room_id or not room_policy.is_private_room_for(
        identity.principal_id, room_id
    ):
        raise MemoryAccessError("private room access is not permitted")
    project_policy = ProjectAccessPolicy(store)
    project_id = project_policy.room_project(room_id)
    if not project_id:
        raise MemoryAccessError("private room has no project binding")
    project_policy.require_access(identity.principal_id, project_id, "viewer")
    room_policy.touch_private_room(room_id)
    return project_id


def _private_room_session_id(room_id: str) -> str:
    store = _memory_store()
    try:
        return RoomAccessPolicy(store).private_room_session_id(room_id)
    finally:
        store.close()


def _personal_store(
    identity,
    project_id: str,
    *,
    request: Request | None = None,
    role: str = "viewer",
    room_id: str = "",
):
    store = _memory_store()
    try:
        project_policy = ProjectAccessPolicy(store)
        project_policy.sync_directory_policy(identity)
        supplied_project = str(project_id or "").strip()
        private_project = (
            _private_room_project(store, identity, room_id) if room_id else ""
        )
        if private_project and supplied_project and supplied_project != private_project:
            raise MemoryAccessError("project does not match the private room binding")

        configured_project = str(env_get("UAGENT_MEMORY_PROJECT", "") or "").strip()
        token = (
            str(request.cookies.get("uag_oidc_session") or "").strip()
            if request
            else ""
        )
        session_project = get_oidc_session_store().project_id(token) if token else ""
        has_server_binding = bool(configured_project or session_project)
        if has_server_binding:
            bound_project = _project_id(supplied_project or private_project, request)
        elif private_project:
            bound_project = private_project
        else:
            bound_project = _project_id(supplied_project, request)
        if private_project and bound_project != private_project:
            raise MemoryAccessError("project does not match the private room binding")

        project_policy.require_access(identity.principal_id, bound_project, role)
        scoped = ScopedMemoryStore(
            store,
            MemoryAccessContext(
                principal_id=identity.principal_id,
                project_id=bound_project,
                authenticated=True,
                private_session=True,
            ),
        )
        return store, scoped
    except Exception:
        store.close()
        raise


_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_PROXY_HEADERS = (
    "forwarded",
    "via",
    "x-forwarded-for",
    "x-forwarded-host",
    "x-forwarded-proto",
    "x-real-ip",
)


def _may_open_host_sessions(request: Request, identity) -> bool:
    """Whether this Web may show the sessions of the CLI and the GUI.

    Follows ``:load``: only a trusted local Web with the sandbox off. Such a
    Web runs tools as the host user for every browser, so the default
    per-browser guest identity keeps browsers apart but guards nothing here.
    A guest must also be on this machine as far as the server can tell: no
    other origin is allowed to use this Web, no proxy announces itself, and the
    page was opened through a loopback address.
    """
    from urllib.parse import urlsplit

    from ..runtime.web_origin_policy import configured_websocket_origins
    from .command_policy import web_command_denial

    if web_command_denial(
        ":load",
        execution_profile=getattr(web_manager, "execution_profile", "remote"),
        sandbox_enabled=bool(getattr(web_manager, "sandbox_enabled", False)),
    ):
        return False
    if identity.authn_kind == "local":
        return True
    if identity.authn_kind != "browser" or any(
        name in request.headers for name in _PROXY_HEADERS
    ):
        return False
    try:
        hosts = {urlsplit(origin).hostname for origin in configured_websocket_origins()}
    except IdentityConfigurationError:
        return False
    return hosts | {request.url.hostname} <= _LOOPBACK_HOSTS


def _is_host_session(row: dict) -> bool:
    """A session of the CLI or the GUI, owned by no Web identity."""
    return row.get("entry_point") in {"cli", "gui"} and not (
        row.get("principal_id") or row.get("room_id")
    )


def _stored_session_to_open(
    store, session_id, identity, request: Request
) -> tuple[dict, list[dict]]:
    """Return a stored session that the local user may continue in a Room."""
    from .routes_portability import require_session_owner

    if not _may_open_host_sessions(request, identity):
        raise MemoryAccessError("stored sessions can be opened only in local Web")
    if not isinstance(session_id, str) or store is None:
        raise ValueError("invalid stored session")
    try:
        row = store.get_session(session_id)
    except SessionStoreError:
        raise MemoryAccessError("session access denied") from None
    if not _is_host_session(row):
        row = require_session_owner(store, session_id, identity)
    if row.get("room_id"):
        raise ValueError("session already belongs to a room")
    messages = store.list_messages(session_id)
    if not messages:
        raise ValueError("session has no messages")
    return row, messages


@app.post("/api/me/private-room")
async def create_my_private_room(request: Request):
    """Issue an opaque, owner-only room for private Web Memory/Profile turns."""
    session = None
    room = None
    project_context_token = ""
    project_context_max_age = 0
    session_store = getattr(core, "session_store", None)
    try:
        identity = _request_identity(request)
        raw_body = await request.body()
        body = json.loads(raw_body) if raw_body else {}
        if not isinstance(body, dict):
            raise ValueError("request body must be an object")
        portable_payload = None
        portable_id = body.get("portable_session_id")
        if portable_id is not None:
            from .routes_portability import require_session_owner
            from ..runtime.session_portability import snapshot

            if not isinstance(portable_id, str) or session_store is None:
                raise ValueError("invalid portable session")
            require_session_owner(session_store, portable_id, identity)
            if session_store.get_portable_metadata(portable_id) is None:
                raise ValueError("session was not imported from a portable package")
            portable_payload = snapshot(session_store, portable_id)
        source_row = None
        source_messages: list[dict] = []
        if body.get("source_session_id") is not None:
            if portable_payload is not None:
                raise ValueError("only one session can be opened")
            source_row, source_messages = _stored_session_to_open(
                session_store, body["source_session_id"], identity, request
            )
        requested_project = str(body.get("project_id", "") or "").strip()
        browser_project = _browser_guest_project_id(identity)
        configured_project = str(env_get("UAGENT_MEMORY_PROJECT", "") or "").strip()
        oidc_token = str(request.cookies.get("uag_oidc_session") or "").strip()
        oidc_project = (
            get_oidc_session_store().project_id(oidc_token) if oidc_token else ""
        )
        project_context = _project_context_project(identity, request)
        if browser_project:
            if requested_project and requested_project != browser_project:
                raise MemoryAccessError("project is not bound to this browser session")
            bound_project = browser_project
        else:
            bound_project = configured_project or oidc_project or project_context or ""
            if not bound_project and not requested_project:
                bound_project = _workspace_default_project(identity)

        room_id = uuid4().hex
        from ..runtime.runtime_workdir import get_captured_startup_workdir
        from ..runtime.runtime_workdir import get_startup_workdir

        captured_workdir = get_captured_startup_workdir()
        if identity.authn_kind != "local" and captured_workdir:
            room_base_dir = captured_workdir
        else:
            startup_workdir = str(
                env_get("UAGENT_WORKDIR", "") or get_startup_workdir()
            )
            room_base_dir = (
                os.path.abspath(startup_workdir)
                if startup_workdir and os.path.isdir(startup_workdir)
                else os.getcwd()
            )
        source_path = str((source_row or {}).get("project_path") or "")
        if source_path and os.path.isdir(source_path):
            room_base_dir = source_path
        if identity.authn_kind == "local":
            project_id = bound_project or project_id_from_path(room_base_dir)
        elif bound_project:
            if requested_project and requested_project != bound_project:
                raise MemoryAccessError("project is not bound to this server context")
            project_id = bound_project
        else:
            project_id = requested_project
            if not project_id:
                raise MemoryAccessError("server project binding is required")

        store = _memory_store()
        try:
            policy = ProjectAccessPolicy(store)
            if identity.authn_kind != "local":
                policy.sync_directory_policy(identity)
                policy.require_access(identity.principal_id, project_id, "viewer")
        finally:
            store.close()

        room = web_manager.get_room(room_id)
        room.base_dir = room_base_dir
        session_id = uuid4().hex
        if session_store is not None:
            if portable_payload is not None:
                session = session_store.import_portable_payload(
                    portable_payload, principal_id=identity.principal_id
                )
            else:
                session = session_store.create_session(
                    project=project_id or room.base_dir,
                    entry_point="web",
                    project_path=room.base_dir,
                )
            session_id = session.session_id
            if source_messages:
                # Continue in a copy. An idle private Room is deleted together
                # with its session, which must never be the user's CLI history.
                session_store.replace_messages(session_id, source_messages)
            session_store.bind_identity_context(
                session_id,
                principal_id=identity.principal_id,
                room_id=room_id,
            )

        store = _memory_store()
        try:
            if identity.authn_kind != "local":
                policy = ProjectAccessPolicy(store)
                policy.sync_directory_policy(identity)
                policy.require_access(identity.principal_id, project_id, "viewer")
                if (
                    identity.authn_kind not in {"oidc", "browser"}
                    and not configured_project
                    and not oidc_project
                ):
                    try:
                        (
                            project_context_token,
                            project_context_max_age,
                        ) = ProjectContextStore(store).bind(
                            str(request.cookies.get(PROJECT_CONTEXT_COOKIE) or ""),
                            identity,
                            project_id,
                        )
                    except RuntimeError as exc:
                        if str(exc) != "project context session capacity reached":
                            raise
            RoomAccessPolicy(store).create_private_room(
                identity.principal_id,
                room_id,
                project_id=project_id,
                session_id=session_id,
            )
        finally:
            store.close()

        room = web_manager.get_room(room_id)
        room.base_dir = room_base_dir
        room.session_id = session_id
        room.private_session = True
        room.project_id = project_id
        if portable_payload is not None:
            room.portable_history = list(portable_payload["conversation"])
            # The display list holds display copies, not the raw
            # conversation: its tool_calls carry unmasked arguments
            # that must not be broadcast (see _prepare_display_message).
            # The LLM-facing portable_history keeps the raw messages.
            room.messages.extend(
                _rebuild_history_display_message(message, room.base_dir)
                for message in room.portable_history
                if isinstance(message, dict)
            )
        payload = {
            "ok": True,
            "room_id": room_id,
            "project_id": project_id,
            "private": True,
            "session_id": session_id,
        }
        if project_context_token:
            response = JSONResponse(payload)
            secure_cookie = str(env_get("UAGENT_OIDC_COOKIE_SECURE", "1") or "")
            response.set_cookie(
                PROJECT_CONTEXT_COOKIE,
                project_context_token,
                max_age=project_context_max_age,
                httponly=True,
                secure=secure_cookie.strip().lower() not in {"0", "false", "no", "off"},
                samesite="lax",
                path="/",
            )
            return response
        return payload
    except Exception as exc:
        if session is not None and session_store is not None:
            try:
                session_store.delete_session(session.session_id)
            except Exception:
                pass
        return _memory_error(exc)


@app.get("/api/me/memories")
async def get_my_memories(request: Request, project_id: str = "", room_id: str = ""):
    try:
        store, scoped = _personal_store(
            _request_identity(request), project_id, request=request, room_id=room_id
        )
        try:
            memories = [
                record
                for record in scoped.records()
                if not record.get("shared_reference")
            ]
            return {"ok": True, "memories": memories}
        finally:
            store.close()
    except Exception as exc:
        return _memory_error(exc)


@app.post("/api/me/memories")
async def add_my_memory(request: Request):
    try:
        identity = _request_identity(request)
        body = await request.json()
        store, scoped = _personal_store(
            identity,
            body.get("project_id", ""),
            request=request,
            role="editor",
            room_id=str(body.get("room_id", "") or ""),
        )
        try:
            return {"ok": True, "memory": scoped.append(str(body.get("note", "")))}
        finally:
            store.close()
    except Exception as exc:
        return _memory_error(exc)


@app.put("/api/me/memories/{memory_id}")
async def update_my_memory(memory_id: str, request: Request):
    try:
        identity = _request_identity(request)
        body = await request.json()
        store, scoped = _personal_store(
            identity,
            body.get("project_id", ""),
            request=request,
            role="editor",
            room_id=str(body.get("room_id", "") or ""),
        )
        try:
            memory = scoped.update(
                memory_id,
                str(body.get("note", "")),
                expected_revision=int(body.get("expected_revision", 0)),
            )
            return {"ok": True, "memory": memory}
        finally:
            store.close()
    except Exception as exc:
        return _memory_error(exc)


@app.delete("/api/me/memories/{memory_id}")
async def delete_my_memory(memory_id: str, request: Request):
    try:
        identity = _request_identity(request)
        body = await request.json()
        store, scoped = _personal_store(
            identity,
            body.get("project_id", ""),
            request=request,
            role="editor",
            room_id=str(body.get("room_id", "") or ""),
        )
        try:
            scoped.forget(
                memory_id, expected_revision=int(body.get("expected_revision", 0))
            )
            return {"ok": True}
        finally:
            store.close()
    except Exception as exc:
        return _memory_error(exc)


@app.get("/api/me/memories/{memory_id}/grants")
async def list_memory_grants(
    memory_id: str, request: Request, project_id: str = "", room_id: str = ""
):
    try:
        store, scoped = _personal_store(
            _request_identity(request), project_id, request=request, room_id=room_id
        )
        try:
            return {"ok": True, "grants": scoped.list_grants(memory_id)}
        finally:
            store.close()
    except Exception as exc:
        return _memory_error(exc)


@app.post("/api/me/memories/{memory_id}/grants")
async def share_memory(memory_id: str, request: Request):
    try:
        identity = _request_identity(request)
        body = await request.json()
        store, scoped = _personal_store(
            identity,
            body.get("project_id", ""),
            request=request,
            role="editor",
            room_id=str(body.get("room_id", "") or ""),
        )
        try:
            grant_id = scoped.share(
                memory_id,
                str(body.get("grantee_principal_id", "")),
                expected_revision=int(body.get("expected_revision", 0)),
            )
            return {"ok": True, "grant_id": grant_id}
        finally:
            store.close()
    except Exception as exc:
        return _memory_error(exc)


@app.delete("/api/me/memories/{memory_id}/grants/{grant_id}")
async def revoke_memory_grant(memory_id: str, grant_id: str, request: Request):
    try:
        identity = _request_identity(request)
        body = await request.json()
        store, scoped = _personal_store(
            identity,
            body.get("project_id", ""),
            request=request,
            role="editor",
            room_id=str(body.get("room_id", "") or ""),
        )
        try:
            scoped.revoke(memory_id, grant_id)
            return {"ok": True}
        finally:
            store.close()
    except Exception as exc:
        return _memory_error(exc)


@app.get("/api/me/shared-memories")
async def get_shared_memories(
    request: Request, project_id: str = "", room_id: str = ""
):
    try:
        store, scoped = _personal_store(
            _request_identity(request), project_id, request=request, room_id=room_id
        )
        try:
            memories = [
                record for record in scoped.records() if record.get("shared_reference")
            ]
            return {"ok": True, "memories": memories}
        finally:
            store.close()
    except Exception as exc:
        return _memory_error(exc)


@app.get("/api/me/shared-memories/{memory_id}")
async def get_shared_memory(
    memory_id: str, request: Request, project_id: str = "", room_id: str = ""
):
    try:
        store, scoped = _personal_store(
            _request_identity(request), project_id, request=request, room_id=room_id
        )
        try:
            memory = scoped.get(memory_id)
            if not memory or not memory.get("shared_reference"):
                return JSONResponse(
                    status_code=404, content={"error": "memory not found"}
                )
            return {"ok": True, "memory": memory}
        finally:
            store.close()
    except Exception as exc:
        return _memory_error(exc)


@app.get("/api/me/projects")
async def get_my_projects(request: Request):
    """List only projects available to the authenticated principal."""
    try:
        identity = _request_identity(request)
        browser_project = _browser_guest_project_id(identity)
        if browser_project:
            return {
                "ok": True,
                "projects": [browser_project],
                "bound_project": browser_project,
            }
        store = _memory_store()
        try:
            policy = ProjectAccessPolicy(store)
            policy.sync_directory_policy(identity)
            configured = str(env_get("UAGENT_MEMORY_PROJECT", "") or "").strip()
            token = str(request.cookies.get("uag_oidc_session") or "").strip()
            oidc_bound = get_oidc_session_store().project_id(token) or ""
            if configured:
                policy.require_access(identity.principal_id, configured, "viewer")
                return {
                    "ok": True,
                    "projects": [configured],
                    "bound_project": configured,
                }
            context_bound = _project_context_project(identity, request, store)
            bound = oidc_bound or context_bound
            revoked_context = False
            if (
                context_bound
                and not oidc_bound
                and not policy.can_access(
                    identity.principal_id, context_bound, "viewer"
                )
            ):
                ProjectContextStore(store).revoke(
                    str(request.cookies.get(PROJECT_CONTEXT_COOKIE) or "")
                )
                bound = ""
                revoked_context = True
            if not bound:
                candidate = _workspace_default_project(identity)
                if candidate and policy.can_access(
                    identity.principal_id, candidate, "viewer"
                ):
                    # A listing must not allocate a browser session: clients
                    # without cookie persistence may request it repeatedly.
                    bound = candidate
            if bound:
                policy.require_access(identity.principal_id, bound, "viewer")
            if policy.is_global_admin(identity.principal_id):
                rows = store.db.execute(
                    "SELECT project_id FROM projects WHERE status='active' "
                    "ORDER BY project_id"
                ).fetchall()
            else:
                rows = store.db.execute(
                    "SELECT DISTINCT p.project_id FROM projects p "
                    "JOIN project_memberships m ON m.project_id=p.project_id "
                    "WHERE p.status='active' AND m.principal_id=? AND m.status='active' "
                    "ORDER BY p.project_id",
                    (identity.principal_id,),
                ).fetchall()
            payload = {
                "ok": True,
                "projects": [str(row["project_id"]) for row in rows],
                "bound_project": bound,
            }
            if revoked_context:
                response = JSONResponse(payload)
                response.delete_cookie(PROJECT_CONTEXT_COOKIE, path="/")
                return response
            return payload
        finally:
            store.close()
    except Exception as exc:
        return _memory_error(exc)


@app.post("/api/project-context")
async def select_project_context(request: Request):
    try:
        identity = _request_identity(request)
        body = await request.json()
        project_id = str(body.get("project_id", "") or "").strip()
        if not project_id:
            raise ValueError("project_id is required")
        store = _memory_store()
        try:
            project_policy = ProjectAccessPolicy(store)
            project_policy.sync_directory_policy(identity)
            project_policy.require_access(identity.principal_id, project_id, "viewer")
        finally:
            store.close()
        configured = str(env_get("UAGENT_MEMORY_PROJECT", "") or "").strip()
        if configured:
            if configured != project_id:
                raise MemoryAccessError("project is not bound to this server context")
            return {"ok": True, "project_id": project_id}
        token = str(request.cookies.get("uag_oidc_session") or "").strip()
        if token and get_oidc_session_store().bind_project(token, project_id):
            return {"ok": True, "project_id": project_id}
        if identity.authn_kind == "oidc":
            raise IdentityResolutionError(
                "authenticated project session is unavailable"
            )
        context_store = _memory_store()
        try:
            context_token, ttl = ProjectContextStore(context_store).bind(
                str(request.cookies.get(PROJECT_CONTEXT_COOKIE) or ""),
                identity,
                project_id,
            )
        finally:
            context_store.close()
        response = JSONResponse({"ok": True, "project_id": project_id})
        secure_cookie = str(env_get("UAGENT_OIDC_COOKIE_SECURE", "1") or "")
        response.set_cookie(
            PROJECT_CONTEXT_COOKIE,
            context_token,
            max_age=ttl,
            httponly=True,
            secure=secure_cookie.strip().lower() not in {"0", "false", "no", "off"},
            samesite="lax",
            path="/",
        )
        return response
    except Exception as exc:
        return _memory_error(exc)


@app.put("/api/projects/{project_id}/rooms/{room_id}")
async def bind_project_room(project_id: str, room_id: str, request: Request):
    try:
        identity = _request_identity(request)
        bound_project = _project_id(project_id, request)
        store = _memory_store()
        try:
            binding_changed = ProjectAccessPolicy(store).bind_room(
                identity.principal_id, bound_project, room_id
            )
        finally:
            store.close()
        if binding_changed:
            await asyncio.to_thread(web_manager.release_sandbox_scopes, room_id=room_id)
        return {"ok": True, "project_id": bound_project, "room_id": room_id}
    except Exception as exc:
        return _memory_error(exc)


@app.get("/api/projects/{project_id}/members")
async def get_project_members(project_id: str, request: Request):
    try:
        identity = _request_identity(request)
        bound_project = _project_id(project_id, request)
        store = _memory_store()
        try:
            members = ProjectAccessPolicy(store).list_members(
                identity.principal_id, bound_project
            )
            return {"ok": True, "members": members}
        finally:
            store.close()
    except Exception as exc:
        return _memory_error(exc)


@app.put("/api/projects/{project_id}/members/{principal_id}")
async def set_project_member(project_id: str, principal_id: str, request: Request):
    try:
        identity = _request_identity(request)
        bound_project = _project_id(project_id, request)
        body = await request.json()
        store = _memory_store()
        try:
            membership = ProjectAccessPolicy(store).set_membership(
                identity.principal_id,
                bound_project,
                principal_id,
                body.get("role", ""),
            )
            return {"ok": True, "membership": membership.__dict__}
        finally:
            store.close()
    except Exception as exc:
        return _memory_error(exc)


@app.delete("/api/projects/{project_id}/members/{principal_id}")
async def delete_project_member(project_id: str, principal_id: str, request: Request):
    try:
        identity = _request_identity(request)
        bound_project = _project_id(project_id, request)
        store = _memory_store()
        try:
            ProjectAccessPolicy(store).revoke_membership(
                identity.principal_id, bound_project, principal_id
            )
        finally:
            store.close()
        await asyncio.to_thread(
            web_manager.release_sandbox_scopes,
            principal_id=principal_id,
            project_id=bound_project,
        )
        return {"ok": True}
    except Exception as exc:
        return _memory_error(exc)


def _room_service(
    request: Request, room_id: str, project_id: str, *, role: str = "viewer"
):
    identity = _request_identity(request)
    store = _memory_store()
    bound_project = _project_id(project_id, request)
    project_policy = ProjectAccessPolicy(store)
    project_policy.sync_directory_policy(identity)
    project_policy.require_access(identity.principal_id, bound_project, role)
    project_policy.require_room_binding(bound_project, room_id)
    policy = RoomAccessPolicy(store)
    if policy.private_room_owner(room_id) is not None:
        if not policy.is_private_room_for(identity.principal_id, room_id):
            raise MemoryAccessError("private room access is not permitted")
        policy.touch_private_room(room_id)
    service = RoomMemoryService(
        store,
        policy,
        principal_id=identity.principal_id,
        project_id=bound_project,
        room_id=room_id,
    )
    return identity, store, policy, service


def _project_memory_service(request: Request, project_id: str):
    identity = _request_identity(request)
    store = _memory_store()
    try:
        bound_project = _project_id(project_id, request)
        policy = ProjectAccessPolicy(store)
        policy.sync_directory_policy(identity)
        service = ProjectMemoryService(
            store,
            policy,
            principal_id=identity.principal_id,
            project_id=bound_project,
        )
        return store, service
    except Exception:
        store.close()
        raise


@app.get("/api/projects/{project_id}/memories")
async def get_project_memories(project_id: str, request: Request):
    try:
        store, service = _project_memory_service(request, project_id)
        try:
            return {"ok": True, "memories": service.records()}
        finally:
            store.close()
    except Exception as exc:
        return _memory_error(exc)


@app.post("/api/projects/{project_id}/memories")
async def add_project_memory(project_id: str, request: Request):
    try:
        body = await request.json()
        store, service = _project_memory_service(request, project_id)
        try:
            return {"ok": True, "memory": service.append(str(body.get("note", "")))}
        finally:
            store.close()
    except Exception as exc:
        return _memory_error(exc)


@app.put("/api/projects/{project_id}/memories/{memory_id}")
async def update_project_memory(project_id: str, memory_id: str, request: Request):
    try:
        body = await request.json()
        store, service = _project_memory_service(request, project_id)
        try:
            memory = service.update(
                memory_id,
                str(body.get("note", "")),
                expected_revision=int(body.get("expected_revision", 0)),
            )
            return {"ok": True, "memory": memory}
        finally:
            store.close()
    except Exception as exc:
        return _memory_error(exc)


@app.delete("/api/projects/{project_id}/memories/{memory_id}")
async def delete_project_memory(project_id: str, memory_id: str, request: Request):
    try:
        body = await request.json()
        store, service = _project_memory_service(request, project_id)
        try:
            service.forget(
                memory_id, expected_revision=int(body.get("expected_revision", 0))
            )
            return {"ok": True}
        finally:
            store.close()
    except Exception as exc:
        return _memory_error(exc)


@app.get("/api/rooms/{room_id}/memories")
async def get_room_memories(room_id: str, request: Request, project_id: str = ""):
    try:
        _, store, _, service = _room_service(request, room_id, project_id)
        try:
            return {"ok": True, "memories": service.records()}
        finally:
            store.close()
    except Exception as exc:
        return _memory_error(exc)


@app.post("/api/rooms/{room_id}/memories")
async def add_room_memory(room_id: str, request: Request):
    try:
        body = await request.json()
        _, store, _, service = _room_service(
            request, room_id, body.get("project_id", ""), role="editor"
        )
        try:
            return {"ok": True, "memory": service.append(str(body.get("note", "")))}
        finally:
            store.close()
    except Exception as exc:
        return _memory_error(exc)


@app.put("/api/rooms/{room_id}/memories/{memory_id}")
async def update_room_memory(room_id: str, memory_id: str, request: Request):
    try:
        body = await request.json()
        _, store, _, service = _room_service(
            request, room_id, body.get("project_id", ""), role="editor"
        )
        try:
            memory = service.update(
                memory_id,
                str(body.get("note", "")),
                expected_revision=int(body.get("expected_revision", 0)),
            )
            return {"ok": True, "memory": memory}
        finally:
            store.close()
    except Exception as exc:
        return _memory_error(exc)


@app.delete("/api/rooms/{room_id}/memories/{memory_id}")
async def delete_room_memory(room_id: str, memory_id: str, request: Request):
    try:
        body = await request.json()
        _, store, _, service = _room_service(
            request, room_id, body.get("project_id", ""), role="editor"
        )
        try:
            service.forget(
                memory_id, expected_revision=int(body.get("expected_revision", 0))
            )
            return {"ok": True}
        finally:
            store.close()
    except Exception as exc:
        return _memory_error(exc)


@app.get("/api/rooms/{room_id}/members")
async def get_room_members(room_id: str, request: Request, project_id: str = ""):
    try:
        identity = _request_identity(request)
        store = _memory_store()
        try:
            bound_project = _project_id(project_id, request)
            project_policy = ProjectAccessPolicy(store)
            project_policy.require_access(identity.principal_id, bound_project, "admin")
            project_policy.require_room_binding(bound_project, room_id)
            members = RoomAccessPolicy(store).list_members(
                identity.principal_id, room_id
            )
            return {"ok": True, "members": members}
        finally:
            store.close()
    except Exception as exc:
        return _memory_error(exc)


@app.put("/api/rooms/{room_id}/members/{principal_id}")
async def set_room_member(room_id: str, principal_id: str, request: Request):
    try:
        identity = _request_identity(request)
        body = await request.json()
        store = _memory_store()
        try:
            bound_project = _project_id(body.get("project_id", ""), request)
            project_policy = ProjectAccessPolicy(store)
            project_policy.require_access(identity.principal_id, bound_project, "admin")
            project_policy.require_room_binding(bound_project, room_id)
            membership = RoomAccessPolicy(store).set_membership(
                identity.principal_id, room_id, principal_id, body.get("role", "")
            )
            return {"ok": True, "membership": membership.__dict__}
        finally:
            store.close()
    except Exception as exc:
        return _memory_error(exc)


@app.delete("/api/rooms/{room_id}/members/{principal_id}")
async def delete_room_member(room_id: str, principal_id: str, request: Request):
    try:
        identity = _request_identity(request)
        body = await request.json()
        store = _memory_store()
        try:
            bound_project = _project_id(body.get("project_id", ""), request)
            project_policy = ProjectAccessPolicy(store)
            project_policy.require_access(identity.principal_id, bound_project, "admin")
            project_policy.require_room_binding(bound_project, room_id)
            RoomAccessPolicy(store).revoke_membership(
                identity.principal_id, room_id, principal_id
            )
        finally:
            store.close()
        await asyncio.to_thread(
            web_manager.release_sandbox_scopes,
            principal_id=principal_id,
            room_id=room_id,
        )
        return {"ok": True}
    except Exception as exc:
        return _memory_error(exc)


@app.get("/api/memories")
async def get_memories(request: Request):
    """Return all long-term memory entries as structured JSON."""
    denied = _legacy_local_only(request)
    if denied is not None:
        return denied
    try:
        records = _long_memory_mod.load_long_memory_records()
    except _long_memory_mod.MemoryLoadError as exc:
        return JSONResponse(
            status_code=503,
            content={"error": "memory_unavailable", "error_type": type(exc).__name__},
        )
    result = []
    for idx, rec in enumerate(records):
        ts = rec.get("ts")
        if isinstance(ts, (int, float)):
            import time as _t

            dt = _t.strftime("%Y-%m-%d %H:%M:%S", _t.localtime(ts))
        else:
            dt = None
        result.append(
            {
                "idx": idx,
                "ts": ts,
                "datetime": dt,
                "note": str(rec.get("note", "")),
            }
        )
    return {"ok": True, "memories": result}


@app.post("/api/memories")
async def add_memory(req: Request):
    """Append a long-term memory entry."""
    denied = _legacy_local_only(req)
    if denied is not None:
        return denied
    body = await req.json()
    note = str(body.get("note", "")).strip()
    if not note:
        return JSONResponse(status_code=400, content={"error": "note is required"})
    if _long_memory_mod.looks_like_secret(note):
        return JSONResponse(
            status_code=400,
            content={"error": "note looks like a secret and cannot be stored"},
        )
    if not _long_memory_mod.append_long_memory(note):
        return JSONResponse(status_code=500, content={"error": "failed to save memory"})
    return {"ok": True}


@app.put("/api/memories/{index}")
async def update_memory(index: int, req: Request):
    """Update a long-term memory entry in-place (preserves order)."""
    denied = _legacy_local_only(req)
    if denied is not None:
        return denied
    body = await req.json()
    new_note = str(body.get("note", "")).strip()
    if not new_note:
        return JSONResponse(status_code=400, content={"error": "note is required"})
    ok = _long_memory_mod.update_long_memory_entry(index, new_note)
    if not ok:
        return JSONResponse(
            status_code=404, content={"error": f"index {index} out of range"}
        )
    return {"ok": True}


@app.delete("/api/memories/{index}")
async def delete_memory(index: int, request: Request):
    """Delete a long-term memory entry."""
    denied = _legacy_local_only(request)
    if denied is not None:
        return denied
    ok = _long_memory_mod.delete_long_memory_entry(index)
    if not ok:
        return JSONResponse(
            status_code=404, content={"error": f"index {index} out of range"}
        )
    return {"ok": True}


@app.get("/api/profile")
async def get_profile(request: Request):
    """Return current profile data."""
    denied = _legacy_local_only(request)
    if denied is not None:
        return denied
    profile = _profile_mod.load_profile()
    return {"ok": True, "profile": profile}


@app.get("/api/me/profile")
async def get_my_profile(request: Request):
    try:
        identity = _request_identity(request)
        profile_key = "" if identity.authn_kind == "local" else identity.principal_id
        profile = (
            _profile_mod.load_profile(profile_key)
            if profile_key
            else _profile_mod.load_profile()
        )
        return {"ok": True, "profile": profile}
    except Exception as exc:
        return _memory_error(exc)


@app.put("/api/me/profile")
async def update_my_profile(request: Request):
    try:
        identity = _request_identity(request)
        body = await request.json()
        profile_key = "" if identity.authn_kind == "local" else identity.principal_id
        current = _profile_mod.load_profile(profile_key)
        for key in ("environment", "preferences", "constraints"):
            if key in body:
                current[key] = body[key]
        if profile_key:
            _profile_mod.save_profile(current, profile_key)
        else:
            _profile_mod.save_profile(current)
        return {"ok": True, "profile": current}
    except Exception as exc:
        return _memory_error(exc)


@app.post("/api/profile/clear")
async def clear_profile(request: Request):
    """Clear profile file."""
    denied = _legacy_local_only(request)
    if denied is not None:
        return denied
    try:
        path = _profile_mod.get_profile_file_path()
        if os.path.exists(path):
            os.remove(path)
        return {"ok": True}
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})


# Register scoped portable transfer routes after shared policy helpers exist.
from . import routes_portability as _routes_portability  # noqa: F401


class _GuestProfileSessions:
    """The sessions that a browser guest of a trusted local Web may read.

    These are the same sessions as in the guest's history list: the guest's own
    ones and those of the CLI and the GUI. The latter carry no actor, so their
    user messages are attributed to the guest, who is the same person here.
    """

    def __init__(self, store, principal_id: str) -> None:
        self._store = store
        self._principal_id = principal_id
        self._host_ids: set[str] = set()

    def list_sessions(self, **_kwargs) -> list[dict]:
        rows = [
            row
            for row in self._store.list_sessions()
            if row.get("principal_id") == self._principal_id or _is_host_session(row)
        ]
        self._host_ids = {row["session_id"] for row in rows if _is_host_session(row)}
        return rows

    def list_messages(self, session_id: str) -> list[dict]:
        messages = self._store.list_messages(session_id)
        if session_id not in self._host_ids:
            return messages
        return [{**message, "actor_id": self._principal_id} for message in messages]


class _GuestProfileCore:
    """The core module with its session store narrowed to one guest."""

    def __init__(self, core_module, principal_id: str) -> None:
        self._core = core_module
        store = getattr(core_module, "session_store", None)
        self.session_store = (
            _GuestProfileSessions(store, principal_id) if store is not None else None
        )

    def __getattr__(self, name: str):
        return getattr(self._core, name)


def _guest_profile_from_logs(core_module, identity):
    from ..runtime.identity_context import TurnContext, bind_turn_context

    # The bound turn selects the guest's own profile file.
    turn = TurnContext.from_identity(identity, entry_point="web")
    with bind_turn_context(turn, identity_context=identity):
        return _profile_mod.profile_from_logs(
            _GuestProfileCore(core_module, identity.principal_id), max_log_files=100
        )


@app.post("/api/profile/fromlog")
async def profile_from_logs(request: Request):
    """Rebuild profile from past logs."""
    try:
        identity = _request_identity(request)
    except Exception as exc:
        return _memory_error(exc)
    guest = identity.authn_kind != "local"
    if guest and not _may_open_host_sessions(request, identity):
        return JSONResponse(
            status_code=403,
            content={"error": "Rebuilding the profile is available only in local Web."},
        )
    from .. import core as _core_mod

    try:
        # One or more LLM calls per batch of logs: run them off the event loop
        # so every other room keeps responding meanwhile.
        if guest:
            result = await asyncio.to_thread(
                _guest_profile_from_logs, _core_mod, identity
            )
        else:
            result = await asyncio.to_thread(
                _profile_mod.profile_from_logs, _core_mod, max_log_files=100
            )
    except Exception as exc:
        return JSONResponse(status_code=500, content={"error": str(exc)})
    if result:
        return {"ok": True, "profile": result}
    return {"ok": False, "error": "Failed to build profile from logs"}


@app.put("/api/profile")
async def update_profile(req: Request):
    """Update profile in-place. Body: {"environment": {...}, "preferences": [...], "constraints": [...]}"""
    denied = _legacy_local_only(req)
    if denied is not None:
        return denied
    body = await req.json()
    current = _profile_mod.load_profile()
    # Merge: only update provided keys
    for key in ("environment", "preferences", "constraints"):
        if key in body:
            current[key] = body[key]
    _profile_mod.save_profile(current)
    return {"ok": True, "profile": current}


def _log_first_user_message(path: str, limit: int = 120) -> str:
    """Return an existing log summary, falling back to the first user message."""
    first_user = ""
    existing_summary = ""
    try:
        with open(path, encoding="utf-8") as stream:
            for line in stream:
                try:
                    record = json.loads(line)
                except Exception:
                    continue
                if not isinstance(record, dict):
                    continue
                # Prefer metadata already present in the log.
                if not existing_summary:
                    for key in ("summary", "session_summary", "title"):
                        value = record.get(key)
                        if isinstance(value, str) and value.strip():
                            existing_summary = (
                                value.replace("\r", " ").replace("\n", " ").strip()
                            )
                            break
                if record.get("role") == "user" and not first_user:
                    text = (
                        str(record.get("content") or "")
                        .replace("\r", " ")
                        .replace("\n", " ")
                        .strip()
                    )
                    if text:
                        first_user = text
    except Exception:
        pass
    title = existing_summary or first_user
    return title[:limit] + ("…" if len(title) > limit else "") if title else ""


@app.get("/api/logs")
async def get_logs(request: Request, page: int = 1, per_page: int = 15, q: str = ""):
    """Return only sessions visible to the authenticated principal."""
    search_term = q.strip().casefold()
    try:
        identity = _request_identity(request)
    except Exception as exc:
        return _memory_error(exc)

    sqlite_sessions = (
        os.environ.get("UAGENT_SESSION_BACKEND", "sqlite").strip().lower() == "sqlite"
        and getattr(core, "session_store", None) is not None
    )
    if sqlite_sessions:
        store = core.session_store
        current_id = getattr(core, "session_id", None)
        host_sessions = identity.authn_kind != "local" and _may_open_host_sessions(
            request, identity
        )
        rows = store.list_sessions(
            principal_id=(
                None
                if identity.authn_kind == "local" or host_sessions
                else identity.principal_id
            )
        )
        rows = [r for r in rows if r["session_id"] != current_id]
        if identity.authn_kind != "local":
            # Authenticated sidebar entries reopen their original authorized
            # Room. Detached/imported sessions without a Room binding are not
            # candidates for the legacy :load command in authenticated Web.
            # A trusted local Web also offers the sessions of the CLI and the
            # GUI, which open as a copy.
            rows = [
                r
                for r in rows
                if (
                    r.get("principal_id") == identity.principal_id
                    and str(r.get("room_id") or "").strip()
                )
                or (host_sessions and _is_host_session(r) and r.get("first_message"))
            ]
        if search_term:
            rows = [
                row
                for row in rows
                if search_term
                in " ".join(
                    str(row.get(key) or "")
                    for key in (
                        "summary",
                        "keywords",
                        "first_message",
                        "project",
                        "session_id",
                    )
                ).casefold()
            ]
        total = len(rows)
        total_pages = max(1, (total + per_page - 1) // per_page)
        page = max(1, min(page, total_pages))
        start = (page - 1) * per_page
        items = []
        for row in rows[start : start + per_page]:
            state = store.latest_response_state(row["session_id"])
            items.append(
                {
                    "path": row["session_id"],
                    "name": row["session_id"],
                    "room_id": row.get("room_id") or "",
                    "project": row.get("project"),
                    "entry_point": row.get("entry_point"),
                    "summary": row.get("summary")
                    or (session_title(row) if row.get("keywords") else ""),
                    "first_message": row.get("first_message") or "",
                    "last_message": row.get("last_message") or "",
                    "size": 0,
                    # Session history is ordered by last_used_at; expose that
                    # same timestamp so the sidebar reflects the latest use.
                    "mtime": row.get("last_used_at") or row.get("created_at"),
                    "has_responses_state": state is not None,
                    "response_count": 1 if state else 0,
                    "response_status": (
                        state.get("status", "unknown") if state else "none"
                    ),
                    "latest_response_id": state.get("response_id", "") if state else "",
                    "response_provider": state.get("provider", "") if state else "",
                    "response_model": state.get("model", "") if state else "",
                }
            )
        return {
            "ok": True,
            "logs": items,
            "total": total,
            "page": page,
            "per_page": per_page,
            "total_pages": total_pages,
        }

    if identity.authn_kind != "local":
        return JSONResponse(
            status_code=403,
            content={
                "error": "authenticated log access requires the SQLite session store"
            },
        )
    files = core.find_log_files(exclude_current=True)
    items = []
    for f in files:
        try:
            st = os.stat(f)
            items.append(
                {
                    "path": f,
                    "name": os.path.basename(f),
                    "summary": _log_first_user_message(f),
                    "size": st.st_size,
                    "mtime": st.st_mtime,
                }
            )
            state_records = core.read_responses_state_records(f)
            latest_state = state_records[-1] if state_records else None
            items[-1].update(
                {
                    "has_responses_state": bool(state_records),
                    "response_count": len(state_records),
                    "response_status": (
                        str(latest_state.get("status") or "unknown")
                        if latest_state
                        else "none"
                    ),
                    "latest_response_id": (
                        str(latest_state.get("response_id") or "")
                        if latest_state
                        else ""
                    ),
                    "response_provider": (
                        str(latest_state.get("provider") or "") if latest_state else ""
                    ),
                    "response_model": (
                        str(latest_state.get("model") or "") if latest_state else ""
                    ),
                }
            )
        except Exception:
            pass
    # Search within the already authorized local log list.
    if search_term:
        items = [
            item
            for item in items
            if search_term
            in " ".join(
                str(item.get(key) or "") for key in ("summary", "name", "path")
            ).casefold()
        ]
    # Sort by mtime descending
    items.sort(key=lambda x: x.get("mtime", 0) or 0, reverse=True)  # type: ignore[return-value]
    total = len(items)
    total_pages = max(1, (total + per_page - 1) // per_page)
    page = max(1, min(page, total_pages))
    start = (page - 1) * per_page
    end = start + per_page
    return {
        "ok": True,
        "logs": items[start:end],
        "total": total,
        "page": page,
        "per_page": per_page,
        "total_pages": total_pages,
    }


@app.get("/api/logs/preview-by-path")
async def get_log_preview_by_path(request: Request, path: str = ""):
    """Return a preview only for a session visible to the current principal."""
    try:
        identity = _request_identity(request)
    except Exception as exc:
        return _memory_error(exc)
    if not path:
        return JSONResponse(status_code=400, content={"error": _("path is required")})
    sqlite_sessions = (
        os.environ.get("UAGENT_SESSION_BACKEND", "sqlite").strip().lower() == "sqlite"
        and getattr(core, "session_store", None) is not None
    )
    if sqlite_sessions:
        rows = core.session_store.list_sessions(
            principal_id=(
                None if identity.authn_kind == "local" else identity.principal_id
            )
        )
        rows = [r for r in rows if r["session_id"] != getattr(core, "session_id", None)]
        matches = [i for i, row in enumerate(rows) if row["session_id"] == path]
        if not matches:
            return JSONResponse(status_code=404, content={"error": _("File not found")})
        return await get_log_preview(matches[0], request)
    if identity.authn_kind != "local":
        return JSONResponse(
            status_code=403,
            content={
                "error": "authenticated log access requires the SQLite session store"
            },
        )
    files = core.find_log_files(exclude_current=True)
    norm = os.path.normpath(path)
    matches = [i for i, f in enumerate(files) if os.path.normpath(f) == norm]
    if not matches:
        return JSONResponse(status_code=404, content={"error": _("File not found")})
    idx = matches[0]
    return await get_log_preview(idx, request)


@app.get("/api/logs/{index}/preview")
async def get_log_preview(index: int, request: Request):
    """Return a preview only for a session visible to the current principal."""
    try:
        identity = _request_identity(request)
    except Exception as exc:
        return _memory_error(exc)
    sqlite_sessions = (
        os.environ.get("UAGENT_SESSION_BACKEND", "sqlite").strip().lower() == "sqlite"
        and getattr(core, "session_store", None) is not None
    )
    if sqlite_sessions:
        store = core.session_store
        rows = store.list_sessions(
            principal_id=(
                None if identity.authn_kind == "local" else identity.principal_id
            )
        )
        rows = [r for r in rows if r["session_id"] != getattr(core, "session_id", None)]
        if index < 0 or index >= len(rows):
            return JSONResponse(
                status_code=404, content={"error": _("Index out of range")}
            )
        row = rows[index]
        messages = store.list_messages(row["session_id"])
        users = [
            content_text(m.get("content")).strip()
            for m in messages
            if m.get("role") == "user"
        ]
        return {
            "ok": True,
            "index": index,
            "path": row["session_id"],
            "name": row["session_id"],
            "mtime": row.get("created_at"),
            "summary": row.get("summary") or "",
            "total_user": sum(m.get("role") == "user" for m in messages),
            "total_assistant": sum(m.get("role") == "assistant" for m in messages),
            "total_tool": sum(m.get("role") == "tool" for m in messages),
            "preserved_system": sum(m.get("role") == "system" for m in messages),
            "total_messages": len(messages),
            "first_user": users[0][:200] if users else "",
            "last_user": users[-1][:200] if users else "",
        }

    if identity.authn_kind != "local":
        return JSONResponse(
            status_code=403,
            content={
                "error": "authenticated log access requires the SQLite session store"
            },
        )
    files = core.find_log_files(exclude_current=True)
    if index < 0 or index >= len(files):
        return JSONResponse(status_code=404, content={"error": _("Index out of range")})
    path = files[index]
    try:
        mtime = os.path.getmtime(path)
    except Exception:
        mtime = None
    first_user = ""
    last_user = ""
    total_user = 0
    total_assistant = 0
    total_tool = 0
    preserved_system = 0
    last_cwd_path = None
    try:
        with open(path, encoding="utf-8") as f:
            for ln in f:
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    obj = json.loads(ln)
                except Exception:
                    continue
                role = obj.get("role")
                if role == "user":
                    total_user += 1
                    content = str(obj.get("content") or "").strip()
                    if content:
                        if not first_user:
                            first_user = content[:200]
                        last_user = content[:200]
                elif role == "assistant":
                    total_assistant += 1
                elif role == "tool":
                    total_tool += 1
                elif role == "system":
                    content = obj.get("content")
                    if isinstance(content, str):
                        if content.startswith("[SKILL] ") or content.startswith(
                            "[HOOK] "
                        ):
                            preserved_system += 1
                        if content.startswith("[CWD] "):
                            try:
                                cobj = json.loads(content[len("[CWD] ") :].strip())
                            except Exception:
                                cobj = None
                            if isinstance(cobj, dict):
                                p = cobj.get("path")
                                if isinstance(p, str) and p.strip():
                                    last_cwd_path = p
    except Exception:
        pass
    # Match CLI :logs / :load "Conversation message count":
    # 1 (re-inserted SYSTEM_PROMPT) + preserved [SKILL]/[HOOK] system messages
    # + user/assistant/tool messages + [CWD] marker when auto-restored.
    cwd_bonus = 1 if (last_cwd_path and os.path.isdir(last_cwd_path)) else 0
    total_messages = (
        1 + preserved_system + total_user + total_assistant + total_tool + cwd_bonus
    )
    return {
        "ok": True,
        "index": index,
        "path": path,
        "name": os.path.basename(path),
        "mtime": mtime,
        "total_user": total_user,
        "total_assistant": total_assistant,
        "total_tool": total_tool,
        "preserved_system": preserved_system,
        "total_messages": total_messages,
        "first_user": first_user,
        "last_user": last_user,
    }


@app.get("/api/commands")
async def api_commands(req: Request, room_id: str = ""):
    """Return executable command choices for the authenticated room.

    Catalog discovery must not expose forbidden host commands or import
    plugins when the Web execution profile is restricted.
    """
    try:
        identity = _request_identity(req)
    except Exception as exc:
        return _memory_error(exc)
    if not room_id:
        return JSONResponse(status_code=400, content={"error": "room_id is required"})
    from .connection_identity import require_room_access

    try:
        _project_id, private_session = require_room_access(identity, room_id)
    except PermissionError as exc:
        return JSONResponse(status_code=403, content={"error": str(exc)})
    except Exception as exc:
        return _memory_error(exc)

    from ..i18n import reset_contextvar_locale, set_contextvar_locale
    from ..util_help import _static_help_catalog
    from .command_policy import web_command_denial

    execution_profile = getattr(web_manager, "execution_profile", "remote")
    sandbox_enabled = bool(getattr(web_manager, "sandbox_enabled", False))
    local_trusted = execution_profile == "local_trusted" and not sandbox_enabled
    forbidden_history = private_session or identity.authn_kind != "local"

    token = set_contextvar_locale(req.query_params.get("lang"))
    try:

        def build_catalog():
            result = {}
            seen = set()
            for name, detail in _static_help_catalog(tr=_).items():
                # The static help lookup also contains alias references.
                if id(detail) in seen:
                    continue
                seen.add(id(detail))
                if forbidden_history and name in {"load", "cont", "logs", "sessions"}:
                    continue
                if web_command_denial(
                    ":" + name,
                    execution_profile=execution_profile,
                    sandbox_enabled=sandbox_enabled,
                ):
                    continue
                result[name] = {
                    "name": name,
                    "summary": str(detail.get("summary") or ""),
                    "usage": str(detail.get("usage") or ":" + name),
                    "subcommands": [],
                }
            if local_trusted:
                from .. import tools

                for dynamic in tools.get_dynamic_command_catalog():
                    name = dynamic["name"]
                    if forbidden_history and name in {
                        "load",
                        "cont",
                        "logs",
                        "sessions",
                    }:
                        continue
                    if web_command_denial(
                        ":" + name,
                        execution_profile=execution_profile,
                        sandbox_enabled=sandbox_enabled,
                    ):
                        continue
                    item = result.setdefault(
                        name,
                        {
                            "name": name,
                            "summary": "",
                            "usage": ":" + name,
                            "subcommands": [],
                        },
                    )
                    item["subcommands"] = dynamic["subcommands"]
                    if not item["summary"]:
                        item["summary"] = next(
                            (
                                choice["summary"]
                                for choice in dynamic["subcommands"]
                                if choice["summary"]
                            ),
                            "",
                        )
                skills_item = result.get("skills")
                if skills_item is not None:
                    # Built-in :skills subcommands and the skills the user
                    # can run by name (:skills <name> [request]).
                    try:
                        from ..runtime.skill_invocation import skills_picker_choices

                        skills_item["subcommands"] = skills_item[
                            "subcommands"
                        ] + skills_picker_choices(
                            {sub["name"] for sub in skills_item["subcommands"]}
                        )
                    except Exception:
                        pass
            return sorted(result.values(), key=lambda item: item["name"])

        commands = await asyncio.to_thread(build_catalog)
        return JSONResponse(
            content={"ok": True, "commands": commands},
            headers={"Cache-Control": "no-store"},
        )
    finally:
        reset_contextvar_locale(token)


@app.post("/api/command")
async def api_command(req: Request):
    """Execute a room command for an authenticated room participant."""
    try:
        identity = _request_identity(req)
        body = await req.json()
    except Exception as exc:
        if isinstance(exc, (IdentityConfigurationError, IdentityResolutionError)):
            return _memory_error(exc)
        return JSONResponse(status_code=400, content={"error": _("Invalid JSON body")})
    room_id = str(body.get("room_id", "")).strip()
    cmd_line = str(body.get("command", "")).strip()
    if not room_id or not cmd_line:
        return JSONResponse(
            status_code=400,
            content={"error": _("room_id and command are required")},
        )
    from .connection_identity import require_room_access

    try:
        project_id, private_session = require_room_access(identity, room_id)
    except Exception as exc:
        return _memory_error(exc)
    command_name = cmd_line.lstrip(":").strip().split(maxsplit=1)[0].lower()
    if (private_session or identity.authn_kind != "local") and command_name in {
        "load",
        "cont",
        "logs",
        "sessions",
    }:
        return JSONResponse(
            status_code=403,
            content={"error": "session history commands are disabled for this room"},
        )
    from .command_policy import web_command_denial

    denial = web_command_denial(
        cmd_line,
        execution_profile=getattr(web_manager, "execution_profile", "remote"),
        sandbox_enabled=bool(getattr(web_manager, "sandbox_enabled", False)),
    )
    if denial:
        return JSONResponse(status_code=403, content={"error": denial})
    room = web_manager.get_room(room_id)
    if private_session:
        room.private_session = True
        room.project_id = project_id
        room.session_id = _private_room_session_id(room_id) or room.session_id
    if not cmd_line.startswith(":"):
        cmd_line = f":{cmd_line}"
    if _handle_mode_command(cmd_line):
        return {"ok": True, "command": cmd_line, "result": "mode_changed"}
    # :cd -> room.set_base_dir() (room-scoped, no os.chdir())
    if cmd_line.lstrip(":").strip().startswith("cd"):
        _cd_arg = cmd_line.lstrip(":").strip()[3:].strip()
        try:
            with guard_room_session_command(room, "load"):
                room.set_base_dir(_cd_arg or ".")
            room.persist_cwd_marker(getattr(core, "session_store", None))
            return {"ok": True, "command": "cd", "workdir": room.base_dir}
        except RoomSessionBusyError as _cd_e:
            return JSONResponse(status_code=409, content={"error": str(_cd_e)})
        except Exception as _cd_e:
            return JSONResponse(status_code=400, content={"error": str(_cd_e)})
    try:
        _client, _depname = None, ""
        if command_name != "otel":
            try:
                _pname, _client, _depname = providers.make_client(core)
            except Exception:
                pass
        import io as _io
        import sys as _sys

        _capture = _io.StringIO()
        _old_stdout = _sys.stdout
        try:
            _sys.stdout = _capture
            from ..util_cmd_session import bind_session_selection_context
            from ..uagent_llm import _bound_auto_unload_state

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
                        room, enabled=web_manager.room_worker_pool is not None
                    ):
                        with _bound_auto_unload_state(room):
                            _result = tools_util.handle_command(
                                cmd_line, room.history, _client, _depname, core=core
                            )
        finally:
            _sys.stdout = _old_stdout
        _output = _capture.getvalue().strip()
        if isinstance(_result, tools_util.CommandResult) and _result.run_llm:
            from ..runtime.identity_context import TurnContext

            worker_dir = room.base_dir
            turn = TurnContext.from_identity(
                identity,
                room_id=room_id,
                project_id=project_id or project_id_from_path(worker_dir),
                session_id=(
                    room.session_id or str(getattr(core, "session_id", "") or "")
                ),
                entry_point="web",
                private_session=private_session,
                server_bound_project=bool(project_id),
            )
            threading.Thread(
                target=run_agent_worker,
                args=(room, _result.prompt, None),
                kwargs={
                    "project_path": worker_dir,
                    "turn_context": turn,
                    "identity_context": identity,
                },
                daemon=True,
            ).start()
            return {
                "ok": True,
                "command": cmd_line,
                "run_llm": True,
                "prompt": _result.prompt,
            }
        if _output:
            room.add_message(
                {
                    "role": "assistant",
                    "content": _output,
                }
            )
        return {"ok": True, "command": cmd_line, "run_llm": False}
    except RoomSessionBusyError as e:
        return JSONResponse(status_code=409, content={"error": str(e)})
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})
