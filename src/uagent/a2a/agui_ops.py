"""AG-UI operations endpoints: tools-enabled toggle and session logs.

Phase 2 of the SDK Web-parity work: SDK clients talk to this A2A
server, not the Web server, so two more Web UI surfaces are exposed
here, mirroring their Web endpoints:

- ``GET /agui/tools-enabled`` / ``POST /agui/tools-enabled`` mirror
  ``/api/tools-enabled``: the process-wide ``core.tools_enabled``
  flag that decides whether tools are sent to the LLM. The flag is
  the same one this server's own turns read on every round, so the
  state meaning is identical. Two Web behaviors translate as
  follows. The busy rejection: the Web side checks its worker pool;
  here a change is rejected with 409 while any turn is in flight in
  this process -- an AG-UI run that has not reached its terminal
  event (a run parked on a human_ask answer included, since its
  turn resumes) or an A2A task in an active status. The Web side's
  room skill-catalog refresh has no counterpart here: AG-UI turns
  rebuild their initial messages on every run and history replay
  carries only user/assistant messages, so no stored catalog can go
  stale; the new flag value simply applies from the next run. One
  A2A-only precondition, tied to the sandbox mode: in the default
  ``off`` mode a turn's tools run on the Host, so enabling always
  goes through. In an opted-in sandbox mode (``auto`` / ``mxc``) a
  Remote turn's tools run only through the MXC sandbox backend,
  which the lifespan initializes only when the server starts with
  tools enabled. Enabling tools while no compliant backend is
  installed (the server was started with ``--no-use-tool`` /
  ``UAGENT_USE_TOOL=0``) is therefore rejected with 409 instead of
  reporting a success whose sandbox tools would all be denied; the
  error says a restart with tools enabled is required. Disabling
  tools never needs the backend and always goes through (subject
  to the busy check).
- ``GET /agui/logs`` mirrors ``/api/logs``: the paginated session
  listing (``page`` / ``per_page`` / ``q``) with the same envelope
  and item shape, from the same sources -- the SQLite session store
  (opened the same ad-hoc way the task-artifact endpoints open it;
  A2A turns attach to that store per turn) or, without it, the
  JSONL log files. The Web endpoint filters by principal; this
  server has a single-token model, so the bearer token is the
  credential and the listing is the local-equivalent unfiltered
  one. One difference from the Web file branch: the Web endpoint
  excludes its live session's log file, but this server does not
  rotate ``core.LOG_FILE`` between tasks -- in JSONL mode (or with
  the session store disabled) every A2A turn appends to that one
  file, so excluding it would hide all of the server's activity;
  the file listing therefore includes the current file. Log
  *content* preview endpoints and live log streaming are not part
  of this surface.

The routes sit inside the AG-UI gate and the existing bearer auth.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Callable
from typing import Any

try:
    from fastapi import Depends, FastAPI, Request
except ImportError:
    from .._pip_auto import install_with_status as _install_fa

    _install_fa("fastapi")
    from fastapi import Depends, FastAPI, Request

from .agui import active_runs_by_thread
from .errors import A2AHttpError
from .task_store import TaskStatus

# The task store's own active set (task_store._ACTIVE_STATUSES): a
# turn runs in exactly these statuses. INPUT_REQUIRED is not busy --
# no turn is held open while a task waits for its answer, so a
# toggle then is no different from a toggle between turns.
_ACTIVE_TASK_STATUSES = (
    TaskStatus.IN_PROGRESS.value,
    TaskStatus.CANCEL_REQUESTED.value,
)

_BUSY_MESSAGE = (
    "Cannot change tools-enabled while busy. " "Wait for the current task to complete."
)

_SANDBOX_UNAVAILABLE_MESSAGE = (
    "Cannot enable tools: the sandbox backend was not initialized "
    "at startup (this server was started with tools disabled). "
    "Restart the server with tools enabled "
    "(--use-tool or UAGENT_USE_TOOL=1) to enable tools."
)


def _a2a_sandbox_mode() -> str:
    """The server's resolved sandbox mode (published by build_app)."""
    try:
        from .. import core

        return str(getattr(core, "a2a_sandbox_mode", "off") or "off")
    except Exception:
        return "off"


