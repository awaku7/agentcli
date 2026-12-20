"""AG-UI settings endpoints: the ``UAGENT_*`` settings catalog over A2A.

Phase 1 of the SDK Web-parity work: SDK clients talk to this A2A
server, not the Web server, so the settings surface the Web UI got
in PR #792 is exposed here as well:

- ``GET /agui/settings`` returns the catalog plus current values;
- ``POST /agui/settings`` changes one value (``{"name", "value"}``;
  a ``null`` value unsets the setting).

Both surfaces share one implementation: the catalog derivation and
the validate-and-save path live in ``web_impl.settings_catalog``
(its imports are not Web-specific), so the A2A side holds no copy
and the two cannot drift. Secret values never leave the server on
reads (the catalog reports only ``is_set`` for them) and writes are
write-only, exactly as on the Web endpoint.

The routes sit inside the AG-UI gate and the existing bearer auth.
The A2A server has a single-token model, so the bearer token is the
credential; the Web side's admin-principal requirement for catalog
writes has no finer equivalent here.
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

from ..web_impl.settings_catalog import (
    SettingValidationError,
    apply_setting,
    build_catalog,
)
from .errors import A2AHttpError


def register_agui_settings_routes(
    app: FastAPI, *, bearer_auth: Callable[..., Any]
) -> None:
    """Register the settings endpoints on the A2A app.

    ``bearer_auth`` is the server's ``require_bearer_auth`` dependency,
    passed in by ``build_app`` so these routes use the exact object
    the other AG-UI routes use.
    """

    @app.get("/agui/settings")
    async def agui_get_settings(_auth: Any = Depends(bearer_auth)):
        # The first catalog build scans the source tree for setting
        # hints; keep it (and the save below) off the event loop.
        settings = await asyncio.to_thread(build_catalog)
        return {"ok": True, "settings": settings}

    @app.post("/agui/settings")
    async def agui_set_setting(request: Request, _auth: Any = Depends(bearer_auth)):
        # Body handling mirrors the Web endpoint (POST
        # /api/settings/catalog): same failures, same messages; only
        # the error body shape follows this server's AIP-193 form.
        try:
            body = await request.json()
        except Exception:
            raise A2AHttpError(
                status_code=400,
                code="INVALID_ARGUMENT",
                message="Invalid JSON body.",
            ) from None
        if not isinstance(body, dict) or not isinstance(body.get("name"), str):
            raise A2AHttpError(
                status_code=400,
                code="INVALID_ARGUMENT",
                message="A setting name is required.",
            )
        try:
            # apply_setting serializes the whole mutation / save /
            # rollback sequence in the shared catalog layer, so
            # overlapping requests dispatched to worker threads here
            # cannot race each other (or a concurrent catalog read).
            entry = await asyncio.to_thread(
                apply_setting, body["name"], body.get("value")
            )
        except SettingValidationError as exc:
            raise A2AHttpError(
                status_code=400, code="INVALID_ARGUMENT", message=str(exc)
            ) from None
        except Exception as exc:
            raise A2AHttpError(
                status_code=500,
                code="INTERNAL",
                message=f"Failed to save setting: {exc}",
            ) from None
        return {"ok": True, "setting": entry}
