"""Runtime helpers that bridge UAG lifecycle boundaries to observability spans."""

from __future__ import annotations

import threading
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Iterator, Mapping

from .api import ObservabilityBackend, ObservabilitySpan
from .bootstrap import get_observability_backend
from .noop import NOOP_SPAN


@dataclass(frozen=True)
class _PendingToolSpan:
    name: str
    side_effect: str = ""
    tool_call_id: str = ""


@dataclass
class _ActiveToolSpan:
    manager: Any
    span: ObservabilitySpan
    tool_name: str = ""
    content_buffer: Any = None
    next_content_ordinal: int = 1
    failed: bool = False


@dataclass
class _ProviderSdkDiagnostic:
    span: ObservabilitySpan | None = None
    status_set: bool = False

    def set_status(self, status: str) -> None:
        if status not in {"unset", "ok", "error"}:
            return
        self.status_set = True
        if self.span is None:
            return
        try:
            self.span.set_status(status)
        except Exception:
            pass


class _ProviderSdkDiagnosticState:
    """One active provider-diagnostic claim owned by one canonical chat span."""

    def __init__(
        self,
        *,
        backend: ObservabilityBackend,
        provider: str,
    ) -> None:
        self._backend = backend
        self._provider = provider
        self._lock = threading.Lock()
        self._active = True
        self._claimed = False

    def start(self, provider: str) -> tuple[Any, ObservabilitySpan] | None:
        """Claim and start the one child while the owning chat scope is active."""

        manager: Any = None
        with self._lock:
            if not self._active or self._claimed or provider != self._provider:
                return None
            self._claimed = True
            try:
                manager = self._backend.start_span(
                    "provider_sdk",
                    attributes={"uag.provider.id": provider},
                )
                span = manager.__enter__()
            except Exception:
                if manager is not None:
                    try:
                        manager.__exit__(None, None, None)
                    except Exception:
                        pass
                return None
            return manager, span

    def close(self) -> None:
        """Prevent copied contexts from creating a child after chat-scope exit."""

        with self._lock:
            self._active = False


_PROVIDER_DIAGNOSTIC_PROVIDERS = frozenset({"openai", "claude"})
_PENDING_TOOL_SPAN: ContextVar[_PendingToolSpan | None] = ContextVar(
    "uagent_pending_tool_observability_span", default=None
)
_ACTIVE_TOOL_SPANS: ContextVar[tuple[_ActiveToolSpan, ...]] = ContextVar(
    "uagent_active_tool_observability_spans", default=()
)
_ACTIVE_PROVIDER_SDK_DIAGNOSTIC_STATE: ContextVar[
    _ProviderSdkDiagnosticState | None
] = ContextVar("uagent_active_provider_sdk_diagnostic_state", default=None)


@contextmanager
def canonical_chat_diagnostic_scope(
    span: ObservabilitySpan,
    backend: ObservabilityBackend,
    provider: object,
) -> Iterator[None]:
    """Bind Phase 4C state only to a successfully created canonical ``chat``."""

    if span is NOOP_SPAN:
        yield
        return
    if type(provider) is not str or provider not in _PROVIDER_DIAGNOSTIC_PROVIDERS:
        yield
        return

    try:
        from .settings import get_observability_settings

        if not backend.enabled:
            yield
            return
        settings = get_observability_settings()
        raw_providers = settings.provider_instrumentation
        if type(raw_providers) is not frozenset or provider not in raw_providers:
            yield
            return
    except Exception:
        yield
        return

    state = _ProviderSdkDiagnosticState(backend=backend, provider=provider)
    token = _ACTIVE_PROVIDER_SDK_DIAGNOSTIC_STATE.set(state)
    try:
        yield
    finally:
        state.close()
        _ACTIVE_PROVIDER_SDK_DIAGNOSTIC_STATE.reset(token)


@contextmanager
def provider_sdk_diagnostic_span(provider: object) -> Iterator[_ProviderSdkDiagnostic]:
    """Trace one selected provider SDK call as a closed metadata-only child span.

    The child is fail-closed unless a live canonical ``chat`` scope owns the same
    logical provider. The shared state binds the exact parent backend and permits
    one terminal child-start attempt, including across copied ContextVars, so one
    canonical chat cannot gain duplicate, cross-provider, or late provider children.
    """

    diagnostic = _ProviderSdkDiagnostic()
    if type(provider) is not str or provider not in _PROVIDER_DIAGNOSTIC_PROVIDERS:
        yield diagnostic
        return

    state = _ACTIVE_PROVIDER_SDK_DIAGNOSTIC_STATE.get()
    if state is None:
        yield diagnostic
        return

    started = state.start(provider)
    if started is None:
        yield diagnostic
        return
    manager, diagnostic.span = started

    try:
        try:
            yield diagnostic
        except BaseException:
            diagnostic.set_status("error")
            raise
        else:
            if not diagnostic.status_set:
                diagnostic.set_status("ok")
    finally:
        try:
            manager.__exit__(None, None, None)
        except Exception:
            pass


