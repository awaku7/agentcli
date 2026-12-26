from __future__ import annotations
from ..runtime.workspace_context import current_workdir
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)


import json
import asyncio
import sys
import os
from ..env_utils import env_get
from ..runtime.tool_execution_result import ToolExecutionText
from typing import Any

from .mcp.client import MCPClient
from .mcp.session_pool import (
    MCPSessionCancelled,
    MCPSessionStale,
    get_mcp_http_session_pool,
)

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


from .context import get_callbacks


def _json_out(**payload: Any) -> str:
    """Return a stable JSON string for tool outputs.

    - Ensure_ascii=False for Japanese.
    - Drop None values to keep output compact.
    - default=str to avoid serialization errors.
    """

    data = {k: v for k, v in payload.items() if v is not None}
    return json.dumps(data, ensure_ascii=False, default=lambda x: str(x))


def _error_out(message: Any, code: str = "MCP_ERROR") -> str:
    return _json_out(ok=False, error={"code": code, "message": str(message)})


def _finalize_output(value: Any) -> str:
    """Return the public handle_mcp_v2 result as valid JSON text.

    MCP servers are allowed to return plain text. Keep already-enveloped JSON
    intact, parse other valid JSON values, and wrap non-JSON text in a stable
    result object. This is deliberately the final step so output truncation
    cannot leave callers with malformed JSON.
    """
    text = value if isinstance(value, str) else str(value)
    try:
        parsed = json.loads(text)
    except (TypeError, json.JSONDecodeError):
        return _json_out(ok=True, result={"text": text})
    if isinstance(parsed, dict) and "ok" in parsed:
        return json.dumps(parsed, ensure_ascii=False, default=lambda x: str(x))
    return _json_out(ok=True, result=parsed)


def mask_values(data: Any) -> Any:
    """Replace values in a dictionary or list with '*' (preserving structure)."""
    if isinstance(data, dict):
        return {k: mask_values(v) for k, v in data.items()}
    elif isinstance(data, list):
        return [mask_values(v) for v in data]
    else:
        return "*"


TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "x_parallel_safe": True,
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "function": {
        "name": "handle_mcp_v2",
        "description": _(
            "tool.description",
            default="Call a tool from an MCP server. Provide tool arguments as a dictionary in args.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "handle_mcp_v2",
                "handle mcp v2",
                "mcp tool",
                "model context protocol",
                "call remote tool",
                "mcp",
            ],
        ),
        "x_search_terms_en": [
            "handle_mcp_v2",
            "handle mcp v2",
            "mcp tool",
            "model context protocol",
            "call remote tool",
            "mcp",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "server_name": {
                    "type": "string",
                    "description": _(
                        "param.server_name.description",
                        default="Server name defined in mcp_servers.json. If specified, it takes priority over url.",
                    ),
                },
                "url": {
                    "type": "string",
                    "description": _(
                        "param.url.description",
                        default="MCP server endpoint URL (http://... or stdio://command...).",
                    ),
                },
                "tool_name": {
                    "type": "string",
                    "description": _(
                        "param.tool_name.description",
                        default="The name of the tool to execute.",
                    ),
                },
                "protocol_mode": {
                    "type": "string",
                    "enum": ["auto", "legacy", "stateless"],
                    "description": _(
                        "param.protocol_mode.description",
                        default=(
                            "MCP protocol mode: auto, legacy (stateful SDK), or stateless HTTP. "
                            "Use stateless for stateless servers; use auto or legacy for "
                            "session-required Streamable HTTP servers."
                        ),
                    ),
                },
                "args": {
                    "type": "object",
                    "additionalProperties": True,
                    "description": _(
                        "param.args.description",
                        default="Tool arguments to pass through to the MCP tool. Provide a JSON object.",
                    ),
                },
            },
            "required": ["tool_name"],
        },
    },
}


def _mcp_tool_entries(result: Any) -> list[Any]:
    if isinstance(result, dict):
        entries = result.get("tools", [])
    else:
        entries = getattr(result, "tools", [])
    return list(entries) if isinstance(entries, (list, tuple)) else []


def _mcp_tool_field(tool: Any, key: str, default: Any = None) -> Any:
    if isinstance(tool, dict):
        return tool.get(key, default)
    return getattr(tool, key, default)


