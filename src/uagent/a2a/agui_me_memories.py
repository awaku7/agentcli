"""AG-UI personal-memory endpoints: Memory V3 over A2A.

The multi-user counterpart of ``a2a/agui_memories.py``: the Web
server's principal/project-scoped memory surface (``/api/me/*`` in
``web_impl/routes_api.py``) exposed here as well, so SDK clients
can reach the same personal-memory shelf the multi-user Web UI
uses:

- ``GET /agui/me/memories`` / ``POST /agui/me/memories``;
- ``PUT /agui/me/memories/{memory_id}`` /
  ``DELETE /agui/me/memories/{memory_id}`` (revision-checked);
- ``GET`` / ``POST /agui/me/memories/{memory_id}/grants`` and
  ``DELETE /agui/me/memories/{memory_id}/grants/{grant_id}``;
- ``GET /agui/me/shared-memories`` and
  ``GET /agui/me/shared-memories/{memory_id}``;
- ``GET /agui/me/projects``.

Identity comes from server configuration only. The Web routes
resolve a principal from the caller's authenticated session and a
project from the server-side binding; this server has no sessions,
so the principal is the one named by ``UAGENT_A2A_MEMORY_PRINCIPAL``
and the project is the existing server binding -- the
``UAGENT_MEMORY_PROJECT`` setting, else the server workspace
project (the same final fallback ``web_impl`` uses for identities
without a session binding). Neither value is ever taken from the
request: a body or query value naming a principal or a project is
ignored, exactly because the scoped store's rule is that identity
comes from the trusted server side, never from a payload. When
``UAGENT_A2A_MEMORY_PRINCIPAL`` is not set, these routes are not
registered at all (fail-closed; requests 404 like the gate being
off). There is no default principal.

The caveat this design carries, stated plainly: with a principal
configured, the A2A bearer token effectively acts as that
principal. Anyone holding the token can read, write, delete and
share that person's V3 memories through these endpoints, and
grants are recorded under that principal's name. The token must
therefore be guarded like that person's credential.

Everything else is the Web surface's own machinery, reused rather
than reimplemented: records go through ``ScopedMemoryStore`` with
a ``MemoryAccessContext`` for the configured principal and the
bound project, and the project membership check is
``ProjectAccessPolicy.require_access`` (viewer for reads, editor
for writes), exactly as ``web_impl``'s ``_personal_store`` builds
it. Memberships are never created or widened here: when the
configured principal has no membership in the bound project (and
is not a global admin via ``UAGENT_ADMIN_PRINCIPALS``), the
store's refusal is the answer, and the operator must grant the
membership through the usual project administration. The Web
routes' directory-policy sync is not run: it reconciles
memberships from a session identity's verified directory groups,
which a configured principal does not carry. Error mapping mirrors
the Web ``_memory_error`` split, carried in this server's AIP-193
body: access refusals are 403, revision conflicts 409, invalid
input 400, and the SQLite-backend requirement surfaces with the
Web store's own message (Memory V3 has no JSONL form).

Two neighbouring surfaces stay out, as visible follow-ups:
project-shared memories (``/api/projects/{id}/memories``) and room
memories. Agent runs are the run-side counterpart in
``a2a/run_identity.py``: with a principal configured here, runs
started through this server run under the same principal and use
this V3 shelf; without one, they keep the local identity and the
legacy shelf (the ``/agui/memories`` surface).

The routes sit inside the AG-UI gate and the existing bearer auth.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

try:
    from fastapi import Depends, FastAPI, Request
except ImportError:
    from .._pip_auto import install_with_status as _install_fa

    _install_fa("fastapi")
    from fastapi import Depends, FastAPI, Request

from ..env_utils import env_get
from ..runtime.memory_access import (
    MemoryAccessContext,
    MemoryAccessError,
    ScopedMemoryStore,
)
from ..runtime.memory_scope import resolve_server_workspace_project
from ..runtime.memory_store import MemoryStoreConflictError, open_memory_store
from ..runtime.project_access import ProjectAccessPolicy
from ..tools import long_memory as _long_memory
from .errors import A2AHttpError

PRINCIPAL_ENV = "UAGENT_A2A_MEMORY_PRINCIPAL"
_PROJECT_ENV = "UAGENT_MEMORY_PROJECT"


def _configured_principal() -> str:
    """The principal this server acts as, or "" when not configured."""
    return str(env_get(PRINCIPAL_ENV, "") or "").strip()


def _bound_project() -> str:
    """The server-side project binding, mirroring ``web_impl``.

    The configured ``UAGENT_MEMORY_PROJECT`` wins; otherwise the
    server workspace project is the fallback, as in
    ``_workspace_default_project`` for identities without a session
    binding. "" means this server has no binding at all.
    """
    configured = str(env_get(_PROJECT_ENV, "") or "").strip()
    if configured:
        return configured
    return resolve_server_workspace_project()


def _open_store():
    """The V3 memory store, with the Web store's SQLite requirement."""
    if not _long_memory.is_sqlite_backend():
        raise RuntimeError("Memory V3 Web API requires SQLite memory")
    return open_memory_store(_long_memory._sqlite_path())


