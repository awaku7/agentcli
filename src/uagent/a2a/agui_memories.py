"""AG-UI memory endpoints: long-term memory CRUD over A2A.

Phase 3 of the SDK Web-parity work: SDK clients talk to this A2A
server, not the Web server, so the memory surface is exposed here
as well:

- ``GET /agui/memories`` lists the long-term memory entries;
- ``POST /agui/memories`` appends one entry (``{"note"}``);
- ``PUT /agui/memories/{memory_id}`` replaces one entry's text;
- ``DELETE /agui/memories/{memory_id}`` forgets one entry.

The store and the semantics are the Web UI's local-mode memory
surface (``/api/memories`` in ``web_impl/routes_api.py``): both go
through ``tools.long_memory``, the local (unscoped) layer over the
SQLite store (or the JSONL file when configured that way). That
layer opens the store fresh on every call -- there is no record
cache -- so this server reads and writes exactly the records the
CLI, the agent tools and the local Web UI see, and a write made
here is visible to any of them on its next read. Deletes run the
same forget propagation the tools use (the runtime invalidation in
``runtime.memory_forget``), so this process stops projecting a
forgotten entry just like a forget issued anywhere else; another
already-running process's in-flight snapshot is not invalidated
(the generation counter is per-process), which is the same caveat
the Web endpoint's mutations have today.

Two deliberate differences from the Web endpoint, both following
the design memo for this phase:

- Entries are addressed by ``memory_id``, not by the Web list
  index. Records carry a stable ``memory_id`` -- a pre-migration
  JSONL row that has none yet is assigned its deterministic legacy
  id by the shared layer when it is listed here (and that id is
  persisted, so the by-id helpers below resolve it) -- and the
  by-id helpers used here are the same ones the agent's own
  memory tools call; an index would shift under the client
  whenever any entry is added or forgotten. The list items keep
  the Web shape (``idx`` / ``ts`` / ``datetime`` / ``note``) and
  additionally carry ``memory_id`` so clients can address entries.
- A replace reports the store layer's screening outcome
  distinctly: an over-long or credential-looking note is a 400
  here, where the Web index path collapses every failure of the
  same underlying update into its 404. Appends keep the Web
  behavior exactly (the append path performs no such screening).

The Web server's other memory surface, ``/api/me/memories`` (the
principal/project-scoped store with revisions and grants), is its
multi-user machinery and is out of scope for this server, exactly
like OIDC, projects and private rooms: this server has a
single-token model, so the bearer token is the credential and
these endpoints operate on the local store, the local-mode
equivalent. Mutation responses mirror ``/api/memories``
(``{"ok": true}``); errors use this server's AIP-193 body, with
the Web endpoint's messages where it has them.

The routes sit inside the AG-UI gate and the existing bearer auth.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Any

try:
    from fastapi import Depends, FastAPI, Request
except ImportError:
    from .._pip_auto import install_with_status as _install_fa

    _install_fa("fastapi")
    from fastapi import Depends, FastAPI, Request

from ..tools import long_memory as _long_memory
from .errors import A2AHttpError

_NOT_FOUND_MESSAGE = "no active memory with that memory_id"
_SECRET_MESSAGE = (
    "note looks like it contains a credential; "
    "credentials must not be stored in memory"
)
_TOO_LONG_MESSAGE = "note is too long; keep it to one concise note"


def _memory_item(index: int, record: dict[str, Any]) -> dict[str, Any]:
    """One list item: the Web ``/api/memories`` shape plus the id."""
    ts = record.get("ts")
    if isinstance(ts, (int, float)):
        dt = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))
    else:
        dt = None
    return {
        "idx": index,
        "memory_id": str(record.get("memory_id") or ""),
        "ts": ts,
        "datetime": dt,
        "note": str(record.get("note", "")),
    }


def _list_memories() -> list[dict[str, Any]]:
    try:
        # The with-ids load resolves (and persists) a stable id for
        # legacy JSONL rows that have none, so every listed entry is
        # addressable through the PUT/DELETE routes below.
        records = _long_memory.load_long_memory_records_with_ids()
    except _long_memory.MemoryLoadError as exc:
        # The Web endpoint reports an unreadable store as 503 with
        # this message and the error type alongside; the AIP-193
        # body carries the type in the ErrorInfo metadata.
        raise A2AHttpError(
            status_code=503,
            code="UNAVAILABLE",
            message="memory_unavailable",
            details={"error_type": type(exc).__name__},
        ) from None
    return [_memory_item(index, record) for index, record in enumerate(records)]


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


def _note_from(body: dict[str, Any]) -> str:
    """The validated note text, with the Web endpoint's 400."""
    note = str(body.get("note", "")).strip()
    if not note:
        raise A2AHttpError(
            status_code=400,
            code="INVALID_ARGUMENT",
            message="note is required",
        )
    return note


