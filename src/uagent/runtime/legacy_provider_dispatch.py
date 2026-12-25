"""Compatibility dispatch tables for provider-family round helpers.

The provider-specific request implementations remain in ``llm_round_helpers``
while this module owns only the selection of an already-normalized caller.
"""

from __future__ import annotations

from typing import Any, Callable

from ..llm_round_helpers import (
    _call_deepseek_round,
    _call_openai_azure_round,
    _call_novita_round,
    _call_together_round,
    _call_vercel_round,
    _call_zai_round,
)
from .legacy_gemini_adapter import _call_gemini_round
from .legacy_claude_adapter import _call_claude_round
from .legacy_converse_adapter import _call_converse_round

_LEGACY_REASONING_ROUND_CALLERS = {
    "zai": _call_zai_round,
    "vercel": _call_vercel_round,
    "together": _call_together_round,
    "novita": _call_novita_round,
}

_LEGACY_GEMINI_ROUND_CALLERS = {
    "gemini": _call_gemini_round,
    "vertexai": _call_gemini_round,
}


def _observed_request_parts(kwargs: dict[str, Any], provider: str) -> Any:
    """Capture available selected tool schemas for metadata-only estimates."""
    messages = kwargs.get("call_messages") or ()
    send_tools = kwargs.get(
        "send_tools", kwargs.get("send_tools_this_round", provider == "claude")
    )
    core = kwargs.get("core")
    selected = getattr(core, "context_tool_specs", None) if send_tools else None
    if isinstance(selected, (list, tuple)) and selected:
        return {"messages": messages, "tools": selected}
    return messages


def _call_with_fallback_chat_span(
    *,
    provider: str,
    caller: Callable[..., Any],
    kwargs: dict[str, Any],
) -> Any:
    """Trace exactly one compatibility provider call, excluding post-processing."""

    from .observability.runtime import (
        fallback_chat_span,
        provider_sdk_diagnostic_span,
    )

    with fallback_chat_span(
        provider=provider,
        model=str(kwargs.get("depname") or ""),
        request_input=_observed_request_parts(kwargs, provider),
        core=kwargs.get("core"),
    ) as observability_span:
        with provider_sdk_diagnostic_span(provider) as provider_diagnostic:
            result = caller(**kwargs)
            if isinstance(result, tuple) and result and isinstance(result[0], bool):
                provider_diagnostic.set_status("ok" if result[0] else "error")
        if isinstance(result, tuple) and result and isinstance(result[0], bool):
            if result[0] and len(result) > 2 and isinstance(result[2], str):
                from .context_tokens import estimate_tokens

                # The fallback observer cannot inspect provider usage directly.
                # Only estimate available generated text, never tool-only output.
                if result[2]:
                    observability_span.set_attribute(
                        "uag.tokens.estimate.output",
                        estimate_tokens(
                            result[2],
                            provider=provider,
                            model=str(kwargs.get("depname") or ""),
                        ),
                    )
            if result[0]:
                observability_span.set_attribute("uag.status", "completed")
                observability_span.set_status("ok")
            else:
                observability_span.set_attribute("uag.status", "failed")
                observability_span.set_status("error", "provider round failed")
        return result


def _call_inception_streaming_round(**kwargs: Any) -> Any:
    """Let each concrete Inception request own exactly one chat span.

    The inner RoundOrchestrator already traces its provider request. If that
    path fails and ``llm_round_helpers`` invokes its direct SDK fallback via
    ``call_maybe_thread_fn``, the wrapper below creates a separate fallback
    span for that replacement request. This avoids both duplicate spans on the
    happy path and missing spans on the direct-fallback path.
    """

    call_maybe_thread_fn = kwargs.get("call_maybe_thread_fn")
    if not callable(call_maybe_thread_fn):
        return _call_openai_azure_round(**kwargs)

    from .observability.runtime import fallback_chat_span

    def traced_call_maybe_thread(fn, *args, **call_kwargs):
        with fallback_chat_span(
            provider="inception",
            model=str(kwargs.get("depname") or ""),
            request_input=_observed_request_parts(kwargs, "inception"),
            core=kwargs.get("core"),
        ) as observability_span:
            result = call_maybe_thread_fn(fn, *args, **call_kwargs)
            # The owning waiter returns before the fallback span closes.
            # A detached worker can only update its local sink, not core.
            usage_sink = getattr(fn, "_uag_inception_usage_sink", None)
            core = kwargs.get("core")
            if usage_sink and core is not None:
                core._last_responses_usage = usage_sink[-1]
            observability_span.set_attribute("uag.status", "completed")
            observability_span.set_status("ok")
            return result

    inner_kwargs = dict(kwargs)
    inner_kwargs["call_maybe_thread_fn"] = traced_call_maybe_thread
    return _call_openai_azure_round(**inner_kwargs)


