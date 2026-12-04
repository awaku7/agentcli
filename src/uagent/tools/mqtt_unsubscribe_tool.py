from __future__ import annotations

import json
from typing import Any

from .mqtt_shared import disconnect
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

BUSY_LABEL = True
STATUS_LABEL = "tool:mqtt_unsubscribe"

from .mqtt_subscribe_tool import _SUBSCRIPTIONS, _SUBS_LOCK

TOOL_SPEC: dict[str, Any] = {
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "type": "function",
    "x_parallel_safe": False,
    "function": {
        "name": "mqtt_unsubscribe",
        "description": _(
            "tool.description",
            default=(
                "Cancel an MQTT subscription by subscription_id, "
                "or list active subscriptions."
            ),
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "mqtt unsubscribe",
                "mqtt_unsubscribe",
                "mqtt",
                "MQTT",
                "cancel",
                "subscription",
                "subscription_id",
            ],
        ),
        "x_search_terms_en": [
            "mqtt unsubscribe",
            "mqtt_unsubscribe",
            "mqtt",
            "MQTT",
            "cancel",
            "subscription",
            "subscription_id",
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
                        default="Action: 'unsubscribe' or 'list'.",
                    ),
                },
                "subscription_id": {
                    "type": "string",
                    "description": _(
                        "param.subscription_id.description",
                        default="Subscription ID to cancel.",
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
        return _("msg.no_subscriptions", default="No active MQTT subscriptions.")
    lines = [
        _("msg.header", default="Active MQTT subscriptions ({count}):", count=len(subs))
    ]
    for s in subs:
        lines.append(
            f"  [{s.get('subscription_id')}] {s.get('label', '?')} @ {s.get('host')} topic={s.get('topic')}"
        )
    return "\n".join(lines).strip()


def _format_unsub(payload: dict[str, Any]) -> str:
    if not payload.get("ok"):
        return f"Error: {payload.get('error', 'unknown')}"
    return _(
        "msg.unsubscribed",
        default="MQTT subscription {id} cancelled.",
        id=payload.get("subscription_id", "?"),
    )


def _run_tool_impl(args: dict[str, Any]) -> str:
    action = str(args.get("action") or "unsubscribe").strip().lower()

    if action == "list":
        with _SUBS_LOCK:
            subs = [
                {
                    "subscription_id": sid,
                    "host": s.get("host"),
                    "topic": s.get("topic"),
                    "label": s.get("label"),
                    "status": s.get("status"),
                }
                for sid, s in _SUBSCRIPTIONS.items()
            ]
        result = {"ok": True, "count": len(subs), "subscriptions": subs}
        return json.dumps(result, ensure_ascii=False)

    sub_id = str(args.get("subscription_id") or "").strip()
    if not sub_id:
        err = _("err.id_required", default="subscription_id is required.")
        return make_std_response(False, err)

    with _SUBS_LOCK:
        info = _SUBSCRIPTIONS.pop(sub_id, None)
    if not info:
        err = f"subscription_id '{sub_id}' not found"
        return make_std_response(False, err)

    client = info.get("client")
    if client:
        disconnect(client)

    result = {"ok": True, "subscription_id": sub_id}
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
        return make_std_response(
            True, str(payload.get("message") or "unsubscribed"), data
        )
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
