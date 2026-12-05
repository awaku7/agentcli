from __future__ import annotations

import json
from typing import Any

from .echonet_shared import subscribe
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

BUSY_LABEL = True
STATUS_LABEL = "tool:echonet_subscribe"

TOOL_SPEC: dict[str, Any] = {
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "type": "function",
    "x_parallel_safe": True,
    "function": {
        "name": "echonet_subscribe",
        "description": _(
            "tool.description",
            default=(
                "Subscribe to ECHONET Lite INF (notification) messages from a device. "
                "When the device sends an unsolicited property change notification, "
                "the LLM is automatically informed."
            ),
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "echonet subscribe",
                "echonet_subscribe",
                "echonet",
                "ECHONET",
                "notification",
                "messages",
            ],
        ),
        "x_search_terms_en": [
            "echonet subscribe",
            "echonet_subscribe",
            "echonet",
            "ECHONET",
            "notification",
            "messages",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "ip": {
                    "type": "string",
                    "description": _(
                        "param.ip.description",
                        default="Target device IPv4 address to monitor (required).",
                    ),
                },
                "eoj": {
                    "type": "string",
                    "description": _(
                        "param.eoj.description",
                        default=(
                            "Optional EOJ filter (e.g. '013001' for a specific AC, "
                            "'0130' for all ACs). Omit to receive all notifications from this IP."
                        ),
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
                        default="Optional prompt injected into the LLM when a notification arrives.",
                    ),
                },
            },
            "required": ["ip"],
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
            "msg.subscribed",
            default="ECHONET Lite subscription active: id={id}, {label}",
        ).format(
            id=payload.get("listener_id", "?"),
            label=sub.get("label") or f"{sub.get('ip')}",
        )
    ]
    lines.append(f"  ip: {sub.get('ip')}")
    if sub.get("eoj"):
        lines.append(f"  eoj: {sub.get('eoj')}")
    lines.append(f"  label: {sub.get('label')}")
    return "\n".join(lines).strip()


def _run_tool_impl(args: dict[str, Any]) -> str:
    ip = str(args.get("ip") or "").strip()
    eoj = str(args.get("eoj") or "").strip()
    label = str(args.get("label") or "").strip()
    on_change_prompt = str(args.get("on_change_prompt") or "").strip()

    if not ip:
        err = _("err.ip_required", default="ip is required.")
        return json.dumps({"ok": False, "error": err}, ensure_ascii=False)

    result = subscribe(ip=ip, eoj=eoj, label=label, on_change_prompt=on_change_prompt)
    return json.dumps(result, ensure_ascii=False)


def run_tool(args: dict[str, Any]) -> str:
    """Tool boundary: convert the implementation's payload to the envelope.

    _run_tool_impl returns the tool's JSON payload (an "ok" flag, an
    optional error, and result fields). The first line of the text
    rendering becomes the envelope summary; the error code
    invalid_argument maps to the args outcome and timeout to the
    timeout outcome.
    """
    payload = json.loads(_run_tool_impl(args))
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
