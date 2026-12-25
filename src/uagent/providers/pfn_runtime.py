"""Registry adapter for PFN/PLaMo's OpenAI-compatible endpoint.

PFN uses the standard Chat Completions transport but has a provider-specific
streaming/tool contract. Projection and serialization are inherited from the
OpenAI-compatible runtime; only the wire event parser is specialized here.
The legacy ``pfn_chat_with_tools`` entry point remains available while this
adapter is adopted behind the registry feature gate.
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from typing import Any, Iterator, Mapping

from ..runtime.round_contracts import (
    CancellationToken,
    ContextPlan,
    ProviderProjection,
    SerializedRequest,
    StreamEvent,
)
from .llm_pfn import (
    _pfn_messages,
    _value,
    iter_pfn_stream_content,
    parse_pfn_response,
)
from ..runtime.provider_usage import openai_compatible_usage_to_dict
from .openai_compatible_runtime import OpenAICompatibleRuntime
from .stream_reader import read_in_thread
from ..llm_helpers import stream_stop_requested


class PfnProviderRuntime(OpenAICompatibleRuntime):
    """Adapt PFN's special tool and stream behavior to normalized events."""

    def project(
        self, plan: ContextPlan, session: Mapping[str, Any]
    ) -> ProviderProjection:
        if plan.tool_specs:
            plan = replace(
                plan,
                messages=tuple(
                    _pfn_messages(
                        [dict(message) for message in plan.messages],
                        send_tools_this_round=True,
                    )
                ),
            )
        return super().project(plan, session)

    def run(
        self, request: SerializedRequest, cancellation: CancellationToken
    ) -> Iterator[StreamEvent]:
        self._sequence = 0
        payload = {
            key: value for key, value in request.payload.items() if key != "transport"
        }
        request_tools = request.payload.get("tools") or ()
        use_stream = bool(self._streaming and not request_tools)
        yield self._event("ResponseStarted", {"stream_mode": "delta"})
        try:
            if cancellation.is_cancelled():
                yield self._event("ResponseCancelled", {"reason": "cancelled"})
                return
            if use_stream:
                # The final usage-only chunk is opt-in on PLaMo.
                options = dict(payload.get("stream_options") or {})
                options.setdefault("include_usage", True)
                payload["stream_options"] = options
            response = self._call_maybe_thread(
                lambda: self._client.chat.completions.create(
                    **payload,
                    stream=use_stream,
                )
            )
            measured_usage: dict[str, int] = {}
            response_metadata: dict[str, Any] = {}
            if use_stream:
                from ..runtime.observability.runtime import (
                    response_metadata_snapshot,
                )

                def chunks_with_usage() -> Iterator[Any]:
                    nonlocal measured_usage
                    chunks = response
                    if self._reads_in_thread:
                        chunks = read_in_thread(response, cancellation)
                    try:
                        for chunk in chunks:
                            chunk_metadata = response_metadata_snapshot(chunk)
                            if chunk_metadata:
                                response_metadata.update(chunk_metadata)
                            if not (_value(chunk, "choices") or []):
                                terminal = openai_compatible_usage_to_dict(
                                    _value(chunk, "usage"), responses=False
                                )
                                if terminal:
                                    measured_usage = terminal
                            yield chunk
                    finally:
                        # iter_until_stopped() closes this generator on Stop;
                        # forward that to the SDK response so the connection
                        # is released instead of waiting for cleanup.
                        close = getattr(response, "close", None)
                        if callable(close):
                            try:
                                close()
                            except Exception:
                                pass

                for text in iter_pfn_stream_content(chunks_with_usage()):
                    if cancellation.is_cancelled():
                        yield self._event("ResponseCancelled", {"reason": "cancelled"})
                        return
                    yield self._event("TextDelta", {"text": text})
                # iter_pfn_stream_content also ends early on Stop; that is a
                # cancellation, not a completed (truncated) response.
                if stream_stop_requested() or cancellation.is_cancelled():
                    yield self._event("ResponseCancelled", {"reason": "cancelled"})
                    return
            else:
                measured_usage = openai_compatible_usage_to_dict(
                    _value(response, "usage"), responses=False
                )
                from ..runtime.observability.runtime import (
                    response_metadata_snapshot,
                )

                response_metadata.update(response_metadata_snapshot(response))
                text, calls = parse_pfn_response(response)
                if text:
                    yield self._event("TextDelta", {"text": text})
                # A missing provider ID used to fall back to the call index,
                # which repeats across rounds and silently collided with an
                # earlier recorded call in the same session. Mint a unique
                # fallback once here so the delta and completion events agree.
                normalized = {
                    index: {
                        "id": call.get("id", "") or f"pfn_fc_{uuid.uuid4().hex[:12]}",
                        "name": call.get("function", {}).get("name", ""),
                        "arguments": call.get("function", {}).get("arguments", ""),
                    }
                    for index, call in enumerate(calls)
                }
                for index, call in normalized.items():
                    yield self._event(
                        "ToolCallDelta",
                        {
                            "index": index,
                            "tool_call_id": str(call["id"] or index),
                            "name_fragment": call["name"],
                            "arguments_fragment": call["arguments"],
                        },
                    )
                yield from self._complete_tools(normalized)
            terminal_data = {"usage": measured_usage} if measured_usage else {}
            terminal_data.update(response_metadata)
            yield self._event("ResponseCompleted", terminal_data)
        except Exception as exc:
            self.last_error = exc
            yield self._event(
                "ResponseFailed",
                {"message": str(exc), "error_type": type(exc).__name__},
            )


__all__ = ["PfnProviderRuntime"]
