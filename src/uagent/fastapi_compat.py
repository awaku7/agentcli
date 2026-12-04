"""Shared FastAPI construction helpers.

FastAPI 0.165 added native OpenTelemetry telemetry. When an OTEL provider
is configured (uag's own observability backend configures one), its ASGI
middleware calls ``opentelemetry._logs.get_logger()`` with positional
arguments that opentelemetry-api 1.46 no longer accepts, so every request
raises TypeError. uag does not use FastAPI's native telemetry, so its apps
are built with it fully disabled. FastAPI older than 0.165 has no
``telemetry`` parameter (and no native telemetry), so the argument is only
passed when the installed FastAPI supports it.
"""

from __future__ import annotations

import inspect

from fastapi import FastAPI

_TELEMETRY_OFF = {
    "tracing": False,
    "metrics": False,
    "logs": False,
    "operation_spans": False,
}


def telemetry_off_kwargs() -> dict:
    """Return kwargs that disable FastAPI's native telemetry.

    The result is ``{"telemetry": {...}}`` on FastAPI versions that accept
    the parameter, and an empty dict on older versions.
    """
    if "telemetry" in inspect.signature(FastAPI.__init__).parameters:
        return {"telemetry": dict(_TELEMETRY_OFF)}
    return {}
