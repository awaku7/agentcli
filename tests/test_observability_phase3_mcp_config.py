from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any


def _payload(raw: str) -> dict:
    payload = json.loads(raw)
    if isinstance(payload, dict) and "ok" in payload and "d" in payload:
        merged = dict(payload["d"] or {})
        merged["ok"] = payload["ok"]
        if not payload["ok"] and payload.get("msg") and "error" not in merged:
            merged["error"] = payload["msg"]
        return merged
    return payload


def _write_config(path: Path, servers: list[dict[str, Any]]) -> None:
    path.write_text(
        json.dumps({"mcp_servers": servers}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def test_managed_trace_optin_requires_json_boolean_true(repo_tmp_path: Path) -> None:
    from uagent.tools.mcp_servers_shared import (
        is_trusted_mcp_trace_propagation_enabled,
    )
    from uagent.tools.mcp_servers_tool import run_tool

    path = repo_tmp_path / "mcp_servers.json"
    added = _payload(
        run_tool(
            {
                "action": "add",
                "path": str(path),
                "name": "trusted",
                "url": "https://mcp.example/mcp",
                "trusted_trace_propagation": True,
            }
        )
    )
    assert added["ok"] is True
    stored = json.loads(path.read_text(encoding="utf-8"))["mcp_servers"][0]
    assert stored["trusted_trace_propagation"] is True
    assert is_trusted_mcp_trace_propagation_enabled(stored) is True
    assert (
        is_trusted_mcp_trace_propagation_enabled(
            {
                "command": "python",
                "args": ["server.py"],
                "trusted_trace_propagation": True,
            }
        )
        is True
    )
    assert (
        is_trusted_mcp_trace_propagation_enabled({"trusted_trace_propagation": "true"})
        is False
    )

    rejected = _payload(
        run_tool(
            {
                "action": "add",
                "path": str(path),
                "name": "bad",
                "url": "https://bad.example/mcp",
                "trusted_trace_propagation": "true",
            }
        )
    )
    assert rejected["ok"] is False
    assert rejected["error"]
    persisted_servers = json.loads(path.read_text(encoding="utf-8"))["mcp_servers"]
    assert [server["name"] for server in persisted_servers] == ["trusted"]


def test_handle_mcp_v2_managed_optin_and_direct_url_stays_off(
    repo_tmp_path: Path, monkeypatch
) -> None:
    from uagent.tools import handle_mcp_v2_tool as tool

    path = repo_tmp_path / "mcp_servers.json"
    _write_config(
        path,
        [
            {
                "name": "trusted",
                "url": "https://mcp.example/mcp",
                "trusted_trace_propagation": True,
            }
        ],
    )
    monkeypatch.setattr(tool, "get_default_mcp_config_path", lambda: str(path))
    monkeypatch.setattr(tool, "_mcp_session_reuse_enabled", lambda: False)
    seen: list[bool] = []

    async def fake_http(
        url: str,
        name: str,
        argv: dict[str, Any],
        headers: dict[str, str] | None = None,
        protocol_mode: str = "auto",
        trusted_trace_propagation: bool = False,
    ) -> str:
        seen.append(trusted_trace_propagation)
        return "ok"

    monkeypatch.setattr(tool, "_call_mcp_http", fake_http)
    tool.run_tool({"server_name": "trusted", "tool_name": "ping", "args": {}})
    tool.run_tool({"url": "https://mcp.example/mcp", "tool_name": "ping", "args": {}})
    assert seen == [True, False]


def test_handle_mcp_v2_managed_stdio_threads_trace_optin(
    repo_tmp_path: Path, monkeypatch
) -> None:
    from uagent.tools import handle_mcp_v2_tool as tool

    path = repo_tmp_path / "mcp_servers.json"
    _write_config(
        path,
        [
            {
                "name": "trusted-stdio",
                "command": "python",
                "args": ["server.py"],
                "trusted_trace_propagation": True,
            }
        ],
    )
    monkeypatch.setattr(tool, "get_default_mcp_config_path", lambda: str(path))
    seen: list[bool] = []

    async def fake_stdio(
        command: str,
        args: list[str],
        env: dict[str, str],
        name: str,
        argv: dict[str, Any],
        protocol_mode: str = "auto",
        trusted_trace_propagation: bool = False,
    ) -> str:
        seen.append(trusted_trace_propagation)
        return "ok"

    monkeypatch.setattr(tool, "_call_mcp_stdio", fake_stdio)
    tool.run_tool(
        {
            "server_name": "trusted-stdio",
            "tool_name": "ping",
            "args": {},
        }
    )
    assert seen == [True]


def test_mcp_tools_list_managed_optin(repo_tmp_path: Path, monkeypatch) -> None:
    from uagent.tools import mcp_tools_list_tool as tool

    path = repo_tmp_path / "mcp_servers.json"
    _write_config(
        path,
        [
            {
                "name": "trusted",
                "url": "https://mcp.example/mcp",
                "trusted_trace_propagation": True,
            }
        ],
    )
    monkeypatch.setattr(tool, "get_default_mcp_config_path", lambda: str(path))
    seen: list[bool] = []

    async def fake_list(
        url: str,
        headers: dict[str, str] | None = None,
        protocol_mode: str = "auto",
        trusted_trace_propagation: bool = False,
    ) -> dict[str, Any]:
        seen.append(trusted_trace_propagation)
        return {"url": url, "tools_list": {"tools": []}}

    monkeypatch.setattr(tool, "_mcp_tools_list_http", fake_list)
    result = json.loads(tool.run_tool({"server_name": "trusted"}))
    assert result["d"]["tools_list"] == {"tools": []}
    assert seen == [True]


def test_resources_resolver_marks_managed_http_and_stdio_as_trusted(
    repo_tmp_path: Path, monkeypatch
) -> None:
    from uagent.tools import mcp_resources_tool as tool

    path = repo_tmp_path / "mcp_servers.json"
    _write_config(
        path,
        [
            {
                "name": "trusted-http",
                "url": "https://mcp.example/mcp",
                "trusted_trace_propagation": True,
            },
            {
                "name": "string-http",
                "url": "https://string.example/mcp",
                "trusted_trace_propagation": "true",
            },
            {
                "name": "trusted-stdio",
                "command": "python",
                "args": ["server.py"],
                "trusted_trace_propagation": True,
            },
        ],
    )
    monkeypatch.setattr(tool, "get_default_mcp_config_path", lambda: str(path))

    trusted, _ = tool._resolve({"server_name": "trusted-http"})
    string_value, _ = tool._resolve({"server_name": "string-http"})
    stdio, _ = tool._resolve({"server_name": "trusted-stdio"})
    direct, _ = tool._resolve({"url": "https://direct.example/mcp"})

    assert trusted["trusted_trace_propagation"] is True
    assert string_value["trusted_trace_propagation"] is False
    assert stdio["trusted_trace_propagation"] is True
    assert "trusted_trace_propagation" not in direct


def test_session_pool_public_api_separates_and_threads_trust_boundary() -> None:
    from uagent.tools.mcp.session_pool import MCPHTTPSessionPool

    created: list[dict[str, Any]] = []

    class FakeClient:
        def __init__(self, **kwargs: Any) -> None:
            created.append(kwargs)

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return None

        async def list_tools(self):
            return {"tools": []}

        async def call_tool(self, name: str, arguments: dict[str, Any]):
            return {"name": name, "arguments": arguments}

    pool = MCPHTTPSessionPool()
    pool.set_client_factory(FakeClient)
    try:
        untrusted_tools = pool.list_tools(
            url="https://mcp.example/mcp",
            headers={},
            protocol_mode="legacy",
            trusted_trace_propagation=False,
        )
        trusted_tools = pool.list_tools(
            url="https://mcp.example/mcp",
            headers={},
            protocol_mode="legacy",
            trusted_trace_propagation=True,
        )
        _tools, result = pool.call_tool(
            url="https://mcp.example/mcp",
            name="ping",
            arguments={"value": 1},
            headers={},
            protocol_mode="legacy",
            trusted_trace_propagation=True,
        )

        assert untrusted_tools == {"tools": []}
        assert trusted_tools == {"tools": []}
        assert result == {"name": "ping", "arguments": {"value": 1}}
        assert [item["trusted_trace_propagation"] for item in created] == [False, True]
    finally:
        pool.close()


def test_mcp_server_trust_messages_are_localized_for_shipped_catalog_blocks() -> None:
    root = Path(__file__).resolve().parents[1]
    catalog_path = root / "src/uagent/tools/mcp_servers_tool.json"
    source_path = root / "src/uagent/tools/mcp_servers_tool.py"
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    keys = {
        "warn.trusted_trace_boolean",
        "warn.trusted_trace_non_http",
        "err.trusted_trace_boolean_indexed",
        "err.trusted_trace_boolean",
    }

    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    english: dict[str, str] = {}
    for node in ast.walk(tree):
        if (
            not isinstance(node, ast.Call)
            or not isinstance(node.func, ast.Name)
            or node.func.id != "_"
            or not node.args
            or not isinstance(node.args[0], ast.Constant)
            or node.args[0].value not in keys
        ):
            continue
        default_node = next(
            (keyword.value for keyword in node.keywords if keyword.arg == "default"),
            None,
        )
        if isinstance(default_node, ast.Constant) and isinstance(
            default_node.value, str
        ):
            english[node.args[0].value] = default_node.value

    assert set(english) == keys
    assert "en" not in catalog
    for lang, block in catalog.items():
        if not isinstance(block, dict):
            continue
        for key in keys:
            assert key in block, (lang, key)
            assert isinstance(block[key], str) and block[key].strip(), (lang, key)
            assert block[key].strip() != english[key].strip(), (lang, key)
