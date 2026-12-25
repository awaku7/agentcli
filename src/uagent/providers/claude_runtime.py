"""Registry runtime for the Anthropic Messages API."""

from __future__ import annotations

from typing import Any, Iterator, Mapping

from ..env_utils import env_get
from ..llm_helpers import (
    _choose_auto_effort,
    _extract_latest_user_text,
    _is_thinking_task,
)
from ..runtime.round_contracts import (
    CancellationToken,
    SerializedRequest,
    StreamEvent,
)
from .llm_claude import build_claude_output_config_for_effort, claude_chat_with_tools
from .openai_compatible_runtime import OpenAICompatibleRuntime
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


class ClaudeRuntime(OpenAICompatibleRuntime):
    """Ask Claude for one complete reply through ``claude_chat_with_tools``.

    That function converts the conversation, chooses the tools, thinking and
    cache options, and repeats a request without an option that a model refuses.
    It also shows the thinking and keeps the reply's native blocks on ``core``.
    """

    # The older round calls the same function: it could only repeat a failure of
    # our own code, and pay for the reply again.
    shares_older_adapter = True

    def __init__(self, *, core: Any = None, **kwargs: Any) -> None:
        kwargs["streaming"] = False
        super().__init__(**kwargs)
        self._core = core

    def _show_info(self, message: str) -> None:
        """Print a note about the request, but not again in every round."""
        if getattr(self._core, "_last_claude_outcfg_info", None) != message:
            print(message)
        try:
            self._core._last_claude_outcfg_info = message
        except (AttributeError, TypeError):
            pass

    def run(
        self, request: SerializedRequest, cancellation: CancellationToken
    ) -> Iterator[StreamEvent]:
        yield self._event("ResponseStarted", {"stream_mode": "delta"})
        if cancellation.is_cancelled():
            yield self._event("ResponseCancelled", {"reason": "cancelled"})
            return
        payload = request.payload
        try:
            self._core._last_responses_usage = None
        except (AttributeError, TypeError):
            pass
        try:
            text, tool_calls = self._call_maybe_thread(
                lambda: claude_chat_with_tools(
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
            )
        except TimeoutError as exc:
            self.last_error = exc
            yield self._event("ResponseTimedOut", {"reason": "timeout"})
            return
        except Exception as exc:
            self.last_error = exc
            yield self._event(
                "ResponseFailed",
                {"error_type": type(exc).__name__, "message": str(exc)},
            )
            return
        if cancellation.is_cancelled():
            yield self._event("ResponseCancelled", {"reason": "cancelled"})
            return
        if text:
            yield self._event("TextDelta", {"text": text})
        for index, call in enumerate(tool_calls):
            yield from self._tool_call_events(index, call)
        # The token counts, together with the ID and model of the response.
        reported = getattr(self._core, "_last_responses_usage", None) or {}
        usage = {key: value for key, value in reported.items() if type(value) is int}
        metadata = {key: reported[key] for key in reported if key not in usage}
        yield self._event(
            "ResponseCompleted", {**({"usage": usage} if usage else {}), **metadata}
        )

    def _tool_call_events(
        self, index: int, call: Mapping[str, Any]
    ) -> Iterator[StreamEvent]:
        function = call["function"]
        yield self._event(
            "ToolCallDelta",
            {
                "index": index,
                "tool_call_id": call["id"],
                "name_fragment": function["name"],
                "arguments_fragment": function["arguments"],
            },
        )
        yield self._event(
            "ToolCallCompleted",
            {
                # A computer action also carries its place in the native batch.
                **{key: value for key, value in call.items() if key != "id"},
                "index": index,
                "tool_call_id": call["id"],
                "name": function["name"],
                "arguments": function["arguments"],
            },
        )


__all__ = ["ClaudeRuntime", "build_claude_output_config"]
