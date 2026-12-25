"""Registry runtime for the Gemini API and Vertex AI."""

from __future__ import annotations

from typing import Any, Mapping

from ..runtime.stream_host import build_host_stream_callbacks
from .adapter_runtime import AdapterRuntime
from .gemini_round import GeminiRoundState, missing_discovery_call
from .llm_gemini import gemini_chat_with_tools


class GeminiRuntime(AdapterRuntime):
    """Ask Gemini through ``gemini_chat_with_tools``.

    That function serves both Google APIs (GenerateContent and Interactions). It
    chooses the tools, thinking and safety options, tries other Vertex AI
    regions, and shows text and thoughts while they arrive.
    """

    def __init__(
        self, *, round_state: GeminiRoundState | None = None, **kwargs: Any
    ) -> None:
        super().__init__(**kwargs)
        self._state = round_state or GeminiRoundState(
            provider=self._provider, model=self._model, core=self._core
        )

    def _ask(self, payload: Mapping[str, Any]) -> Any:
        messages = list(payload.get("messages") or ())
        send_tools = bool(payload.get("tools"))
        text, tool_calls, content = gemini_chat_with_tools(
            self._client,
            self._model,
            messages,
            cached_content=self._state.cache_name,
            stream=self._streaming,
            core=self._core,
            force_thinking_level=self._state.thinking_level,
            send_tools=send_tools,
            provider=self._provider,
            callbacks=build_host_stream_callbacks(self._core),
            raise_early_errors=True,
        )
        if not tool_calls:
            call = missing_discovery_call(
                provider=self._provider,
                model=self._model,
                core=self._core,
                messages=self._state.history or messages,
                send_tools=send_tools,
            )
            tool_calls = [call] if call else []
        return text, tool_calls, content

    def _read_reply(self, reply: Any) -> tuple[str, list[dict[str, Any]]]:
        text, tool_calls, content = reply
        # The round loop stores it with the reply.
        self._set_on_core("_last_gemini_content", content)
        return text, tool_calls


__all__ = ["GeminiRuntime"]
