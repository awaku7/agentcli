"""What one LLM round does after its provider request failed.

Both round implementations (the provider registry and the older
OpenAI-compatible round) ask :class:`RoundErrorRecovery` whether to send the
request again and with which changes, so there is one set of rules. The caller
owns the request itself; this module owns the retry budget, the messages shown
to the user and the error record.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any, Callable
from urllib.error import URLError

from .._lazy_sdk import is_openai_error
from ..i18n import _
from .error_renderer import (
    exception_text,
    is_zscaler_responses_block,
    provider_error_label,
)
from .retry_coordinator import RoundRetryCoordinator
from .round_ui import stop_round_spinner

_STALE_CONTINUATION_MARKERS = (
    "no tool call found",
    "no tool output found",
    "previous_response_id",
    "invalid_prompt",
    "expected null, received string",
    # Meta may report an expired Responses continuation without naming
    # previous_response_id explicitly.
    "referenced response not found",
    "response not found or expired",
)

# Raised by our own conversion code, not by a provider or its SDK.
_DEFECT_TYPES = (
    AssertionError,
    AttributeError,
    LookupError,
    NotImplementedError,
    TypeError,
    ValueError,
)

# gRPC statuses that the same request can only repeat.
_FINAL_GRPC_STATUSES = frozenset(
    {
        "INVALID_ARGUMENT",
        "NOT_FOUND",
        "PERMISSION_DENIED",
        "UNAUTHENTICATED",
        "UNIMPLEMENTED",
    }
)


class ProviderStreamError(RuntimeError):
    """A failure the provider reported inside its stream, without raising."""

    def __init__(self, error: Any) -> None:
        details = dict(error or {})
        super().__init__(str(details.get("message") or "the response failed"))
        self.body = {"error": details}


@dataclass(frozen=True)
class RecoveryDecision:
    """Whether to send the request again, and what to send it with."""

    retry: bool
    client: Any
    call_messages: list[dict[str, Any]]
    send_tools: bool
    disable_reasoning: bool = False


def error_text_of(exc: BaseException) -> str:
    """The lowered message, body and response text of a provider error."""
    parts = [str(exc)]
    body = getattr(exc, "body", None)
    if body is not None:
        parts.append(str(body))
    raw = getattr(exc, "response", None)
    if raw is not None:
        try:
            parts.append(str(getattr(raw, "text", "") or ""))
        except Exception:
            pass
    return "\n".join(parts).lower()


def _http_status(exc: BaseException) -> int | None:
    from .llm_error_classifier import LLMErrorClassifier

    return LLMErrorClassifier._status_code(exc)


def _grpc_status(exc: BaseException) -> str:
    code = getattr(exc, "code", None)
    if not callable(code):
        return ""
    try:
        return str(getattr(code(), "name", "") or "")
    except Exception:
        return ""


def _is_sdk_connection_error(exc: BaseException) -> bool:
    """Whether a provider SDK (OpenAI, zai or Together) could not connect."""
    return is_openai_error(exc, "APIConnectionError") or any(
        cls.__name__ == "APIConnectionError" for cls in type(exc).__mro__
    )


def _is_bad_request(exc: BaseException) -> bool:
    """Whether the provider refused the request itself, with any SDK."""
    if is_openai_error(exc, "BadRequestError"):
        return True
    from ..llm_errors import _is_rate_limit_error

    return _http_status(exc) == 400 and not _is_rate_limit_error(exc)


def _without_unanswered_calls(
    messages: list[dict[str, Any]],
) -> list[dict[str, Any]] | None:
    """The messages without tool calls that have no result, if there are any."""
    from ..providers.llm_deepseek import _repair_incomplete_tool_sequences

    repaired = copy.deepcopy(messages)
    return repaired if _repair_incomplete_tool_sequences(repaired) else None


def _without_cut_tool_rounds(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop each tool call whose result was cut off, with its whole message.

    Providers refuse a call without its result. The native blocks of the message
    contain the call as well, so removing only ``tool_calls`` is not enough.
    """
    answered = {
        message.get("tool_call_id")
        for message in messages
        if message.get("role") == "tool"
    }
    dropped: set[Any] = set()
    kept: list[dict[str, Any]] = []
    for message in messages:
        call_ids = {
            call.get("id")
            for call in message.get("tool_calls") or []
            if isinstance(call, dict)
        }
        if call_ids - answered:
            dropped |= call_ids
        elif message.get("role") != "tool" or (
            message.get("tool_call_id") not in dropped
        ):
            kept.append(message)
    return kept


