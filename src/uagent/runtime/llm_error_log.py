"""Persistent, content-minimal logging for terminal LLM request failures."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from typing import Any

from ..utils.paths import get_log_dir
from ..utils.secret_mask import mask_args
from .error_renderer import exception_text

_WRITE_LOCK = threading.Lock()


def _message_role_diagnostics(messages: Any) -> dict[str, Any]:
    if not isinstance(messages, (list, tuple)):
        return {"message_count": 0, "message_roles": [], "system_positions": []}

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


def record_llm_error(
    *,
    core: Any,
    provider: str,
    model: str,
    error: BaseException,
    messages: Any,
) -> None:
    """Append a redacted LLM failure record under the configured log directory.

    Prompt and response contents are deliberately excluded. Role ordering is
    retained to help diagnose request-shape errors such as misplaced system
    messages. Logging is best-effort and must never interrupt the LLM flow.
    """
    try:
        session_id = getattr(core, "_session_store_active_id", None) or getattr(
            core, "session_id", None
        )
        status_code = getattr(error, "status_code", None)
        if not isinstance(status_code, (int, float, str, type(None))):
            status_code = str(status_code)[:80]
        error_message = str(mask_args(exception_text(error), truncate=False))[:1000]
        record = {
            "schema_version": 1,
            "timestamp": datetime.now(timezone.utc)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "event": "llm_request_error",
            "session_id": str(session_id) if session_id else None,
            "provider": str(provider)[:80],
            "model": str(model)[:160],
            "error_type": type(error).__name__[:160],
            "status_code": status_code,
            "error": error_message,
            **_message_role_diagnostics(messages),
        }
        path = get_log_dir() / "llm_errors.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        encoded = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
        with _WRITE_LOCK, path.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(encoded + "\n")
    except Exception:
        return


__all__ = ["record_llm_error"]
