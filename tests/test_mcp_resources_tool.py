from __future__ import annotations

import json


def test_mcp_resources_validates_action_and_uri() -> None:
    from uagent.tools.mcp_resources_tool import run_tool

    assert "action" in run_tool({"action": "invalid"})
    assert "uri" in run_tool({"action": "read"})


def test_mcp_resources_reads_with_shared_client(monkeypatch) -> None:
    import uagent.tools.mcp_resources_tool as tool

    captured: dict[str, object] = {}

    async def fake_request(connection, action, uri):
        captured.update(connection=connection, action=action, uri=uri)
        return {"contents": [{"uri": uri, "text": "hello"}]}

    monkeypatch.setattr(tool, "_request", fake_request)
    output = tool.run_tool(
        {
            "url": "https://example.test/mcp",
            "action": "read",
            "uri": "file:///README.md",
            "protocol_mode": "stateless",
        }
    )

    assert json.loads(output)["d"]["contents"][0]["text"] == "hello"
    assert captured["action"] == "read"
    assert captured["uri"] == "file:///README.md"
    assert captured["connection"]["protocol_mode"] == "stateless"


class _FakeSdkResult:
    """Stand-in for an MCP SDK result model (stateful connections)."""

    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def model_dump(self, mode: str = "python") -> dict:
        return self._payload

    def __str__(self) -> str:  # what json.dumps(default=str) used to emit
        return "resources=[Resource(...)]"


def test_mcp_resources_stateful_sdk_result_is_a_success(monkeypatch) -> None:
    import uagent.tools.mcp_resources_tool as tool

    async def fake_request(connection, action, uri):
        return _FakeSdkResult({"resources": [{"uri": "file:///a", "name": "a"}]})

    monkeypatch.setattr(tool, "_request", fake_request)
    output = tool.run_tool({"url": "https://example.test/mcp", "action": "list"})

    payload = json.loads(output)
    assert payload["ok"] is True
    assert payload["d"]["resources"] == [{"uri": "file:///a", "name": "a"}]
