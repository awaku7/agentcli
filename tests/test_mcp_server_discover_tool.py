from __future__ import annotations

import json


def test_mcp_server_discover_uses_stateless_by_default(monkeypatch) -> None:
    import uagent.tools.mcp_server_discover_tool as tool

    captured: dict[str, object] = {}

    async def fake_request(connection):
        captured.update(connection)
        return {"result": {"supportedVersions": ["2026-07-28"]}}

    monkeypatch.setattr(tool, "_request", fake_request)
    output = tool.run_tool({"url": "https://example.test/mcp"})

    assert json.loads(output)["d"]["result"]["supportedVersions"] == ["2026-07-28"]
    assert captured["protocol_mode"] == "stateless"


class _FakeSdkResult:
    """Stand-in for an MCP SDK result model (stateful connections)."""

    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def model_dump(self, mode: str = "python") -> dict:
        return self._payload

    def __str__(self) -> str:  # what json.dumps(default=str) used to emit
        return "result=DiscoverResult(...)"


def test_mcp_server_discover_sdk_result_is_a_success(monkeypatch) -> None:
    import uagent.tools.mcp_server_discover_tool as tool

    async def fake_request(connection):
        return _FakeSdkResult({"result": {"supportedVersions": ["2026-07-28"]}})

    monkeypatch.setattr(tool, "_request", fake_request)
    output = tool.run_tool({"url": "https://example.test/mcp"})

    payload = json.loads(output)
    assert payload["ok"] is True
    assert payload["d"]["result"]["supportedVersions"] == ["2026-07-28"]


def test_mcp_server_discover_requires_endpoint() -> None:
    from uagent.tools.mcp_server_discover_tool import run_tool

    assert "MCP" in run_tool({})
