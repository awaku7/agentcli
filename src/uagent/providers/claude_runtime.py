"""Registry runtime for the Anthropic Messages API."""

from __future__ import annotations

from typing import Any, Mapping

from ..env_utils import env_get
from ..llm_helpers import (
    _choose_auto_effort,
    _extract_latest_user_text,
    _is_thinking_task,
)
from .adapter_runtime import AdapterRuntime
from .llm_claude import build_claude_output_config_for_effort, claude_chat_with_tools
from .structured_output import structured_output_request


def build_claude_output_config(
    *,
    provider: str,
    model: str,
    messages: list[dict[str, Any]],
    disable_reasoning: bool = False,
    capability_resolver: Any = None,
) -> tuple[dict[str, Any] | None, str, str | None]:
    """The ``output_config`` of a request, the reasoning setting and the effort.

    The effort is None when the request does not contain one.
    """
    from ..runtime.capability_resolver import structured_output_native_enabled

    reasoning = (env_get("UAGENT_REASONING") or "").strip().lower()
    if disable_reasoning:
        reasoning = "off"
    effort: str | None = None
    if reasoning in ("minimal", "low", "medium", "high", "xhigh"):
        effort = reasoning
    elif reasoning == "auto":
        user_text = _extract_latest_user_text(messages)
        if _is_thinking_task(user_text):
            effort = _choose_auto_effort(user_text)

    config = (
        build_claude_output_config_for_effort(model, effort)
        if effort and provider == "claude"
        else None
    )
    if config is None:
        effort = None
    output_format = structured_output_request(messages)
    if output_format is not None and structured_output_native_enabled(
        provider, model, resolver=capability_resolver
    ):
        schema = (
            output_format["json_schema"]["schema"]
            if output_format.get("type") == "json_schema"
            else {"type": "object"}
        )
        config = {**(config or {}), "format": {"type": "json_schema", "schema": schema}}
    return config, reasoning, effort


class ClaudeRuntime(AdapterRuntime):
    """Ask Claude for one complete reply through ``claude_chat_with_tools``.

    That function converts the conversation, chooses the tools, thinking and
    cache options, and repeats a request without an option that a model refuses.
    It also shows the thinking and keeps the reply's native blocks on ``core``.
    """

    def __init__(self, **kwargs: Any) -> None:
        kwargs["streaming"] = False
        super().__init__(**kwargs)

    def _show_info(self, message: str) -> None:
        """Print a note about the request, but not again in every round."""
        if getattr(self._core, "_last_claude_outcfg_info", None) != message:
            print(message)
        self._set_on_core("_last_claude_outcfg_info", message)

    def _ask(self, payload: Mapping[str, Any]) -> Any:
        return claude_chat_with_tools(
            self._client,
            self._model,
            list(payload.get("messages") or ()),
            output_config=payload.get("output_config"),
            on_output_config_info=self._show_info,
            on_output_config_fallback=print,
            send_tools=bool(payload.get("tools")),
            core=self._core,
            provider=self._provider,
        )


__all__ = ["ClaudeRuntime", "build_claude_output_config"]
