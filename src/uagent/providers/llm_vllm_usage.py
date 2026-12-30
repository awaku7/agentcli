"""vLLM-specific OpenAI-compatible usage normalization and request options.

This module deliberately does not duplicate the shared Chat/Responses runtime.
"""

from __future__ import annotations

from typing import Any


def request_vllm_chat_stream_usage(payload: dict[str, Any]) -> None:
    """Enable final usage without overriding an explicit stream option."""
    options = dict(payload.get("stream_options") or {})
    options.setdefault("include_usage", True)
    payload["stream_options"] = options
