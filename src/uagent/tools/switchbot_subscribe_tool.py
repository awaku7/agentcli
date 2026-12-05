from __future__ import annotations

import json
from typing import Any

from .switchbot_shared import subscribe
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

BUSY_LABEL = True
STATUS_LABEL = "tool:switchbot_subscribe"

TOOL_SPEC: dict[str, Any] = {
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "type": "function",
    "x_parallel_safe": True,
    "function": {
        "name": "switchbot_subscribe",
        "description": _(
            "tool.description",
            default=(
                "Subscribe to SwitchBot device status changes via polling. "
                "Since SwitchBot Cloud has no webhook, the device is polled "
                "at the specified interval. When a change is detected, "
                "the LLM is automatically notified."
            ),
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "switchbot subscribe",
                "switchbot_subscribe",
                "switchbot",
                "changes",
                "polling",
            ],
        ),
        "x_search_terms_en": [
            "switchbot subscribe",
            "switchbot_subscribe",
            "switchbot",
            "changes",
            "polling",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "dev": {
                    "type": "string",
                    "description": _(
                        "param.dev.description",
                        default="SwitchBot device ID (required). Use switchbot_cloud_list to find it.",
                    ),
                },
                "interval": {
                    "type": "integer",
                    "default": 60,
                    "minimum": 10,
                    "description": _(
                        "param.interval.description",
                        default="Polling interval in seconds (minimum 10).",
                    ),
                },
                "label": {
                    "type": "string",
                    "description": _(
                        "param.label.description",
                        default="Human-readable label (e.g. 'Living_room_air_conditioner').",
                    ),
                },
                "on_change_prompt": {
                    "type": "string",
                    "description": _(
                        "param.on_change_prompt.description",
                        default="Optional prompt for LLM when state changes.",
                    ),
                },
            },
            "required": ["dev"],
            "additionalProperties": False,
        },
    },
}


def _format_text(payload: dict[str, Any]) -> str:
    sub = payload.get("subscription") or {}
    if not payload.get("ok"):
        return f"Error: {payload.get('error', 'unknown')}"
    lines = [
        _(
            "msg.subscribed", default="SwitchBot subscription active: id={id}, {label}"
        ).format(
            id=payload.get("subscription_id", "?"),
            label=sub.get("label") or sub.get("device_id", ""),
        )
    ]
    lines.append(f"  device_id: {sub.get('device_id')}")
    lines.append(f"  interval: {sub.get('interval')}s")
    if sub.get("label"):
        lines.append(f"  label: {sub.get('label')}")
    return "\n".join(lines).strip()


def _run_tool_impl(args: dict[str, Any]) -> str:
    device_id = str(args.get("dev") or "").strip()
    interval = int(args.get("interval", 60))
    label = str(args.get("label") or "").strip()
    on_change_prompt = str(args.get("on_change_prompt") or "").strip()

    if not device_id:
        err = _("err.dev_required", default="device_id (dev) is required.")
        return make_std_response(False, err, status="invalid_args")

    result = subscribe(
        device_id=device_id,
        interval=max(10, interval),
        label=label,
        on_change_prompt=on_change_prompt,
    )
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