def _validate_mcp_arguments(
    name: str, argv: dict[str, Any], tools_result: Any
) -> str | None:
    """Reject unknown MCP arguments when the server publishes an input schema.

    Servers that do not publish a schema remain callable. Set
    ``UAGENT_MCP_ARGUMENT_VALIDATION=tolerant`` for compatibility with servers
    that intentionally accept extra fields.
    """
    if (env_get("UAGENT_MCP_ARGUMENT_VALIDATION", "strict") or "").strip().lower() in {
        "tolerant",
        "allow",
        "off",
        "disabled",
        "0",
        "false",
        "no",
    }:
        return None

    tool = next(
        (
            item
            for item in _mcp_tool_entries(tools_result)
            if str(_mcp_tool_field(item, "name", "")) == name
        ),
        None,
    )
    if tool is None:
        return None

    schema = _mcp_tool_field(tool, "inputSchema")
    if not isinstance(schema, dict):
        schema = _mcp_tool_field(tool, "input_schema")
    if not isinstance(schema, dict):
        return None

    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return None
    unknown = sorted(set(argv) - set(properties))
    if not unknown:
        return None
    return _error_out(
        "Unknown MCP argument(s) for "
        f"'{name}': {', '.join(unknown)}. Allowed arguments: "
        f"{', '.join(sorted(str(key) for key in properties)) or '(none)'}. "
        "(No operation performed)",
        "MCP_UNKNOWN_ARGUMENT",
    )


class _McpCancelled(Exception):
    """Raised when the host cancels an in-flight MCP request."""


class _McpStale(Exception):
    """Raised when a response completes after cancellation became visible."""


async def _await_mcp_operation(awaitable: Any) -> Any:
    task = asyncio.create_task(awaitable)
    callbacks = get_callbacks()
    callback = getattr(callbacks, "is_cancelled", None)
    generation_callback = getattr(callbacks, "request_generation", None)
    try:
        initial_generation = (
            generation_callback() if callable(generation_callback) else None
        )
    except Exception:
        initial_generation = None
    try:
        while not task.done():
            if callable(callback) and callback():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                raise _McpCancelled()
            await asyncio.sleep(0.05)
        result = await task
        if callable(callback) and callback():
            raise _McpStale()
        if callable(generation_callback):
            try:
                if generation_callback() != initial_generation:
                    raise _McpStale()
            except _McpStale:
                raise
            except Exception:
                pass
        return result
    except asyncio.CancelledError as exc:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        raise _McpCancelled() from exc


async def _call_mcp_stdio(
    command: str,
    args: list[str],
    env: dict[str, str],
    name: str,
    argv: dict[str, Any],
    protocol_mode: str = "auto",
    trusted_trace_propagation: bool = False,
) -> str:
    try:
        async with MCPClient(
            command=command,
            args=args,
            env=env,
            protocol_mode=protocol_mode,
            trusted_trace_propagation=trusted_trace_propagation,
        ) as client:
            try:
                tools_result = await client.list_tools()
            except Exception:
                tools_result = None
            validation_error = _validate_mcp_arguments(name, argv, tools_result)
            if validation_error is not None:
                return validation_error
            result = await _await_mcp_operation(client.call_tool(name, argv))
            return _format_result(result)
    except _McpStale:
        return _error_out("MCP response arrived after cancellation", "MCP_STALE")
    except _McpCancelled:
        return _error_out("MCP request cancelled", "MCP_CANCELLED")
    except Exception as exc:
        return _error_out(f"MCP stdio call failed: {exc}", "MCP_STDIO_CALL_FAILED")


