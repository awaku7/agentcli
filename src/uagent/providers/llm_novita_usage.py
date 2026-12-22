"""Novita AI Chat Completions request-scoped usage accounting."""

from __future__ import annotations

from typing import Any


def request_novita_stream_usage(payload: dict[str, Any]) -> None:
    """Request the terminal usage chunk without discarding caller options."""
    options = dict(payload.get("stream_options") or {})
    options.setdefault("include_usage", True)
    payload["stream_options"] = options


def publish_novita_usage(core: Any, measured: dict[str, int]) -> None:
    """Publish only after the owning request has completed successfully."""
    if core is None or not measured:
        return
    try:
        core._last_responses_usage = measured
    except (AttributeError, TypeError):
        pass
