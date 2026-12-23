"""Request rules for Meta's muse-inference local server.

``muse-inference serve`` exposes Chat Completions for the Muse Glimmer models.
It rejects request fields it cannot honor instead of ignoring them, so one
unsupported value in the conversation history would fail every later round.
This module keeps such values out of the request.
"""

from __future__ import annotations

import json
from typing import Any, Mapping

from ..env_utils import env_get

PROVIDER = "muse_inference"
# The server listens on IPv4 loopback only, so avoid resolving "localhost".
DEFAULT_BASE_URL = "http://127.0.0.1:8000/v1"
DEFAULT_MODEL = "glimmer_1_5"

# The server's own model ID -> the official name used by the llmcapa catalog.
CATALOG_MODEL_IDS = {"glimmer_1_5": "muse-glimmer-1.5-30b"}
# Accepted by every Muse Glimmer release. The Meta row for Glimmer 1.0 lists no
# levels, although this engine accepts these three.
_BASE_EFFORTS = ("low", "medium", "high")
_EFFORTS = {
    # Muse cannot turn reasoning off; "low" is the closest level.
    "off": "low",
    "false": "low",
    "none": "low",
    "minimal": "low",
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "xhigh",
    "max": "xhigh",
}
_IMAGE_PREFIXES = ("data:image/png;base64,", "data:image/jpeg;base64,")
_IMAGE_OMITTED = "[Image omitted: %s]"


def muse_inference_base_url() -> str:
    """Return the configured server URL.

    ``MUSE_INFERENCE_BASE_URL`` is set by ``muse-inference serve <script>``
    for the program it launches.
    """
    return (
        (env_get("UAGENT_MUSE_INFERENCE_BASE_URL", "") or "").strip()
        or (env_get("MUSE_INFERENCE_BASE_URL", "") or "").strip()
        or DEFAULT_BASE_URL
    )


def muse_inference_max_images() -> int:
    """Return how many images one request may carry; 0 means text only.

    The server's default checkpoints are text-only and its API does not report
    image support, so images are opt-in.
    """
    raw = (env_get("UAGENT_MUSE_INFERENCE_MAX_IMAGES", "0") or "0").strip()
    try:
        return max(0, int(raw))
    except ValueError:
        return 0


def muse_inference_effort(model: str, level: str | None) -> str | None:
    """Map a UAG reasoning level to one the served model accepts."""
    from ..llmcapa_util import get_reasoning_effort_values

    effort = _EFFORTS.get((level or "").strip().lower())
    if effort is None or effort in _BASE_EFFORTS:
        return effort
    supported = get_reasoning_effort_values(model, PROVIDER) or _BASE_EFFORTS
    return effort if effort in supported else "high"


def _image_url(part: Mapping[str, Any]) -> str | None:
    """Return the URL of a Chat or Responses style image part, else None."""
    if part.get("type") not in {"image_url", "input_image"}:
        return None
    value = part.get("image_url")
    if isinstance(value, Mapping):
        value = value.get("url")
    return value if isinstance(value, str) else ""


def _normalize_parts(parts: list[Any], keep: list[bool]) -> list[dict[str, Any]]:
    """Project content parts to the two shapes the server accepts.

    ``keep`` holds one decision per usable image, in conversation order, and is
    consumed from the front.
    """
    out: list[dict[str, Any]] = []
    for part in parts:
        if isinstance(part, str):
            out.append({"type": "text", "text": part})
            continue
        if not isinstance(part, Mapping):
            continue
        text = part.get("text")
        url = _image_url(part)
        if url is not None:
            if not url.startswith(_IMAGE_PREFIXES):
                note = _IMAGE_OMITTED % "only inline PNG and JPEG are supported"
                out.append({"type": "text", "text": note})
            elif keep.pop(0):
                # Extra keys such as "detail" are rejected.
                out.append({"type": "image_url", "image_url": {"url": url}})
            else:
                note = _IMAGE_OMITTED % "over the image limit of this server"
                out.append({"type": "text", "text": note})
        elif isinstance(text, str):
            out.append({"type": "text", "text": text})
        else:
            note = f"[Unsupported content omitted: {part.get('type') or 'unknown'}]"
            out.append({"type": "text", "text": note})
    return out


def _normalize_tool_call(call: Any) -> Any:
    """Replace malformed historical arguments, which the server rejects."""
    if not isinstance(call, Mapping) or not isinstance(call.get("function"), Mapping):
        return call
    function = call["function"]
    try:
        parsed = json.loads(function.get("arguments") or "{}")
    except (TypeError, ValueError, RecursionError):
        parsed = None
    if isinstance(parsed, dict):
        return call
    return {**call, "function": {**function, "arguments": "{}"}}


def normalize_muse_inference_messages(
    messages: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Return messages the server accepts, without mutating the input.

    The newest images are kept when the history holds more than the limit.
    """
    usable = sum(
        1
        for message in messages
        if isinstance(message.get("content"), list)
        for part in message["content"]
        if isinstance(part, Mapping)
        and (_image_url(part) or "").startswith(_IMAGE_PREFIXES)
    )
    dropped = max(0, usable - muse_inference_max_images())
    keep = [index >= dropped for index in range(usable)]

    out: list[dict[str, Any]] = []
    for message in messages:
        copied = dict(message)
        if isinstance(copied.get("content"), list):
            copied["content"] = _normalize_parts(copied["content"], keep)
        if isinstance(copied.get("tool_calls"), list):
            copied["tool_calls"] = [
                _normalize_tool_call(call) for call in copied["tool_calls"]
            ]
        out.append(copied)
    return out
