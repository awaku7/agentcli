"""Shared reader for streamed Images API responses."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any


def _event_payload(event: Any) -> dict[str, Any]:
    if isinstance(event, dict):
        return event
    if hasattr(event, "model_dump"):
        payload = event.model_dump()
        if isinstance(payload, dict):
            return payload
    return {}


def _event_image(payload: dict[str, Any]) -> str:
    candidate = payload.get("b64_json")
    if not candidate:
        data = payload.get("data")
        if isinstance(data, dict):
            candidate = data.get("b64_json")
        elif isinstance(data, list):
            candidate = next(
                (item.get("b64_json") for item in data if isinstance(item, dict)),
                None,
            )
    return str(candidate) if candidate else ""


def read_image_stream(
    events: Iterable[Any],
    *,
    event_prefix: str,
    mime: str,
    image_event: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Consume an image stream, separating partial images from final ones.

    ``event_prefix`` is the API's event family (``image_generation`` or
    ``image_edit``) and names the progress events passed to ``image_event``.
    The last reported ``usage`` is returned; recording it is up to the caller.
    """
    b64_list: list[str] = []
    partial_b64_list: list[str] = []
    items: list[dict[str, Any]] = []
    usage = None
    for event in events:
        payload = _event_payload(event)
        if payload.get("usage") is not None:
            usage = payload["usage"]
        image = _event_image(payload)
        if not image:
            continue
        is_partial = "partial" in str(payload.get("type", "")).lower()
        target = partial_b64_list if is_partial else b64_list
        target.append(image)
        items.append({"index": len(target), "stream": True, "partial": is_partial})
        if image_event is None:
            continue
        try:
            image_event(
                {
                    "event": f"{event_prefix}."
                    + ("partial_image" if is_partial else "completed"),
                    "index": len(target),
                    "mime": mime,
                    "data_base64": image,
                    "is_final": not is_partial,
                }
            )
        except Exception:
            # Progress display must never interrupt the image request.
            pass
    return {
        "b64_list": b64_list,
        "partial_b64_list": partial_b64_list,
        "items": items,
        "usage": usage,
    }
