"""What one Gemini or Vertex AI round knows beyond a single request."""

from __future__ import annotations

import json
import uuid
from typing import Any, Callable

GEMINI_PROVIDERS = frozenset({"gemini", "vertexai"})


class GeminiRoundState:
    """The changes that the requests of one round carry over to the next one.

    ``history`` is the stored conversation. ``cache_name`` names the cached
    content with the system prompt and the tools; a request that uses it has
    neither.
    """

    def __init__(
        self,
        *,
        provider: str = "gemini",
        model: str = "",
        core: Any = None,
        history: list[dict[str, Any]] | None = None,
        cache_name: Any = None,
        thinking_level: str | None = None,
    ) -> None:
        self.provider = provider
        self.model = model
        self.core = core
        self.history = history
        self.cache_name = cache_name
        self.thinking_level = thinking_level
        self._replayed = False
        self._reset = False

    def repaired_messages(
        self,
        exc: BaseException,
        call_messages: list[dict[str, Any]],
        authorize: Callable[[str, str], bool],
    ) -> list[dict[str, Any]] | None:
        """The messages for another request after ``exc``, or None.

        The state may change as well: the next request then does without the
        cached content, or asks for another thinking level.
        """
        text = str(exc).lower()
        if "requests ending with a model turn" in text:
            if not self._replayed and authorize(
                "feature_fallback", "gemini model-turn repair"
            ):
                self._replayed = True
                messages = self._full_history() if self.history else call_messages
            elif not self._reset and authorize(
                "feature_fallback", "gemini model-turn hard reset"
            ):
                self._reset = True
                messages = _latest_request(self.history or call_messages)
            else:
                return None
            self._leave_cache()
            return [*messages, {"role": "user", "content": "Continue."}]
        if (
            self.thinking_level is None
            and "thinking level minimal is not supported for this model" in text
            and authorize("feature_fallback", "gemini thinking level unsupported")
        ):
            self.thinking_level = "medium"
            try:
                from ..util_tools import set_reasoning_mode

                set_reasoning_mode("medium")
            except Exception:
                pass
            try:
                self.core.set_status(True, "LLM:medium")
            except Exception:
                pass
            return call_messages
        return None

    def without_cache(
        self, call_messages: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """``call_messages`` with the system prompt that the cache contained."""
        if not self.cache_name:
            return call_messages
        self._leave_cache()
        system = [
            dict(message)
            for message in self.history or ()
            if message.get("role") == "system"
            and not message.get("_uagent_ui_only")
            and not message.get("_uagent_internal")
        ]
        return [*system, *call_messages]

    def _full_history(self) -> list[dict[str, Any]]:
        from ..llm_message_helpers import _build_call_messages

        return _build_call_messages(
            provider=self.provider,
            messages=self.history or [],
            core=self.core,
            depname=self.model,
            gemini_cache_name=None,
        )

    def _leave_cache(self) -> None:
        self.cache_name = None
        try:
            self.core._gemini_cache_needs_refresh = True
        except Exception:
            pass


def _latest_request(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Only the system prompt and the latest user message."""
    kept = [
        dict(message)
        for message in messages
        if isinstance(message, dict) and message.get("role") == "system"
    ]
    latest = next(
        (
            dict(message)
            for message in reversed(messages)
            if isinstance(message, dict)
            and message.get("role") == "user"
            and str(message.get("content") or "").strip()
        ),
        {"role": "user", "content": "Continue."},
    )
    return [*kept, latest]


def missing_discovery_call(
    *,
    provider: str,
    model: str,
    core: Any,
    messages: list[dict[str, Any]],
    send_tools: bool,
) -> dict[str, Any] | None:
    """The ``tool_catalog`` call to make for a model that has not made one.

    Some Gemini models answer the first request with thoughts only, although it
    demands this call. Asking again gives the same reply. With native tool
    retrieval there is no such step, and the tool is not offered.
    """
    if (
        provider not in GEMINI_PROVIDERS
        or not send_tools
        or getattr(core, "_gemini_tool_catalog_ready", False)
    ):
        return None
    try:
        from ..runtime.tool_discovery import gemini_interactions_tool_retrieval_enabled

        if gemini_interactions_tool_retrieval_enabled(provider, model):
            return None
    except Exception:
        pass
    specs = getattr(core, "context_tool_specs", None)
    if specs is None:
        try:
            from .. import tools

            specs = tools.get_tool_specs()
        except Exception:
            specs = []
    if not isinstance(specs, list) or not any(
        isinstance(spec, dict)
        and (spec.get("function") or {}).get("name") == "tool_catalog"
        for spec in specs
    ):
        return None
    query = next(
        (
            str(message.get("content") or "")[-4000:]
            for message in reversed(messages)
            if isinstance(message, dict) and message.get("role") == "user"
        ),
        "",
    )
    return {
        # Tool-call IDs must not repeat across the stored sessions.
        "id": f"gemini_discovery_{uuid.uuid4().hex[:12]}",
        "type": "function",
        "function": {
            "name": "tool_catalog",
            "arguments": json.dumps({"query": query}, ensure_ascii=False),
        },
    }


__all__ = ["GEMINI_PROVIDERS", "GeminiRoundState", "missing_discovery_call"]
