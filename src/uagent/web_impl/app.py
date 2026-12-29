"""FastAPI application object and static/template paths (split from web.py)."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar
import hmac
import mimetypes
import os
import re
import threading
from typing import Any

from ..env_utils import env_get
from ..runtime.browser_identity import BrowserIdentityCookieMiddleware

try:
    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse
    from fastapi.staticfiles import StaticFiles
except ImportError:
    from .._pip_auto import install_with_status as _install

    _install("uvicorn")
    _install("fastapi")
    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse
    from fastapi.staticfiles import StaticFiles

from ..fastapi_compat import telemetry_off_kwargs


@asynccontextmanager
async def _web_lifespan(_app):
    """Start and stop maintenance tasks for the Web application."""
    from .routes_api import _private_room_cleanup_loop

    cleanup_task = asyncio.create_task(_private_room_cleanup_loop())
    try:
        yield
    finally:
        from .rooms import web_manager

        if web_manager.room_worker_pool is not None:
            await asyncio.to_thread(web_manager.room_worker_pool.shutdown)
        cleanup_task.cancel()
        try:
            await cleanup_task
        except asyncio.CancelledError:
            pass
        try:
            from .sub_agent_jobs import shutdown_web_job_runtime

            await asyncio.to_thread(shutdown_web_job_runtime)
        except Exception:
            pass
        manager = getattr(web_manager, "sandbox_session_manager", None)
        if manager is not None:
            try:
                await asyncio.to_thread(manager.close_all)
            finally:
                web_manager.sandbox_session_manager = None
                try:
                    from ..runtime.mxc_backend import (
                        current_session_manager,
                        install_session_manager,
                    )

                    if current_session_manager() is manager:
                        install_session_manager(None)
                except Exception:
                    pass


app = FastAPI(title="uag Web", lifespan=_web_lifespan, **telemetry_off_kwargs())
app.add_middleware(BrowserIdentityCookieMiddleware)

# Python's Windows MIME registry commonly identifies ``.mjs`` as plain text.
# Browsers reject module scripts served with that type, preventing standalone
# Web modules such as the command picker from initializing.
mimetypes.add_type("text/javascript", ".mjs")

# web.py used to live directly under src/uagent; this module is one level
# deeper (src/uagent/web_impl/), so step up one extra directory.
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC_DIR = os.path.join(BASE_DIR, "static")


class RevalidatedStaticFiles(StaticFiles):
    """Static files that a browser checks for changes before each use.

    The names stay the same between versions. Without this header a browser
    guesses how long a file is fresh and runs an old UI against a new server.
    An unchanged file is still answered with 304.
    """

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


app.mount("/static", RevalidatedStaticFiles(directory=STATIC_DIR), name="static")


_request_memory_stores: ContextVar[list[Any] | None] = ContextVar(
    "uag_web_request_memory_stores", default=None
)
_memory_store_tracking_lock = threading.Lock()

_PROCESS_AUTH_READ_PATHS = frozenset(
    {
        "/api/tools-enabled",
        "/api/settings/catalog",
    }
)
_PROCESS_ADMIN_PATHS = frozenset(
    {
        "/api/artifacts/cleanup",
        "/api/artifacts/cleanup/report",
        "/api/admin/integration/v1/manifest",
    }
)
_PROCESS_ADMIN_WRITE_PATHS = frozenset(
    {
        "/api/tools-enabled",
        "/api/settings/catalog",
    }
)


def _ensure_memory_store_tracking() -> None:
    """Track MemoryStore instances opened by Web API routes for this request.

    routes_api imports ``open_memory_store`` directly, so install a lightweight
    wrapper around that module-local reference. The wrapper uses a ContextVar,
    which keeps concurrently executing requests isolated. Re-check on every
    request so tests or integrations that replace the factory are wrapped too.
    """
    from . import routes_api

    with _memory_store_tracking_lock:
        current = routes_api.open_memory_store
        if getattr(current, "_uag_web_request_store_tracking", False):
            return

        def tracked_open_memory_store(path):
            store = current(path)
            opened = _request_memory_stores.get()
            if opened is not None:
                opened.append(store)
            return store

        setattr(
            tracked_open_memory_store,
            "_uag_web_request_store_tracking",
            True,
        )
        routes_api.open_memory_store = tracked_open_memory_store


def _management_api_requires_directory_sync(path: str) -> bool:
    parts = [part for part in str(path or "").split("/") if part]
    if len(parts) < 4 or parts[0] != "api":
        return False
    if parts[1] == "projects" and parts[3] in {"members", "rooms"}:
        return True
    return parts[1] == "rooms" and parts[3] == "members"


def _request_identity(request: Request):
    """Reuse the Web API identity helper so tests/integrations share one resolver."""
    from . import routes_api

    return routes_api._request_identity(request)


def _http_mutation_origin_guard(request: Request) -> JSONResponse | None:
    """Reject cross-site state-changing HTTP requests before route handling."""

    if request.method.upper() not in {"POST", "PUT", "PATCH", "DELETE"}:
        return None
    if (
        request.method.upper() == "POST"
        and not request.headers.get("origin")
        and re.fullmatch(
            r"/api/admin/integration/v1/projects/[^/]+/memberships",
            request.url.path,
        )
    ):
        # Server-to-server endpoint requires both an independent bearer secret
        # and a signed, body-bound actor assertion in its own handler. Only
        # requests without Origin skip the browser-specific Origin policy.
        # Any supplied Origin must still meet the normal browser policy.
        return None
    from ..runtime.identity_context import (
        IdentityConfigurationError,
        IdentityResolutionError,
    )
    from ..runtime.web_origin_policy import validate_http_mutation_origin

    try:
        validate_http_mutation_origin(request)
    except (IdentityConfigurationError, IdentityResolutionError):
        return JSONResponse(
            status_code=403,
            content={"error": "request Origin is not allowed"},
        )
    return None


def _process_api_guard(request: Request):
    """Protect process-wide controls without changing local single-user behavior."""
    path = request.url.path
    method = request.method.upper()
    if path == "/api/admin/integration/v1/manifest" and method == "GET":
        expected_token = str(env_get("UAGENT_MANAGEMENT_API_TOKEN", "") or "").strip()
        if not expected_token:
            from ..admin_pairing import get_manifest_pairing_token

            expected_token = get_manifest_pairing_token() or ""
        authorization = str(request.headers.get("authorization", "") or "").strip()
        if expected_token and len(expected_token.encode("utf-8")) < 32:
            return None, JSONResponse(
                status_code=503,
                content={"error": "service credential is not configured securely"},
            )
        if expected_token and authorization:
            scheme, separator, supplied_token = authorization.partition(" ")
            if (
                scheme.lower() != "bearer"
                or not separator
                or not supplied_token.strip()
            ):
                return None, JSONResponse(
                    status_code=401, content={"error": "invalid service credential"}
                )
            if not hmac.compare_digest(
                expected_token.encode("utf-8"), supplied_token.strip().encode("utf-8")
            ):
                return None, JSONResponse(
                    status_code=401, content={"error": "invalid service credential"}
                )
            # This credential is scoped to the read-only integration manifest.
            return None, None
    requires_admin = path in _PROCESS_ADMIN_PATHS or (
        method != "GET" and path in _PROCESS_ADMIN_WRITE_PATHS
    )
    requires_auth = requires_admin or path in _PROCESS_AUTH_READ_PATHS
    if not requires_auth:
        return None, None
    try:
        identity = _request_identity(request)
    except Exception:
        return None, JSONResponse(
            status_code=401, content={"error": "authentication required"}
        )
    if requires_admin:
        from ..runtime.room_access import configured_admin_principals

        if identity.principal_id not in configured_admin_principals():
            return identity, JSONResponse(
                status_code=403, content={"error": "administrator required"}
            )
    return identity, None


def _sync_management_directory_policy(request: Request, identity: Any | None) -> Any:
    """Refresh directory-derived access before project/room administration."""
    if not _management_api_requires_directory_sync(request.url.path):
        return identity
    if identity is None:
        identity = _request_identity(request)
    from ..runtime.enterprise_identity import directory_group_policy_is_configured

    if not directory_group_policy_is_configured():
        return identity
    from . import routes_api
    from ..runtime.project_access import ProjectAccessPolicy

    store = routes_api._memory_store()
    try:
        ProjectAccessPolicy(store).sync_directory_policy(identity)
    finally:
        store.close()
    return identity


@app.middleware("http")
async def _close_request_memory_stores(request: Request, call_next):
    """Authorize guarded Web controls and close MemoryStore handles per request."""
    _ensure_memory_store_tracking()
    opened: list[Any] = []
    token = _request_memory_stores.set(opened)
    try:
        origin_denied = _http_mutation_origin_guard(request)
        if origin_denied is not None:
            return origin_denied
        identity, denied = _process_api_guard(request)
        if denied is not None:
            return denied
        try:
            _sync_management_directory_policy(request, identity)
        except Exception:
            return JSONResponse(
                status_code=403, content={"error": "authorization policy unavailable"}
            )
        return await call_next(request)
    finally:
        try:
            for store in reversed(opened):
                try:
                    store.close()
                except Exception:
                    pass
        finally:
            _request_memory_stores.reset(token)