def _personal_scoped(principal: str, *, role: str):
    """Open the store and build the configured principal's scope.

    The ``web_impl`` ``_personal_store`` chain with the session-only
    steps (OIDC session project, project-context cookie, private
    rooms, directory-policy sync) left out: what remains is the
    server binding plus the policy's own membership check.
    """
    store = _open_store()
    try:
        project_id = _bound_project()
        if not project_id:
            raise MemoryAccessError("server project binding is required")
        ProjectAccessPolicy(store).require_access(principal, project_id, role)
        scoped = ScopedMemoryStore(
            store,
            MemoryAccessContext(
                principal_id=principal,
                project_id=project_id,
                authenticated=True,
                private_session=True,
            ),
        )
        return store, scoped
    except Exception:
        store.close()
        raise


async def _execute(operation: Callable[[], Any]) -> Any:
    """Run one store operation off the event loop, mapping errors.

    The mapping mirrors the Web ``_memory_error`` split. The
    conflict check comes before ``RuntimeError`` because
    ``MemoryStoreConflictError`` is a ``RuntimeError`` subclass.
    """
    try:
        return await asyncio.to_thread(operation)
    except A2AHttpError:
        raise
    except MemoryAccessError as exc:
        raise A2AHttpError(
            status_code=403, code="PERMISSION_DENIED", message=str(exc)
        ) from None
    except MemoryStoreConflictError as exc:
        raise A2AHttpError(status_code=409, code="CONFLICT", message=str(exc)) from None
    except ValueError as exc:
        raise A2AHttpError(
            status_code=400, code="INVALID_ARGUMENT", message=str(exc)
        ) from None
    except RuntimeError as exc:
        raise A2AHttpError(status_code=500, code="INTERNAL", message=str(exc)) from None
    except Exception as exc:
        # The Web mapping's fall-through: anything else is a 500
        # carrying the error's own message.
        raise A2AHttpError(status_code=500, code="INTERNAL", message=str(exc)) from None


async def _json_body(request: Request) -> dict[str, Any]:
    """Parse a JSON object body, with the AG-UI endpoints' 400."""
    try:
        body = await request.json()
    except Exception:
        raise A2AHttpError(
            status_code=400,
            code="INVALID_ARGUMENT",
            message="Invalid JSON body.",
        ) from None
    if not isinstance(body, dict):
        raise A2AHttpError(
            status_code=400,
            code="INVALID_ARGUMENT",
            message="Invalid JSON body.",
        )
    return body


def _expected_revision(body: dict[str, Any]) -> int:
    """The body's revision claim, parsed as the Web routes parse it."""
    return int(body.get("expected_revision", 0))


def _list_own(principal: str) -> dict[str, Any]:
    store, scoped = _personal_scoped(principal, role="viewer")
    try:
        memories = [
            record for record in scoped.records() if not record.get("shared_reference")
        ]
        return {"ok": True, "memories": memories}
    finally:
        store.close()


def _append(principal: str, note: str) -> dict[str, Any]:
    store, scoped = _personal_scoped(principal, role="editor")
    try:
        return {"ok": True, "memory": scoped.append(note)}
    finally:
        store.close()


def _update(
    principal: str, memory_id: str, note: str, expected_revision: int
) -> dict[str, Any]:
    store, scoped = _personal_scoped(principal, role="editor")
    try:
        memory = scoped.update(memory_id, note, expected_revision=expected_revision)
        return {"ok": True, "memory": memory}
    finally:
        store.close()


def _forget(principal: str, memory_id: str, expected_revision: int) -> dict[str, Any]:
    store, scoped = _personal_scoped(principal, role="editor")
    try:
        scoped.forget(memory_id, expected_revision=expected_revision)
        return {"ok": True}
    finally:
        store.close()


def _list_grants(principal: str, memory_id: str) -> dict[str, Any]:
    store, scoped = _personal_scoped(principal, role="viewer")
    try:
        return {"ok": True, "grants": scoped.list_grants(memory_id)}
    finally:
        store.close()


def _share(
    principal: str, memory_id: str, grantee: str, expected_revision: int
) -> dict[str, Any]:
    store, scoped = _personal_scoped(principal, role="editor")
    try:
        grant_id = scoped.share(memory_id, grantee, expected_revision=expected_revision)
        return {"ok": True, "grant_id": grant_id}
    finally:
        store.close()


def _revoke(principal: str, memory_id: str, grant_id: str) -> dict[str, Any]:
    store, scoped = _personal_scoped(principal, role="editor")
    try:
        scoped.revoke(memory_id, grant_id)
        return {"ok": True}
    finally:
        store.close()


