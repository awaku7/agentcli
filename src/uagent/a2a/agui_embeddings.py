"""AG-UI embeddings endpoint: text to vectors for SDK clients.

``POST /agui/embeddings`` (``{"input": "text" | ["text", ...]}``)
embeds the texts with the embedding provider this server is
configured for and returns one vector per text, in input order.  The
call is separate from runs and sessions: nothing is stored, and the
texts are sent whole (no chunking).

The provider's key never leaves the server, and the client cannot
choose the provider or the model: they are the ones the
semantic-search tools use (see ``uagent/embeddings.py``).  The limits
below are reported by ``GET /agui/capabilities``.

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

from ..embeddings import (
    EmbeddingError,
    EmbeddingNotConfiguredError,
    embed_texts,
    resolve_embedding_config,
)
from .errors import A2AHttpError

MAX_INPUTS = 256
MAX_INPUT_CHARS = 32_000
MAX_TOTAL_CHARS = 1_000_000


def embedding_capabilities() -> dict[str, Any]:
    """The ``embeddings`` part of ``GET /agui/capabilities``."""
    return {
        "configured": bool(resolve_embedding_config()),
        "maxInputs": MAX_INPUTS,
        "maxInputChars": MAX_INPUT_CHARS,
        "maxTotalChars": MAX_TOTAL_CHARS,
    }


def _invalid(message: str) -> A2AHttpError:
    return A2AHttpError(status_code=400, code="INVALID_ARGUMENT", message=message)


def parse_input(body: Any) -> list[str]:
    """The texts of a request body; raises a 400 when it is not valid."""
    if not isinstance(body, dict):
        raise _invalid("The body must be a JSON object.")
    unknown = sorted(set(body) - {"input"})
    if unknown:
        # An ignored "model" would look as if it had been honoured.
        raise _invalid(f"Unknown field: {unknown[0][:64]}")
    value = body.get("input")
    texts = [value] if isinstance(value, str) else value
    if not isinstance(texts, list) or not texts:
        raise _invalid("input must be a string or a non-empty list of strings.")
    if len(texts) > MAX_INPUTS:
        raise _invalid(f"input takes at most {MAX_INPUTS} texts.")
    total = 0
    for index, text in enumerate(texts):
        if not isinstance(text, str) or not text.strip():
            raise _invalid(f"input[{index}] must be a non-empty string.")
        if len(text) > MAX_INPUT_CHARS:
            raise _invalid(
                f"input[{index}] is longer than {MAX_INPUT_CHARS} characters."
            )
        total += len(text)
    if total > MAX_TOTAL_CHARS:
        raise _invalid(f"input is longer than {MAX_TOTAL_CHARS} characters in total.")
    return texts


def _provider_error(exc: EmbeddingError) -> A2AHttpError:
    if isinstance(exc, EmbeddingNotConfiguredError):
        return A2AHttpError(
            status_code=409, code="FAILED_PRECONDITION", message=str(exc)
        )
    if exc.status_code == 429:
        return A2AHttpError(
            status_code=429, code="RESOURCE_EXHAUSTED", message=str(exc)
        )
    if exc.status_code in (400, 413, 422):
        # The provider refused the texts, e.g. one over the model's limit.
        return _invalid(str(exc))
    return A2AHttpError(status_code=502, code="UNAVAILABLE", message=str(exc))


def register_agui_embeddings_routes(
    app: FastAPI, *, bearer_auth: Callable[..., Any]
) -> None:
    """Register the embeddings endpoint on the A2A app.

    ``bearer_auth`` is the server's ``require_bearer_auth`` dependency,
    passed in by ``build_app`` so this route uses the exact object the
    other AG-UI routes use.
    """

    @app.post("/agui/embeddings")
    async def agui_embeddings(request: Request, _auth: Any = Depends(bearer_auth)):
        try:
            body = await request.json()
        except Exception:
            raise _invalid("Invalid JSON body.") from None
        texts = parse_input(body)
        try:
            # Blocking HTTP: keep it off the event loop.
            result = await asyncio.to_thread(embed_texts, texts)
        except EmbeddingError as exc:
            raise _provider_error(exc) from None
        payload: dict[str, Any] = {
            "ok": True,
            "provider": result.provider,
            "model": result.model,
            "embeddings": result.vectors,
        }
        if result.input_tokens is not None:
            payload["usage"] = {"inputTokens": result.input_tokens}
        return payload
