"""Regression tests: FastAPI native telemetry stays off in uag apps.

FastAPI 0.165's native telemetry raises TypeError on every request when an
OpenTelemetry provider is configured and opentelemetry-api is 1.46+ (its
``get_logger()`` signature changed). uag configures its own OTEL providers
for its observability backend, so both FastAPI apps (Web and A2A) are built
with FastAPI's native telemetry disabled.
"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import textwrap

import pytest

pytest.importorskip("opentelemetry.sdk.trace")

from uagent.a2a.server import build_app
from uagent.auth import InMemoryCredentialStore
from uagent.fastapi_compat import telemetry_off_kwargs
from uagent.web_impl.app import app as web_app

_REPO_ROOT = Path(__file__).resolve().parents[1]


def test_telemetry_off_kwargs_shape() -> None:
    kwargs = telemetry_off_kwargs()
    if kwargs:
        assert kwargs == {
            "telemetry": {
                "tracing": False,
                "metrics": False,
                "logs": False,
                "operation_spans": False,
            }
        }


def _assert_native_telemetry_off(app) -> None:
    config = getattr(app, "_telemetry", None)
    if config is None:
        return  # FastAPI version without native telemetry.
    assert config["tracing"] is False
    assert config["metrics"] is False
    assert config["logs"] is False
    assert config["operation_spans"] is False


def test_web_app_native_telemetry_off() -> None:
    _assert_native_telemetry_off(web_app)


def test_a2a_app_native_telemetry_off() -> None:
    app = build_app(credential_store=InMemoryCredentialStore(), sandbox_required=False)
    _assert_native_telemetry_off(app)


_PROBE = textwrap.dedent("""
    from opentelemetry import _logs, metrics, trace
    from opentelemetry.sdk._logs import LoggerProvider
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.trace import TracerProvider

    trace.set_tracer_provider(TracerProvider())
    metrics.set_meter_provider(MeterProvider())
    _logs.set_logger_provider(LoggerProvider())

    from fastapi.testclient import TestClient

    from uagent.a2a.server import build_app
    from uagent.auth import InMemoryCredentialStore

    a2a_app = build_app(
        credential_store=InMemoryCredentialStore(), sandbox_required=False
    )
    response = TestClient(a2a_app).get("/__telemetry_probe__")
    assert response.status_code < 600

    print("TELEMETRY_PROBE_OK")
    """)


def test_requests_survive_configured_otel_providers() -> None:
    env = {k: v for k, v in os.environ.items() if "proxy" not in k.lower()}
    env["PYTHONPATH"] = str(_REPO_ROOT / "src")
    result = subprocess.run(
        [sys.executable, "-c", _PROBE],
        capture_output=True,
        text=True,
        cwd=_REPO_ROOT,
        env=env,
        timeout=180,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "TELEMETRY_PROBE_OK" in result.stdout
