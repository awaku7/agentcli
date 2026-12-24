"""Diagnosis-only recording of terminal LLM request failures.

Records land in the session store, in a dedicated table outside the
message stream: session loading never returns them, and they are
deleted together with the session. Prompt and response contents are
deliberately excluded. Role ordering is retained to help diagnose
request-shape errors such as misplaced system messages. Recording is
best-effort and must never interrupt the LLM flow.

Media tools (image generation/editing, vision analysis, speech
synthesis, transcription) have no core; they record through
``record_tool_error``, which reaches the same table via the session
store carried on the process-wide tool callbacks.

A host that has to report why a turn produced no answer (the A2A
server) collects the same redacted texts with ``capture_llm_errors``.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from ..utils.secret_mask import mask_args

_CAPTURED: ContextVar[list[str] | None] = ContextVar(
    "uagent_captured_llm_errors", default=None
)


@contextmanager
def capture_llm_errors() -> Iterator[list[str]]:
    """Collect the redacted text of each LLM failure recorded in the block."""
    errors: list[str] = []
    token = _CAPTURED.set(errors)
    try:
        yield errors
    finally:
        _CAPTURED.reset(token)


def _message_role_diagnostics(messages: Any) -> dict[str, Any]:
    if not isinstance(messages, (list, tuple)):
        return {
            "message_count": 0,
            "message_roles": [],
            "system_positions": [],
            "system_after_non_system": False,
        }

    roles: list[str] = []
    system_positions: list[int] = []
    non_system_seen = False
    system_after_non_system = False
    for index, message in enumerate(messages):
        if not isinstance(message, dict):
            role = "unknown"
        else:
            role = str(message.get("role") or "unknown")[:32]
        roles.append(role)
        if role == "system":
            if len(system_positions) < 100:
                system_positions.append(index)
            if non_system_seen:
                system_after_non_system = True
        else:
            non_system_seen = True

    return {
        "message_count": len(roles),
        "message_roles": roles[-256:],
        "system_positions": system_positions,
        "system_after_non_system": system_after_non_system,
    }


def _redacted_error_text(error: BaseException) -> str:
    # Mask the complete exception text before changing its shape or
    # truncating it. The masker's header patterns anchor on line
    # boundaries, so flattening newlines first would let a credential
    # followed by more text pass through in plaintext; cutting first
    # can likewise split a quoted secret so the masker no longer
    # recognizes it. Mask again after flattening to catch anything
    # the joined lines make recognizable, and truncate last.
    text = str(mask_args(str(error), truncate=False))
    text = text.replace("\r", " ").replace("\n", " ")
    text = re.sub(r"\s+", " ", text).strip()
    return str(mask_args(text, truncate=False))[:1000]


def _write_error_event(
    store: Any,
    session_id: Any,
    *,
    provider: str,
    model: str,
    error: BaseException,
    messages: Any,
) -> None:
    status_code = getattr(error, "status_code", None)
    if status_code is not None and not isinstance(status_code, (int, float, str)):
        status_code = str(status_code)[:80]
    store.record_llm_error_event(
        str(session_id),
        provider=str(provider)[:80],
        model=str(model)[:160],
        error_type=type(error).__name__[:160],
        status_code=None if status_code is None else str(status_code)[:80],
        error=_redacted_error_text(error),
        **_message_role_diagnostics(messages),
    )


def record_llm_error(
    *,
    core: Any,
    provider: str,
    model: str,
    error: BaseException,
    messages: Any,
) -> None:
    """Record a redacted LLM failure on the session attached to ``core``.

    Without an attached session store (or with session persistence
    degraded for this run) nothing is stored; an enclosing
    ``capture_llm_errors`` block receives the text either way.
    """
    try:
        captured = _CAPTURED.get()
        if captured is not None:
            captured.append(_redacted_error_text(error))
    except Exception:
        pass
    try:
        # The spinner's final line must not claim success after an error.
        from .spinner import mark_failed

        mark_failed()
    except Exception:
        pass
    try:
        if core is None:
            return
        if getattr(core, "_session_store_write_disabled", False):
            return
        store = getattr(core, "session_store", None)
        if store is None:
            return
        session_id = getattr(core, "_session_store_active_id", None) or getattr(
            core, "session_id", None
        )
        if not session_id:
            return
        _write_error_event(
            store,
            session_id,
            provider=provider,
            model=model,
            error=error,
            messages=messages,
        )
    except Exception:
        return


def record_tool_error(
    *,
    provider: str,
    model: str,
    error: BaseException,
) -> None:
    """Record a redacted media-tool failure via the tool callbacks.

    Tools have no core; the session store and session id arrive through
    the process-wide tool callbacks set by ``session_store_attach``.
    Without them nothing is recorded. Message diagnostics are empty:
    tool calls have no conversation message list.
    """
    try:
        # Imported lazily: llm_error_log must not import tools.context
        # at module level (the tools package imports runtime modules).
        from ..tools.context import get_callbacks

        callbacks = get_callbacks()
        store = getattr(callbacks, "session_store", None)
        session_id = getattr(callbacks, "session_id", None)
        # A private Web room turn only rebinds the core's active
        # session id; the process-wide callbacks still carry the
        # startup session. The bound turn context is the active
        # private session's identity, so prefer it there.
        try:
            from .identity_context import get_current_turn_context

            turn = get_current_turn_context()
            if (
                turn is not None
                and getattr(turn, "private_session", False)
                and getattr(turn, "session_id", None)
            ):
                session_id = turn.session_id
        except Exception:
            pass
        if store is None or not session_id:
            return
        _write_error_event(
            store,
            session_id,
            provider=provider,
            model=model,
            error=error,
            messages=None,
        )
    except Exception:
        return


__all__ = ["capture_llm_errors", "record_llm_error", "record_tool_error"]