def _tools_enable_allowed() -> bool:
    """Whether enabling tools can take effect in the current mode.

    In the default ``off`` mode the tools run on the Host, so
    enabling always works. In an opted-in sandbox mode the tools
    run only through the MXC backend the lifespan initialized at
    startup, so enabling requires that backend to be ready.
    """
    if _a2a_sandbox_mode() == "off":
        return True
    return _sandbox_backend_ready()


def _sandbox_backend_ready() -> bool:
    """Whether a compliant MXC sandbox backend is installed.

    Mirrors the lifespan's validation in ``a2a/server.py``: a
    session manager must be installed and its capabilities must
    satisfy the Remote profile's minimum (including the VM
    acceptance evidence when a VM minimum is configured). A server
    started with tools disabled never initializes a manager, so
    this is False there until a restart.
    """
    try:
        from ..runtime.execution_broker import (
            IsolationLevel,
            SecurityProfile,
            required_sandbox_capabilities,
        )
        from ..runtime.mxc_backend import current_session_manager

        manager = current_session_manager()
        if manager is None:
            return False
        capabilities = getattr(manager, "capabilities", None)
        if capabilities is None:
            return False
        minimum, required = required_sandbox_capabilities(SecurityProfile.REMOTE)
        if not capabilities.satisfies(minimum_isolation=minimum, required=required):
            return False
        if minimum >= IsolationLevel.VM and not capabilities.remote_acceptance_passed:
            return False
        return True
    except Exception:
        return False


def _any_turn_active(store: Any) -> bool:
    """Whether a turn is in flight in this process (see module docstring)."""
    if active_runs_by_thread():
        return True
    _page, total, _next = store.list_page(
        limit=1, internal_statuses=_ACTIVE_TASK_STATUSES
    )
    return total > 0


def _file_log_summary(path: str, limit: int = 120) -> str:
    """Return an existing log summary, falling back to the first user message.

    Mirrors the Web endpoint's helper of the same job
    (``web_impl.routes_api``); that module builds the whole Web app
    at import, so the A2A side cannot import the helper itself.
    """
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


