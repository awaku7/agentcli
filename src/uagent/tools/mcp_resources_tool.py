from __future__ import annotations

import asyncio
import json
import os
from dataclasses import asdict, is_dataclass
from typing import Any

from ..env_utils import env_get
from .i18n_helper import make_tool_translator
from .response_util import make_std_response
from .mcp.client import MCPClient
from .mcp_servers_shared import (
    get_default_mcp_config_path,
    is_trusted_mcp_trace_propagation_enabled,
)

_ = make_tool_translator(__file__)

TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "x_parallel_safe": True,
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "function": {
        "name": "mcp_resources",
        "description": _(
            "tool.description",
            default="List MCP resources or read one resource from an MCP server.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=["mcp resources", "mcp resource", "read mcp resource"],
        ),
        "x_search_terms_en": [
            "mcp resources",
            "mcp resource",
            "read mcp resource",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list", "read"],
                    "description": _(
                        "param.action.description",
                        default="Use list to enumerate resources or read to fetch a URI.",
                    ),
                    "default": "list",
                },
                "uri": {
                    "type": "string",
                    "description": _(
                        "param.uri.description",
                        default="Resource URI required when action=read.",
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


def _headers(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    result: dict[str, str] = {}
    for key, value in raw.items():
        text = "" if value is None else str(value).strip()
        if text.startswith("env:"):
            text = env_get(text[4:].strip(), "") or os.environ.get(text[4:].strip(), "")
        elif text.startswith("${") and text.endswith("}"):
            name = text[2:-1].strip()
            text = env_get(name, "") or os.environ.get(name, "")
        result[str(key)] = text
    return result


def _resolve(args: dict[str, Any]) -> tuple[dict[str, Any], str]:
    server_name = str(args.get("server_name") or "").strip()
    if not server_name:
        return {"url": str(args.get("url") or "")}, ""
    path = get_default_mcp_config_path()
    with open(path, "r", encoding="utf-8") as handle:
        config = json.load(handle)
    for server in config.get("mcp_servers", []):
        if isinstance(server, dict) and server.get("name") == server_name:
            mode = str(
                args.get("protocol_mode") or server.get("protocol_mode") or "auto"
            )
            resolved_url = server.get("url") or None
            connection = {
                "url": resolved_url,
                "command": server.get("command") or None,
                "args": [str(item) for item in server.get("args", [])],
                "env": {str(k): str(v) for k, v in (server.get("env") or {}).items()},
                "headers": _headers(server.get("headers")),
                "protocol_mode": mode,
            }
            connection["trusted_trace_propagation"] = (
                is_trusted_mcp_trace_propagation_enabled(server)
            )
            return connection, server_name
    raise ValueError(f"MCP server not found: {server_name}")


def _to_jsonable(value: Any) -> Any:
    """Convert an MCP result to plain JSON data.

    Stateful (stdio / legacy HTTP) connections return MCP SDK model
    objects instead of dicts; ``json.dumps(..., default=str)`` would turn
    those into a single string, which the envelope wrapper then reports
    as a failure. Serialize models (and dataclasses / plain objects)
    to dictionaries first so the payload survives intact.
    """
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(key): _to_jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_to_jsonable(item) for item in value]
    if is_dataclass(value):
        try:
            return _to_jsonable(asdict(value))
        except Exception:
            pass
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        try:
            return _to_jsonable(model_dump(mode="json"))
        except Exception:
            try:
                return _to_jsonable(model_dump())
            except Exception:
                pass
    for method_name in ("dict", "to_dict"):
        method = getattr(value, method_name, None)
        if callable(method):
            try:
                return _to_jsonable(method())
            except Exception:
                pass
    if hasattr(value, "__dict__"):
        try:
            return _to_jsonable(vars(value))
        except Exception:
            pass
    return str(value)


async def _request(connection: dict[str, Any], action: str, uri: str) -> Any:
    async with MCPClient(**connection) as client:
        if action == "read":
            return await client.read_resource(uri)
        return await client.list_resources()


def _run_tool_impl(args: dict[str, Any]) -> str:
    args = args or {}
    action = str(args.get("action") or "list").strip().lower()
    if action not in {"list", "read"}:
        return make_std_response(
            False,
            _("err.action", default="Error: action must be list or read."),
            status="invalid_args",
        )
    uri = str(args.get("uri") or "").strip()
    if action == "read" and not uri:
        return make_std_response(
            False,
            _("err.uri_required", default="Error: uri is required for read."),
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
        mode = str(
            args.get("protocol_mode") or connection.get("protocol_mode") or "auto"
        )
        connection["protocol_mode"] = mode
        result = asyncio.run(_request(connection, action, uri))
        return json.dumps(_to_jsonable(result), ensure_ascii=False, default=str)
    except Exception as exc:
        return make_std_response(
            False,
            _("err.request", default="Error: MCP resource request failed: %(error)s")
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
