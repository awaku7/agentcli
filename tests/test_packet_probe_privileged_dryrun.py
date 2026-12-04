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


def test_raw_probe_dry_run_returns_plan_without_privilege() -> None:
    from uagent.tools import packet_probe_tool

    result = _payload(
        packet_probe_tool.run_tool(
            {
                "action": "tcp_syn",
                "target": "192.168.1.10",
                "port": 443,
                "dry_run": True,
            }
        )
    )

    assert result["ok"] is True
    assert result["dry_run"] is True
    assert result["requires_privilege"] is True
    assert result["action"] == "tcp_syn"
