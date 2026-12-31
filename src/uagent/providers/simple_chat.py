"""One plain Chat Completions request with the parameters its model accepts."""

from __future__ import annotations

from typing import Any

from ..llmcapa_util import (
    clamp_max_tokens,
    openai_is_reasoning_model,
    openai_uses_max_completion_tokens,
)

# ``max_completion_tokens`` also covers the model's reasoning. It is only a
# ceiling, so a small answer limit is raised to leave room for that.
_MIN_COMPLETION_TOKENS = 8000

_REJECTION_MARKERS = (
    "unsupported",
    "not support",
    "unknown parameter",
    "unexpected keyword",
    "only the default",
)


def _rejects(error: Exception, *names: str) -> bool:
    text = str(error).lower()
    return all(name in text for name in names) and any(
        marker in text for marker in _REJECTION_MARKERS
    )


def create_simple_chat(
    client: Any,
    *,
    provider: str | None,
    model: str,
    messages: list[dict[str, Any]],
    max_tokens: int,
    temperature: float = 0.0,
    **extra: Any,
) -> Any:
    """Send the request, adapting the token limit and the temperature.

    Newer OpenAI models take ``max_completion_tokens`` instead of
    ``max_tokens``, and reasoning models refuse a temperature. A model that is
    not known here yet is asked again without what it explicitly rejected.
    """
    kwargs: dict[str, Any] = {"model": model, "messages": messages, **extra}

    def use_completion_tokens() -> None:
        kwargs.pop("max_tokens", None)
        kwargs["max_completion_tokens"] = clamp_max_tokens(
            max(max_tokens, _MIN_COMPLETION_TOKENS), model, provider
        )

    if openai_uses_max_completion_tokens(model, provider):
        use_completion_tokens()
    else:
        kwargs["max_tokens"] = max_tokens
    if not openai_is_reasoning_model(model, provider):
        kwargs["temperature"] = temperature

    while True:
        try:
            return client.chat.completions.create(**kwargs)
        except Exception as error:
            if "max_tokens" in kwargs and _rejects(
                error, "max_tokens", "max_completion_tokens"
            ):
                use_completion_tokens()
            elif "temperature" in kwargs and _rejects(error, "temperature"):
                del kwargs["temperature"]
            else:
                raise
