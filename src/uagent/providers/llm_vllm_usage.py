"""vLLM-specific OpenAI-compatible usage normalization and request options.

This module deliberately does not duplicate the shared Chat/Responses runtime.
"""

from __future__ import annotations

from typing import Any, Iterator

from ..runtime.provider_usage import usage_field, vllm_usage_to_dict


def request_vllm_chat_stream_usage(payload: dict[str, Any]) -> None:
    """Enable final usage without overriding an explicit stream option."""
    options = dict(payload.get("stream_options") or {})
    options.setdefault("include_usage", True)
    payload["stream_options"] = options


def capture_vllm_responses_usage(stream: Any, *, provider: str, sink: list[Any]) -> Any:
    """Capture vLLM terminal usage without changing other providers' streams."""
    if provider != "vllm":
        return stream

    def _events() -> Iterator[Any]:
        source = (
            stream.iter_events()
            if callable(getattr(stream, "iter_events", None))
            else stream
        )
        try:
            for event in source:
                if getattr(event, "type", None) == "response.completed":
                    response = getattr(event, "response", None)
                    usage = usage_field(response, "usage")
                    if usage is not None:
                        # Keep the original API object; normalize once on publish.
                        sink.append(usage)
                yield event
        finally:
            # Closing this generator early (e.g. after a Stop) must also close
            # the underlying HTTP stream.
            close = getattr(stream, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass

    return _events()


def publish_vllm_legacy_usage(
    core: Any, usage: Any, *, responses: bool, response: Any = None
) -> None:
    """Publish a fresh measured snapshot only after a successful legacy round."""
    if core is None:
        return
    measured = vllm_usage_to_dict(usage, responses=responses)
    if not measured:
        return
    if response is not None:
        from ..runtime.observability.runtime import response_metadata_snapshot

        measured.update(response_metadata_snapshot(response))
    try:
        core._last_responses_usage = measured
    except (AttributeError, TypeError):
        pass
