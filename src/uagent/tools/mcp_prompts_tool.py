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
        "name": "mcp_prompts",
        "description": _(
            "tool.description",
            default="List MCP prompts or get a prompt from an MCP server.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=["mcp prompts", "mcp prompt", "get mcp prompt"],
        ),
        "x_search_terms_en": [
            "mcp prompts",
            "mcp prompt",
            "get mcp prompt",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list", "get"],
                    "description": _(
                        "param.action.description",
                        default="Use list to enumerate prompts or get to retrieve one.",
                    ),
                    "default": "list",
                },
                "name": {
                    "type": "string",
                    "description": _(
                        "param.name.description",
                        default="Prompt name required when action=get.",
                    ),
                },
                "arguments": {
                    "type": "object",
                    "additionalProperties": True,
                    "description": _(
                        "param.arguments.description",
                        default="Optional prompt arguments for action=get.",
                    ),
                },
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
                    "default": "auto",
                },
            },
            "required": [],
        },
    },
}


async def _request(
    connection: dict[str, Any],
    action: str,
    name: str,
    arguments: dict[str, str] | None,
) -> Any:
    async with MCPClient(**connection) as client:
        if action == "get":
            return await client.get_prompt(name, arguments)
        return await client.list_prompts()


def _run_tool_impl(args: dict[str, Any]) -> str:
    args = args or {}
    action = str(args.get("action") or "list").strip().lower()
    if action not in {"list", "get"}:
        return make_std_response(
            False,
            _("err.action", default="Error: action must be list or get."),
            status="invalid_args",
        )
    name = str(args.get("name") or "").strip()
    if action == "get" and not name:
        return make_std_response(
            False,
            _("err.name_required", default="Error: name is required for get."),
            status="invalid_args",
        )
    arguments = args.get("arguments")
    if arguments is not None and not isinstance(arguments, dict):
        return make_std_response(
            False,
            _(
                "err.arguments_object",
                default="Error: arguments must be an object.",
            ),
            status="invalid_args",
        )
    try:
        connection, _resolved_name = _resolve(args)
        if not connection.get("url") and not connection.get("command"):
            return make_std_response(
                False,
                _("err.endpoint_required", default="Error: MCP endpoint is required."),
                status="invalid_args",
            )
        connection["protocol_mode"] = str(
            args.get("protocol_mode") or connection.get("protocol_mode") or "auto"
        )
        result = asyncio.run(_request(connection, action, name, arguments))
        return json.dumps(_to_jsonable(result), ensure_ascii=False, default=str)
    except Exception as exc:
        return make_std_response(
            False,
            _("err.request", default="Error: MCP prompt request failed: %(error)s")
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
