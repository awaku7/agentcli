"""Registry runtime for DeepSeek, MiMo, Novita, Together, Vercel and Z.AI."""

from __future__ import annotations

import inspect
from dataclasses import replace
from typing import Any, Mapping

from ..runtime.round_contracts import (
    ContextPlan,
    ProviderProjection,
    SerializedRequest,
)
from .collected_chat_runtime import ThreadedChatRuntime


def _create_accepts(client: Any, name: str) -> bool:
    """Whether ``client.chat.completions.create`` accepts the keyword ``name``.

    An unknown signature (a wrapper, for example) counts as accepting it.
    """
    try:
        params = inspect.signature(client.chat.completions.create).parameters
    except (AttributeError, TypeError, ValueError):
        return True
    return name in params or any(
        param.kind is inspect.Parameter.VAR_KEYWORD for param in params.values()
    )


class ReasoningChatRuntime(ThreadedChatRuntime):
    """Send the request options that the provider's adapter builds.

    Used by the providers in ``provider_caps.REASONING_CHAT_PROVIDERS``. The
    options come from ``openai_projection_policy.build_reasoning_chat_projection``.
    """

    def project(
        self, plan: ContextPlan, session: Mapping[str, Any]
    ) -> ProviderProjection:
        projection = super().project(plan, session)
        if self._provider not in {"deepseek", "mimo"}:
            return projection
        from .llm_deepseek import _normalize_chat_image_content

        messages = _normalize_chat_image_content(
            [dict(message) for message in projection.messages]
        )
        return replace(projection, messages=tuple(messages))

    def serialize(self, projection: ProviderProjection) -> SerializedRequest:
        request = super().serialize(projection)
        payload = dict(request.payload)
        if not payload.get("tools"):
            payload.pop("tool_choice", None)
        if "thinking" in payload and not _create_accepts(self._client, "thinking"):
            # A parameter of zai-sdk only. Without that SDK the client is
            # OpenAI's, which sends other fields through extra_body.
            payload["extra_body"] = {
                **(payload.get("extra_body") or {}),
                "thinking": payload.pop("thinking"),
            }
        if self._streaming:
            # The last chunk then carries the usage. Z.AI and MiMo send it
            # unasked. The Together SDK takes the option only in extra_body.
            if self._provider in {"deepseek", "novita", "vercel"}:
                payload["stream_options"] = {"include_usage": True}
            elif self._provider == "together":
                payload["extra_body"] = {
                    **(payload.get("extra_body") or {}),
                    "stream_options": {"include_usage": True},
                }
        return replace(request, payload=payload)


__all__ = ["ReasoningChatRuntime"]
