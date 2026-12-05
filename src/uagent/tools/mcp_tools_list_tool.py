from __future__ import annotations

from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

import json
import asyncio
import os
from dataclasses import asdict, is_dataclass
from ..env_utils import env_get
from typing import Any

from .mcp.client import MCPClient

try:
    from .mcp_servers_shared import (
        get_default_mcp_config_path,
        is_trusted_mcp_trace_propagation_enabled,
    )
except ImportError:

    def is_trusted_mcp_trace_propagation_enabled(server: Any) -> bool:
        return (
            isinstance(server, dict) and server.get("trusted_trace_propagation") is True
        )

    def get_default_mcp_config_path():
        import os

        env_path = env_get("UAGENT_MCP_CONFIG")
        if env_path:
            return os.path.abspath(os.path.expanduser(env_path))

        try:
            from uagent.utils.paths import get_mcp_servers_json_path

            return str(get_mcp_servers_json_path())
        except Exception:
            return os.path.join(
                os.path.expanduser("~"), ".uag", "mcps", "mcp_servers.json"
            )


TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "x_parallel_safe": True,
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "function": {
        "name": "mcp_tools_list",
        "description": _(
            "tool.description",
            default="Connect to an MCP server and list available tools. Supports HTTP and stdio transports.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "mcps_list",
                "mcps list",
            ],
        ),
        "x_search_terms_en": [
            "mcps_list",
            "mcps list",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": _(
                        "param.url.description",
                        default=(
                            "MCP server endpoint URL. If omitted, a configured server may be used."
                        ),
                    ),
                },
                "server_name": {
                    "type": "string",
                    "description": _(
                        "param.server_name.description",
                        default="Server name from the config file (mcp_servers[].name).",
                    ),
                },
                "pretty": {
                    "type": "boolean",
                    "description": _(
                        "param.pretty.description",
                        default="If true, pretty-print JSON output (default: true).",
                    ),
                    "default": True,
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


def _to_jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value

    if isinstance(value, dict):
        return {str(k): _to_jsonable(v) for k, v in value.items()}

    if isinstance(value, (list, tuple, set)):
        return [_to_jsonable(v) for v in value]

    if is_dataclass(value):
        try:
            return _to_jsonable(asdict(value))
        except Exception:
            pass

    for method_name in ("model_dump", "dict", "to_dict"):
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


def _resolve_http_headers(raw: Any) -> dict[str, str]:
    """Build HTTP headers for MCP streamable HTTP.

    Supports plain strings and env refs: "env:VAR" or "${VAR}".
    """

    if not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for k, v in raw.items():
        key = str(k).strip()
        if not key:
            continue
        val = "" if v is None else str(v)
        s = val.strip()
        if s.startswith("env:"):
            env_name = s[4:].strip()
            val = env_get(env_name, "") or os.environ.get(env_name, "")
        elif s.startswith("${") and s.endswith("}") and len(s) > 3:
            env_name = s[2:-1].strip()
            val = env_get(env_name, "") or os.environ.get(env_name, "")
        out[key] = str(val)
    return out


async def _mcp_tools_list_http(
    url: str,
    headers: dict[str, str] | None = None,
    protocol_mode: str = "auto",
    trusted_trace_propagation: bool = False,
) -> dict[str, Any]:
    async with MCPClient(
        url=url,
        headers=headers or {},
        protocol_mode=protocol_mode,
        trusted_trace_propagation=trusted_trace_propagation,
    ) as client:
        tools_result = await client.list_tools()
        raw_tools = getattr(tools_result, "tools", []) or (
            tools_result.get("result", {}).get("tools", [])
            if isinstance(tools_result, dict)
            else []
        )
        tools = []
        for tool in raw_tools or []:
            tools.append(
                {
                    "name": (tool.get("name") if isinstance(tool, dict) else tool.name),
                    "description": (
                        tool.get("description")
                        if isinstance(tool, dict)
                        else tool.description
                    ),
                    "inputSchema": _to_jsonable(
                        (tool.get("inputSchema") or tool.get("input_schema", {}))
                        if isinstance(tool, dict)
                        else getattr(tool, "inputSchema", None)
                        or getattr(tool, "input_schema", {})
                    ),
                }
            )
        return {
            "url": client.url,
            "initialize": _to_jsonable(client.initialize_result),
            "protocol": _to_jsonable(client.protocol_info),
            "tools_list": {"tools": tools},
        }


async def _mcp_tools_list_stdio(
    command: str,
    args: list[str],
    env: dict[str, str],
    protocol_mode: str = "auto",
    trusted_trace_propagation: bool = False,
) -> dict[str, Any]:
    async with MCPClient(
        command=command,
        args=args,
        env=env,
        protocol_mode=protocol_mode,
        trusted_trace_propagation=trusted_trace_propagation,
    ) as client:
        tools_result = await client.list_tools()
        raw_tools = getattr(tools_result, "tools", []) or (
            tools_result.get("result", {}).get("tools", [])
            if isinstance(tools_result, dict)
            else []
        )
        tools = []
        for tool in raw_tools or []:
            tools.append(
                {
                    "name": (tool.get("name") if isinstance(tool, dict) else tool.name),
                    "description": (
                        tool.get("description")
                        if isinstance(tool, dict)
                        else tool.description
                    ),
                    "inputSchema": _to_jsonable(
                        (tool.get("inputSchema") or tool.get("input_schema", {}))
                        if isinstance(tool, dict)
                        else getattr(tool, "inputSchema", None)
                        or getattr(tool, "input_schema", {})
                    ),
                }
            )
        return {
            "command": command,
            "args": args,
            "initialize": _to_jsonable(client.initialize_result),
            "protocol": _to_jsonable(client.protocol_info),
            "tools_list": {"tools": tools},
        }


def _run_tool_impl(args: dict[str, Any]) -> str:
    args = args or {}

    url = args.get("url")
    server_name = args.get("server_name")
    pretty = bool(args.get("pretty", True))
    protocol_mode = str(args.get("protocol_mode") or "auto").strip().lower()
    # Resolve url/command from config if needed
    command = ""
    cmd_args: list[str] = []
    cmd_env: dict[str, str] = {}
    http_headers: dict[str, str] = {}
    trusted_trace_propagation = False

    if (not url) and server_name:
        try:
            config_path = str(get_default_mcp_config_path())
            if config_path and os.path.exists(config_path):
                with open(config_path, "r", encoding="utf-8") as f:
                    cfg = json.load(f)

                servers = cfg.get("mcp_servers") if isinstance(cfg, dict) else []
                if isinstance(servers, list):
                    for s in servers:
                        if isinstance(s, dict) and s.get("name") == server_name:
                            url = s.get("url")
                            command = str(s.get("command") or "")
                            raw_args = s.get("args") or []
                            cmd_args = (
                                [str(x) for x in raw_args]
                                if isinstance(raw_args, list)
                                else []
                            )
                            raw_env = s.get("env") or {}
                            cmd_env = (
                                {str(k): str(v) for k, v in raw_env.items()}
                                if isinstance(raw_env, dict)
                                else {}
                            )
                            http_headers = _resolve_http_headers(s.get("headers"))
                            trusted_trace_propagation = (
                                is_trusted_mcp_trace_propagation_enabled(s)
                            )
                            if "protocol_mode" not in args:
                                protocol_mode = (
                                    str(s.get("protocol_mode") or "auto")
                                    .strip()
                                    .lower()
                                )
                            break
        except Exception:
            pass

    if not url and not server_name:
        return json.dumps(
            {"ok": False, "error": "Either 'url' or 'server_name' must be provided."},
            ensure_ascii=False,
        )

    # If neither url nor command is resolved, fail early.
    if (not url) and (not command):
        return json.dumps(
            {
                "ok": False,
                "error": "MCP server is not configured (no url/command).",
                "server_name": server_name,
            },
            ensure_ascii=False,
        )

    try:
        # 1) stdio via configured command
        if (not url) and command:
            result = asyncio.run(
                _mcp_tools_list_stdio(
                    command,
                    cmd_args,
                    cmd_env,
                    protocol_mode,
                    trusted_trace_propagation,
                )
            )

        # 2) stdio shorthand url
        elif isinstance(url, str) and url.startswith("stdio://"):
            cmd = url[len("stdio://") :]
            # no args/env in shorthand
            result = asyncio.run(
                _mcp_tools_list_stdio(
                    cmd,
                    [],
                    {},
                    protocol_mode,
                    trusted_trace_propagation,
                )
            )

        # 3) http
        else:
            result = asyncio.run(
                _mcp_tools_list_http(
                    str(url),
                    http_headers,
                    protocol_mode,
                    trusted_trace_propagation,
                )
            )

        if pretty:
            return json.dumps(result, ensure_ascii=False, indent=2)
        return json.dumps(result, ensure_ascii=False)

    except Exception as e:
        return json.dumps(
            {
                "ok": False,
                "error": str(e),
            },
            ensure_ascii=False,
        )


def run_tool(args: dict[str, Any]) -> str:
    """Tool boundary: convert the implementation's payload to the envelope."""
    raw = _run_tool_impl(args)
    payload = json.loads(raw)
    if "ok" in payload and "msg" in payload:
        # Already an envelope (an early validation return).
        return raw
    message = payload.get("message")
    data = {
        key: value
        for key, value in payload.items()
        if key not in ("ok", "error")
        and not (key == "message" and isinstance(message, str))
    }
    if payload.get("ok", True):
        summary = message if isinstance(message, str) and message else "ok"
        return make_std_response(True, summary, data)
    error = payload.get("error")
    code = ""
    if isinstance(error, dict):
        summary = str(error.get("message") or "")
        code = str(error.get("code") or "")
        data["error"] = error
    elif error is not None:
        summary = message if isinstance(message, str) and message else str(error)
    else:
        summary = message if isinstance(message, str) else ""
    status = None
    if code == "invalid_argument":
        status = "invalid_args"
    elif code == "timeout":
        status = "timeout"
    return make_std_response(False, summary or "error", data, status=status)
