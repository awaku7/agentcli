"""Gemini/Vertex compatibility adapter extracted from legacy round helpers."""

from __future__ import annotations

from typing import Any

from ..i18n import _
from ..llm_errors import format_provider_error_text
from ..llm_helpers import LLMWaitInterrupted, _maybe_print_certifi_where
from ..providers.gemini_round import GeminiRoundState
from ..providers.llm_gemini import gemini_chat_with_tools
from .legacy_context_recovery import rollback_largest_recent_history
from .llm_error_classifier import is_context_overflow_error
from .retry_coordinator import RoundRetryCoordinator
from .stream_host import build_host_stream_callbacks


def _call_gemini_round(
    *,
    client: Any,
    depname: str,
    call_messages: list[dict[str, Any]],
    history_messages: list[dict[str, Any]] | None = None,
    gemini_cache_name: Any,
    core: Any,
    make_client_fn: Any,
    call_maybe_thread_fn: Any,
    max_retries_429: int,
    retry_base: float,
    retry_cap: float,
    stream_responses: bool,
    force_thinking_level: str | None = None,
    send_tools: bool = True,
    provider: str = "gemini",
    gemini_chat_fn: Any = None,
    retry_coordinator: RoundRetryCoordinator | None = None,
) -> Any:
    def _record_request_error(exc: BaseException) -> None:
        try:
            from .llm_error_log import record_llm_error

            record_llm_error(
                core=core,
                provider=provider,
                model=depname,
                error=exc,
                messages=call_messages,
            )
        except Exception:
            # Diagnostics must never interfere with provider error handling.
            pass

    retry_coordinator = retry_coordinator or RoundRetryCoordinator(max_retries_429)
    retry_coordinator.expose_budget(core)
    attempt_429 = 0
    gemini_content_dump: dict[str, Any] = {}
    assistant_text = ""
    tool_calls_list: list[dict[str, Any]] = []
    state = GeminiRoundState(
        provider=provider,
        model=depname,
        core=core,
        history=history_messages,
        cache_name=gemini_cache_name,
        thinking_level=force_thinking_level,
    )

    while True:
        try:
            assistant_text, tool_calls_list, gemini_content_dump = call_maybe_thread_fn(
                lambda: (gemini_chat_fn or gemini_chat_with_tools)(
                    client,
                    depname,
                    call_messages,
                    cached_content=state.cache_name,
                    stream=stream_responses,
                    core=core,
                    force_thinking_level=state.thinking_level,
                    send_tools=send_tools,
                    provider=provider,
                    callbacks=build_host_stream_callbacks(core),
                )
            )
            break
        except LLMWaitInterrupted:
            return True, client, "", [], {}
        except Exception as e:
            repaired = state.repaired_messages(
                e, call_messages, retry_coordinator.authorize
            )
            if repaired is not None:
                call_messages[:] = repaired
                continue
            if is_context_overflow_error(e) and history_messages is not None:
                rollback = rollback_largest_recent_history(history_messages)
                if rollback is not None:
                    print(
                        _(
                            "context.rollback_user_notice",
                            default=(
                                "[INFO] Context limit exceeded; rolled back from the "
                                "largest message in the last %(lookback)d messages "
                                "(%(removed)d message(s) removed)."
                            ),
                            lookback=10,
                            removed=rollback["removed"],
                        ),
                        flush=True,
                    )
                    _record_request_error(e)
                    return False, client, "", [], {}
            attempt_429, new_client, action = retry_coordinator.rate_limit_step(
                exception=e,
                provider=provider,
                model=depname,
                attempt=attempt_429,
                max_retries=max_retries_429,
                base=retry_base,
                cap=retry_cap,
                recreate_client_fn=(lambda: make_client_fn(core)[1]),
            )
            if action == "retry":
                if new_client is not None:
                    client = new_client
                continue
            if action == "give_up":
                print(
                    "[Claude Error] "
                    + _("429 retry limit (%(max_retries)s) reached.")
                    % {"max_retries": max_retries_429}
                )
                _maybe_print_certifi_where(e)
                print(format_provider_error_text(e))
                _record_request_error(e)
                return False, client, "", [], {}
            print(_("[Gemini Error] An error occurred while generating a response."))
            _maybe_print_certifi_where(e)
            print(format_provider_error_text(e))
            _record_request_error(e)
            return False, client, "", [], {}

    return True, client, assistant_text, tool_calls_list, gemini_content_dump


__all__ = ["_call_gemini_round"]
