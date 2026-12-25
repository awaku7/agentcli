"""AG-UI chunks endpoint: split a long text before embedding it.

``POST /agui/chunks`` (``{"text": ...}`` plus the options below) splits
an English or Japanese text without cutting sentences (see
``uagent/text_chunks.py``).  It is on the server so that the SDKs of
every language split alike.  No model is called and nothing is stored.

- ``size``: the target length in characters;
- ``maxSize``: the longest passage without a sentence end;
- ``overlapSentences``: how many sentences a chunk repeats;
- ``onOversize``: ``"error"`` or ``"split"`` for a passage over
  ``maxSize``.

The route sits inside the AG-UI gate and the existing bearer auth.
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

from ..text_chunks import OversizeTextError, chunk_text
from .agui_embeddings import MAX_INPUT_CHARS
from .errors import A2AHttpError

MAX_TEXT_CHARS = 1_000_000
MIN_SIZE = 50
MAX_OVERLAP_SENTENCES = 5

_FIELDS = frozenset({"text", "size", "maxSize", "overlapSentences", "onOversize"})


def chunking_capabilities() -> dict[str, Any]:
    """The ``chunking`` part of ``GET /agui/capabilities``."""
    return {"maxTextChars": MAX_TEXT_CHARS}


def _invalid(message: str) -> A2AHttpError:
    return A2AHttpError(status_code=400, code="INVALID_ARGUMENT", message=message)


def _integer(body: dict[str, Any], name: str, low: int, high: int) -> int | None:
    value = body.get(name)
    if value is None:
        return None
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not low <= value <= high
    ):
        raise _invalid(f"{name} must be an integer from {low} to {high}.")
    return value


def parse_request(body: Any) -> tuple[str, dict[str, Any]]:
    """The text and the ``chunk_text`` options; a 400 when not valid."""
    if not isinstance(body, dict):
        raise _invalid("The body must be a JSON object.")
    unknown = sorted(set(body) - _FIELDS)
    if unknown:
        raise _invalid(f"Unknown field: {unknown[0][:64]}")
    text = body.get("text")
    if not isinstance(text, str) or not text.strip():
        raise _invalid("text must be a non-empty string.")
    if len(text) > MAX_TEXT_CHARS:
        raise _invalid(f"text is longer than {MAX_TEXT_CHARS} characters.")

    # A chunk must fit in one input of POST /agui/embeddings.
    size = _integer(body, "size", MIN_SIZE, MAX_INPUT_CHARS)
    max_size = _integer(body, "maxSize", MIN_SIZE, MAX_INPUT_CHARS)
    if max_size is not None and max_size < (size or MIN_SIZE):
        raise _invalid("maxSize must not be below size.")
    overlap = _integer(body, "overlapSentences", 0, MAX_OVERLAP_SENTENCES)
    on_oversize = body.get("onOversize")
    if on_oversize not in (None, "error", "split"):
        raise _invalid('onOversize must be "error" or "split".')
    return text, {
        "size": size,
        "max_size": max_size,
        "overlap_sentences": 1 if overlap is None else overlap,
        "split_oversize": on_oversize == "split",
    }


def register_agui_chunks_routes(
    app: FastAPI, *, bearer_auth: Callable[..., Any]
) -> None:
    """Register the chunks endpoint on the A2A app.

    ``bearer_auth`` is the server's ``require_bearer_auth`` dependency,
    passed in by ``build_app`` so this route uses the exact object the
    other AG-UI routes use.
    """

    @app.post("/agui/chunks")
    async def agui_chunks(request: Request, _auth: Any = Depends(bearer_auth)):
        try:
            body = await request.json()
        except Exception:
            raise _invalid("Invalid JSON body.") from None
        text, options = parse_request(body)
        try:
            # A long text takes a while: keep it off the event loop.
            chunks = await asyncio.to_thread(chunk_text, text, **options)
        except OversizeTextError as exc:
            raise _invalid(str(exc)) from None
        return {
            "ok": True,
            "chunks": [{"text": chunk.text, "cut": chunk.cut} for chunk in chunks],
        }
