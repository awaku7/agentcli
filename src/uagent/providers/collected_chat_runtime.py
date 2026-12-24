"""Registry runtime for Chat Completions providers that answer in one piece."""

from __future__ import annotations

import json
import uuid
from dataclasses import replace
from typing import Any, Callable, Iterator, Mapping

from ..runtime.round_contracts import (
    CancellationToken,
    ContextPlan,
    ProviderProjection,
    SerializedRequest,
    StreamEvent,
)
from .openai_compatible_runtime import (
    OpenAICompatibleRuntime,
    _mapping_value,
    _reasoning_text,
    _terminal_usage,
)


def _content_text(content: Any) -> str:
    """The text of a reply whose content is a string or a list of parts."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return str(content)
    parts: list[str] = []
    for item in content:
        if isinstance(item, str):
            parts.append(item)
            continue
        for key in ("text", "content", "value"):
            value = _mapping_value(item, key)
            if isinstance(value, str):
                parts.append(value)
                break
    return "".join(parts)


def _tool_call(item: Any) -> dict[str, str] | None:
    """One reply tool call as id, name and raw arguments; None without a name."""
    function = _mapping_value(item, "function")
    name = _mapping_value(function, "name")
    if not isinstance(name, str) or not name:
        return None
    arguments = _mapping_value(function, "arguments")
    if arguments is None:
        arguments = "{}"
    elif not isinstance(arguments, str):
        arguments = (
            json.dumps(arguments, ensure_ascii=False)
            if isinstance(arguments, Mapping)
            else str(arguments)
        )
    return {
        # A reply without an ID gets a unique one: the tool result is matched to
        # its call by it, also across rounds.
        "id": str(_mapping_value(item, "id") or uuid.uuid4().hex[:12]),
        "name": name,
        "arguments": arguments,
    }


class CollectedChatRuntime(OpenAICompatibleRuntime):
    """Send the plain Chat Completions request and read one complete reply.

    Used by the providers in ``provider_caps.COLLECTED_CHAT_PROVIDERS``.
    """

    def __init__(
        self,
        *,
        call_maybe_thread_fn: Callable[[Any], Any] | None = None,
        **kwargs: Any,
    ) -> None:
        kwargs["streaming"] = False
        super().__init__(**kwargs)
        # Waits for the reply in a thread, so Stop does not have to wait for it:
        # LLMWaitInterrupted then passes through to the round loop.
        self._call_maybe_thread = call_maybe_thread_fn or (lambda fn: fn())

    def project(
        self, plan: ContextPlan, session: Mapping[str, Any]
    ) -> ProviderProjection:
        from .llm_deepseek import _normalize_chat_image_content

        projection = super().project(plan, session)
        messages = _normalize_chat_image_content(
            [dict(message) for message in projection.messages]
        )
        if self._provider == "llama_cpp":
            from .llm_llama_cpp import normalize_llama_cpp_messages

            messages = normalize_llama_cpp_messages(messages)
        return replace(projection, messages=tuple(messages))

    def serialize(self, projection: ProviderProjection) -> SerializedRequest:
        from .llm_openrouter import finalize_tool_schema_sync

        request = super().serialize(projection)
        payload = dict(request.payload)
        if self._provider == "llama_cpp":
            from .llm_llama_cpp import (
                apply_llama_cpp_extra_body,
                apply_llama_cpp_reasoning,
            )

            apply_llama_cpp_reasoning(payload)
            if payload.get("tools"):
                # llama-server and the uagent executor both support parallel
                # calls; unsafe tools are still serialized by the executor.
                payload["parallel_tool_calls"] = True
            apply_llama_cpp_extra_body(
                payload,
                provider=self._provider,
                messages=list(projection.messages),
            )
        finalize_tool_schema_sync(payload, provider=self._provider)
        return replace(request, payload=payload)

    def run(
        self, request: SerializedRequest, cancellation: CancellationToken
    ) -> Iterator[StreamEvent]:
        yield self._event("ResponseStarted", {"stream_mode": "delta"})
        if cancellation.is_cancelled():
            yield self._event("ResponseCancelled", {"reason": "cancelled"})
            return
        payload = {
            key: value for key, value in request.payload.items() if key != "transport"
        }
        try:
            response = self._call_maybe_thread(
                lambda: self._client.chat.completions.create(**payload)
            )
            yield from self._chat_response_events(response, cancellation)
        except TimeoutError as exc:
            self.last_error = exc
            yield self._event("ResponseTimedOut", {"reason": "timeout"})
        except Exception as exc:
            self.last_error = exc
            yield self._event(
                "ResponseFailed",
                {"error_type": type(exc).__name__, "message": str(exc)},
            )

    def _chat_response_events(
        self, response: Any, cancellation: CancellationToken
    ) -> Iterator[StreamEvent]:
        from ..runtime.observability.runtime import response_metadata_snapshot
        from .responses_common import parse_assistant_text_tool_calls

        if cancellation.is_cancelled():
            yield self._event("ResponseCancelled", {"reason": "cancelled"})
            return
        choices = _mapping_value(response, "choices") or []
        message = _mapping_value(choices[0], "message") if choices else None
        reasoning = _reasoning_text(message)
        if reasoning:
            yield self._event("ReasoningDelta", {"text": reasoning})
        text = _content_text(_mapping_value(message, "content"))
        calls = [
            call
            for call in map(_tool_call, _mapping_value(message, "tool_calls") or [])
            if call is not None
        ]
        if not calls:
            # Some models write their calls into the text.
            text, recovered = parse_assistant_text_tool_calls(text)
            calls = [call for call in map(_tool_call, recovered) if call is not None]
        if text:
            yield self._event("TextDelta", {"text": text})
        for index, call in enumerate(calls):
            yield self._event(
                "ToolCallDelta",
                {
                    "index": index,
                    "tool_call_id": call["id"],
                    "name_fragment": call["name"],
                    "arguments_fragment": call["arguments"],
                },
            )
            # Malformed arguments are passed on: the executor reports them to
            # the model, which can then correct the call.
            yield self._event(
                "ToolCallCompleted",
                {
                    "index": index,
                    "tool_call_id": call["id"],
                    "name": call["name"],
                    "arguments": call["arguments"],
                },
            )
        data = _terminal_usage(
            _mapping_value(response, "usage"),
            responses=False,
            provider=self._provider,
        )
        data.update(response_metadata_snapshot(response))
        yield self._event("ResponseCompleted", data)


__all__ = ["CollectedChatRuntime"]