def _list_shared(principal: str) -> dict[str, Any]:
    store, scoped = _personal_scoped(principal, role="viewer")
    try:
        memories = [
            record for record in scoped.records() if record.get("shared_reference")
        ]
        return {"ok": True, "memories": memories}
    finally:
        store.close()


def _get_shared(principal: str, memory_id: str) -> dict[str, Any]:
    store, scoped = _personal_scoped(principal, role="viewer")
    try:
        memory = scoped.get(memory_id)
        if not memory or not memory.get("shared_reference"):
            raise A2AHttpError(
                status_code=404, code="NOT_FOUND", message="memory not found"
            )
        return {"ok": True, "memory": memory}
    finally:
        store.close()


def _list_projects(principal: str) -> dict[str, Any]:
    """The configured principal's projects, mirroring ``/api/me/projects``.

    A configured ``UAGENT_MEMORY_PROJECT`` binding narrows the list
    to that project (with the policy's viewer check, as on the Web
    side); otherwise the list is the principal's active memberships
    -- every active project for a global admin -- and the workspace
    project is reported as the binding only when the principal can
    actually view it.
    """
    store = _open_store()
    try:
        policy = ProjectAccessPolicy(store)
        configured = str(env_get(_PROJECT_ENV, "") or "").strip()
        if configured:
            policy.require_access(principal, configured, "viewer")
            return {
                "ok": True,
                "projects": [configured],
                "bound_project": configured,
            }
        bound = resolve_server_workspace_project()
        if bound and not policy.can_access(principal, bound, "viewer"):
            bound = ""
        if policy.is_global_admin(principal):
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
                (principal,),
            ).fetchall()
        return {
            "ok": True,
            "projects": [str(row["project_id"]) for row in rows],
            "bound_project": bound,
        }
    finally:
        store.close()


def register_agui_me_memories_routes(
    app: FastAPI, *, bearer_auth: Callable[..., Any]
) -> bool:
    """Register the Memory V3 endpoints on the A2A app.

    Returns False (and registers nothing) when no principal is
    configured: the surface exists only when the operator has named
    the principal this server acts as. ``bearer_auth`` is the
    server's ``require_bearer_auth`` dependency, passed in by
    ``build_app`` so these routes use the exact object the other
    AG-UI routes use. The store helpers do SQLite I/O, so they run
    off the event loop.
    """
    principal = _configured_principal()
    if not principal:
        return False

    @app.get("/agui/me/memories")
    async def agui_me_get_memories(_auth: Any = Depends(bearer_auth)):
        return await _execute(lambda: _list_own(principal))

    @app.post("/agui/me/memories")
    async def agui_me_add_memory(request: Request, _auth: Any = Depends(bearer_auth)):
        body = await _json_body(request)
        note = str(body.get("note", ""))
        return await _execute(lambda: _append(principal, note))

    @app.put("/agui/me/memories/{memory_id}")
    async def agui_me_update_memory(
        memory_id: str, request: Request, _auth: Any = Depends(bearer_auth)
    ):
        body = await _json_body(request)
        note = str(body.get("note", ""))
        return await _execute(
            lambda: _update(principal, memory_id, note, _expected_revision(body))
        )

    @app.delete("/agui/me/memories/{memory_id}")
    async def agui_me_delete_memory(
        memory_id: str, request: Request, _auth: Any = Depends(bearer_auth)
    ):
        body = await _json_body(request)
        return await _execute(
            lambda: _forget(principal, memory_id, _expected_revision(body))
        )

    @app.get("/agui/me/memories/{memory_id}/grants")
    async def agui_me_list_grants(memory_id: str, _auth: Any = Depends(bearer_auth)):
        return await _execute(lambda: _list_grants(principal, memory_id))

    @app.post("/agui/me/memories/{memory_id}/grants")
    async def agui_me_share_memory(
        memory_id: str, request: Request, _auth: Any = Depends(bearer_auth)
    ):
        body = await _json_body(request)
        grantee = str(body.get("grantee_principal_id", ""))
        return await _execute(
            lambda: _share(principal, memory_id, grantee, _expected_revision(body))
        )

    @app.delete("/agui/me/memories/{memory_id}/grants/{grant_id}")
    async def agui_me_revoke_grant(
        memory_id: str,
        grant_id: str,
        request: Request,
        _auth: Any = Depends(bearer_auth),
    ):
        await _json_body(request)
        return await _execute(lambda: _revoke(principal, memory_id, grant_id))

    @app.get("/agui/me/shared-memories")
    async def agui_me_get_shared_memories(_auth: Any = Depends(bearer_auth)):
        return await _execute(lambda: _list_shared(principal))

    @app.get("/agui/me/shared-memories/{memory_id}")
    async def agui_me_get_shared_memory(
        memory_id: str, _auth: Any = Depends(bearer_auth)
    ):
        return await _execute(lambda: _get_shared(principal, memory_id))

    @app.get("/agui/me/projects")
    async def agui_me_get_projects(_auth: Any = Depends(bearer_auth)):
        return await _execute(lambda: _list_projects(principal))

    return True
