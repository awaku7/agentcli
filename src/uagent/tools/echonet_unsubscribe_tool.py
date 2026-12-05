from __future__ import annotations

import json
from typing import Any

from .echonet_shared import list_subscriptions, unsubscribe
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

BUSY_LABEL = True
STATUS_LABEL = "tool:echonet_unsubscribe"

TOOL_SPEC: dict[str, Any] = {
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "type": "function",
    "x_parallel_safe": True,
    "function": {
        "name": "echonet_unsubscribe",
        "description": _(
            "tool.description",
            default=(
                "Cancel an ECHONET Lite INF subscription by listener_id, "
                "or list active subscriptions."
            ),
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "echonet unsubscribe",
                "echonet_unsubscribe",
                "echonet",
                "ECHONET",
                "cancel",
                "subscription",
                "listener_id",
            ],
        ),
        "x_search_terms_en": [
            "echonet unsubscribe",
            "echonet_unsubscribe",
            "echonet",
            "ECHONET",
            "cancel",
            "subscription",
            "listener_id",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["unsubscribe", "list"],
                    "default": "unsubscribe",
                    "description": _(
                        "param.action.description",
                        default="Action: 'unsubscribe' (default) or 'list'.",
                    ),
                },
                "listener_id": {
                    "type": "string",
                    "description": _(
                        "param.listener_id.description",
                        default="Listener ID to unsubscribe (required for action=unsubscribe).",
                    ),
                },
            },
            "additionalProperties": False,
        },
    },
}


def _format_list(payload: dict[str, Any]) -> str:
    if not payload.get("ok"):
        return f"Error: {payload.get('error', 'unknown')}"
    subs = payload.get("subscriptions") or []
    if not subs:
        return _(
            "msg.no_subscriptions", default="No active ECHONET Lite subscriptions."
        )
    lines = [
        _(
            "msg.header",
            default="Active ECHONET Lite subscriptions ({count}):",
            count=len(subs),
        )
    ]
    for s in subs:
        label = s.get("label") or s.get("ip", "?")
        lines.append(f"  [{s.get('listener_id')}] {label} @ {s.get('ip')}")
    return "\n".join(lines).strip()


def _format_unsub(payload: dict[str, Any]) -> str:
    if not payload.get("ok"):
        return f"Error: {payload.get('error', 'unknown')}"
    return _(
        "msg.unsubscribed", default="ECHONET Lite subscription {id} cancelled."
    ).format(id=payload.get("listener_id", "?"))


def _run_tool_impl(args: dict[str, Any]) -> str:
    action = str(args.get("action") or "unsubscribe").strip().lower()

    if action == "list":
        result = list_subscriptions()
        return json.dumps(result, ensure_ascii=False)

    listener_id = str(args.get("listener_id") or "").strip()
    if not listener_id:
        err = _(
            "err.id_required", default="listener_id is required for action=unsubscribe."
        )
        payload = {"ok": False, "error": err}
        return json.dumps(payload, ensure_ascii=False)

    result = unsubscribe(listener_id)
    return json.dumps(result, ensure_ascii=False)


def run_tool(args: dict[str, Any]) -> str:
    """Tool boundary: convert the implementation's payload to the envelope.

    _run_tool_impl returns the tool's JSON payload (an "ok" flag, an
    optional error, and result fields). The first line of the matching
    text rendering becomes the envelope summary.
    """
    payload = json.loads(_run_tool_impl(args))
    data = {key: value for key, value in payload.items() if key not in ("ok", "error")}
    if payload.get("ok"):
        action = str(args.get("action") or "unsubscribe").strip().lower()
        text = _format_list(payload) if action == "list" else _format_unsub(payload)
        return make_std_response(True, text.splitlines()[0], data)
    error = payload.get("error")
    message = ""
    if isinstance(error, dict):
        message = str(error.get("message") or "")
    elif error is not None:
        message = str(error)
    if isinstance(error, dict):
        # Keep the structured error (code, detail) in the payload; only
        # its message is promoted to the envelope summary.
        data = {**data, "error": error}
    return make_std_response(False, message or "error", data)