def call_legacy_gemini_round(*, provider: str, **kwargs: Any) -> Any:
    """Dispatch Gemini-family rounds through the compatibility registry."""
    try:
        caller = _LEGACY_GEMINI_ROUND_CALLERS[(provider or "").strip().lower()]
    except KeyError as exc:
        raise ValueError(f"unsupported Gemini provider: {provider}") from exc
    if caller is _call_gemini_round:
        from .. import llm_round_helpers

        kwargs.setdefault("gemini_chat_fn", llm_round_helpers.gemini_chat_with_tools)
    return _call_with_fallback_chat_span(
        provider=provider,
        caller=caller,
        # Vertex AI has its own models, regions and request options.
        kwargs={**kwargs, "provider": provider},
    )


def call_legacy_claude_round(*, provider: str = "claude", **kwargs: Any) -> Any:
    """Dispatch Anthropic Messages-compatible rounds through the adapter."""
    from .. import llm_round_helpers

    kwargs.setdefault("claude_chat_fn", llm_round_helpers.claude_chat_with_tools)
    return _call_with_fallback_chat_span(
        provider=provider,
        caller=_call_claude_round,
        kwargs={**kwargs, "provider": provider},
    )


def call_legacy_converse_round(*, provider: str = "bedrock", **kwargs: Any) -> Any:
    """Dispatch Bedrock Converse rounds through the adapter."""
    from .. import llm_round_helpers

    kwargs.setdefault(
        "converse_chat_fn", llm_round_helpers.bedrock_converse_chat_with_tools
    )
    return _call_with_fallback_chat_span(
        provider=provider,
        caller=_call_converse_round,
        kwargs={**kwargs, "provider": provider},
    )


def call_legacy_openai_azure_round(**kwargs: Any) -> Any:
    """Dispatch OpenAI-compatible Chat/Responses rounds."""
    provider = str(kwargs.get("provider") or "").strip().lower()
    if provider == "inception" and bool(kwargs.get("stream_responses")):
        return _call_inception_streaming_round(**kwargs)
    return _call_with_fallback_chat_span(
        provider=provider,
        caller=_call_openai_azure_round,
        kwargs=kwargs,
    )


def call_legacy_deepseek_round(
    *,
    provider: str,
    use_responses_api: bool,
    client: Any,
    depname: str,
    call_messages: list[dict[str, Any]],
    core: Any,
    make_client_fn: Any,
    call_maybe_thread_fn: Any,
    stream_responses: bool,
    send_tools_this_round: bool,
    max_retries_429: int,
    retry_base: float,
    retry_cap: float,
    messages: list[dict[str, Any]],
    responses_state: dict[str, Any],
) -> Any:
    """Dispatch DeepSeek's Responses compatibility route or chat route."""
    common_kwargs = {
        "client": client,
        "depname": depname,
        "call_messages": call_messages,
        "core": core,
        "make_client_fn": make_client_fn,
        "call_maybe_thread_fn": call_maybe_thread_fn,
        "send_tools_this_round": send_tools_this_round,
        "max_retries_429": max_retries_429,
        "retry_base": retry_base,
        "retry_cap": retry_cap,
        "provider": provider,
    }
    if use_responses_api and provider == "deepseek":
        caller = _call_openai_azure_round
        call_kwargs = {
            **common_kwargs,
            "use_responses_api": use_responses_api,
            "stream_responses": stream_responses,
            "messages": messages,
            "responses_state": responses_state,
        }
    else:
        caller = _call_deepseek_round
        call_kwargs = common_kwargs
    return _call_with_fallback_chat_span(
        provider=provider,
        caller=caller,
        kwargs=call_kwargs,
    )


def call_legacy_reasoning_round(*, provider: str, **kwargs: Any) -> Any:
    """Dispatch shared reasoning-provider rounds through one registry."""
    try:
        caller = _LEGACY_REASONING_ROUND_CALLERS[(provider or "").strip().lower()]
    except KeyError as exc:
        raise ValueError(f"unsupported legacy reasoning provider: {provider}") from exc
    return _call_with_fallback_chat_span(
        provider=provider,
        caller=caller,
        kwargs=kwargs,
    )


__all__ = [
    "call_legacy_claude_round",
    "call_legacy_converse_round",
    "call_legacy_deepseek_round",
    "call_legacy_gemini_round",
    "call_legacy_openai_azure_round",
    "call_legacy_reasoning_round",
]
