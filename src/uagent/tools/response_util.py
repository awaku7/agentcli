"""Utility for standardizing tool responses."""

from __future__ import annotations

import json
from typing import Any, Optional


def make_response(ok: bool, message: str, data: Optional[dict[str, Any]] = None) -> str:
    """Create a standardized JSON response string.

    Format:
    {
        "ok": bool,
        "message": str,
        "data": dict | None
    }
    """
    res = {
        "ok": ok,
        "message": message,
    }
    if data is not None:
        res["data"] = data

    return json.dumps(res, ensure_ascii=False)


# The UAG standard tool-result envelope (short keys, to keep results small):
#
#     {"ok": bool, "st": str, "msg": str, "d": dict}
#
# - "ok": whether the call succeeded.
# - "st": the outcome code, one of the wire values in STATUS_WIRE_CODES.
#   Omitted for a plain success; "err" for a plain failure. It is the single
#   source of truth for classification — consumers must not guess the
#   outcome from the "msg" text or the "d" payload. Two denial outcomes
#   are kept apart: "denied" (perm) is the environment refusing (OS
#   permissions, authentication), while "policy" (pol) is UAG's own rules
#   refusing before the tool runs.
# - "msg": a short summary; for a failure, what went wrong.
# - "d": the payload, when there is one.
#
# Code inside UAG uses the long status names (TOOL_RESULT_STATUSES); only
# the JSON form uses the short codes.
TOOL_RESULT_STATUSES = (
    "success",
    "failed",
    "timeout",
    "cancelled",
    "denied",
    "policy",
    "invalid_args",
)

STATUS_WIRE_CODES = {
    "success": "ok",
    "failed": "err",
    "timeout": "tout",
    "cancelled": "cx",
    "denied": "perm",
    "policy": "pol",
    "invalid_args": "args",
}

WIRE_CODE_STATUSES = {code: status for status, code in STATUS_WIRE_CODES.items()}


def make_std_response(
    ok: bool,
    msg: str,
    data: Optional[dict[str, Any]] = None,
    *,
    status: Optional[str] = None,
) -> str:
    """Create a UAG standard envelope JSON string (see the notes above).

    ``status`` takes a long name from TOOL_RESULT_STATUSES and is emitted
    as its short wire code in "st". When omitted, it is derived from
    ``ok``: a success omits "st" entirely, a failure emits "err".
    """
    if status is None:
        status = "success" if ok else "failed"
    if status not in TOOL_RESULT_STATUSES:
        raise ValueError(f"unsupported tool result status: {status}")
    res: dict[str, Any] = {"ok": ok}
    if status != "success":
        res["st"] = STATUS_WIRE_CODES[status]
    res["msg"] = msg
    if data is not None:
        res["d"] = data

    return json.dumps(res, ensure_ascii=False)
