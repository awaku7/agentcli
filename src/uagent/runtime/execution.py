from __future__ import annotations

import asyncio
import threading
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING

from .lifecycle import (
    AgentLifecycle,
    InvalidLifecycleTransition,
    LifecycleSnapshot,
)
from .logging_setup import log_event

if TYPE_CHECKING:
    from .identity_context import TurnContext


class _AgentCorrelationState:
    """One synchronized terminal correlation-attempt state per Agent span."""

    __slots__ = ("span", "_finalized", "_lock")

    def __init__(self, span: object) -> None:
        self.span = span
        self._finalized = False
        self._lock = threading.Lock()

    def claim(self, span: object) -> bool:
        if span is not self.span:
            return False
        with self._lock:
            if self._finalized:
                return False
            self._finalized = True
            return True


_CURRENT_LIFECYCLE: ContextVar[AgentLifecycle | None] = ContextVar(
    "uagent_current_lifecycle", default=None
)
_CURRENT_CALLBACK: ContextVar[Callable[[LifecycleSnapshot], None] | None] = ContextVar(
    "uagent_current_lifecycle_callback", default=None
)
_CURRENT_AGENT_SPAN: ContextVar[object | None] = ContextVar(
    "uagent_current_agent_span", default=None
)
_CURRENT_AGENT_CORRELATION_STATE: ContextVar[_AgentCorrelationState | None] = (
    ContextVar("uagent_current_agent_correlation_state", default=None)
)
_TOOL_RUNNER_ACTIVE: ContextVar[bool] = ContextVar(
    "uagent_tool_runner_active", default=False
)


def tool_runner_active() -> bool:
    """Whether execution is currently inside a centralized tool runner."""
    return _TOOL_RUNNER_ACTIVE.get()


def set_tool_runner_active(active: bool):
    """Set tool-runner status and return a token for reset()."""
    return _TOOL_RUNNER_ACTIVE.set(active)


def reset_tool_runner_active(token) -> None:
    _TOOL_RUNNER_ACTIVE.reset(token)


_LIFECYCLE_EVENTS = {
    "CREATED": "agent.created",
    "RUNNING": "agent.started",
    "WAITING_TOOL": "agent.waiting_tool",
    "COMPLETED": "agent.completed",
    "FAILED": "agent.failed",
    "CANCELLED": "agent.cancelled",
    "TIMEOUT": "agent.timeout",
    "PAUSED": "agent.paused",
}


def _attach_turn_correlation(
    observability_span: object, turn_context: TurnContext
) -> bool:
    try:
        from .observability.pseudonymous_correlation import (
            attach_pseudonymous_correlation,
        )
        from .observability.settings import get_observability_settings
        from .observability.user_identity import user_attributes

        settings = get_observability_settings()
        for key, value in user_attributes(turn_context, settings).items():
            observability_span.set_attribute(key, value)

        return bool(
            attach_pseudonymous_correlation(
                observability_span,
                turn_context,
                settings,
            )
        )
    except Exception:
        return False


def apply_turn_context_to_current_agent_span(turn_context: TurnContext) -> None:
    """Enrich an already-open Agent span when a host resolves its turn later."""

    observability_span = _CURRENT_AGENT_SPAN.get()
    if observability_span is None:
        return
    try:
        observability_span.set_attribute("uag.entry_point", turn_context.entry_point)
        observability_span.set_attribute("uag.auth.kind", turn_context.authn_kind)
        if turn_context.session_id:
            observability_span.set_attribute(
                "gen_ai.conversation.id", turn_context.session_id
            )
    except Exception:
        pass
    correlation_state = _CURRENT_AGENT_CORRELATION_STATE.get()
    if correlation_state is not None and correlation_state.claim(observability_span):
        _attach_turn_correlation(observability_span, turn_context)