def current_conversation_id() -> str:
    """Return the bound turn's session id for GenAI conversation correlation.

    ``gen_ai.conversation.id`` is the conventions' join key between the
    spans of one conversation. The id comes from the bound turn context,
    so a span always names the session its turn actually runs in (for
    example a private Web room's session, not the startup session).
    Returns "" when no turn context is bound.
    """

    try:
        from ..identity_context import get_current_turn_context

        turn = get_current_turn_context()
    except Exception:
        return ""
    if turn is None:
        return ""
    return str(turn.session_id or "").strip()


def response_metadata_attributes(response: Any) -> dict[str, Any]:
    """Extract GenAI response metadata from a provider API response.

    Accepts SDK objects or plain mappings in the Chat Completions shape
    (``choices[].finish_reason``), the Responses shape, or the Gemini
    shape (``model_version``, ``candidates[].finish_reason``). Only values
    the provider actually reported are returned, under the internal
    ``uag.llm.*`` names the semantic mapping exports as
    ``gen_ai.response.*``. Per the conventions, nothing is synthesized:
    a shape with no finish reasons (e.g. Responses) yields none.
    """

    def _field(value: Any, name: str) -> Any:
        if isinstance(value, Mapping):
            return value.get(name)
        return getattr(value, name, None)

    attributes: dict[str, Any] = {}
    model = _field(response, "model") or _field(response, "model_version")
    if isinstance(model, str) and model.strip():
        attributes["uag.llm.response_model"] = model.strip()
    # Gemini generate-content responses name the identifier
    # ``response_id`` instead of ``id``.
    response_id = _field(response, "id") or _field(response, "response_id")
    if isinstance(response_id, str) and response_id.strip():
        attributes["uag.llm.response_id"] = response_id.strip()
    choices = _field(response, "choices")
    if not isinstance(choices, (list, tuple)):
        choices = _field(response, "candidates")
    if isinstance(choices, (list, tuple)):
        reasons: list[str] = []
        for choice in choices:
            reason = _field(choice, "finish_reason")
            if isinstance(reason, str) and reason.strip():
                reasons.append(reason.strip())
        if reasons:
            attributes["uag.llm.finish_reasons"] = reasons
    else:
        # Shapes without per-choice reasons (e.g. Anthropic) report a
        # single stop reason for the whole response.
        stop_reason = _field(response, "stop_reason")
        if isinstance(stop_reason, str) and stop_reason.strip():
            attributes["uag.llm.finish_reasons"] = [stop_reason.strip()]
    return attributes


def response_metadata_snapshot(response: Any) -> dict[str, Any]:
    """Snapshot-dict form of :func:`response_metadata_attributes`.

    Provider usage snapshots (``core._last_responses_usage``) carry the
    metadata under these short keys.
    """

    names = {
        "uag.llm.response_model": "response_model",
        "uag.llm.response_id": "response_id",
        "uag.llm.finish_reasons": "finish_reasons",
    }
    return {
        names[key]: value
        for key, value in response_metadata_attributes(response).items()
    }


def before_structured_event(event_code: str, fields: Mapping[str, Any]) -> None:
    """Update span state before a structured event is serialized.

    Tool dispatch is recorded before confirmation/execution. We retain only safe
    metadata there and start the actual tool span later at the centralized
    lifecycle boundary, so denied confirmations never create execution spans.
    """

    if event_code == "tool.dispatch":
        _PENDING_TOOL_SPAN.set(
            _PendingToolSpan(
                name=str(fields.get("tool") or "").strip(),
                side_effect=str(fields.get("side_effect") or "").strip(),
                tool_call_id=str(fields.get("tool_call_id") or "").strip(),
            )
        )
        return

    active_stack = _ACTIVE_TOOL_SPANS.get()
    if not active_stack:
        return
    active = active_stack[-1]
    if event_code == "tool.failed":
        active.failed = True
        active.span.set_attribute("uag.status", "error")
        error_type = str(fields.get("error_type") or "").strip()
        if error_type:
            active.span.set_attribute("uag.error.type", error_type)
        active.span.set_status("error", error_type or None)
        active.span.add_event("tool.failed")
    elif event_code == "tool.completed" and not active.failed:
        active.span.set_attribute("uag.status", "ok")
        active.span.set_status("ok")
        active.span.add_event("tool.completed")


def after_structured_event(event_code: str) -> None:
    """Close tool spans only after terminal log correlation has been emitted."""

    if event_code not in {"tool.completed", "tool.failed"}:
        return
    _finish_active_tool_span()


def _new_tool_content_buffer() -> Any:
    try:
        from .content_capture import ContentCapturePolicy
        from .settings import get_observability_settings
        from .tool_content_capture import ToolContentCaptureBuffer

        policy = ContentCapturePolicy.from_settings(get_observability_settings())
        if not policy.enabled:
            return None
        return ToolContentCaptureBuffer(policy)
    except Exception:
        return None


