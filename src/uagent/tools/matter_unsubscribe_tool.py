from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from ._matter_subscribe import remove_subscription
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

BUSY_LABEL = False
STATUS_LABEL = "tool:matter_unsubscribe"

TOOL_SPEC: dict[str, Any] = {
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "type": "function",
    "x_parallel_safe": True,
    "function": {
        "name": "matter_unsubscribe",
        "description": _(
            "tool.description",
            default="Remove a Matter device subscription.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "matter unsubscribe",
                "matter_unsubscribe",
                "matter",
                "MATTER",
                "remove",
                "subscription",
            ],
        ),
        "x_search_terms_en": [
            "matter unsubscribe",
            "matter_unsubscribe",
            "matter",
            "MATTER",
            "remove",
            "subscription",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "subscription_id": {
                    "type": "string",
                    "description": _(
                        "param.subscription_id.description",
                        default="Subscription ID to remove.",
                    ),
                },
            },
            "required": ["subscription_id"],
            "additionalProperties": False,
        },
    },
}


def _run_tool_impl(args: dict[str, Any]) -> str:
    sub_id = str(args.get("subscription_id") or "").strip()

    if not sub_id:
        payload = {
            "ok": False,
            "error": {
                "code": "invalid_argument",
                "message": _(
                    "err.subscription_id_required",
                    default="Subscription ID is required.",
                ),
            },
        }
        return json.dumps(payload, ensure_ascii=False)

    found = remove_subscription(sub_id)
    if not found:
        payload = {
            "ok": False,
            "error": {
                "code": "not_found",
                "message": _(
                    "err.subscription_not_found", default="Subscription not found: {id}"
                ).format(id=sub_id),
            },
        }
        return json.dumps(payload, ensure_ascii=False)

    result = {
        "ok": True,
        "removed": sub_id,
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    return json.dumps(result, ensure_ascii=False)


def _format_text(result: dict[str, Any]) -> str:
    if not result.get("ok"):
        error = result.get("error", {})
        return f"Error: {error.get('message', 'unknown error')}"
    return f"Subscription removed: {result.get('removed', '?')}"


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
