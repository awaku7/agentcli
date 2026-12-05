from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from ._matter_subscribe import create_subscription
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

BUSY_LABEL = False
STATUS_LABEL = "tool:matter_subscribe"

TOOL_SPEC: dict[str, Any] = {
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "type": "function",
    "x_parallel_safe": True,
    "function": {
        "name": "matter_subscribe",
        "description": _(
            "tool.description",
            default="Subscribe to state changes of a Matter device.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "matter subscribe",
                "matter_subscribe",
                "matter",
                "MATTER",
                "changes",
            ],
        ),
        "x_search_terms_en": [
            "matter subscribe",
            "matter_subscribe",
            "matter",
            "MATTER",
            "changes",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "dev": {
                    "type": "string",
                    "description": _(
                        "param.dev.description",
                        default="Device ID (required).",
                    ),
                },
                "endpoint": {
                    "type": "string",
                    "description": _(
                        "param.endpoint.description",
                        default=("Endpoint filter (optional)."),
                    ),
                },
                "cluster": {
                    "type": "string",
                    "description": _(
                        "param.cluster.description",
                        default=("Cluster filter (optional)."),
                    ),
                },
                "attribute": {
                    "type": "string",
                    "description": _(
                        "param.attribute.description",
                        default=("Attribute filter (optional)."),
                    ),
                },
                "duration": {
                    "type": "integer",
                    "default": 3600,
                    "description": _(
                        "param.duration.description",
                        default=("Subscription duration in seconds (default 3600)."),
                    ),
                },
            },
            "required": ["dev"],
            "additionalProperties": False,
        },
    },
}


def _format_text(result: dict[str, Any]) -> str:
    if not result.get("ok"):
        error = result.get("error", {})
        return f"Error: {error.get('message', 'unknown error')}"
    sub = result.get("subscription", {})
    return (
        f"Subscribed to Matter device: {sub.get('dev')}\n"
        f"  Subscription ID: {sub.get('subscription_id')}\n"
        f"  Endpoint: {sub.get('endpoint') or 'all'}\n"
        f"  Cluster: {sub.get('cluster') or 'all'}\n"
        f"  Attribute: {sub.get('attribute') or 'all'}\n"
        f"  Duration: {sub.get('duration')}s\n"
        f"  Remaining: {sub.get('remaining_seconds')}s"
    )


def _run_tool_impl(args: dict[str, Any]) -> str:
    device_id = str(args.get("dev") or "").strip()

    if not device_id:
        payload = {
            "ok": False,
            "error": {
                "code": "invalid_argument",
                "message": _(
                    "err.device_id_required", default="Device ID is required."
                ),
            },
        }
        return json.dumps(payload, ensure_ascii=False)

    sub = create_subscription(
        device_id=device_id,
        endpoint=str(args.get("endpoint")) if args.get("endpoint") else None,
        cluster=str(args.get("cluster")) if args.get("cluster") else None,
        attribute=str(args.get("attribute")) if args.get("attribute") else None,
        duration=int(args.get("duration", 3600)),
    )

    result = {
        "ok": True,
        "subscription": sub,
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
