"""ucp_order_tool

Retrieve orders via UCP.
"""

from __future__ import annotations

from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

import json
from typing import Any

from .ucp_shared import (
    discover_business,
    ucp_request,
    UCPError,
)

BUSY_LABEL = True
STATUS_LABEL = "tool:ucp_order"

TOOL_SPEC: dict[str, Any] = {
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "type": "function",
    "function": {
        "name": "ucp_order",
        "description": _(
            "tool.description",
            default=(
                "Retrieve an order via UCP. "
                "Fetches a specific order by its ID. "
                "The UCP specification defines no order list operation."
            ),
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "business_url": {
                    "type": "string",
                    "description": _(
                        "param.business_url.description",
                        default="Base URL of the business.",
                    ),
                },
                "order_id": {
                    "type": "string",
                    "description": _(
                        "param.order_id.description",
                        default="Order ID to retrieve.",
                    ),
                },
            },
            "required": ["business_url", "order_id"],
            "additionalProperties": False,
        },
    },
}


def _run_tool_impl(args: dict[str, Any]) -> str:
    business_url = str(args.get("business_url") or "").strip()
    order_id = str(args.get("order_id") or "").strip()

    if not business_url:
        return json.dumps(
            {
                "ok": False,
                "error": {
                    "code": "invalid_argument",
                    "message": "business_url is required.",
                },
            },
            ensure_ascii=False,
        )

    if not order_id:
        return json.dumps(
            {
                "ok": False,
                "error": {
                    "code": "invalid_argument",
                    "message": "order_id is required.",
                },
            },
            ensure_ascii=False,
        )

    try:
        profile = discover_business(business_url)
    except Exception as exc:
        return json.dumps(
            {
                "ok": False,
                "error": {"code": "discovery_failed", "message": str(exc)},
            },
            ensure_ascii=False,
        )

    try:
        resp = ucp_request(
            business_url,
            "orders/{id}".format(id=order_id),
            method="GET",
            profile=profile,
        )
    except UCPError as exc:
        return json.dumps(
            {
                "ok": False,
                "error": {"code": "ucp_error", "message": str(exc)},
            },
            ensure_ascii=False,
        )
    except Exception as exc:
        return json.dumps(
            {
                "ok": False,
                "error": {"code": "request_failed", "message": str(exc)},
            },
            ensure_ascii=False,
        )

    return json.dumps(
        {
            "ok": True,
            "business_url": business_url,
            "order_id": order_id,
            "result": resp,
        },
        ensure_ascii=False,
        indent=2,
    )


def run_tool(args: dict[str, Any]) -> str:
    """Tool boundary: convert the implementation's payload to the envelope."""
    raw = _run_tool_impl(args)
    payload = json.loads(raw)
    if "ok" in payload and "msg" in payload:
        # Already an envelope (an early validation return).
        return raw
    message = payload.get("message")
    data = {
        key: value
        for key, value in payload.items()
        if key not in ("ok", "error")
        and not (key == "message" and isinstance(message, str))
    }
    if payload.get("ok", True):
        summary = message if isinstance(message, str) and message else "ok"
        return make_std_response(True, summary, data)
    error = payload.get("error")
    code = ""
    if isinstance(error, dict):
        summary = str(error.get("message") or "")
        code = str(error.get("code") or "")
        data["error"] = error
    elif error is not None:
        summary = message if isinstance(message, str) and message else str(error)
    else:
        summary = message if isinstance(message, str) else ""
    status = None
    if code == "invalid_argument":
        status = "invalid_args"
    elif code == "timeout":
        status = "timeout"
    return make_std_response(False, summary or "error", data, status=status)
