from __future__ import annotations

"""
WebSocket message handler for VSCode extension integration.
Dispatches incoming messages to the appropriate handler.
"""

import json
import os
import re
from html import unescape
from pathlib import Path
from typing import Any

from uagent.runtime.time_context import stamp_user_time
from uagent.runtime.token_ledger import TokenLedger
from uagent.runtime.usage_report import UsageReport, bind_usage_report
from uagent.ws_config import WsConfigManager
from uagent.ws_session import WsSessionManager


def _format_llm_error(exc: BaseException) -> str:
    """Return a short, readable error instead of forwarding proxy HTML."""
    raw = str(exc).strip()
    if "<!doctype" in raw.lower() or "<html" in raw.lower():

        def text_from_html(value: str) -> str:
            value = re.sub(r"<[^>]+>", " ", value)
            return re.sub(r"\s+", " ", unescape(value)).strip()

        reason_match = re.search(
            r'class=["\']eu_co\s+rsn["\'][^>]*>(.*?)</',
            raw,
            flags=re.IGNORECASE | re.DOTALL,
        )
        target_match = re.search(
            r"You tried to visit:\s*.*?>(https?://[^<]+)<",
            raw,
            flags=re.IGNORECASE | re.DOTALL,
        )
        reason = (
            text_from_html(reason_match.group(1))
            if reason_match
            else "外部ネットワークまたはプロキシにより拒否されました"
        )
        target = target_match.group(1) if target_match else "LLM API"
        return f"LLM APIへの接続に失敗しました。\n原因: {reason}\n接続先: {target}"

    detail = raw or "詳細不明"
    return f"{type(exc).__name__}: {detail[:1000]}"


