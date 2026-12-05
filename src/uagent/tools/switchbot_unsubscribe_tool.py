from __future__ import annotations

import json
from typing import Any

from .switchbot_shared import list_subscriptions, unsubscribe
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

BUSY_LABEL = True
STATUS_LABEL = "tool:switchbot_unsubscribe"

TOOL_SPEC: dict[str, Any] = {
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "type": "function",
    "x_parallel_safe": True,
    "function": {
        "name": "switchbot_unsubscribe",
        "description": _(
            "tool.description",
            default=(
                "Cancel a SwitchBot subscription by subscription_id, "
                "or list active subscriptions."
            ),
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "switchbot unsubscribe",
                "switchbot_unsubscribe",
                "switchbot",
                "cancel",
                "subscription",
                "subscription_id",
            ],
        ),
        "x_search_terms_en": [
            "switchbot unsubscribe",
            "switchbot_unsubscribe",
            "switchbot",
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
                        default="Action: 'unsubscribe' (default) or 'list'.",
                    ),
                },
                "subscription_id": {
                    "type": "string",
                    "description": _(
                        "param.subscription_id.description",
                        default="Subscription ID to cancel (required for action=unsubscribe).",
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
        return _("msg.no_subscriptions", default="No active SwitchBot subscriptions.")
    lines = [
        _(
            "msg.header",
            default="Active SwitchBot subscriptions ({count}):",
            count=len(subs),
        )
    ]
    for s in subs:
        label = s.get("label") or s.get("device_id", "?")
        lines.append(
            f"  [{s.get('subscription_id')}] {label} (interval={s.get('interval')}s)"
        )
    return "\n".join(lines).strip()


def _format_unsub(payload: dict[str, Any]) -> str:
    if not payload.get("ok"):
        return f"Error: {payload.get('error', 'unknown')}"
    return _(
        "msg.unsubscribed", default="SwitchBot subscription {id} cancelled."
    ).format(id=payload.get("subscription_id", "?"))


def _run_tool_impl(args: dict[str, Any]) -> str:
    action = str(args.get("action") or "unsubscribe").strip().lower()

    if action == "list":
        result = list_subscriptions()
        return json.dumps(result, ensure_ascii=False)

    sub_id = str(args.get("subscription_id") or "").strip()
    if not sub_id:
        err = _(
            "err.id_required",
            default="subscription_id is required for action=unsubscribe.",
        )
        return make_std_response(False, err, status="invalid_args")

    result = unsubscribe(sub_id)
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
            True,
            (
                _format_list(payload)
                if str(args.get("action") or "unsubscribe").strip().lower() == "list"
                else _format_unsub(payload)
            ).splitlines()[0],
            data,
        )
    error = payload.get("error")
    message = ""
    code = ""
    if isinstance(error, dict):
        message = str(error.get("message") or "")
        code = str(error.get("code") or "")
    elif error is not None:
        message = str(error)
    status = None
    if code == "invalid_argument":
        status = "invalid_args"
    elif code == "timeout":
        status = "timeout"
    if isinstance(error, dict):
        # Keep the structured error (code, detail) in the payload; only
        # its message is promoted to the envelope summary.
        data = {**data, "error": error}
    return make_std_response(False, message or "error", data, status=status)
