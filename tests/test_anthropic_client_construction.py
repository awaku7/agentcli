"""Tests for Anthropic client construction across SDK generations."""

from __future__ import annotations

import os
import sys
from typing import Any

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from uagent.providers import util_providers  # noqa: E402


class _Httpx1OnlyClient:
    """Accepts standard httpx objects (anthropic 1.x style)."""

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs


class _Httpx2OnlyClient:
    """Rejects standard httpx objects (anthropic 2.x style)."""

    def __init__(self, **kwargs: Any) -> None:
        for key in ("timeout", "http_client"):
            value = kwargs.get(key)
            if value is not None and type(value).__module__.split(".")[0] == "httpx":
                raise TypeError(f"Invalid `{key}` argument; this SDK uses `httpx2`.")
        self.kwargs = kwargs


def test_httpx_style_sdk_receives_timeout_and_http_client():
    client = util_providers._construct_anthropic_client(_Httpx1OnlyClient, api_key="k")
    assert "timeout" in client.kwargs
    assert "http_client" in client.kwargs


def test_httpx2_style_sdk_keeps_timeout_and_http_client():
    import pytest

    pytest.importorskip("httpx2")
    client = util_providers._construct_anthropic_client(_Httpx2OnlyClient, api_key="k")
    assert type(client.kwargs["timeout"]).__module__.startswith("httpx2")
    assert "http_client" in client.kwargs


def test_gateway_client_sends_x_api_key_header(monkeypatch):
    seen: dict[str, Any] = {}

    class _Recorder:
        def __init__(self, **kwargs: Any) -> None:
            seen.update(kwargs)

    import anthropic

    monkeypatch.setattr(anthropic, "Anthropic", _Recorder)
    util_providers._make_anthropic_messages_client(
        api_key="secret", base_url="https://gw.example", default_headers={"A": "b"}
    )
    assert seen["default_headers"]["X-Api-Key"] == "secret"
    assert seen["default_headers"]["A"] == "b"
