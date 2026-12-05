from __future__ import annotations

import asyncio
import json
from typing import Any

from .i18n_helper import make_tool_translator
from .response_util import make_std_response
from .mcp.client import MCPClient
from .mcp_resources_tool import _resolve, _to_jsonable

_ = make_tool_translator(__file__)

TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "x_parallel_safe": True,
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "function": {
        "name": "mcp_server_discover",
        "description": _(
            "tool.description",
            default="Discover an MCP server's protocol versions, capabilities, and identity.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=["mcp discover", "mcp server discovery", "mcp capabilities"],
        ),
        "x_search_terms_en": [
            "mcp discover",
            "mcp server discovery",
            "mcp capabilities",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": _(
                        "param.url.description",
                        default="MCP endpoint URL, unless server_name is configured.",
                    ),
                },
                "server_name": {
                    "type": "string",
                    "description": _(
                        "param.server_name.description",
                        default="Configured MCP server name.",
                    ),
                },
                "protocol_mode": {
                    "type": "string",
                    "enum": ["auto", "legacy", "stateless"],
                    "description": _(
                        "param.protocol_mode.description",
                        default="MCP protocol mode: auto, legacy, or stateless.",
                    ),
                    "default": "stateless",
                },
            },
            "required": [],
        },
    },
}


async def _request(connection: dict[str, Any]) -> Any:
    async with MCPClient(**connection) as client:
        return await client.discover()


def _run_tool_impl(args: dict[str, Any]) -> str:
    args = args or {}
    try:
        connection, _resolved_name = _resolve(args)
        if not connection.get("url") and not connection.get("command"):
            return make_std_response(
                False,
                _("err.endpoint_required", default="Error: MCP endpoint is required."),
                status="invalid_args",
            )
        connection["protocol_mode"] = str(
            args.get("protocol_mode") or connection.get("protocol_mode") or "stateless"
        )
        result = asyncio.run(_request(connection))
        return json.dumps(_to_jsonable(result), ensure_ascii=False, default=str)
    except Exception as exc:
        return make_std_response(
            False,
            _("err.request", default="Error: MCP discovery failed: %(error)s")
            % {"error": exc},
        )


def run_tool(args: dict[str, Any]) -> str:
    """Tool boundary: JSON payloads become the standard envelope and
    site-converted error envelopes pass through untouched."""
    raw = _run_tool_impl(args)
    try:
        payload = json.loads(raw)
    except (ValueError, TypeError):
        payload = None
    if isinstance(payload, dict):
        if "ok" in payload and "msg" in payload:
            return raw
        data = {
            key: value
            for key, value in payload.items()
            if key not in ("ok", "message", "error")
        }
        if isinstance(payload.get("error"), dict):
            data["error"] = payload["error"]
        message = payload.get("message")
        if not (isinstance(message, str) and message):
            error = payload.get("error")
            if isinstance(error, dict):
                message = str(error.get("message") or "error")
            elif error:
                message = str(error)
            else:
                message = "ok" if payload.get("ok", True) else "error"
        status = None
        err = payload.get("error")
        if isinstance(err, str):
            if err == "invalid_argument":
                status = "invalid_args"
            elif err == "timeout":
                status = "timeout"
        return make_std_response(
            bool(payload.get("ok", True)), message, data, status=status
        )
    text = raw if isinstance(raw, str) else str(raw)
    return make_std_response(False, text)
