"""OpenRouter request-scoped measured token accounting."""

from __future__ import annotations

from typing import Any


def request_openrouter_stream_usage(payload: dict[str, Any]) -> None:
    """Enable final usage chunks while preserving explicit caller options."""
    options = dict(payload.get("stream_options") or {})
    options.setdefault("include_usage", True)
    payload["stream_options"] = options
