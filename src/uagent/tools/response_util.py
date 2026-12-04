"""Utility for standardizing tool responses."""

from __future__ import annotations

import json
from typing import Any, Optional

# The UAG standard tool-result envelope. ``status`` is the single source of
# truth for how a result is classified; consumers must not guess the outcome
# from the message text or the data payload.
TOOL_RESULT_STATUSES = ("success", "failed", "timeout", "cancelled")


def make_response(
    ok: bool,
    message: str,
    data: Optional[dict[str, Any]] = None,
    *,
    status: Optional[str] = None,
) -> str:
    """Create a standardized JSON response string.

    Format:
    {
        "ok": bool,
        "status": str (optional; one of TOOL_RESULT_STATUSES),
        "message": str,
        "data": dict | None
    }

    ``status`` is omitted unless given, so existing callers keep producing
    the exact same output. Pass it when the outcome is not a plain
    success/failure, e.g. ``status="timeout"`` for a timed-out operation
    (with ``ok=False``).
    """
    if status is not None and status not in TOOL_RESULT_STATUSES:
        raise ValueError(f"unsupported tool result status: {status}")
    res: dict[str, Any] = {
        "ok": ok,
        "message": message,
    }
    if status is not None:
        res["status"] = status
    if data is not None:
        res["data"] = data

    return json.dumps(res, ensure_ascii=False)