def is_adapter_defect(exc: BaseException) -> bool:
    """Whether ``exc`` comes from our own code rather than from a provider."""
    if _http_status(exc) is not None or is_openai_error(exc, "OpenAIError"):
        return False
    return isinstance(exc, _DEFECT_TYPES)


def fallback_reasoning_effort(effort: Any, exc: BaseException) -> str | None:
    """The nearest effort to try when a model rejects ``effort``."""
    nearest = {"minimal": "low", "xhigh": "high"}.get(str(effort or ""))
    if nearest is None:
        return None
    text = error_text_of(exc)
    if any(m in text for m in ("reasoning.effort", "invalid value", "unsupported")):
        return nearest
    return None


class RoundErrorRecovery:
    """Decide on retries for one round, within one shared budget.

    ``retry_once`` allows one plain repeat after a connection failure or an
    unexpected provider error. The registry sets it; the older round, which
    never repeated these, does not.
    """

    def __init__(
        self,
        *,
        provider: str,
        model: str,
        core: Any,
        make_client_fn: Callable[[Any], Any],
        max_retries_429: int,
        retry_base: float,
        retry_cap: float,
        responses_state: Any = None,
        retry_once: bool = False,
    ) -> None:
        self._provider = provider
        self._model = model
        self._core = core
        self._make_client_fn = make_client_fn
        self._max_retries_429 = max_retries_429
        self._retry_base = retry_base
        self._retry_cap = retry_cap
        self._responses_state = responses_state
        self._retry_once = retry_once
        self._prefix = f"[{provider_error_label(provider)} Error] "
        self._attempt_429 = 0
        self._context_overflow_retried = False
        self._stale_retried = False
        self._proxy_retried = False
        self._tool_calls_repaired = False
        self.coordinator = RoundRetryCoordinator(max_retries_429)
        if core is not None:
            self.coordinator.expose_budget(core)

    def authorize(self, reason: str, detail: str) -> bool:
        return self.coordinator.authorize(reason, detail)

    def record(self, exc: BaseException, messages: Any) -> None:
        """Keep the failure for diagnosis and for hosts that report it."""
        try:
            from .llm_error_log import record_llm_error

            record_llm_error(
                core=self._core,
                provider=self._provider,
                model=self._model,
                error=exc,
                messages=messages,
            )
        except Exception:
            # Diagnostics must never interfere with provider error handling.
            pass

    def clear_stale_marker(self) -> None:
        """Allow Responses continuation again after a successful request."""
        state = self._responses_state
        if (
            isinstance(state, dict)
            and state.pop("_stale_rid_occurred", None) is not None
        ):
            self._save_state()

    def handle(
        self,
        exc: Exception,
        *,
        client: Any,
        call_messages: list[dict[str, Any]],
        send_tools: bool,
        use_responses_api: bool,
        used_previous_response_id: bool,
    ) -> RecoveryDecision:
        """Report ``exc`` and decide whether to send the request again."""

        def retry(**changes: Any) -> RecoveryDecision:
            values: dict[str, Any] = {
                "client": client,
                "call_messages": call_messages,
                "send_tools": send_tools,
            }
            values.update(changes)
            return RecoveryDecision(retry=True, **values)

        def fail(*, record: bool = True) -> RecoveryDecision:
            if record:
                self.record(exc, call_messages)
            return RecoveryDecision(
                retry=False,
                client=client,
                call_messages=call_messages,
                send_tools=send_tools,
            )

        # The failed request may have consumed or invalidated the stored
        # response, so the next one replays the local history.
        if isinstance(self._responses_state, dict):
            self._responses_state.pop("previous_response_id", None)
            self._save_state()

        # Handle OpenAI's structured context_length_exceeded code as well
        # as older SDK error messages that only mention the context window.
        from .llm_error_classifier import is_context_overflow_error

        if is_context_overflow_error(exc):
            self.record(exc, call_messages)
            reduced = self._reduced_history(call_messages)
            if reduced is not None:
                stop_round_spinner()
                self._say(
                    _(
                        "Context limit exceeded; retrying once with older "
                        "history reduced and the latest user request kept."
                    )
                )
                return retry(call_messages=reduced)
            self._say(_("Input exceeds the context window."))
            self._show(exc)
            return fail(record=False)

        if (
            use_responses_api
            and not self._proxy_retried
            and is_zscaler_responses_block(exc)
        ):
            if not self.authorize("transport", "responses proxy block"):
                return fail()
            self._proxy_retried = True
            stop_round_spinner()
            self._say(
                "Responses API request was blocked by the proxy; retrying once..."
            )
            return retry()

        is_bad_request = _is_bad_request(exc)
        text = error_text_of(exc)
        is_stale = any(m in text for m in _STALE_CONTINUATION_MARKERS) or (
            "response with id" in text and "not found" in text
        )
        if (
            is_bad_request
            or is_openai_error(exc, "APIResponseValidationError")
            or (
                self._provider.strip().lower() == "vllm"
                and used_previous_response_id
                and getattr(exc, "status_code", None) == 404
                and is_stale
            )
        ):
            if (
                is_bad_request
                and "does not support tools" in text
                and self.authorize("feature_fallback", "tools unsupported")
            ):
                self._say(
                    _(
                        "Model does not support tools. "
                        "Auto-disabling tools and retrying..."
                    )
                )
                from .. import core as _core_module

                _core_module.tools_enabled = False
                # Without tools the skill catalog only points at a tool
                # the model cannot call; later rounds drop it from the
                # history too.
                from .skills_catalog import without_catalog

                return retry(
                    call_messages=without_catalog(call_messages), send_tools=False
                )
            if (
                is_bad_request
                and "does not support thinking" in text
                and self.authorize("feature_fallback", "thinking unsupported")
            ):
                self._say(
                    _(
                        "Model does not support thinking. "
                        "Disabling thinking and retrying..."
                    )
                )
                return retry(disable_reasoning=True)
            if (
                is_bad_request
                and "reasoning_content" in text
                and "passed back" in text
                and self.authorize("feature_fallback", "reasoning not replayable")
            ):
                # Replies from another model, or from a time without reasoning,
                # have none to send back.
                self._say(
                    _(
                        "Earlier replies have no reasoning to send back. "
                        "Disabling thinking and retrying..."
                    )
                )
                return retry(disable_reasoning=True)
            if (
                is_bad_request
                and not self._tool_calls_repaired
                and "insufficient tool messages" in text
            ):
                repaired = _without_unanswered_calls(call_messages)
                if repaired is not None and self.authorize(
                    "feature_fallback", "incomplete tool sequence"
                ):
                    self._tool_calls_repaired = True
                    self._say(_("Repaired incomplete tool sequences, retrying..."))
                    return retry(call_messages=repaired)
            # A Responses continuation can fail when the stored
            # previous_response_id is stale, incomplete, or unsupported
            # (e.g. OpenRouter expects null and may return invalid_prompt
            # with a non-integer error.code that surfaces as
            # APIResponseValidationError).
            if is_stale:
                if self._retry_with_full_history(exc, used_previous_response_id):
                    return retry()
                stop_round_spinner()
                return fail()
            stop_round_spinner()
            self._say(_("400 BadRequest"))
            self._say(
                _("Error code: %(code)s - %(err)s")
                % {
                    "code": getattr(exc, "status_code", 400) or 400,
                    "err": exception_text(exc),
                }
            )
            return fail()

        is_connection_error = _is_sdk_connection_error(exc)
        if is_connection_error or _grpc_status(exc) == "UNAVAILABLE":
            from ..providers.util_providers import (
                is_ssl_cert_error,
                set_ssl_verify_disabled,
            )

            if is_ssl_cert_error(exc):
                if not self.authorize("client_recreate", "ssl verification"):
                    return fail()
                self._say(
                    _(
                        "SSL certificate verification failed. Auto-disabling SSL verify and retrying..."
                    )
                )
                self._show_certifi(exc)
                set_ssl_verify_disabled(True)
                new_client = self._make_client_fn(self._core)[1]
                return retry(client=client if new_client is None else new_client)
        if is_connection_error:
            if self._may_repeat(exc):
                return retry()
            stop_round_spinner()
            self._say(_("Connection error"))
            self._show(exc)
            return fail()
        if isinstance(exc, URLError):
            if self._may_repeat(exc):
                return retry()
            stop_round_spinner()
            print(_("[Network Error]"))
            self._show(exc)
            return fail()

        self._attempt_429, new_client, action = self.coordinator.rate_limit_step(
            exception=exc,
            provider=self._provider,
            model=self._model,
            attempt=self._attempt_429,
            max_retries=self._max_retries_429,
            base=self._retry_base,
            cap=self._retry_cap,
            recreate_client_fn=lambda: self._make_client_fn(self._core)[1],
        )
        if action == "retry":
            return retry(client=client if new_client is None else new_client)
        if action == "give_up":
            self._say(
                _("429 retry limit (%(max_retries)s) reached.")
                % {"max_retries": self._max_retries_429}
            )
            self._show(exc)
            return fail()

        if self._may_repeat(exc):
            return retry()
        stop_round_spinner()
        print("[LLM Error] " + _("Unexpected exception.") + " " + exception_text(exc))
        self._show_certifi(exc)
        return fail()

    def _may_repeat(self, exc: BaseException) -> bool:
        """Charge the one plain repeat, unless it can only fail again."""
        if not self._retry_once or is_adapter_defect(exc):
            return False
        if not getattr(exc, "may_repeat", True):
            return False
        status = _http_status(exc)
        if status is not None and 400 <= status < 500 and status not in {408, 409}:
            return False
        if _grpc_status(exc) in _FINAL_GRPC_STATUSES:
            return False
        if not self.authorize("transport", exception_text(exc)):
            return False
        self._retry_once = False
        return True

    def _reduced_history(
        self, call_messages: list[dict[str, Any]]
    ) -> list[dict[str, Any]] | None:
        if self._context_overflow_retried:
            return None
        from .legacy_context_recovery import rollback_largest_recent_history
        from .message_transform import normalize_surrogates

        messages = list(call_messages)
        try:
            rollback = rollback_largest_recent_history(
                messages, preserve_latest_user=True
            )
        except Exception:
            return None
        if (
            rollback is None
            or rollback.get("removed", 0) <= 0
            or rollback.get("size", 0) <= 512
            or not self.authorize("context_overflow", f"{self._provider}:{self._model}")
        ):
            return None
        self._context_overflow_retried = True
        return normalize_surrogates(_without_cut_tool_rounds(messages))

    def _retry_with_full_history(
        self, exc: BaseException, used_previous_response_id: bool
    ) -> bool:
        """One-shot full-history retry after a bad previous_response_id."""
        state = self._responses_state
        if self._stale_retried:
            stop_round_spinner()
            self._say(
                _(
                    "The Responses API rejected the full-history "
                    "retry; starting a new session is required."
                )
            )
            try:
                from ..core import clear_responses_continuation

                clear_responses_continuation()
            except Exception:
                if isinstance(state, dict):
                    state.pop("previous_response_id", None)
                    state["_stale_rid_occurred"] = True
            return False
        if not self.authorize("stale_continuation", str(exc)):
            return False
        self._stale_retried = True
        if isinstance(state, dict):
            state["_stale_rid_occurred"] = True
            self._save_state()
        # Clear the spinner line first (no-op when disabled).
        stop_round_spinner()
        if used_previous_response_id:
            self._say(_("Stale previous_response_id. Retrying with full history..."))
        else:
            self._say(
                _(
                    "Responses tool chain rejected. "
                    "Retrying with sanitized full history..."
                )
            )
        return True

    def _say(self, text: str) -> None:
        print(self._prefix + text)

    def _show(self, exc: BaseException) -> None:
        self._show_certifi(exc)
        print(exception_text(exc))

    @staticmethod
    def _show_certifi(exc: BaseException) -> None:
        from ..llm_helpers import _maybe_print_certifi_where

        _maybe_print_certifi_where(exc)

    @staticmethod
    def _save_state() -> None:
        from ..core import _save_responses_state

        _save_responses_state()


__all__ = [
    "ProviderStreamError",
    "RecoveryDecision",
    "RoundErrorRecovery",
    "error_text_of",
    "fallback_reasoning_effort",
    "is_adapter_defect",
]