@contextmanager
def lifecycle_execution(
    lifecycle: AgentLifecycle | None = None,
    *,
    cancel_exceptions: tuple[type[BaseException], ...] = (),
    on_transition: Callable[[LifecycleSnapshot], None] | None = None,
    turn_context: TurnContext | None = None,
) -> Iterator[AgentLifecycle]:
    """Track one synchronous Agent execution with a shared lifecycle.

    The context manager deliberately treats cancellation-like exceptions as a
    cancelled execution and all other exceptions as failures. Invalid terminal
    transitions are ignored so a concurrent cancellation remains authoritative.

    When observability is enabled, this is the canonical ``invoke_agent`` span
    boundary. Web callers pass their already-authorized ``TurnContext``. Web
    turns stay detached as fresh roots unless the server previously bound an
    explicitly trusted reverse-proxy trace carrier for this worker context.
    """
    from .identity_context import get_current_turn_context
    from .observability.bootstrap import get_observability_backend

    current = lifecycle or AgentLifecycle()
    effective_turn_context = turn_context or get_current_turn_context()
    span_attributes = {
        "uag.agent.name": "uag",
        "uag.agent.lifecycle_status": current.status.value.lower(),
    }
    if effective_turn_context is not None:
        span_attributes["uag.entry_point"] = effective_turn_context.entry_point
        span_attributes["uag.auth.kind"] = effective_turn_context.authn_kind
        if effective_turn_context.session_id:
            span_attributes["gen_ai.conversation.id"] = (
                effective_turn_context.session_id
            )
    backend = get_observability_backend()
    is_web_root = bool(
        effective_turn_context is not None
        and effective_turn_context.entry_point == "web"
    )
    trusted_ingress_carrier: dict[str, str] = {}
    if is_web_root:
        try:
            from .observability.trusted_ingress import get_trusted_ingress_carrier

            trusted_ingress_carrier = get_trusted_ingress_carrier()
        except Exception:
            trusted_ingress_carrier = {}

    with ExitStack() as observability_stack:
        try:
            from .observability.trace_ownership_runtime import (
                masked_trace_ownership_scope,
            )

            observability_stack.enter_context(masked_trace_ownership_scope())
        except Exception:
            pass

        trusted_parent_attached = False
        if is_web_root and trusted_ingress_carrier:
            try:
                trusted_parent_attached = bool(
                    observability_stack.enter_context(
                        backend.attach_remote_context(trusted_ingress_carrier)
                    )
                )
            except Exception:
                trusted_parent_attached = False
        observability_span = observability_stack.enter_context(
            backend.start_span(
                "invoke_agent",
                attributes=span_attributes,
                root=is_web_root and not trusted_parent_attached,
            )
        )
        try:
            from .observability.trace_ownership_runtime import (
                admit_current_segment,
                bound_trace_ownership_scope,
            )

            ownership_binding = admit_current_segment(
                backend,
                effective_turn_context,
                observability_span,
            )
            observability_stack.enter_context(
                bound_trace_ownership_scope(ownership_binding)
            )
        except Exception:
            pass

        correlation_state = _AgentCorrelationState(observability_span)
        if effective_turn_context is not None and correlation_state.claim(
            observability_span
        ):
            _attach_turn_correlation(
                observability_span,
                effective_turn_context,
            )
        try:
            from .observability.content_runtime import bind_agent_content_capture
            from .observability.settings import get_observability_settings

            observability_stack.enter_context(
                bind_agent_content_capture(
                    observability_span,
                    get_observability_settings(),
                )
            )
        except Exception:
            pass
        lifecycle_token = _CURRENT_LIFECYCLE.set(current)
        callback_token = _CURRENT_CALLBACK.set(on_transition)
        span_token = _CURRENT_AGENT_SPAN.set(observability_span)
        correlation_token = _CURRENT_AGENT_CORRELATION_STATE.set(correlation_state)
        if current.status.value == "CREATED":
            _emit_lifecycle_events(current.snapshot())
        _safe_transition(current, "start")
        try:
            try:
                yield current
            except (asyncio.CancelledError, KeyboardInterrupt, SystemExit):
                _safe_transition(current, "cancel")
                raise
            except TimeoutError:
                _safe_transition(current, "timeout")
                raise
            except BaseException as exc:
                if cancel_exceptions and isinstance(exc, cancel_exceptions):
                    _safe_transition(current, "cancel")
                else:
                    _safe_transition(current, "fail")
                raise
            else:
                _safe_transition(current, "complete")
        finally:
            lifecycle_status = current.status.value
            observability_span.set_attribute(
                "uag.agent.lifecycle_status", lifecycle_status.lower()
            )
            if lifecycle_status == "COMPLETED":
                observability_span.set_status("ok")
            elif lifecycle_status in {"FAILED", "TIMEOUT"}:
                observability_span.set_status("error", lifecycle_status.lower())
            elif lifecycle_status == "CANCELLED":
                observability_span.set_status("unset", "cancelled")
            _CURRENT_AGENT_CORRELATION_STATE.reset(correlation_token)
            _CURRENT_AGENT_SPAN.reset(span_token)
            _CURRENT_CALLBACK.reset(callback_token)
            _CURRENT_LIFECYCLE.reset(lifecycle_token)


def current_lifecycle() -> AgentLifecycle | None:
    return _CURRENT_LIFECYCLE.get()


def mark_current_lifecycle_failed() -> None:
    """Fail the active lifecycle through the canonical event/callback boundary."""

    lifecycle = current_lifecycle()
    if lifecycle is not None:
        _safe_transition(lifecycle, "fail")


def mark_tool_waiting() -> None:
    lifecycle = current_lifecycle()
    if lifecycle is not None:
        _safe_transition(lifecycle, "waiting_for_tool")
    try:
        from .observability.runtime import start_pending_tool_span

        start_pending_tool_span()
    except Exception:
        pass


def mark_tool_running() -> None:
    lifecycle = current_lifecycle()
    if lifecycle is not None:
        _safe_transition(lifecycle, "resume")

    # The centralized tool runner calls this from its ``finally`` block. If a
    # BaseException such as KeyboardInterrupt/CancelledError is still active,
    # no terminal tool.completed/tool.failed event will follow, so close the
    # current tool span here instead of leaking its OTel context.
    try:
        import sys

        if sys.exc_info()[0] is not None:
            from .observability.runtime import abandon_active_tool_span

            abandon_active_tool_span()
    except Exception:
        pass


def _safe_transition(lifecycle: AgentLifecycle, method: str) -> None:
    try:
        snapshot = getattr(lifecycle, method)()
    except InvalidLifecycleTransition:
        return
    _emit_lifecycle_events(snapshot)
    callback = _CURRENT_CALLBACK.get()
    if callback is not None:
        try:
            callback(snapshot)
        except Exception:
            pass


def _emit_lifecycle_events(snapshot: LifecycleSnapshot) -> None:
    fields = {"status": snapshot.status.value, "updated_at": snapshot.updated_at}
    try:
        log_event("agent.lifecycle.changed", **fields)
        event_name = _LIFECYCLE_EVENTS.get(snapshot.status.value)
        if event_name is not None:
            log_event(event_name, **fields)
    except Exception:
        pass
