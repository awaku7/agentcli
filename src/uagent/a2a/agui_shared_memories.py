"""AG-UI project-shared and room memory endpoints: Memory V3 over A2A.

The remaining two shelves of the Web server's principal-scoped
memory surface, next to the personal shelf in
``a2a/agui_me_memories.py`` (``/api/me/*``): project-shared
memories (``/api/projects/{project_id}/memories`` in
``web_impl/routes_api.py``) and room memories
(``/api/rooms/{room_id}/memories``), exposed here as well so SDK
clients can reach the same shelves the multi-user Web UI uses:

- ``GET`` / ``POST /agui/projects/{project_id}/memories`` and
  ``PUT`` / ``DELETE
  /agui/projects/{project_id}/memories/{memory_id}``
  (revision-checked);
- ``GET`` / ``POST /agui/rooms/{room_id}/memories`` and
  ``PUT`` / ``DELETE /agui/rooms/{room_id}/memories/{memory_id}``
  (revision-checked).

Identity comes from server configuration only, exactly as for the
personal shelf: the principal is the one named by
``UAGENT_A2A_MEMORY_PRINCIPAL`` and the routes are not registered
at all when it is unset (fail-closed; requests 404 like the gate
being off). Project and room ids in the path are resource
identifiers, not identity. The project itself is the existing
server binding -- the ``UAGENT_MEMORY_PROJECT`` setting, else the
server workspace project -- mirroring ``web_impl``'s
``_project_id``: a project id in the path that does not match the
binding is refused with the Web side's own message, and the room
routes take their project from the binding alone (the Web routes
carry it in the query or body only to have it checked against the
same binding). A principal or project value carried by a request
never changes whose shelf is read or written.

The caveat of the personal shelf applies unchanged: with a
principal configured, the A2A bearer token effectively acts as
that principal -- a token holder can read and write the project
and room memories that principal may reach, under that
principal's name -- so the token must be guarded like that
person's credential.

Everything else is the Web surface's own machinery, reused rather
than reimplemented: project records go through
``ProjectMemoryService`` (its own viewer/editor checks run on
every operation), room records through ``RoomMemoryService``
behind the same chain ``web_impl``'s ``_room_service`` builds --
the project policy's access check for the requested role, the
room-to-project binding check, and the private-room owner check
with its activity touch -- and the room policy's own membership
checks inside the service (any room membership reads, editor or
admin writes, admin deletes anything, an editor deletes only its
own records). Memberships and room bindings are never created or
widened here: when the configured principal lacks the membership
(or is not a global admin via ``UAGENT_ADMIN_PRINCIPALS``), the
policy layer's refusal is the answer, and the operator must grant
access through the usual project/room administration. The Web
routes' directory-policy sync is not run, for the same reason as
on the personal shelf: it reconciles memberships from a session
identity's verified directory groups, which a configured principal
does not carry. Error mapping is the personal shelf's (the Web
``_memory_error`` split in this server's AIP-193 body: access
refusals 403, revision conflicts 409, invalid input 400, and the
SQLite-backend requirement surfaces with the Web store's own
message).

This surface does not itself change what A2A agent runs read:
run-side identity is the companion change
(``a2a/run_identity.py``), under which runs with a configured
principal use these same shelves. These endpoints are the
management window onto them.

The routes sit inside the AG-UI gate and the existing bearer auth.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

try:
    from fastapi import Depends, FastAPI, Request
except ImportError:
    from .._pip_auto import install_with_status as _install_fa

    _install_fa("fastapi")
    from fastapi import Depends, FastAPI, Request

from ..runtime.memory_access import MemoryAccessError
from ..runtime.project_access import ProjectAccessPolicy, ProjectMemoryService
from ..runtime.room_access import RoomAccessPolicy, RoomMemoryService
from .agui_me_memories import (
    _bound_project,
    _configured_principal,
    _execute,
    _expected_revision,
    _json_body,
    _open_store,
)


def _resolve_project(project_id: str) -> str:
    """The path project, checked against the server binding.

    ``web_impl``'s ``_project_id`` with the session fallbacks (OIDC
    session project, project-context cookie) replaced by this
    server's binding -- the same binding the personal shelf uses.
    A path project that is not the bound project is refused; the
    binding itself is never taken from the request.
    """
    bound = _bound_project()
    if not bound:
        raise MemoryAccessError("server project binding is required")
    project = str(project_id or "").strip()
    if project and project != bound:
        raise MemoryAccessError("project is not bound to this server context")
    return bound


def _project_service(principal: str, project_id: str):
    """Build the Web routes' project memory service for the principal.

    The ``web_impl`` ``_project_memory_service`` chain with the
    session-only steps (session identity, directory-policy sync)
    left out: what remains is the binding check plus the service,
    whose own role checks run per operation.
    """
    store = _open_store()
    try:
        resolved = _resolve_project(project_id)
        service = ProjectMemoryService(
            store,
            ProjectAccessPolicy(store),
            principal_id=principal,
            project_id=resolved,
        )
        return store, service
    except Exception:
        store.close()
        raise


def _room_service(principal: str, room_id: str, *, role: str):
    """Build the Web routes' room memory service for the principal.

    The ``web_impl`` ``_room_service`` chain with the session-only
    steps left out: the project is the server binding, and the
    project access check, the room binding check and the
    private-room owner check are the policies' own, in the Web
    routes' order.
    """
    store = _open_store()
    try:
        project_id = _bound_project()
        if not project_id:
            raise MemoryAccessError("server project binding is required")
        project_policy = ProjectAccessPolicy(store)
        project_policy.require_access(principal, project_id, role)
        project_policy.require_room_binding(project_id, room_id)
        room_policy = RoomAccessPolicy(store)
        if room_policy.private_room_owner(room_id) is not None:
            if not room_policy.is_private_room_for(principal, room_id):
                raise MemoryAccessError("private room access is not permitted")
            room_policy.touch_private_room(room_id)
        service = RoomMemoryService(
            store,
            room_policy,
            principal_id=principal,
            project_id=project_id,
            room_id=room_id,
        )
        return store, service
    except Exception:
        store.close()
        raise


def _list_project(principal: str, project_id: str) -> dict[str, Any]:
    store, service = _project_service(principal, project_id)
    try:
        return {"ok": True, "memories": service.records()}
    finally:
        store.close()


def _append_project(principal: str, project_id: str, note: str) -> dict[str, Any]:
    store, service = _project_service(principal, project_id)
    try:
        return {"ok": True, "memory": service.append(note)}
    finally:
        store.close()


def _update_project(
    principal: str, project_id: str, memory_id: str, note: str, expected_revision: int
) -> dict[str, Any]:
    store, service = _project_service(principal, project_id)
    try:
        memory = service.update(memory_id, note, expected_revision=expected_revision)
        return {"ok": True, "memory": memory}
    finally:
        store.close()


def _forget_project(
    principal: str, project_id: str, memory_id: str, expected_revision: int
) -> dict[str, Any]:
    store, service = _project_service(principal, project_id)
    try:
        service.forget(memory_id, expected_revision=expected_revision)
        return {"ok": True}
    finally:
        store.close()


def _list_room(principal: str, room_id: str) -> dict[str, Any]:
    store, service = _room_service(principal, room_id, role="viewer")
    try:
        return {"ok": True, "memories": service.records()}
    finally:
        store.close()


def _append_room(principal: str, room_id: str, note: str) -> dict[str, Any]:
    store, service = _room_service(principal, room_id, role="editor")
    try:
        return {"ok": True, "memory": service.append(note)}
    finally:
        store.close()


def _update_room(
    principal: str, room_id: str, memory_id: str, note: str, expected_revision: int
) -> dict[str, Any]:
    store, service = _room_service(principal, room_id, role="editor")
    try:
        memory = service.update(memory_id, note, expected_revision=expected_revision)
        return {"ok": True, "memory": memory}
    finally:
        store.close()


def _forget_room(
    principal: str, room_id: str, memory_id: str, expected_revision: int
) -> dict[str, Any]:
    store, service = _room_service(principal, room_id, role="editor")
    try:
        service.forget(memory_id, expected_revision=expected_revision)
        return {"ok": True}
    finally:
        store.close()


def register_agui_shared_memories_routes(
    app: FastAPI, *, bearer_auth: Callable[..., Any]
) -> bool:
    """Register the project/room memory endpoints on the A2A app.

    Returns False (and registers nothing) when no principal is
    configured, exactly as the personal-memory surface does: the
    surface exists only when the operator has named the principal
    this server acts as. ``bearer_auth`` is the server's
    ``require_bearer_auth`` dependency, passed in by ``build_app``
    so these routes use the exact object the other AG-UI routes
    use. The store helpers do SQLite I/O, so they run off the event
    loop.
    """
    principal = _configured_principal()
    if not principal:
        return False

    @app.get("/agui/projects/{project_id}/memories")
    async def agui_project_get_memories(
        project_id: str, _auth: Any = Depends(bearer_auth)
    ):
        return await _execute(lambda: _list_project(principal, project_id))

    @app.post("/agui/projects/{project_id}/memories")
    async def agui_project_add_memory(
        project_id: str, request: Request, _auth: Any = Depends(bearer_auth)
    ):
        body = await _json_body(request)
        note = str(body.get("note", ""))
        return await _execute(lambda: _append_project(principal, project_id, note))

    @app.put("/agui/projects/{project_id}/memories/{memory_id}")
    async def agui_project_update_memory(
        project_id: str,
        memory_id: str,
        request: Request,
        _auth: Any = Depends(bearer_auth),
    ):
        body = await _json_body(request)
        note = str(body.get("note", ""))
        return await _execute(
            lambda: _update_project(
                principal, project_id, memory_id, note, _expected_revision(body)
            )
        )

    @app.delete("/agui/projects/{project_id}/memories/{memory_id}")
    async def agui_project_delete_memory(
        project_id: str,
        memory_id: str,
        request: Request,
        _auth: Any = Depends(bearer_auth),
    ):
        body = await _json_body(request)
        return await _execute(
            lambda: _forget_project(
                principal, project_id, memory_id, _expected_revision(body)
            )
        )

    @app.get("/agui/rooms/{room_id}/memories")
    async def agui_room_get_memories(room_id: str, _auth: Any = Depends(bearer_auth)):
        return await _execute(lambda: _list_room(principal, room_id))

    @app.post("/agui/rooms/{room_id}/memories")
    async def agui_room_add_memory(
        room_id: str, request: Request, _auth: Any = Depends(bearer_auth)
    ):
        body = await _json_body(request)
        note = str(body.get("note", ""))
        return await _execute(lambda: _append_room(principal, room_id, note))

    @app.put("/agui/rooms/{room_id}/memories/{memory_id}")
    async def agui_room_update_memory(
        room_id: str,
        memory_id: str,
        request: Request,
        _auth: Any = Depends(bearer_auth),
    ):
        body = await _json_body(request)
        note = str(body.get("note", ""))
        return await _execute(
            lambda: _update_room(
                principal, room_id, memory_id, note, _expected_revision(body)
            )
        )

    @app.delete("/agui/rooms/{room_id}/memories/{memory_id}")
    async def agui_room_delete_memory(
        room_id: str,
        memory_id: str,
        request: Request,
        _auth: Any = Depends(bearer_auth),
    ):
        body = await _json_body(request)
        return await _execute(
            lambda: _forget_room(
                principal, room_id, memory_id, _expected_revision(body)
            )
        )

    return True
