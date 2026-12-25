"""Registry runtime for providers whose adapter sends the request itself."""

from __future__ import annotations

from typing import Any, Iterator, Mapping

from ..runtime.round_contracts import (
    CancellationToken,
    ProviderProjection,
    SerializedRequest,
    StreamEvent,
)
from .openai_compatible_runtime import OpenAICompatibleRuntime


class AdapterRuntime(OpenAICompatibleRuntime):
    """Turn the finished reply of a provider adapter into round events.

    The adapter converts the conversation, chooses the options and shows what
    arrives before the reply is complete.
    """

    # The older round calls the same function: it could only repeat a failure of
    # our own code, and pay for the reply again.
    shares_older_adapter = True

    def __init__(self, *, core: Any = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._core = core

    def serialize(self, projection: ProviderProjection) -> SerializedRequest:
        """Hand over the conversation without any Chat Completions options."""
        payload = {
            "model": projection.model,
            "messages": list(projection.messages),
            **projection.options,
        }
        if projection.tool_specs:
            payload["tools"] = list(projection.tool_specs)
        return SerializedRequest(
            identifiers=self._identifiers,
            plan_id=projection.plan_id,
            projection_id=projection.projection_id,
            provider=projection.provider,
            model=projection.model,
            payload=payload,
        )

    def _ask(self, payload: Mapping[str, Any]) -> Any:
        """Send the request. This may run in another thread."""
        raise NotImplementedError

    def _read_reply(self, reply: Any) -> tuple[str, list[dict[str, Any]]]:
        """The text and the tool calls of what ``_ask`` returned."""
        return reply

    def _set_on_core(self, name: str, value: Any) -> None:
        try:
            setattr(self._core, name, value)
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
        self._set_on_core("_last_responses_usage", None)
        try:
            reply = self._call_maybe_thread(lambda: self._ask(payload))
            text, tool_calls = self._read_reply(reply)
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


__all__ = ["AdapterRuntime"]