def start_pending_tool_span() -> None:
    """Start one logical execute_tool span at the centralized runner boundary."""

    pending = _PENDING_TOOL_SPAN.get()
    _PENDING_TOOL_SPAN.set(None)
    backend = get_observability_backend()
    if not backend.enabled:
        return
    attributes: dict[str, Any] = {}
    tool_name = ""
    if pending is not None:
        tool_name = pending.name
        if pending.name:
            attributes["uag.tool.name"] = pending.name
        if pending.tool_call_id:
            attributes["gen_ai.tool.call.id"] = pending.tool_call_id
        if pending.side_effect:
            attributes["uag.tool.side_effect"] = pending.side_effect
    try:
        manager = backend.start_span("execute_tool", attributes=attributes)
        span = manager.__enter__()
    except Exception:
        return
    active_stack = _ACTIVE_TOOL_SPANS.get()
    _ACTIVE_TOOL_SPANS.set(
        (
            *active_stack,
            _ActiveToolSpan(
                manager=manager,
                span=span,
                tool_name=tool_name,
                content_buffer=_new_tool_content_buffer(),
            ),
        )
    )


def _capture_trusted_tool_content(
    *,
    tool_name: str,
    category: str,
    value: object,
) -> bool:
    active_stack = _ACTIVE_TOOL_SPANS.get()
    if not active_stack:
        return False
    active = active_stack[-1]
    if (
        type(tool_name) is not str
        or not active.tool_name
        or active.tool_name != tool_name
        or active.content_buffer is None
        or active.next_content_ordinal > 32
    ):
        return False
    try:
        from .tool_content_capture import make_tool_candidate

        candidate = make_tool_candidate(
            tool_name=tool_name,
            category=category,
            value=value,
            ordinal=active.next_content_ordinal,
        )
        if candidate is None:
            return False
        if not active.content_buffer.admit(candidate):
            return False
        active.next_content_ordinal += 1
        return True
    except Exception:
        return False


def capture_trusted_tool_arguments(tool_name: str, args: object) -> bool:
    """Submit reviewed tool arguments to the owning ``execute_tool`` span."""

    return _capture_trusted_tool_content(
        tool_name=tool_name,
        category="tool_arguments",
        value=args,
    )


def capture_trusted_tool_result(tool_name: str, result: object) -> bool:
    """Submit a reviewed successful tool result to the owning tool span."""

    return _capture_trusted_tool_content(
        tool_name=tool_name,
        category="tool_result",
        value=result,
    )


def mark_active_tool_span_failed(error_type: str = "") -> None:
    """Mark the active execute_tool span failed for a returned tool failure.

    The centralized runner only observes raised exceptions, so a tool
    that converts a provider failure into a failure result calls this at
    the failure point to give its span the same error status the
    ``tool.failed`` event path produces. Only the exception type name
    is recorded, never the exception message. No-op when no tool span
    is active (observability disabled or outside a tool call).
    """

    try:
        active_stack = _ACTIVE_TOOL_SPANS.get()
        if not active_stack:
            return
        active = active_stack[-1]
        active.failed = True
        active.span.set_attribute("uag.status", "error")
        error_type = str(error_type or "").strip()
        if error_type:
            active.span.set_attribute("uag.error.type", error_type)
        active.span.set_status("error", error_type or None)
        active.span.add_event("tool.failed")
    except Exception:
        pass


def abandon_active_tool_span() -> None:
    """Best-effort cleanup for an unexpected runner path with no terminal event."""

    active_stack = _ACTIVE_TOOL_SPANS.get()
    if not active_stack:
        return
    active = active_stack[-1]
    active.failed = True
    active.span.set_attribute("uag.status", "abandoned")
    active.span.set_status("error", "tool span abandoned")
    _finish_active_tool_span()


def _finish_active_tool_span() -> None:
    active_stack = _ACTIVE_TOOL_SPANS.get()
    if not active_stack:
        return
    active = active_stack[-1]
    _ACTIVE_TOOL_SPANS.set(active_stack[:-1])
    try:
        if active.content_buffer is not None:
            active.content_buffer.emit_to(active.span)
    except Exception:
        pass
    try:
        active.manager.__exit__(None, None, None)
    except Exception:
        pass


def _reset_runtime_observability_for_tests() -> None:
    _PENDING_TOOL_SPAN.set(None)
    _ACTIVE_PROVIDER_SDK_DIAGNOSTIC_STATE.set(None)
    while _ACTIVE_TOOL_SPANS.get():
        _finish_active_tool_span()


__all__ = [
    "abandon_active_tool_span",
    "after_structured_event",
    "before_structured_event",
    "canonical_chat_diagnostic_scope",
    "capture_trusted_tool_arguments",
    "capture_trusted_tool_result",
    "current_conversation_id",
    "mark_active_tool_span_failed",
    "provider_sdk_diagnostic_span",
    "start_pending_tool_span",
]
