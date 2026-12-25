"""Registry runtime for the Amazon Bedrock Converse API."""

from __future__ import annotations

from typing import Any, Mapping

from .adapter_runtime import AdapterRuntime
from .llm_bedrock_converse import bedrock_converse_chat_with_tools


class ConverseRuntime(AdapterRuntime):
    """Ask Bedrock through ``bedrock_converse_chat_with_tools``.

    That function converts the conversation, chooses the tools and the cache
    points, and repeats a request without cache points that a model refuses. It
    also shows the reasoning and keeps the reply's native blocks on ``core``.
    """

    def __init__(self, **kwargs: Any) -> None:
        # The function streams by itself, but it returns the complete answer.
        kwargs["streaming"] = False
        super().__init__(**kwargs)

    def _ask(self, payload: Mapping[str, Any]) -> Any:
        return bedrock_converse_chat_with_tools(
            self._client,
            self._model,
            list(payload.get("messages") or ()),
            on_output_config_fallback=print,
            send_tools=bool(payload.get("tools")),
            core=self._core,
            provider=self._provider,
        )


__all__ = ["ConverseRuntime"]
