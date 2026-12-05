from __future__ import annotations

import json
from typing import Any

from .echonet_cache_shared import cache_clear, cache_snapshot
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

BUSY_LABEL = True
STATUS_LABEL = "tool:echonet_cache"

TOOL_SPEC: dict[str, Any] = {
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "type": "function",
    "function": {
        "name": "echonet_cache",
        "description": _(
            "tool.description",
            default="Inspect or clear the shared ECHONET Lite cache.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "echonet cache",
                "echonet_cache",
                "echonet",
                "ECHONET",
                "inspect",
                "clear",
                "shared",
            ],
        ),
        "x_search_terms_en": [
            "echonet cache",
            "echonet_cache",
            "echonet",
            "ECHONET",
            "inspect",
            "clear",
            "shared",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["snapshot", "clear"],
                    "default": "snapshot",
                    "description": _(
                        "param.action.description",
                        default="Cache action to perform: snapshot or clear.",
                    ),
                },
                "namespace": {
                    "type": "string",
                    "description": _(
                        "param.namespace.description",
                        default=("Cache namespace (omit for all)."),
                    ),
                },
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    },
}


def _format_snapshot(payload: dict[str, Any]) -> str:
    lines = [
        _(
            "msg.snapshot",
            default="ECHONET cache snapshot: {count} item(s).",
            count=payload.get("count", 0),
        )
    ]
    namespaces = payload.get("namespaces") or {}
    if namespaces:
        parts = [f"{name}={count}" for name, count in sorted(namespaces.items())]
        lines.append(f"Namespaces: {', '.join(parts)}")
    items = payload.get("items") or []
    if not items:
        lines.append(
            _(
                "msg.no_items",
                default="No cached entries are present.",
            )
        )
        return "\n".join(lines).strip()
    for idx, item in enumerate(items, 1):
        lines.append(f"[{idx}] {item.get('namespace') or '-'}")
        lines.append(f"  key: {item.get('key') or '-'}")
        lines.append(f"  age_ms: {item.get('age_ms')}")
        if item.get("created_at"):
            lines.append(f"  created_at: {item.get('created_at')}")
        lines.append("")
    return "\n".join(lines).strip()


def _run_tool_impl(args: dict[str, Any]) -> str:
    action = str(args.get("action") or "snapshot").strip().lower()
    namespace = args.get("namespace")

    if action == "snapshot":
        payload = cache_snapshot()
        payload["action"] = "snapshot"
        return json.dumps(payload, ensure_ascii=False)

    if action == "clear":
        removed = cache_clear(
            str(namespace).strip()
            if namespace is not None and str(namespace).strip()
            else None
        )
        payload = {
            "ok": True,
            "action": "clear",
            "namespace": (
                str(namespace).strip()
                if namespace is not None and str(namespace).strip()
                else None
            ),
            "removed": removed,
        }
        return json.dumps(payload, ensure_ascii=False)

    payload = {
        "ok": False,
        "error": {
            "code": "invalid_argument",
            "message": _(
                "err.invalid_action",
                default="Error: action must be 'snapshot' or 'clear'.",
            ),
        },
    }
    return json.dumps(payload, ensure_ascii=False)


def run_tool(args: dict[str, Any]) -> str:
    """Tool boundary: convert the implementation's payload to the envelope.

    _run_tool_impl returns the tool's JSON payload (an "ok" flag, an
    optional {"code", "message"} error, and result fields). The
    snapshot's first text line, or the cleared-entries message,
    becomes the envelope summary; invalid_argument maps to args.
    """
    payload = json.loads(_run_tool_impl(args))
    data = {key: value for key, value in payload.items() if key not in ("ok", "error")}
    if payload.get("ok"):
        if payload.get("action") == "clear":
            msg = _(
                "msg.cleared",
                default="Cleared {removed} cached entries from {scope}.",
                removed=payload.get("removed"),
                scope=payload.get("namespace") or "all namespaces",
            )
        else:
            msg = _format_snapshot(payload).splitlines()[0]
        return make_std_response(True, msg, data)
    error = payload.get("error")
    message = ""
    code = ""
    if isinstance(error, dict):
        message = str(error.get("message") or "")
        code = str(error.get("code") or "")
    elif error is not None:
        message = str(error)
    status = "invalid_args" if code == "invalid_argument" else None
    if isinstance(error, dict):
        # Keep the structured error (code, detail) in the payload; only
        # its message is promoted to the envelope summary.
        data = {**data, "error": error}
    return make_std_response(False, message or "error", data, status=status)