def register_agui_memories_routes(
    app: FastAPI, *, bearer_auth: Callable[..., Any]
) -> None:
    """Register the memory endpoints on the A2A app.

    ``bearer_auth`` is the server's ``require_bearer_auth``
    dependency, passed in by ``build_app`` so these routes use the
    exact object the other AG-UI routes use. The store helpers do
    file/SQLite I/O, so they run off the event loop.
    """

    @app.get("/agui/memories")
    async def agui_get_memories(_auth: Any = Depends(bearer_auth)):
        memories = await asyncio.to_thread(_list_memories)
        return {"ok": True, "memories": memories}

    @app.post("/agui/memories")
    async def agui_add_memory(request: Request, _auth: Any = Depends(bearer_auth)):
        note = _note_from(await _json_body(request))
        if _long_memory.looks_like_secret(note):
            raise A2AHttpError(
                status_code=400,
                code="INVALID_ARGUMENT",
                message=_SECRET_MESSAGE,
            )
        saved = await asyncio.to_thread(_long_memory.append_long_memory, note)
        if not saved:
            raise A2AHttpError(
                status_code=500,
                code="INTERNAL",
                message="Failed to save memory.",
            )
        return {"ok": True}

    @app.put("/agui/memories/{memory_id}")
    async def agui_update_memory(
        memory_id: str, request: Request, _auth: Any = Depends(bearer_auth)
    ):
        note = _note_from(await _json_body(request))
        result = await asyncio.to_thread(
            _long_memory.update_long_memory_by_id, memory_id, note
        )
        if result.get("saved"):
            return {"ok": True}
        reason = result.get("reason")
        if reason == "not_found":
            raise A2AHttpError(
                status_code=404,
                code="NOT_FOUND",
                message=_NOT_FOUND_MESSAGE,
            )
        if reason == "secret":
            raise A2AHttpError(
                status_code=400,
                code="INVALID_ARGUMENT",
                message=_SECRET_MESSAGE,
            )
        if reason == "too_long":
            raise A2AHttpError(
                status_code=400,
                code="INVALID_ARGUMENT",
                message=_TOO_LONG_MESSAGE,
            )
        # "empty" cannot reach here (the note is validated above);
        # anything else is a store failure.
        raise A2AHttpError(
            status_code=500,
            code="INTERNAL",
            message="Failed to update memory.",
        )

    @app.delete("/agui/memories/{memory_id}")
    async def agui_delete_memory(memory_id: str, _auth: Any = Depends(bearer_auth)):
        # The by-id delete reports only success/failure, so resolve
        # the target first to tell "not found" apart from a store
        # failure -- the same split the delete memory tool makes.
        target = await asyncio.to_thread(
            _long_memory.find_deletable_long_memory_by_id, memory_id
        )
        if target is None:
            raise A2AHttpError(
                status_code=404,
                code="NOT_FOUND",
                message=_NOT_FOUND_MESSAGE,
            )
        deleted = await asyncio.to_thread(
            _long_memory.delete_long_memory_by_id, memory_id
        )
        if not deleted:
            raise A2AHttpError(
                status_code=500,
                code="INTERNAL",
                message="Failed to delete memory.",
            )
        return {"ok": True}