def _logs_envelope(items: list[dict[str, Any]], page: int, per_page: int) -> dict:
    """Slice ``items`` into the Web endpoint's listing envelope."""
    per_page = max(1, per_page)
    total = len(items)
    total_pages = max(1, (total + per_page - 1) // per_page)
    page = max(1, min(page, total_pages))
    start = (page - 1) * per_page
    return {
        "ok": True,
        "logs": items[start : start + per_page],
        "total": total,
        "page": page,
        "per_page": per_page,
        "total_pages": total_pages,
    }


def _session_store_items(search_term: str) -> list[dict[str, Any]] | None:
    """Listing items from the SQLite session store, or None when unused.

    None means the caller falls back to the JSONL log files, exactly
    like the Web endpoint: the store branch applies only when the
    session backend is sqlite and a store is available.
    """
    if os.environ.get("UAGENT_SESSION_BACKEND", "sqlite").strip().lower() != "sqlite":
        return None
    from ..runtime.session_store import SessionStore

    store = SessionStore.from_environment()
    if store is None:
        return None
    try:
        rows = store.list_sessions()
        if search_term:
            rows = [
                row
                for row in rows
                if search_term
                in " ".join(
                    str(row.get(key) or "")
                    for key in ("summary", "first_message", "project", "session_id")
                ).casefold()
            ]
        items = []
        for row in rows:
            state = store.latest_response_state(row["session_id"])
            items.append(
                {
                    "path": row["session_id"],
                    "name": row["session_id"],
                    "room_id": row.get("room_id") or "",
                    "project": row.get("project"),
                    "entry_point": row.get("entry_point"),
                    "summary": row.get("summary") or "",
                    "first_message": row.get("first_message") or "",
                    "last_message": row.get("last_message") or "",
                    "size": 0,
                    # Session history is ordered by last_used_at; expose
                    # that same timestamp so the listing reflects the
                    # latest use (as the Web endpoint does).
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
        return items
    finally:
        store.close()


def _file_items(search_term: str) -> list[dict[str, Any]]:
    """Listing items from the JSONL log files (the Web endpoint's fallback)."""
    from .. import core

    items: list[dict[str, Any]] = []
    # Include the current log file (unlike the Web endpoint): this
    # server never rotates core.LOG_FILE between tasks, so in JSONL
    # mode it holds every A2A turn this process has run -- excluding
    # it would return an empty listing until the server restarts.
    for path in core.find_log_files(exclude_current=False):
        try:
            st = os.stat(path)
            item: dict[str, Any] = {
                "path": path,
                "name": os.path.basename(path),
                "summary": _file_log_summary(path),
                "size": st.st_size,
                "mtime": st.st_mtime,
            }
            state_records = core.read_responses_state_records(path)
            latest_state = state_records[-1] if state_records else None
            item.update(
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
            items.append(item)
        except Exception:
            pass
    if search_term:
        items = [
            item
            for item in items
            if search_term
            in " ".join(
                str(item.get(key) or "") for key in ("summary", "name", "path")
            ).casefold()
        ]
    # Sort by mtime descending, like the Web endpoint.
    items.sort(key=lambda x: x.get("mtime", 0) or 0, reverse=True)
    return items


def _list_log_items(q: str) -> list[dict[str, Any]]:
    search_term = q.strip().casefold()
    items = _session_store_items(search_term)
    if items is not None:
        return items
    return _file_items(search_term)


def register_agui_ops_routes(
    app: FastAPI, *, bearer_auth: Callable[..., Any], store: Any
) -> None:
    """Register the tools-enabled and logs endpoints on the A2A app.

    ``bearer_auth`` is the server's ``require_bearer_auth`` dependency
    and ``store`` its task store; ``build_app`` passes both in so
    these routes use the exact objects the other AG-UI routes use.
    """

    @app.get("/agui/tools-enabled")
    async def agui_get_tools_enabled(_auth: Any = Depends(bearer_auth)):
        from .. import core

        return {"enabled": bool(getattr(core, "tools_enabled", True))}

    @app.post("/agui/tools-enabled")
    async def agui_set_tools_enabled(
        request: Request, _auth: Any = Depends(bearer_auth)
    ):
        from .. import core

        # The busy check reads the task store; keep it off the event
        # loop. The check and the flag write are not atomic -- the
        # Web endpoint has the same shape (a flag read, then a write);
        # a turn starting in between simply reads the flag per round.
        if await asyncio.to_thread(_any_turn_active, store):
            raise A2AHttpError(status_code=409, code="CONFLICT", message=_BUSY_MESSAGE)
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
        enabled = bool(body.get("enabled", True))
        if enabled and not _tools_enable_allowed():
            # In an opted-in sandbox mode, the flag alone would
            # advertise tools whose sandbox execution is then denied
            # on every call (no backend was initialized at startup);
            # fail closed with the restart the operator actually
            # needs, and leave the flag off.
            raise A2AHttpError(
                status_code=409,
                code="FAILED_PRECONDITION",
                message=_SANDBOX_UNAVAILABLE_MESSAGE,
            )
        core.tools_enabled = enabled
        state = "ON" if enabled else "OFF"
        return {
            "ok": True,
            "enabled": enabled,
            "message": f"Tool sending to LLM is now {state}",
        }

    @app.get("/agui/logs")
    async def agui_get_logs(
        page: int = 1,
        per_page: int = 15,
        q: str = "",
        _auth: Any = Depends(bearer_auth),
    ):
        # The listing scans the session store or the log files; keep
        # it off the event loop.
        items = await asyncio.to_thread(_list_log_items, q)
        return _logs_envelope(items, page, per_page)
