from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from ._matter_history import clear_history, history_count, query_history
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

BUSY_LABEL = False
STATUS_LABEL = "tool:matter_state_history"

_DEFAULT_OUTPUT_FORMAT = "json"

TOOL_SPEC: dict[str, Any] = {
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "type": "function",
    "x_parallel_safe": True,
    "function": {
        "name": "matter_state_history",
        "description": _(
            "tool.description",
            default="Query Matter device state change history.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "matter state history",
                "matter_state_history",
                "matter",
                "MATTER",
                "query",
                "change",
            ],
        ),
        "x_search_terms_en": [
            "matter state history",
            "matter_state_history",
            "matter",
            "MATTER",
            "query",
            "change",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "dev": {
                    "type": "string",
                    "description": _(
                        "param.dev.description",
                        default=("Device ID (optional, omit for all)."),
                    ),
                },
                "attribute": {
                    "type": "string",
                    "description": _(
                        "param.attribute.description",
                        default=("Attribute name filter (optional)."),
                    ),
                },
                "since": {
                    "type": "string",
                    "description": _(
                        "param.since.description",
                        default=("Start time ISO8601 (optional)."),
                    ),
                },
                "until": {
                    "type": "string",
                    "description": _(
                        "param.until.description",
                        default=("End time ISO8601 (optional)."),
                    ),
                },
                "limit": {
                    "type": "integer",
                    "default": 100,
                    "minimum": 1,
                    "maximum": 10000,
                    "description": _(
                        "param.limit.description",
                        default=("Max entries (default 100, max 10000)."),
                    ),
                },
                "clear": {
                    "type": "boolean",
                    "description": _(
                        "param.clear.description",
                        default=("If true, clear all history."),
                    ),
                },
            },
            "additionalProperties": False,
        },
    },
}


def _format_text(result: dict[str, Any]) -> str:
    if not result.get("ok"):
        error = result.get("error", {})
        return f"Error: {error.get('message', 'unknown error')}"
    if result.get("cleared"):
        return f"State history cleared. Removed {result['cleared']} entries."
    items = result.get("items", [])
    lines = [
        f"Matter state history: {len(items)} entries (total: {result.get('total', 0)})",
    ]
    for entry in items[-20:]:  # Show last 20
        dev = entry.get("dev", "?")
        attr = entry.get("attribute", "?")
        old = entry.get("old", "?")
        new = entry.get("new", "?")
        ts = entry.get("ts", "?")
        lines.append(f"  {ts}  {dev}.{attr}: {old} -> {new}")
    if len(items) > 20:
        lines.append(f"  ... ({len(items) - 20} more)")
    return "\n".join(lines)


def _run_tool_impl(args: dict[str, Any]) -> str:
    do_clear = bool(args.get("clear", False))

    if do_clear:
        cleared = clear_history()
        result = {
            "ok": True,
            "cleared": cleared,
            "total": 0,
            "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        return json.dumps(result, ensure_ascii=False)

    device_id = args.get("dev")
    attribute = args.get("attribute")
    since = args.get("since")
    until = args.get("until")
    limit = int(args.get("limit", 100))

    items = query_history(
        device_id=str(device_id) if device_id is not None else None,
        attribute=str(attribute) if attribute is not None else None,
        since=str(since) if since is not None else None,
        until=str(until) if until is not None else None,
        limit=limit,
    )

    result = {
        "ok": True,
        "count": len(items),
        "items": items,
        "total": history_count(),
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
