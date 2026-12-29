from __future__ import annotations

import asyncio
import json
from typing import Any

from . import opcua_subscribe_tool as _subscribe
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

BUSY_LABEL = True
STATUS_LABEL = "tool:opcua_unsubscribe"


async def _close(info: dict[str, Any]) -> str:
    """End a subscription on its own loop; return why that failed, or ""."""
    try:
        await asyncio.wait_for(
            info["sub_obj"].delete(), _subscribe.STEP_TIMEOUT_SECONDS
        )
    except Exception:
        # Disconnecting also ends a subscription that could not be deleted.
        pass
    try:
        await _subscribe.disconnect(info["client"])
    except Exception as exc:
        return str(exc) or type(exc).__name__
    return ""


def _unsubscribe(sub_id: str) -> dict[str, Any]:
    with _subscribe._SUBS_LOCK:
        info = _subscribe._SUBSCRIPTIONS.pop(sub_id, None)
    if info is None:
        return {"ok": False, "error": f"subscription_id '{sub_id}' not found"}
    # Whatever the server does, no further change reaches the user.
    info["handler"].active = False
    loop = info["loop"]
    if not loop.is_running():
        # The connection lived on that loop and ended with it.
        return {"ok": True, "subscription_id": sub_id}
    future = asyncio.run_coroutine_threadsafe(_close(info), loop)
    try:
        # Both steps have their own limit; never cancel them halfway.
        problem = future.result(timeout=2 * _subscribe.STEP_TIMEOUT_SECONDS + 2)
    except Exception as exc:
        problem = str(exc) or type(exc).__name__
    result: dict[str, Any] = {"ok": True, "subscription_id": sub_id}
    if problem:
        # Notifications have stopped, but the server may not know yet.
        result["warning"] = f"the server was not informed: {problem}"
    return result


TOOL_SPEC: dict[str, Any] = {
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "type": "function",
    "x_parallel_safe": False,
    "function": {
        "name": "opcua_unsubscribe",
        "description": _(
            "tool.description",
            default=(
                "Cancel an OPC UA subscription by subscription_id, "
                "or list active subscriptions."
            ),
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "opcua unsubscribe",
                "opcua_unsubscribe",
                "opcua",
                "OPCUA",
                "cancel",
                "subscription",
                "subscription_id",
            ],
        ),
        "x_search_terms_en": [
            "opcua unsubscribe",
            "opcua_unsubscribe",
            "opcua",
            "OPCUA",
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
        return _("msg.no_subscriptions", default="No active OPC UA subscriptions.")
    lines = [
        _(
            "msg.header",
            default="Active OPC UA subscriptions ({count}):",
            count=len(subs),
        )
    ]
    for s in subs:
        lines.append(
            f"  [{s.get('subscription_id')}] {s.get('label', '?')} @ {s.get('url')}"
        )
    return "\n".join(lines).strip()


def _format_unsub(payload: dict[str, Any]) -> str:
    if not payload.get("ok"):
        return f"Error: {payload.get('error', 'unknown')}"
    return _(
        "msg.unsubscribed",
        default="OPC UA subscription {id} cancelled.",
        id=payload.get("subscription_id", "?"),
    )


def _run_tool_impl(args: dict[str, Any]) -> str:
    action = str(args.get("action") or "unsubscribe").strip().lower()

    if action == "list":
        with _subscribe._SUBS_LOCK:
            subs = list(_subscribe._SUBSCRIPTIONS.values())
        result = {
            "ok": True,
            "count": len(subs),
            "subscriptions": [
                {
                    "subscription_id": s.get("subscription_id", "?"),
                    "url": s.get("url", ""),
                    "node_id": s.get("node_id", ""),
                    "label": s.get("label", ""),
                    "status": s.get("status", "unknown"),
                }
                for s in subs
            ],
        }
        return json.dumps(result, ensure_ascii=False)

    sub_id = str(args.get("subscription_id") or "").strip()
    if not sub_id:
        err = _(
            "err.id_required",
            default="subscription_id is required for action=unsubscribe.",
        )
        return make_std_response(False, err, status="invalid_args")

    return json.dumps(_unsubscribe(sub_id), ensure_ascii=False)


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
