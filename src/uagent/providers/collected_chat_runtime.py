"""Registry runtimes for the plain Chat Completions request.

``ThreadedChatRuntime`` sends the request and reads the reply without blocking
Stop. ``CollectedChatRuntime`` uses it for providers that answer in one piece.
"""

from __future__ import annotations

import json
import queue
import threading
import uuid
from contextvars import copy_context
from dataclasses import replace
from typing import Any, Callable, Iterator, Mapping

from ..llm_helpers import _env_default_on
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


def _unique_ids(calls: list[dict[str, str]]) -> list[dict[str, str]]:
    """Give a call whose ID another call of the reply already has a new one."""
    seen: set[str] = set()
    for call in calls:
        if call["id"] in seen:
            call["id"] = uuid.uuid4().hex[:12]
        seen.add(call["id"])
    return calls


def _close(stream: Any) -> None:
    close = getattr(stream, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            pass


def _read_in_thread(stream: Any, cancellation: CancellationToken) -> Iterator[Any]:
    """Yield the items of ``stream``; end at once when the round is cancelled.

    A provider can be silent for a long time between two items. The thread that
    is left waiting then closes the stream at the next one.
    """
    items: queue.SimpleQueue[tuple[str, Any]] = queue.SimpleQueue()
    abandoned = threading.Event()

    def read() -> None:
        try:
            for item in stream:
                if abandoned.is_set():
                    break
                items.put(("item", item))
            items.put(("end", None))
        except BaseException as exc:
            items.put(("error", exc))
        finally:
            _close(stream)

    threading.Thread(
        target=copy_context().run, args=(read,), daemon=True, name="uagent-llm-stream"
    ).start()
    try:
        while True:
            try:
                kind, value = items.get(timeout=0.05)
            except queue.Empty:
                if cancellation.is_cancelled():
                    return
                continue
            if kind == "end":
                return
            if kind == "error":
                raise value
            yield value
    finally:
        abandoned.set()


class ThreadedChatRuntime(OpenAICompatibleRuntime):
    """Send one Chat Completions request and read its reply, streamed or not."""

    # Some models write their tool calls into the text.
    recovers_text_calls = False

    def __init__(
        self,
        *,
        call_maybe_thread_fn: Callable[[Any], Any] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        # Waits for the reply in a thread, so Stop does not have to wait for it:
        # LLMWaitInterrupted then passes through to the round loop.
        self._call_maybe_thread = call_maybe_thread_fn or (lambda fn: fn())
        threads_enabled = _env_default_on("UAGENT_LLM_IN_THREAD")
        self._reads_in_thread = threads_enabled and call_maybe_thread_fn is not None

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
            # A request for one complete reply does not mention streaming.
            mode = {"stream": True} if self._streaming else {}
            response = self._call_maybe_thread(
                lambda: self._client.chat.completions.create(**payload, **mode)
            )
            if self._streaming:
                yield from self._chat_events(response, cancellation)
            else:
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
        if not calls and self.recovers_text_calls:
            text, recovered = parse_assistant_text_tool_calls(text)
            calls = [call for call in map(_tool_call, recovered) if call is not None]
        if text:
            yield self._event("TextDelta", {"text": text})
        yield from self._call_events(calls)
        data = _terminal_usage(
            _mapping_value(response, "usage"),
            responses=False,
            provider=self._provider,
        )
        data.update(response_metadata_snapshot(response))
        yield self._event("ResponseCompleted", data)

    def _chat_events(
        self, stream: Any, cancellation: CancellationToken
    ) -> Iterator[StreamEvent]:
        from ..runtime.observability.runtime import response_metadata_snapshot

        fragments: dict[int, dict[str, str]] = {}
        usage: dict[str, Any] = {}
        metadata: dict[str, Any] = {}
        chunks = stream
        if self._reads_in_thread:
            chunks = _read_in_thread(stream, cancellation)
        try:
            for chunk in chunks:
                if cancellation.is_cancelled():
                    break
                reported = _terminal_usage(
                    _mapping_value(chunk, "usage"),
                    responses=False,
                    provider=self._provider,
                )
                if reported:
                    usage = reported
                metadata.update(response_metadata_snapshot(chunk) or {})
                choices = _mapping_value(chunk, "choices") or []
                delta = _mapping_value(choices[0], "delta") if choices else None
                reasoning = _reasoning_text(delta)
                if reasoning:
                    yield self._event("ReasoningDelta", {"text": reasoning})
                content = _mapping_value(delta, "content")
                if isinstance(content, str) and content:
                    yield self._event("TextDelta", {"text": content})
                for item in _mapping_value(delta, "tool_calls") or []:
                    call = fragments.setdefault(
                        int(_mapping_value(item, "index") or 0),
                        {"id": "", "name": "", "arguments": ""},
                    )
                    call["id"] = str(_mapping_value(item, "id") or call["id"])
                    function = _mapping_value(item, "function")
                    for key in ("name", "arguments"):
                        value = _mapping_value(function, key)
                        if isinstance(value, str):
                            call[key] += value
        finally:
            if not self._reads_in_thread:
                _close(stream)
        if cancellation.is_cancelled():
            yield self._event("ResponseCancelled", {"reason": "cancelled"})
            return
        yield from self._call_events(
            [
                {**call, "id": call["id"] or uuid.uuid4().hex[:12]}
                for _index, call in sorted(fragments.items())
                if call["name"]
            ]
        )
        yield self._event("ResponseCompleted", {**usage, **metadata})

    def _call_events(self, calls: list[dict[str, str]]) -> Iterator[StreamEvent]:
        for index, call in enumerate(_unique_ids(calls)):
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


class CollectedChatRuntime(ThreadedChatRuntime):
    """Ask for one complete reply, with the fields these servers accept.

    Used by the providers in ``provider_caps.COLLECTED_CHAT_PROVIDERS``.
    """

    recovers_text_calls = True

    def __init__(self, **kwargs: Any) -> None:
        kwargs["streaming"] = False
        super().__init__(**kwargs)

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


__all__ = ["CollectedChatRuntime", "ThreadedChatRuntime"]