def _resolve_http_headers(raw: Any) -> dict[str, str]:
    """Build HTTP headers for MCP streamable HTTP.

    Supports:
    - dict values as plain strings
    - values like "env:VAR_NAME" or "${VAR_NAME}" resolved via env_get/os.environ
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


def _mcp_session_reuse_enabled() -> bool:
    raw = (env_get("UAGENT_MCP_SESSION_REUSE", "1") or "1").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def _call_mcp_http_reused(
    url: str,
    name: str,
    argv: dict[str, Any],
    headers: dict[str, str],
    protocol_mode: str,
    trusted_trace_propagation: bool = False,
) -> str:
    callbacks = get_callbacks()
    is_cancelled = getattr(callbacks, "is_cancelled", None)
    request_generation = getattr(callbacks, "request_generation", None)
    pool = get_mcp_http_session_pool()
    pool.set_client_factory(MCPClient)
    tools_result = pool.list_tools(
        url=url,
        headers=headers,
        protocol_mode=protocol_mode,
        trusted_trace_propagation=trusted_trace_propagation,
        is_cancelled=is_cancelled if callable(is_cancelled) else None,
        request_generation=(
            request_generation if callable(request_generation) else None
        ),
    )
    validation_error = _validate_mcp_arguments(name, argv, tools_result)
    if validation_error is not None:
        return validation_error
    _tools_result, result = pool.call_tool(
        url=url,
        name=name,
        arguments=argv,
        headers=headers,
        protocol_mode=protocol_mode,
        trusted_trace_propagation=trusted_trace_propagation,
        is_cancelled=is_cancelled if callable(is_cancelled) else None,
        request_generation=(
            request_generation if callable(request_generation) else None
        ),
    )
    return _format_result(result)


async def _call_mcp_http(
    url: str,
    name: str,
    argv: dict[str, Any],
    headers: dict[str, str] | None = None,
    protocol_mode: str = "auto",
    trusted_trace_propagation: bool = False,
) -> str:
    if _mcp_session_reuse_enabled():
        try:
            return _call_mcp_http_reused(
                url,
                name,
                argv,
                headers or {},
                protocol_mode,
                trusted_trace_propagation,
            )
        except MCPSessionStale:
            return _error_out("MCP response arrived after cancellation", "MCP_STALE")
        except MCPSessionCancelled:
            return _error_out("MCP request cancelled", "MCP_CANCELLED")
        except Exception as exc:
            return _error_out(
                f"MCP http session call failed: {exc}", "MCP_HTTP_CALL_FAILED"
            )

    try:
        async with MCPClient(
            url=url,
            headers=headers or {},
            protocol_mode=protocol_mode,
            trusted_trace_propagation=trusted_trace_propagation,
        ) as client:
            try:
                tools_result = await client.list_tools()
            except Exception:
                tools_result = None
            validation_error = _validate_mcp_arguments(name, argv, tools_result)
            if validation_error is not None:
                return validation_error
            result = await _await_mcp_operation(client.call_tool(name, argv))
            return _format_result(result)
    except _McpStale:
        return _error_out("MCP response arrived after cancellation", "MCP_STALE")
    except _McpCancelled:
        return _error_out("MCP request cancelled", "MCP_CANCELLED")
    except Exception as exc:
        return _error_out(f"MCP http call failed: {exc}", "MCP_HTTP_CALL_FAILED")


def _format_result(result: Any) -> str:
    """Format MCP tool results for LLM.

    Return value policy:
    - Return a human-readable string.
    - If a file is saved locally or the server indicates a saved path, return: "[Saved] <path>".

    NOTE: Some skill pipelines may prefer structured JSON. If needed, wrap this function
    in a separate formatter rather than changing this return type.
    """

    # 0) Plain string
    if isinstance(result, str):
        return result

    # 1) Server-side saved file
    try:
        if isinstance(result, dict) and result.get("saved_path"):
            sp = str(result.get("saved_path"))
            return f"[Saved] {sp}"
    except Exception:
        pass

    def _save_download(filename: str, data: bytes) -> str:
        env_dir = env_get("UAGENT_DOWNLOAD_DIR")
        dl_dir = (
            os.path.abspath(os.path.expanduser(env_dir))
            if env_dir
            else os.path.abspath(os.path.join(current_workdir(), "downloads"))
        )
        os.makedirs(dl_dir, exist_ok=True)

        base = os.path.basename(filename) or "download.bin"
        save_path = os.path.join(dl_dir, base)

        if os.path.exists(save_path):
            root, ext = os.path.splitext(base)
            for i in range(1, 1000):
                cand = os.path.join(dl_dir, f"{root}_{i}{ext}")
                if not os.path.exists(cand):
                    save_path = cand
                    break

        with open(save_path, "wb") as f:
            f.write(data)
        return save_path

    # 2) If server returned plain dict payload (base64 file)
    try:
        if (
            isinstance(result, dict)
            and result.get("data_base64")
            and result.get("filename")
        ):
            import base64

            raw_bytes = base64.b64decode(result.get("data_base64") or "")
            path = _save_download(str(result.get("filename")), raw_bytes)
            return f"[Saved] {path}"
    except Exception as e:
        return ToolExecutionText(
            f"[Error] Failed to save returned file payload: {e}", status="failed"
        )

    output_parts: list[str] = []
    saved_path: str | None = None

    # 3) ToolResult-like with content blocks
    if hasattr(result, "content"):
        for content in result.content:
            # TextContent
            if hasattr(content, "text"):
                text = content.text
                if isinstance(text, str):
                    # If the text itself is JSON containing a file payload, save it.
                    try:
                        parsed = json.loads(text)
                        if isinstance(parsed, dict):
                            if parsed.get("saved_path"):
                                sp = str(parsed.get("saved_path"))
                                saved_path = saved_path or sp
                                output_parts.append(f"[Saved] {sp}")
                                continue
                            if parsed.get("data_base64") and parsed.get("filename"):
                                import base64

                                raw_bytes = base64.b64decode(
                                    parsed.get("data_base64") or ""
                                )
                                path = _save_download(
                                    str(parsed.get("filename")), raw_bytes
                                )
                                saved_path = saved_path or path
                                output_parts.append(f"[Saved] {path}")
                                continue
                    except Exception:
                        pass

                output_parts.append(str(text))
                continue

            # ImageContent
            if hasattr(content, "data") and hasattr(content, "mimeType"):
                output_parts.append(f"[Binary/Image data: {content.mimeType}]")
                continue

            # Best-effort: resource/binary block with base64
            try:
                import base64

                b64 = getattr(content, "blob", None) or getattr(
                    content, "data_base64", None
                )
                fname = getattr(content, "filename", None) or getattr(
                    content, "name", None
                )

                res = getattr(content, "resource", None)
                if res is not None:
                    b64 = (
                        b64
                        or getattr(res, "blob", None)
                        or getattr(res, "data_base64", None)
                    )
                    fname = (
                        fname
                        or getattr(res, "filename", None)
                        or getattr(res, "name", None)
                    )

                if b64:
                    raw_bytes = base64.b64decode(b64)
                    path = _save_download(str(fname or "download.bin"), raw_bytes)
                    saved_path = saved_path or path
                    output_parts.append(f"[Saved] {path}")
                    continue

            except Exception as e:
                output_parts.append(f"[Warn] Unhandled binary-like content: {e}")
                continue

    if not output_parts:
        try:
            raw_text = json.dumps(result, default=lambda x: str(x), ensure_ascii=False)
        except Exception:
            raw_text = str(result)
        return _json_out(ok=True, text=raw_text, raw=result)

    return _json_out(ok=True, text="\n".join(output_parts), saved_path=saved_path)


def _run_tool_impl(args: dict[str, Any]) -> str:
    cb = get_callbacks()

    server_name = str(args.get("server_name", "")).strip()
    url = args.get("url", "")
    name = args.get("tool_name")
    argv = args.get("args", {})
    protocol_mode = str(args.get("protocol_mode") or "auto").strip().lower()
    if protocol_mode not in {"auto", "legacy", "stateless"}:
        return _json_out(
            ok=False,
            text="protocol_mode must be one of: auto, legacy, stateless",
        )

    # Allow tool_arguments to be provided as a JSON string (some proxies/LLMs serialize objects).
    if argv is None:
        argv = {}
    elif isinstance(argv, str):
        s = argv.strip()
        if not s:
            argv = {}
        else:
            try:
                argv = json.loads(s)

                # Some callers double-encode JSON (e.g., tool_arguments='"{}"').
                # Decode at most twice: str -> dict.
                if isinstance(argv, str):
                    s2 = argv.strip()
                    if s2:
                        argv = json.loads(s2)
            except Exception as e:
                return _json_out(
                    ok=False, text=f"Invalid tool_arguments JSON string: {e}"
                )

    if not isinstance(argv, dict):
        return _json_out(
            ok=False,
            text=f"tool_arguments must be an object/dict (or JSON string of an object). got={type(argv).__name__}",
        )

    if not name:
        return _error_out(
            _("err.tool_name_required", default="Error: tool_name is required."),
            "TOOL_NAME_REQUIRED",
        )

    masked_argv = mask_values(argv)
    print(f"[MCP Call] Tool: {name}", file=sys.stderr)
    print(f"[MCP Args] {json.dumps(masked_argv, ensure_ascii=False)}", file=sys.stderr)

    command = ""
    cmd_args = []
    cmd_env = {}
    http_headers: dict[str, str] = {}
    trusted_trace_propagation = False

    config_path = get_default_mcp_config_path()
    if server_name:
        if config_path and os.path.exists(config_path):
            try:
                with open(config_path, "r", encoding="utf-8") as f:
                    config = json.load(f)
                    servers = config.get("mcp_servers", [])
                    configured_names = [
                        str(s.get("name", "")).strip()
                        for s in servers
                        if isinstance(s, dict) and str(s.get("name", "")).strip()
                    ]
                    found = False
                    for s in servers:
                        if s.get("name") == server_name:
                            url = s.get("url", "")
                            command = s.get("command", "")
                            cmd_args = s.get("args", [])
                            cmd_env = s.get("env", {})
                            http_headers = _resolve_http_headers(s.get("headers"))
                            trusted_trace_propagation = (
                                is_trusted_mcp_trace_propagation_enabled(s)
                            )
                            configured_mode = (
                                str(s.get("protocol_mode") or "").strip().lower()
                            )
                            if configured_mode in {"auto", "legacy", "stateless"}:
                                protocol_mode = configured_mode
                            found = True
                            break
                    if not found and not url:
                        available = (
                            ", ".join(configured_names)
                            if configured_names
                            else "(none)"
                        )
                        return _error_out(
                            f"MCP server_name '{server_name}' was not found in "
                            f"{config_path}. Configured server names: {available}. "
                            "Provide one of those names or provide url explicitly. "
                            "(No operation performed)",
                            "MCP_SERVER_NOT_FOUND",
                        )
            except Exception as e:
                return _error_out(f"Error loading MCP config: {e}", "MCP_CONFIG_ERROR")
        elif not url:
            location = config_path or "the default MCP config path"
            return _error_out(
                f"MCP server_name '{server_name}' was supplied, but the MCP config "
                f"was not found at {location}. Provide url explicitly or create the "
                "config with mcp_servers (action=init_template). "
                "(No operation performed)",
                "MCP_CONFIG_NOT_FOUND",
            )

    if not url and not command:
        if server_name:
            return _error_out(
                f"MCP server_name '{server_name}' did not resolve to a URL or command. "
                "Check its mcp_servers.json entry or provide url explicitly. "
                "(No operation performed)",
                "MCP_SERVER_EMPTY",
            )
        else:
            return _error_out(
                "MCP server is not configured. Please add a server via mcp_servers "
                "(action=add) (or create a config via mcp_servers "
                "(action=init_template)) and then specify server_name/url. "
                "(No operation performed)",
                "MCP_SERVER_NOT_CONFIGURED",
            )

    try:
        if command:
            result_text = asyncio.run(
                _call_mcp_stdio(
                    command,
                    cmd_args,
                    cmd_env,
                    name,
                    argv,
                    protocol_mode,
                    trusted_trace_propagation,
                )
            )
        elif url.startswith("stdio://"):
            parts = url[8:].strip().split()
            if not parts:
                return _error_out(
                    _("err.stdio_url_invalid", default="Error: Invalid stdio url"),
                    "INVALID_STDIO_URL",
                )
            result_text = asyncio.run(
                _call_mcp_stdio(
                    parts[0],
                    parts[1:],
                    {},
                    name,
                    argv,
                    protocol_mode,
                    trusted_trace_propagation,
                )
            )
        else:
            result_text = asyncio.run(
                _call_mcp_http(
                    url,
                    name,
                    argv,
                    http_headers,
                    protocol_mode,
                    trusted_trace_propagation,
                )
            )
        trunc = getattr(cb, "truncate_output", None)
        if callable(trunc):
            try:
                truncated = trunc("handle_mcp_v2", result_text, 200_000)
            except TypeError:
                truncated = trunc("handle_mcp_v2", result_text, limit=200_000)
            return _finalize_output(truncated)
        return _finalize_output(result_text)

    except Exception as e:
        return _error_out(
            f"Unexpected error in run_tool: {str(e)}",
            "MCP_UNEXPECTED_ERROR",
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