class WsHandler:
    """Handles incoming WebSocket messages and routes them to methods."""

    def __init__(self):
        self.session_mgr = WsSessionManager()
        self.config_mgr = WsConfigManager()
        self._websocket: Any = None
        self._startup_cache = None  # Cache for (provider, client, depname, messages)

    async def _send_chunk(self, data: str) -> None:
        """Send a streaming text chunk to the current WebSocket, if available."""
        import logging

        logger = logging.getLogger("uag.ws_handler")
        if self._websocket is not None:
            try:
                msg = {"type": "chunk", "data": data}
                payload = json.dumps(msg, ensure_ascii=False)
                await self._websocket.send(payload)
                logger.info("_send_chunk sent OK (len=%d)", len(payload))
            except (Exception, SystemExit) as e:
                logger.error("_send_chunk failed: %s", e)
        else:
            logger.info("_send_chunk: no websocket")

    async def _send_progress(self, data: str) -> None:
        """Send a progress notification via the current WebSocket, if available."""
        import logging

        logger = logging.getLogger("uag.ws_handler")
        if self._websocket is not None:
            try:
                msg = {"type": "progress", "data": data}
                await self._websocket.send(json.dumps(msg, ensure_ascii=False))
                logger.info("_send_progress sent: %s", repr(data))
            except Exception as e:
                logger.error("_send_progress failed: %s", e)

    async def dispatch(self, msg: dict, websocket=None) -> dict:
        """Route a message to the appropriate handler method."""
        self._websocket = websocket
        method = msg.get("method", "")
        params = msg.get("params", {})
        req_id = msg.get("id")

        handlers = {
            "chat": self.handle_chat,
            "ping": self.handle_ping,
            "tools/list": self.handle_tools_list,
            "tools/get": self.handle_tools_get,
            "tool/execute": self.handle_tool_execute,
            "config/get": self.handle_config_get,
            "config/set": self.handle_config_set,
            "config/apply_env": self.handle_config_apply_env,
            "config/display_reasoning_toggle": self.handle_display_reasoning_toggle,
            "session/list": self.handle_session_list,
            "fim": self.handle_fim,
            "human_ask/respond": self.handle_human_ask_respond,
            "session/load": self.handle_session_load,
            "session/new": self.handle_session_new,
            "session/delete": self.handle_session_delete,
            "files/read": self.handle_files_read,
            "workdir/get": self.handle_workdir_get,
            "workdir/set": self.handle_workdir_set,
            "system/specs": self.handle_system_specs,
        }

        handler = handlers.get(method)
        if not handler:
            return {
                "id": req_id,
                "ok": False,
                "error": {
                    "code": "METHOD_NOT_FOUND",
                    "message": f"Unknown method: {method}",
                },
            }

        try:
            result = await handler(params)
            return {"id": req_id, "ok": True, "result": result}
        except FileNotFoundError as e:
            return {
                "id": req_id,
                "ok": False,
                "error": {"code": "FILE_NOT_FOUND", "message": str(e)},
            }
        except PermissionError as e:
            return {
                "id": req_id,
                "ok": False,
                "error": {"code": "PERMISSION_DENIED", "message": str(e)},
            }
        except ValueError as e:
            return {
                "id": req_id,
                "ok": False,
                "error": {"code": "INVALID_PARAMS", "message": str(e)},
            }
        except (Exception, SystemExit) as e:
            return {
                "id": req_id,
                "ok": False,
                "error": {
                    "code": "INTERNAL_ERROR",
                    "message": str(e),
                },
            }

    # ------------------------------------------------------------------
    # Handlers
    # ------------------------------------------------------------------

    async def handle_ping(self, params: dict) -> dict:
        """Health check."""
        import time

        return {"pong": True, "timestamp": time.time()}

    async def handle_chat(self, params: dict) -> dict:
        """Send a message to the LLM and return the reply."""
        message = params.get("message", "")
        if not message:
            raise ValueError("'message' is required")
        # Notify progress before potentially slow startup / LLM call
        await self._send_progress("準備中...")
        import asyncio

        await asyncio.sleep(0)  # flush send buffer so client sees progress

        # Cache startup state so conversation history is preserved across calls.
        try:
            from uagent.providers import util_providers as _providers
            from uagent import uagent_llm as llm_util
            from uagent import core as _core
            from uagent import util_tools
            from uagent.runtime.runtime_memory import append_long_memory_system_messages
            from uagent.tools import long_memory as personal_long_memory

            if self._startup_cache is None:
                provider_name, client, depname_out = _providers.make_client(_core)

                msgs = util_tools.build_initial_messages(core=_core)
                append_long_memory_system_messages(
                    core=_core,
                    messages=msgs,
                    build_long_memory_system_message_fn=util_tools.build_long_memory_system_message,
                    personal_long_memory_mod=personal_long_memory,
                )

                self._startup_cache = {
                    "provider": provider_name,
                    "client": client,
                    "depname": depname_out,
                    "messages": msgs,
                }

            cache = self._startup_cache
            await self._send_progress("LLMに問い合わせ中...")

            # Append user message
            user_msg = {"role": "user", "content": message}
            stamp_user_time(user_msg, _core)
            cache["messages"].append(user_msg)

            import asyncio
            import logging as _lg
            import traceback as _tb

            # Patch core.log_message to intercept tool calls/results in real-time
            _orig_log_message = getattr(_core, "log_message", None)
            _loop = asyncio.get_running_loop()

            async def _send_intermediate(
                role: str, name: str = "", content: str = ""
            ) -> None:
                if self._websocket is not None:
                    try:
                        msg = {
                            "type": "intermediate",
                            "role": role,
                            "name": name,
                            "content": content,
                        }
                        await self._websocket.send(json.dumps(msg, ensure_ascii=False))
                    except Exception as _exc:
                        _lg.getLogger("uag.ws_handler").info(
                            "_send_intermediate send error role=%s: %s",
                            role,
                            _exc,
                        )
                else:
                    _lg.getLogger("uag.ws_handler").info(
                        "_send_intermediate skipped role=%s (no websocket)", role
                    )

            def _patched_log_message(msg: dict[str, Any]) -> None:
                try:
                    if isinstance(msg, dict):
                        role = msg.get("role", "")
                        if role == "assistant":
                            tool_calls = msg.get("tool_calls")
                            if tool_calls:
                                _lg.getLogger("uag.ws_handler").info(
                                    "_patched tool_calls count=%d", len(tool_calls)
                                )
                                for tc in tool_calls:
                                    fn = tc.get("function", {})
                                    tname = fn.get("name", "")
                                    targs = fn.get("arguments", "{}")
                                    try:
                                        from uagent.utils.secret_mask import (
                                            mask_tool_call_arguments_json,
                                        )

                                        targs = mask_tool_call_arguments_json(targs)
                                    except Exception:
                                        pass
                                    _lg.getLogger("uag.ws_handler").info(
                                        "_patched tool_call name=%s", tname
                                    )
                                    asyncio.run_coroutine_threadsafe(
                                        _send_intermediate(
                                            "tool_call",
                                            name=tname,
                                            content=targs[:300],
                                        ),
                                        _loop,
                                    )
                                    # Notify webview for human_ask input
                                    if tname == "human_ask":
                                        try:
                                            ha_args = json.loads(targs)
                                            ha_msg = ha_args.get(
                                                "message",
                                                "(no message)",
                                            )
                                        except Exception:
                                            ha_msg = targs[:300]
                                        asyncio.run_coroutine_threadsafe(
                                            _send_intermediate(
                                                "human_ask_prompt",
                                                content=ha_msg,
                                            ),
                                            _loop,
                                        )
                            rc = (msg.get("reasoning_content", "") or "").strip()
                            if rc:
                                asyncio.run_coroutine_threadsafe(
                                    _send_intermediate("reasoning", content=rc[:500]),
                                    _loop,
                                )
                        elif role == "tool":
                            tname = msg.get("name", "")
                            _tool_display = (
                                os.environ.get("UAGENT_VSCODE_SHOW_TOOL_RESULT") or ""
                            ).lower() in ("1", "true", "yes")
                            if _tool_display:
                                raw = msg.get("content", "") or ""
                                try:
                                    decoded = json.loads(raw)
                                    if isinstance(decoded, dict):
                                        raw = json.dumps(
                                            decoded, ensure_ascii=False, indent=2
                                        )
                                except Exception:
                                    pass
                                tcontent = raw[:300]
                                asyncio.run_coroutine_threadsafe(
                                    _send_intermediate(
                                        "tool_result",
                                        name=tname,
                                        content=tcontent,
                                    ),
                                    _loop,
                                )
                except Exception:
                    pass
                if callable(_orig_log_message):
                    _orig_log_message(msg)

            _log_message_patched = False
            try:
                if callable(_orig_log_message):
                    setattr(_core, "log_message", _patched_log_message)
                    _log_message_patched = True
            except Exception:
                pass

            # Disable streaming for ws_server to capture full response
            _old_streaming = os.environ.get("UAGENT_STREAMING", "1")
            os.environ["UAGENT_STREAMING"] = "0"
            _old_reasoning = os.environ.get("UAGENT_REASONING", "")
            os.environ["UAGENT_REASONING"] = "off"

            _lg.getLogger("uag.ws_handler").info(
                "_BEFORE_CALL provider=%s reasoning=%s streaming=%s msgs=%d",
                cache["provider"],
                os.environ.get("UAGENT_REASONING", "?"),
                os.environ.get("UAGENT_STREAMING", "?"),
                len(cache["messages"]),
            )

            token_counts: dict[str, Any] = {}

            def _run_rounds() -> None:
                # asyncio.to_thread copies the caller's context into the
                # worker thread; counters created there never reach the
                # next request. Bind the handler's own state (one handler
                # serves one conversation) so it persists across requests.
                llm_util._bind_auto_unload_state(self)
                ledger = cache.setdefault("token_ledger", TokenLedger())
                with bind_usage_report(
                    UsageReport(
                        lambda usage: token_counts.update(usage.to_dict()),
                        ledger=ledger,
                    )
                ):
                    llm_util.run_llm_rounds(
                        cache["provider"],
                        cache["client"],
                        cache["depname"],
                        cache["messages"],
                        core=_core,
                        make_client_fn=_providers.make_client,
                        append_result_to_outfile_fn=lambda *a, **kw: None,
                        try_open_images_from_text_fn=lambda *a, **kw: None,
                    )

            try:
                await asyncio.to_thread(_run_rounds)
                _lg.getLogger("uag.ws_handler").info(
                    "_AFTER_CALL_OK provider=%s msgs=%d",
                    cache["provider"],
                    len(cache["messages"]),
                )
            except Exception as _exc:
                _lg.getLogger("uag.ws_handler").error(
                    "_RUN_LLM_ERROR: %s\n%s", _exc, _tb.format_exc()[:500]
                )
            except BaseException as _be:
                # Defensive: legacy SystemExit must not kill the WS server.
                if isinstance(_be, (SystemExit, KeyboardInterrupt)):
                    _lg.getLogger("uag.ws_handler").error(
                        "_RUN_LLM_BASEEXC: %s: %s", type(_be).__name__, _be
                    )
                else:
                    raise

            # Restore original log_message
            if _log_message_patched:
                try:
                    if callable(_orig_log_message):
                        setattr(_core, "log_message", _orig_log_message)
                except Exception:
                    pass

            for _mi, _mm in enumerate(cache["messages"]):
                if isinstance(_mm, dict) and _mm.get("role") == "assistant":
                    _lg.getLogger("uag.ws_handler").info(
                        "_ASSISTANT_MSG[%d] provider=%s content=%s rc=%s",
                        _mi,
                        cache["provider"],
                        repr((_mm.get("content", "") or "")[:100]),
                        repr((_mm.get("reasoning_content", "") or "")[:100]),
                    )

            os.environ["UAGENT_STREAMING"] = _old_streaming
            os.environ["UAGENT_REASONING"] = _old_reasoning
            await self._send_progress("\u5fdc\u7b54\u3092\u51e6\u7406\u4e2d...")

            # Extract the last assistant message as reply
            reply = ""
            for m in reversed(cache["messages"]):
                if isinstance(m, dict) and m.get("role") == "assistant":
                    content = m.get("content", "") or ""
                    if content:
                        reply = content
                        break
                    rc = m.get("reasoning_content", "") or ""
                    if rc:
                        reply = rc
                        break

            self.session_mgr.save_message("user", message)
            self.session_mgr.save_message("assistant", reply or "(empty response)")

            # Stream the final reply as chunks so VSCode can display it
            if reply:
                await self._send_chunk(reply)

            return {
                "reply": reply or "[uag] No response generated.",
                **token_counts,
            }

        except (Exception, SystemExit) as e:
            return {"reply": f"[uag] {_format_llm_error(e)}"}

    async def handle_fim(self, params: dict) -> dict:
        """Fill-in-the-Middle code completion."""
        prefix = params.get("prefix", "")
        suffix = params.get("suffix", "")
        language = params.get("language", "")
        max_tokens = int(params.get("max_tokens", 512))

        if not prefix:
            raise ValueError("'prefix' is required")

        from uagent import core as _core

        result = _core.fim(
            prefix=prefix,
            suffix=suffix,
            language=language,
            max_tokens=max_tokens,
        )
        return {"completion": result}

    async def handle_tools_list(self, params: dict) -> dict:
        """Return a simplified list of all available tools."""
        from uagent.tools import get_tool_catalog

        raw_tools = get_tool_catalog(query="")
        tools = []
        for t in raw_tools:
            tools.append(
                {
                    "name": t.get("name", ""),
                    "description": t.get("description", ""),
                    "parallel_safe": t.get("loaded", False),
                    "parameters": t.get("parameters", []),
                }
            )
        return {"tools": tools}

    async def handle_tools_get(self, params: dict) -> dict:
        """Get detailed spec for a single tool."""
        name = params.get("name", "")
        if not name:
            raise ValueError("'name' is required")
        result = await self.handle_tools_list({})
        for t in result["tools"]:
            if t["name"] == name:
                return {"spec": t}
        raise ValueError(f"Tool '{name}' not found")

    async def handle_tool_execute(self, params: dict) -> dict:
        """Execute a tool by name with given arguments."""
        name = params.get("name", "")
        args = params.get("args", {})
        if not name:
            raise ValueError("'name' is required")

        from uagent.tools import run_tool

        raw_result = run_tool(name, args)
        try:
            parsed = json.loads(raw_result)
        except (json.JSONDecodeError, TypeError):
            parsed = {"raw": str(raw_result)}
        return {"result": parsed}

    async def handle_config_get(self, params: dict) -> dict:
        """Get config value(s)."""
        key = params.get("key")
        if key:
            return {"config": {key: self.config_mgr.get(key)}}
        return {"config": self.config_mgr.get_all()}

    async def handle_human_ask_respond(self, params: dict) -> dict:
        """Receive user response to human_ask from VSCode webview."""
        response = params.get("response", "")
        import uagent.core as _core

        with _core.human_ask_lock:
            if _core.human_ask_active and _core.human_ask_queue is not None:
                _core.human_ask_queue.put(response)
                return {"ok": True, "handled": True}
            return {"ok": True, "handled": False, "reason": "No active human_ask"}

    async def handle_config_set(self, params: dict) -> dict:
        """Set a config value (session-scoped, does not modify env)."""
        key = params.get("key")
        value = params.get("value")
        if not key:
            raise ValueError("'key' is required")
        self.config_mgr.set(key, value)
        return {"ok": True}

    async def handle_config_apply_env(self, params: dict) -> dict:
        """Set an environment variable on the server."""
        key = params.get("key")
        value = params.get("value", "")
        if not key:
            raise ValueError("'key' is required")
        self.config_mgr.apply_env(key, value)
        return {"ok": True, "env_key": f"UAGENT_{key.upper()}", "value": value}

    async def handle_display_reasoning_toggle(self, params: dict) -> dict:
        """Toggle reasoning display on/off. Calls apply_reasoning_arg('')."""
        from uagent.util_tools import apply_reasoning_arg, get_display_reasoning

        apply_reasoning_arg("")
        return {
            "ok": True,
            "display_reasoning": get_display_reasoning(),
        }

    async def handle_session_list(self, params: dict) -> dict:
        """List all saved sessions."""
        sessions = self.session_mgr.list_sessions()
        return {"sessions": sessions}

    async def handle_session_load(self, params: dict) -> dict:
        """Load a session by index."""
        index = int(params.get("index", 0))
        session = self.session_mgr.load(index)
        if session is None:
            raise ValueError(f"Session index {index} not found")
        return {"session": session}

    async def handle_session_new(self, params: dict) -> dict:
        """Create a new session."""
        session_id = self.session_mgr.create()
        return {"id": session_id}

    async def handle_session_delete(self, params: dict) -> dict:
        """Delete a session by ID."""
        session_id = params.get("id", "")
        if not session_id:
            raise ValueError("'id' is required")
        deleted = self.session_mgr.delete(session_id)
        return {"deleted": deleted}

    async def handle_files_read(self, params: dict) -> dict:
        """Read a file within the workdir."""
        path = params.get("path", "")
        if not path:
            raise ValueError("'path' is required")

        from uagent.tools.safe_file_ops_extras import ensure_within_workdir

        safe_path = ensure_within_workdir(path)
        if not os.path.isfile(safe_path):
            raise FileNotFoundError(f"File not found: {safe_path}")

        with open(safe_path, "r", encoding="utf-8", errors="replace") as f:
            content = f.read()

        ext = Path(safe_path).suffix.lower()
        lang_map = {
            ".py": "python",
            ".ts": "typescript",
            ".js": "javascript",
            ".jsx": "javascriptreact",
            ".tsx": "typescriptreact",
            ".html": "html",
            ".css": "css",
            ".json": "json",
            ".md": "markdown",
            ".yml": "yaml",
            ".yaml": "yaml",
            ".rs": "rust",
            ".go": "go",
            ".java": "java",
            ".cs": "csharp",
            ".cpp": "cpp",
            ".c": "c",
            ".h": "c",
            ".hpp": "cpp",
            ".rb": "ruby",
            ".php": "php",
            ".swift": "swift",
            ".kt": "kotlin",
            ".toml": "toml",
            ".xml": "xml",
            ".sql": "sql",
            ".sh": "bash",
            ".bat": "batch",
            ".ps1": "powershell",
            ".dockerfile": "dockerfile",
            ".txt": "text",
        }
        language = lang_map.get(ext, "text")
        return {"content": content, "language": language, "size": len(content)}

    async def handle_workdir_get(self, params: dict) -> dict:
        """Get the current working directory."""
        return {"path": os.getcwd()}

    async def handle_workdir_set(self, params: dict) -> dict:
        """Set the working directory."""
        path = params.get("path", "")
        if not path:
            raise ValueError("'path' is required")

        expanded = os.path.expanduser(path)
        if not os.path.isdir(expanded):
            raise FileNotFoundError(f"Directory not found: {expanded}")

        os.chdir(expanded)
        return {"ok": True, "path": os.getcwd()}

    async def handle_system_specs(self, params: dict) -> dict:
        """Return basic system information."""
        import platform

        return {
            "platform": platform.system(),
            "release": platform.release(),
            "python_version": platform.python_version(),
            "hostname": platform.node(),
        }
