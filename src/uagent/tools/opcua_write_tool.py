from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import Any

from .i18n_helper import make_tool_translator
from .response_util import make_std_response
from .opcua_shared import sync_run

_ = make_tool_translator(__file__)

BUSY_LABEL = True
STATUS_LABEL = "tool:opcua_write"

_DEFAULT_TIMEOUT = 10

TOOL_SPEC: dict[str, Any] = {
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "type": "function",
    "x_parallel_safe": False,
    "function": {
        "name": "opcua_write",
        "description": _(
            "tool.description",
            default=("Write a value to an OPC UA server node."),
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=["opcua write", "opcua_write", "opcua", "OPCUA", "value", "server"],
        ),
        "x_search_terms_en": [
            "opcua write",
            "opcua_write",
            "opcua",
            "OPCUA",
            "value",
            "server",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": _(
                        "param.url.description",
                        default="OPC UA server URL.",
                    ),
                },
                "node_id": {
                    "type": "string",
                    "description": _(
                        "param.node_id.description",
                        default="Target node ID (e.g. 'i=85' or 'ns=2;s=Setpoint').",
                    ),
                },
                "value": {
                    "type": "string",
                    "description": _(
                        "param.value.description",
                        default="Value to write. Use type hint for non-string types.",
                    ),
                },
                "type": {
                    "type": "string",
                    "enum": ["string", "int", "float", "bool"],
                    "default": "string",
                    "description": _(
                        "param.type.description",
                        default="Data type hint for the value.",
                    ),
                },
                "timeout": {
                    "type": "integer",
                    "default": _DEFAULT_TIMEOUT,
                    "minimum": 1,
                    "description": _(
                        "param.timeout.description",
                        default="Connection timeout.",
                    ),
                },
            },
            "required": ["url", "node_id", "value"],
            "additionalProperties": False,
        },
    },
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _convert_value(value_str: str, type_hint: str) -> Any:
    if type_hint == "int":
        return int(value_str)
    if type_hint == "float":
        return float(value_str)
    if type_hint == "bool":
        return value_str.strip().lower() in ("1", "true", "on", "yes")
    return value_str


def _format_text(payload: dict[str, Any]) -> str:
    if not payload.get("ok"):
        return f"Error: {payload.get('error', 'unknown')}"
    return _(
        "msg.summary",
        default="OPC UA write: {node} = {val}",
        node=payload.get("target", {}).get("node_id", "?"),
        val=payload.get("value_written", ""),
    )


def _run_tool_impl(args: dict[str, Any]) -> str:
    url = str(args.get("url") or "").strip()
    node_id_text = str(args.get("node_id") or "").strip()
    value_str = str(args.get("value") or "").strip()
    type_hint = str(args.get("type") or "string").strip().lower()
    timeout = int(args.get("timeout", _DEFAULT_TIMEOUT))

    if not url or not node_id_text or not value_str:
        return make_std_response(
            False, "url, node_id, value are required.", status="invalid_args"
        )

    start_time = time.monotonic()

    async def _write(client, ua):
        nid = None
        if node_id_text.startswith("i="):
            nid = ua.NodeId(int(node_id_text[2:]), 0)
        elif node_id_text.startswith("ns="):
            parts = node_id_text.split(";")
            ns = 0
            identifier = node_id_text
            for p in parts:
                p = p.strip()
                if p.startswith("ns="):
                    ns = int(p[3:])
                elif p.startswith("s="):
                    identifier = p[2:]
                elif p.startswith("i="):
                    identifier = int(p[2:])
            nid = ua.NodeId(identifier, ns)
        else:
            nid = ua.NodeId(node_id_text, 0)

        converted = _convert_value(value_str, type_hint)
        node = client.get_node(nid)
        await node.write_value(converted)
        return str(converted)

    try:
        written = sync_run(_write, url, timeout)
        payload = {
            "ok": True,
            "value_written": written,
            "target": {"url": url, "node_id": node_id_text, "type_hint": type_hint},
            "elapsed_ms": int((time.monotonic() - start_time) * 1000),
        }
        return json.dumps(payload, ensure_ascii=False)
    except Exception as exc:
        return json.dumps(
            {
                "ok": False,
                "error": str(exc),
                "elapsed_ms": int((time.monotonic() - start_time) * 1000),
            },
            ensure_ascii=False,
        )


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
