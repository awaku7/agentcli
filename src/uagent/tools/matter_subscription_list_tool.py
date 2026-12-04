from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from ._matter_subscribe import list_subscriptions
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

BUSY_LABEL = False
STATUS_LABEL = "tool:matter_subscription_list"

TOOL_SPEC: dict[str, Any] = {
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "type": "function",
    "x_parallel_safe": True,
    "function": {
        "name": "matter_subscription_list",
        "description": _(
            "tool.description",
            default="List active Matter device subscriptions.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "matter subscription list",
                "matter_subscription_list",
                "matter",
                "MATTER",
                "subscription",
                "active",
                "subscriptions",
            ],
        ),
        "x_search_terms_en": [
            "matter subscription list",
            "matter_subscription_list",
            "matter",
            "MATTER",
            "subscription",
            "active",
            "subscriptions",
        ],
        "parameters": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
}


def _format_text(result: dict[str, Any]) -> str:
    items = result.get("items", [])
    if not items:
        return "No active subscriptions."
    lines = [f"Active subscriptions: {result.get('count', 0)}"]
    for sub in items:
        lines.append(
            f"  [{sub.get('subscription_id')}] {sub.get('dev')} "
            f"(remaining: {sub.get('remaining_seconds')}s)"
        )
    return "\n".join(lines)


def _run_tool_impl(args: dict[str, Any]) -> str:
    items = list_subscriptions()
    result = {
        "ok": True,
        "count": len(items),
        "items": items,
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    return json.dumps(result, ensure_ascii=False)


def run_tool(args: dict[str, Any]) -> str:
    """Tool boundary: convert the implementation's payload to the envelope.

    _run_tool_impl returns the tool's JSON payload (an "ok" flag, an
    optional error, and result fields). The first line of the text
    rendering becomes the envelope summary; a dict error's code
    invalid_argument maps to the args outcome and timeout to tout.
    """
    raw = _run_tool_impl(args)
    payload = json.loads(raw)
    if "ok" in payload and "msg" in payload:
        # A validation return already in envelope form passes through.
        return raw
    data = {key: value for key, value in payload.items() if key not in ("ok", "error")}
    if payload.get("ok"):
        return make_std_response(True, _format_text(payload).splitlines()[0], data)
    error = payload.get("error")
    message = ""
    code = ""
    if isinstance(error, dict):
        message = str(error.get("message") or "")
        code = str(error.get("code") or "")
    elif error is not None:
        message = str(error)
    if isinstance(error, dict):
        # Keep the detailed error object in the payload; the envelope
        # status carries only the outcome class.
        data["error"] = error
    status = None
    if code == "invalid_argument":
        status = "invalid_args"
    elif code == "timeout":
        status = "timeout"
    return make_std_response(False, message or "error", data, status=status)
