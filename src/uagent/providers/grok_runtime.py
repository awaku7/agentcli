"""Registry adapter for Grok's xAI SDK/gRPC transport.

The registry owns the round boundary, while xAI message/tool conversion and
stream parsing remain provider-specific. Provider chunks are converted to
normalized events as they arrive, without buffering a complete response.
"""

from __future__ import annotations

from typing import Any, Iterator, Mapping

from ..runtime.round_contracts import CancellationToken, SerializedRequest, StreamEvent
from ..runtime.provider_usage import add_side_request_usage, xai_usage_to_dict
from .llm_grok import (
    build_xai_messages,
    build_xai_tools,
    iter_xai_stream_parts,
    parse_xai_response,
)
from .openai_compatible_runtime import OpenAICompatibleRuntime
from .stream_reader import read_in_thread
from .xai_compaction import discard_item, prepare_xai_messages
from ..llm_helpers import stream_stop_requested


class GrokGrpcProviderRuntime(OpenAICompatibleRuntime):
    """Adapt xAI SDK/gRPC responses to the provider-neutral event contract.

    ``core`` (optional) is the session the round belongs to; with it the
    runtime applies xAI server compaction (``xai_compaction.py``).
    """

    def __init__(self, *args: Any, core: Any = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._core = core

    def run(
        self, request: SerializedRequest, cancellation: CancellationToken
    ) -> Iterator[StreamEvent]:
        self._sequence = 0
        payload = request.payload
        call_messages = list(payload.get("messages") or ())
        prepared = prepare_xai_messages(
            call_messages,
            core=self._core,
            client=self._client,
            model=request.model,
            build=build_xai_messages,
        )
        instructions, xai_messages = prepared.instructions, prepared.messages
        request_tools = build_xai_tools(
            bool(payload.get("tools")),
            call_messages=call_messages,
            tool_specs=list(payload.get("tools") or ()),
        )
        options = {
            key: value
            for key, value in payload.items()
            if key not in {"model", "messages", "tools", "instructions"}
        }
        if instructions:
            options["instructions"] = instructions
        if request_tools:
            options["tools"] = request_tools
            options.setdefault("tool_choice", "auto")

        yield self._event("ResponseStarted", {"stream_mode": "delta"})
        latest_usage: dict[str, int] = {}
        latest_metadata: dict[str, Any] = {}

        def observe_response(response: Any) -> None:
            nonlocal latest_usage
            latest_usage = xai_usage_to_dict(getattr(response, "usage", None))
            from ..runtime.observability.runtime import response_metadata_snapshot

            metadata = response_metadata_snapshot(response)
            if metadata:
                latest_metadata.update(metadata)

        try:
            if cancellation.is_cancelled():
                yield self._event("ResponseCancelled", {"reason": "cancelled"})
                return
            chat = self._client.chat.create(
                model=request.model,
                messages=xai_messages,
                **options,
            )
            if self._streaming:
                pending_tool_calls: dict[str, Mapping[str, Any]] = {}
                parts = iter(
                    iter_xai_stream_parts(
                        self._read(chat.stream(), cancellation),
                        on_response=observe_response,
                    )
                )
                while True:
                    if cancellation.is_cancelled():
                        yield self._event("ResponseCancelled", {"reason": "cancelled"})
                        return
                    try:
                        part_type, value = next(parts)
                    except StopIteration:
                        # iter_xai_stream_parts also ends early on Stop; that
                        # is a cancellation, not a completed response.
                        if stream_stop_requested() or cancellation.is_cancelled():
                            yield self._event(
                                "ResponseCancelled", {"reason": "cancelled"}
                            )
                            return
                        break
                    if cancellation.is_cancelled():
                        yield self._event("ResponseCancelled", {"reason": "cancelled"})
                        return
                    if part_type == "text":
                        yield self._event("TextDelta", {"text": str(value)})
                    elif part_type == "reasoning":
                        yield self._event("ReasoningDelta", {"text": str(value)})
                    elif part_type == "tool_call":
                        call_id = str(value.get("id") or "")
                        pending_tool_calls[call_id] = value
                unique_tool_calls: list[Mapping[str, Any]] = []
                seen_signatures: set[tuple[str, str]] = set()
                for call in pending_tool_calls.values():
                    function = call.get("function") or {}
                    signature = (
                        str(function.get("name") or ""),
                        str(function.get("arguments") or ""),
                    )
                    if signature in seen_signatures:
                        continue
                    seen_signatures.add(signature)
                    unique_tool_calls.append(call)
                normalized, tool_events = self._normalize_tool_calls(unique_tool_calls)
                yield from tool_events
                yield from self._complete_tools(normalized)
            else:
                response = self._call_maybe_thread(chat.sample)
                text, tool_calls = parse_xai_response(response)
                observe_response(response)
                if text:
                    yield self._event("TextDelta", {"text": text})
                normalized, tool_events = self._normalize_tool_calls(tool_calls)
                yield from tool_events
                yield from self._complete_tools(normalized)
            latest_usage = add_side_request_usage(latest_usage, prepared.usage)
            terminal_data = {"usage": latest_usage} if latest_usage else {}
            terminal_data.update(latest_metadata)
            yield self._event("ResponseCompleted", terminal_data)
        except Exception as exc:
            self.last_error = exc
            if prepared.compaction_active:
                # The API may have rejected the compaction item; the next
                # attempt sends the full history instead.
                discard_item(self._core)
                self.dropped_server_compaction = True
            yield self._event(
                "ResponseFailed",
                {"message": str(exc), "error_type": type(exc).__name__},
            )

    def _read(self, stream: Any, cancellation: CancellationToken) -> Any:
        """The stream, read so that a silent server does not block Stop."""
        if not self._reads_in_thread:
            return stream
        return read_in_thread(stream, cancellation)

    def _normalize_tool_calls(
        self,
        tool_calls: list[Mapping[str, Any]],
        *,
        start_index: int = 0,
    ) -> tuple[dict[int, dict[str, str]], list[StreamEvent]]:
        normalized: dict[int, dict[str, str]] = {}
        events: list[StreamEvent] = []
        for index, call in enumerate(tool_calls, start=start_index):
            function = call.get("function") or {}
            name = str(function.get("name") or "")
            arguments = str(function.get("arguments") or "")
            call_id = str(call.get("id") or index)
            normalized[index] = {"id": call_id, "name": name, "arguments": arguments}
            events.append(
                self._event(
                    "ToolCallDelta",
                    {
                        "index": index,
                        "tool_call_id": call_id,
                        "name_fragment": name,
                        "arguments_fragment": arguments,
                    },
                )
            )
        return normalized, events

    def _event(self, event_type: str, data: Mapping[str, Any]) -> StreamEvent:
        return super()._event(event_type, data)


__all__ = ["GrokGrpcProviderRuntime"]
