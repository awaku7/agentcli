"""Registry runtime for DeepSeek, MiMo, Novita, Together, Vercel and Z.AI."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Mapping

from ..runtime.round_contracts import (
    ContextPlan,
    ProviderProjection,
    SerializedRequest,
)
from .collected_chat_runtime import ThreadedChatRuntime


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
