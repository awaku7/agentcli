from __future__ import annotations

import json


def _payload(raw: str) -> dict:
    payload = json.loads(raw)
    if isinstance(payload, dict) and "ok" in payload and "d" in payload:
        merged = dict(payload["d"] or {})
        merged["ok"] = payload["ok"]
        if not payload["ok"] and payload.get("msg") and "error" not in merged:
            merged["error"] = payload["msg"]
        return merged
    return payload


def test_tcp_connect_probe_returns_result(monkeypatch) -> None:
    from uagent.tools import packet_probe_tool

    monkeypatch.setattr(
        packet_probe_tool,
        "_probe_tcp",
        lambda target, port, timeout: {"state": "open", "latency_ms": 2.0},
    )

    result = _payload(
        packet_probe_tool.run_tool(
            {
                "action": "tcp_connect",
                "target": "192.168.1.10",
                "port": 443,
                "timeout": 2,
            }
        )
    )

    assert result["ok"] is True
    assert result["backend"] == "socket"
    assert result["state"] == "open"
    assert result["port"] == 443


def test_tcp_connect_rejects_invalid_port() -> None:
    from uagent.tools import packet_probe_tool

    result = _payload(
        packet_probe_tool.run_tool(
            {"action": "tcp_connect", "target": "192.168.1.10", "port": 70000}
        )
    )

    assert result["ok"] is False
    assert result["error"]["code"] == "INVALID_PORT"


def test_tcp_connect_unreachable_probe_is_a_failure(monkeypatch) -> None:
    from uagent.tools import packet_probe_tool

    monkeypatch.setattr(
        packet_probe_tool,
        "_probe_tcp",
        lambda target, port, timeout: {
            "state": "unreachable",
            "error": "[Errno -2] Name or service not known",
        },
    )

    result = _payload(
        packet_probe_tool.run_tool(
            {
                "action": "tcp_connect",
                "target": "no-such-host.invalid",
                "port": 443,
                "timeout": 2,
            }
        )
    )

    assert result["ok"] is False
    assert result["state"] == "unreachable"
    assert result["error"]["code"] == "PROBE_UNREACHABLE"
    assert "Name or service not known" in result["error"]["message"]


def test_raw_probe_requires_explicit_elevation() -> None:
    from uagent.tools import packet_probe_tool

    result = _payload(
        packet_probe_tool.run_tool(
            {"action": "tcp_syn", "target": "192.168.1.10", "port": 443}
        )
    )

    assert result["ok"] is False
    assert result["error"]["code"] == "PRIVILEGE_REQUIRED"
