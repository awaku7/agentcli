"""AG-UI profile endpoints: the user profile over A2A.

Web-parity phase 4. The Web server's profile surface -- the
local-mode ``/api/profile`` family (read, ``fromlog`` rebuild,
``clear``) with the per-principal keying of ``/api/me/profile`` --
exposed under the AG-UI gate so SDK clients can read, rebuild and
clear the same profile the Web UI serves:

- ``GET /agui/profile`` -- the current profile;
- ``POST /agui/profile/rebuild`` -- rebuild it from past logs (the
  Web ``/api/profile/fromlog``);
- ``DELETE /agui/profile`` -- remove the profile file (the Web
  ``/api/profile/clear``).

Everything is ``profile_manager``'s own machinery, reused rather
than reimplemented. Profiles are JSONL snapshots keyed by identity:
the default file (``scheck_profile.jsonl`` under the log directory,
or ``UAGENT_PROFILE_FILE``) for the local identity, and a
digest-named file under ``profiles/`` for a named principal -- the
same files the Web routes, the CLI and the profiling worker read
and write.

Identity comes from server configuration only, as on the other
AG-UI surfaces: when ``UAGENT_A2A_MEMORY_PRINCIPAL`` names a
principal, these endpoints operate on that principal's profile --
the same identity A2A agent runs use (``a2a/run_identity.py``) --
and when it is unset they operate on the local profile, the only
one the single-user Web routes serve. Nothing in a request can name
a principal. Unlike the Memory V3 endpoints, the routes are always
registered: a profile exists for the local identity too, so there
is no unconfigured state to fail closed on. The bearer-token caveat
of the personal-memory endpoints applies when a principal is
configured: the token then acts as that principal for their profile
as well.

The rebuild runs ``profile_manager.profile_from_logs`` inside
``run_identity.call_with_a2a_run_turn``, because that function
takes its identity from the bound turn context -- the very binding
agent runs use -- so a rebuild reads the same sessions and writes
the same profile file as the identity's own runs would. The scoped
binding's preparation refusals (no SQLite backend, no project
binding, no project membership) surface as FAILED_PRECONDITION, the
run side's own refusal shape. A built profile is returned like the
Web route's success; when there is nothing to build from, the Web
route's failure message is carried in this server's AIP-193 body.

``profile_from_logs`` reads the persisted sessions through
``core.session_store`` under the default SQLite session backend,
but this server attaches that store only for the duration of an
agent run (``a2a/engine.py``) and detaches it afterward, so a
rebuild requested between runs would find no store: a configured
principal's rebuild would fail outright and a local rebuild would
silently fall back to the legacy JSONL logs. The rebuild therefore
opens a dedicated session-store connection of its own -- the same
ad-hoc opening the AG-UI log listing and the task-artifact
endpoints use -- and closes it again afterward. The dedicated
connection is never attached to the shared ``core`` module and a
run-owned store is never borrowed: both would race the engine's
attach/detach of ``core.session_store`` (a run starting mid-rebuild
could have its store deleted or overwritten by the rebuild's
cleanup, and a borrowed store could be closed by its run while
the rebuild still reads it). Instead the connection reaches
``profile_from_logs`` through an operation-local proxy of
``core`` whose ``session_store`` is the dedicated connection (or
``None`` when the store is disabled by configuration), so
concurrent runs and concurrent rebuilds each keep their own
connection and lifetime.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable
from typing import Any

try:
    from fastapi import Depends, FastAPI
except ImportError:
    from .._pip_auto import install_with_status as _install_fa

    _install_fa("fastapi")
    from fastapi import Depends, FastAPI

from .. import profile_manager as _profile_mod
from .agui_me_memories import _configured_principal
from .errors import A2AHttpError
from .run_identity import A2ARunIdentityError, call_with_a2a_run_turn


async def _execute(operation: Callable[[], Any]) -> Any:
    """Run one profile operation off the event loop, mapping errors.

    The run binding's preparation refusals are FAILED_PRECONDITION
    (the shape the run side itself uses); anything else is a 500
    carrying the error's own message, mirroring the Web routes'
    fall-through and the sibling AG-UI modules' mapping.
    """
    try:
        return await asyncio.to_thread(operation)
    except A2AHttpError:
        raise
    except A2ARunIdentityError as exc:
        raise A2AHttpError(
            status_code=409, code="FAILED_PRECONDITION", message=str(exc)
        ) from None
    except Exception as exc:
        raise A2AHttpError(status_code=500, code="INTERNAL", message=str(exc)) from None


def _get_profile() -> dict[str, Any]:
    return {"ok": True, "profile": _profile_mod.load_profile(_configured_principal())}


def _clear_profile() -> dict[str, Any]:
    path = _profile_mod.get_profile_file_path(_configured_principal())
    if os.path.exists(path):
        os.remove(path)
    return {"ok": True}


class _CoreWithSessionStore:
    """An operation-local view of ``core`` carrying one session store.

    Reads and writes of every attribute other than ``session_store``
    delegate to the real ``core`` module, so client construction and
    the rest of ``profile_from_logs`` behave exactly as with the
    module itself; only the store lookup is shadowed, with the
    rebuild's own connection (or ``None``). The shared module is
    never mutated, so an agent run attaching or detaching its own
    store -- or another rebuild opening its own connection -- cannot
    disturb this rebuild, and this rebuild cannot disturb them.
    """

    def __init__(self, real_core: Any, session_store: Any) -> None:
        object.__setattr__(self, "_real_core", real_core)
        object.__setattr__(self, "session_store", session_store)

    def __getattr__(self, name: str) -> Any:
        return getattr(object.__getattribute__(self, "_real_core"), name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name in ("_real_core", "session_store"):
            object.__setattr__(self, name, value)
        else:
            setattr(object.__getattribute__(self, "_real_core"), name, value)


def _call_profile_from_logs(core: Any) -> dict[str, Any] | None:
    return call_with_a2a_run_turn(
        _profile_mod.profile_from_logs, core, max_log_files=100
    )


def _rebuild_profile() -> dict[str, Any]:
    from .. import core as _core_mod

    if os.environ.get("UAGENT_SESSION_BACKEND", "sqlite").strip().lower() != "sqlite":
        # The JSONL backend never reads a session store: rebuild
        # exactly as before, on the real core.
        result = _call_profile_from_logs(_core_mod)
    else:
        from ..runtime.session_store import SessionStore

        store = SessionStore.from_environment()
        if store is None:
            # The session store is disabled by configuration; the
            # rebuild keeps its store-less (JSONL / no-source) shape.
            # The proxy still shadows any store attached to the
            # shared module, so nothing is borrowed from a run.
            result = _call_profile_from_logs(_CoreWithSessionStore(_core_mod, None))
        else:
            try:
                result = _call_profile_from_logs(
                    _CoreWithSessionStore(_core_mod, store)
                )
            finally:
                store.close()
    if result:
        return {"ok": True, "profile": result}
    raise A2AHttpError(
        status_code=500,
        code="INTERNAL",
        message="Failed to build profile from logs",
    )


def register_agui_profile_routes(
    app: FastAPI, *, bearer_auth: Callable[..., Any]
) -> None:
    """Register the profile endpoints on the A2A app.

    ``bearer_auth`` is the server's ``require_bearer_auth``
    dependency, passed in by ``build_app`` so these routes use the
    exact object the other AG-UI routes use. The handlers do file
    and log I/O (the rebuild also makes LLM calls), so they run off
    the event loop.
    """

    @app.get("/agui/profile")
    async def agui_get_profile(_auth: Any = Depends(bearer_auth)):
        return await _execute(_get_profile)

    @app.post("/agui/profile/rebuild")
    async def agui_rebuild_profile(_auth: Any = Depends(bearer_auth)):
        return await _execute(_rebuild_profile)

    @app.delete("/agui/profile")
    async def agui_clear_profile(_auth: Any = Depends(bearer_auth)):
        return await _execute(_clear_profile)
