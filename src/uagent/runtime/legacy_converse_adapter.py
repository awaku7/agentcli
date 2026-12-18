"""Bedrock Converse adapter extracted from legacy round helpers."""

from __future__ import annotations

from typing import Any

from ..i18n import _
from ..llm_helpers import _maybe_print_certifi_where
from ..providers.llm_bedrock_converse import bedrock_converse_chat_with_tools
from ..runtime.error_renderer import exception_text
from .retry_coordinator import RoundRetryCoordinator


def _call_converse_round(
    *,
    client: Any,
    depname: str,
    call_messages: list[dict[str, Any]],
    core: Any,
    make_client_fn: Any,
    call_maybe_thread_fn: Any,
    max_retries_429: int,
    retry_base: float,
    retry_cap: float,
    send_tools: bool = True,
    provider: str = "bedrock",
    converse_chat_fn: Any = None,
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
    assistant_text = ""
    tool_calls_list: list[dict[str, Any]] = []

    while True:
        try:
            assistant_text, tool_calls_list = call_maybe_thread_fn(
                lambda: (converse_chat_fn or bedrock_converse_chat_with_tools)(
                    client,
                    depname,
                    call_messages,
                    on_output_config_fallback=lambda m: print(m),
                    send_tools=send_tools,
                    core=core,
                    provider=provider,
                )
            )
            break
        except Exception as e:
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
                    "[Bedrock Converse Error] "
                    + _("429 retry limit (%(max_retries)s) reached.")
                    % {"max_retries": max_retries_429}
                )
                _maybe_print_certifi_where(e)
                print(exception_text(e))
                _record_request_error(e)
                return False, client, "", []
            print(
                _(
                    "[Bedrock Converse Error] An error occurred while generating a response."
                )
            )
            _maybe_print_certifi_where(e)
            print(exception_text(e))
            _record_request_error(e)
            return False, client, "", []

    return True, client, assistant_text, tool_calls_list


__all__ = ["_call_converse_round"]
