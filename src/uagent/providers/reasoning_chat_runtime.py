"""Registry runtime for Novita, Together, Vercel and Z.AI."""

from __future__ import annotations

from dataclasses import replace

from ..runtime.round_contracts import ProviderProjection, SerializedRequest
from .collected_chat_runtime import ThreadedChatRuntime


class ReasoningChatRuntime(ThreadedChatRuntime):
    """Send the request options that the provider's adapter builds.

    Used by the providers in ``provider_caps.REASONING_CHAT_PROVIDERS``. The
    options come from ``openai_projection_policy.build_reasoning_chat_projection``.
    """

    def serialize(self, projection: ProviderProjection) -> SerializedRequest:
        request = super().serialize(projection)
        payload = dict(request.payload)
        if not payload.get("tools"):
            payload.pop("tool_choice", None)
        if self._streaming:
            # The last chunk then carries the usage. Z.AI sends it unasked, and
            # the Together SDK accepts the option only through extra_body.
            if self._provider in {"novita", "vercel"}:
                payload["stream_options"] = {"include_usage": True}
            elif self._provider == "together":
                payload["extra_body"] = {
                    **(payload.get("extra_body") or {}),
                    "stream_options": {"include_usage": True},
                }
        return replace(request, payload=payload)


__all__ = ["ReasoningChatRuntime"]
