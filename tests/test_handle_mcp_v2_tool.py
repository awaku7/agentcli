from __future__ import annotations

import asyncio
import base64
import json
import types
from pathlib import Path

import pytest


def _payload(raw: str) -> dict:
    payload = json.loads(raw)
    if isinstance(payload, dict) and "ok" in payload and "d" in payload:
        merged = dict(payload["d"] or {})
        merged["ok"] = payload["ok"]
        if not payload["ok"] and payload.get("msg") and "error" not in merged:
            merged["error"] = payload["msg"]
        return merged
    return payload


def test_handle_mcp_v2_requires_tool_name() -> None:
    from uagent.tools.handle_mcp_v2_tool import run_tool

    out = run_tool({})
    assert isinstance(out, str)
    assert (
        "tool_name" in out.lower()
        or "required" in out.lower()
        or "error" in out.lower()
    )


def test_handle_mcp_v2_unconfigured_returns_message() -> None:
    from uagent.tools.handle_mcp_v2_tool import run_tool

    out = run_tool({"tool_name": "x"})
    assert "not configured" in out.lower() or "no operation" in out.lower()


def test_handle_mcp_v2_server_name_not_found(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.tools.handle_mcp_v2_tool import run_tool

    cfg = repo_tmp_path / "mcp_servers.json"
    cfg.write_text(
        json.dumps(
            {"mcp_servers": [{"name": "other", "url": "http://example.com/mcp"}]}
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("UAGENT_MCP_CONFIG", str(cfg))

    out = run_tool({"server_name": "missing", "tool_name": "x"})
    payload = _payload(out)
    assert payload["ok"] is False
    assert payload["error"]["code"] == "MCP_SERVER_NOT_FOUND"
    assert "other" in payload["error"]["message"]
    assert "provide url" in payload["error"]["message"].lower()


def test_handle_mcp_v2_server_name_without_config_is_actionable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.tools.handle_mcp_v2_tool import run_tool

    monkeypatch.setenv("UAGENT_MCP_CONFIG", str(tmp_path / "missing.json"))

    out = run_tool({"server_name": "physical_vision", "tool_name": "look_at_table"})
    payload = _payload(out)
    assert payload["ok"] is False
    assert payload["error"]["code"] == "MCP_CONFIG_NOT_FOUND"
    assert "physical_vision" in payload["error"]["message"]
    assert "create the config" in payload["error"]["message"].lower()


def test_handle_mcp_v2_server_name_without_endpoint_is_actionable(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.tools.handle_mcp_v2_tool import run_tool

    cfg = repo_tmp_path / "mcp_servers.json"
    cfg.write_text(json.dumps({"mcp_servers": [{"name": "empty"}]}), encoding="utf-8")
    monkeypatch.setenv("UAGENT_MCP_CONFIG", str(cfg))

    out = run_tool({"server_name": "empty", "tool_name": "x"})
    payload = _payload(out)
    assert payload["ok"] is False
    assert payload["error"]["code"] == "MCP_SERVER_EMPTY"
    assert "did not resolve" in payload["error"]["message"]


def test_handle_mcp_v2_rejects_unknown_mcp_arguments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import uagent.tools.handle_mcp_v2_tool as m

    calls: list[dict] = []

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def list_tools(self):
            return {
                "tools": [
                    {
                        "name": "demo",
                        "inputSchema": {
                            "type": "object",
                            "properties": {"path": {"type": "string"}},
                        },
                    }
                ]
            }

        async def call_tool(self, name, arguments):
            calls.append({"name": name, "arguments": arguments})
            return "CALLED"

    monkeypatch.setattr(m, "MCPClient", lambda **_kwargs: FakeClient())
    monkeypatch.delenv("UAGENT_MCP_ARGUMENT_VALIDATION", raising=False)

    out = asyncio.run(m._call_mcp_http("http://example.com", "demo", {"extra": 1}))
    payload = _payload(out)
    assert payload["ok"] is False
    assert payload["error"]["code"] == "MCP_UNKNOWN_ARGUMENT"
    assert "extra" in payload["error"]["message"]
    assert calls == []


def test_handle_mcp_v2_tolerant_argument_validation_calls_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import uagent.tools.handle_mcp_v2_tool as m

    calls: list[dict] = []

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def list_tools(self):
            return {
                "tools": [
                    {
                        "name": "demo",
                        "inputSchema": {
                            "type": "object",
                            "properties": {"path": {"type": "string"}},
                        },
                    }
                ]
            }

        async def call_tool(self, name, arguments):
            calls.append({"name": name, "arguments": arguments})
            return "CALLED"

    monkeypatch.setattr(m, "MCPClient", lambda **_kwargs: FakeClient())
    monkeypatch.setenv("UAGENT_MCP_ARGUMENT_VALIDATION", "tolerant")

    out = asyncio.run(m._call_mcp_http("http://example.com", "demo", {"extra": 1}))
    assert out == "CALLED"
    assert calls == [{"name": "demo", "arguments": {"extra": 1}}]


def test_handle_mcp_v2_cancels_in_flight_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import uagent.tools.handle_mcp_v2_tool as m

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def list_tools(self):
            return {"tools": []}

        async def call_tool(self, _name, _arguments):
            await asyncio.sleep(10)
            return "TOO_LATE"

    monkeypatch.setattr(m, "MCPClient", lambda **_kwargs: FakeClient())
    monkeypatch.setattr(
        m,
        "get_callbacks",
        lambda: types.SimpleNamespace(is_cancelled=lambda: True),
    )

    out = asyncio.run(m._call_mcp_http("http://example.com", "demo", {}))
    payload = _payload(out)
    assert payload["ok"] is False
    assert payload["error"]["code"] == "MCP_CANCELLED"
    assert "cancelled" in payload["error"]["message"].lower()


def test_handle_mcp_v2_cancels_in_flight_stdio_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import uagent.tools.handle_mcp_v2_tool as m

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def list_tools(self):
            return {"tools": []}

        async def call_tool(self, _name, _arguments):
            await asyncio.sleep(10)
            return "TOO_LATE"

    monkeypatch.setattr(m, "MCPClient", lambda **_kwargs: FakeClient())
    monkeypatch.setattr(
        m,
        "get_callbacks",
        lambda: types.SimpleNamespace(is_cancelled=lambda: True),
    )

    out = asyncio.run(m._call_mcp_stdio("demo", [], {}, "demo", {}))
    payload = _payload(out)
    assert payload["ok"] is False
    assert payload["error"]["code"] == "MCP_CANCELLED"


def test_handle_mcp_v2_marks_completed_response_stale_after_cancel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import uagent.tools.handle_mcp_v2_tool as m

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def list_tools(self):
            return {"tools": []}

        async def call_tool(self, _name, _arguments):
            return "TOO_LATE"

    monkeypatch.setattr(m, "MCPClient", lambda **_kwargs: FakeClient())
    # Exercise _await_mcp_operation directly: with session reuse on, the
    # list_tools phase consumes the first is_cancelled() reading and the
    # outcome depends on worker-thread timing (CANCELLED vs STALE).
    monkeypatch.setenv("UAGENT_MCP_SESSION_REUSE", "0")
    states = iter((False, True))
    monkeypatch.setattr(
        m,
        "get_callbacks",
        lambda: types.SimpleNamespace(is_cancelled=lambda: next(states, True)),
    )

    out = asyncio.run(m._call_mcp_http("http://example.com", "demo", {}))
    payload = _payload(out)
    assert payload["ok"] is False
    assert payload["error"]["code"] == "MCP_STALE"


def test_handle_mcp_v2_rejects_response_from_old_generation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import uagent.tools.handle_mcp_v2_tool as m

    generation = [0]

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def list_tools(self):
            return {"tools": []}

        async def call_tool(self, _name, _arguments):
            generation[0] = 1
            return "OLD_GENERATION"

    monkeypatch.setattr(m, "MCPClient", lambda **_kwargs: FakeClient())
    monkeypatch.setenv("UAGENT_MCP_SESSION_REUSE", "0")
    monkeypatch.setattr(
        m,
        "get_callbacks",
        lambda: types.SimpleNamespace(
            is_cancelled=lambda: False,
            request_generation=lambda: generation[0],
        ),
    )

    out = asyncio.run(m._call_mcp_http("http://example.com", "demo", {}))
    payload = _payload(out)
    assert payload["ok"] is False
    assert payload["error"]["code"] == "MCP_STALE"


def test_handle_mcp_v2_uses_http_and_truncates(monkeypatch: pytest.MonkeyPatch) -> None:
    import uagent.tools.handle_mcp_v2_tool as m
    from uagent.tools.context import ToolCallbacks

    def fake_asyncio_run(coro):
        try:
            name = getattr(coro, "cr_code", None).co_name  # type: ignore[union-attr]
        except Exception:
            name = ""
        try:
            coro.close()
        except Exception:
            pass
        assert name == "_call_mcp_http"
        return "HTTP_RESULT"

    monkeypatch.setattr(m.asyncio, "run", fake_asyncio_run)

    cb = ToolCallbacks(
        truncate_output=lambda tool, text, limit: f"TRUNC({tool})[{text}]"
    )
    monkeypatch.setattr(m, "get_callbacks", lambda: cb)

    out = m.run_tool(
        {
            "url": "http://example.com",
            "tool_name": "some_tool",
            "tool_arguments": {"a": 1},
        }
    )
    payload = _payload(out)
    assert payload == {
        "ok": True,
        "result": {"text": "TRUNC(handle_mcp_v2)[HTTP_RESULT]"},
    }


def test_handle_mcp_v2_stdio_url_uses_stdio(monkeypatch: pytest.MonkeyPatch) -> None:
    import uagent.tools.handle_mcp_v2_tool as m
    from uagent.tools.context import ToolCallbacks

    def fake_asyncio_run(coro):
        try:
            name = getattr(coro, "cr_code", None).co_name  # type: ignore[union-attr]
        except Exception:
            name = ""
        try:
            coro.close()
        except Exception:
            pass
        assert name == "_call_mcp_stdio"
        return "STDIO_RESULT"

    monkeypatch.setattr(m.asyncio, "run", fake_asyncio_run)

    cb = ToolCallbacks(
        truncate_output=lambda tool, text, limit: f"TRUNC({tool})[{text}]"
    )
    monkeypatch.setattr(m, "get_callbacks", lambda: cb)

    out = m.run_tool({"url": "stdio://mycmd --flag", "tool_name": "some_tool"})
    payload = _payload(out)
    assert payload == {
        "ok": True,
        "result": {"text": "TRUNC(handle_mcp_v2)[STDIO_RESULT]"},
    }


def test_finalize_output_wraps_plain_text_and_preserves_json() -> None:
    import uagent.tools.handle_mcp_v2_tool as m

    plain = _payload(m._finalize_output("not json"))
    assert plain == {"ok": True, "result": {"text": "not json"}}

    structured = _payload(m._finalize_output('{"value": 1}'))
    assert structured == {"ok": True, "result": {"value": 1}}

    error = _payload(m._finalize_output('{"ok": false, "error": "bad"}'))
    assert error == {"ok": False, "error": "bad"}


def test_run_tool_validation_errors_are_json() -> None:
    from uagent.tools.handle_mcp_v2_tool import run_tool

    payload = _payload(run_tool({}))
    assert payload["ok"] is False
    assert payload["error"]["code"] == "TOOL_NAME_REQUIRED"


def test_format_result_saves_returned_file_payload(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import uagent.tools.handle_mcp_v2_tool as m

    monkeypatch.setenv("UAGENT_DOWNLOAD_DIR", str(repo_tmp_path))

    payload = {
        "filename": "hello.txt",
        "mime": "text/plain",
        "data_base64": base64.b64encode(b"hello").decode("ascii"),
    }

    out = m._format_result(payload)
    assert out.startswith("[Saved] ")
    saved_path = out[len("[Saved] ") :].strip()
    p = Path(saved_path)
    assert p.exists()
    assert p.read_bytes() == b"hello"


def test_format_result_returns_server_side_saved_path() -> None:
    import uagent.tools.handle_mcp_v2_tool as m

    out = m._format_result({"saved_path": "/tmp/already_saved.bin"})
    assert out == "[Saved] /tmp/already_saved.bin"
