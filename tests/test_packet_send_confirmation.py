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


def test_real_send_requires_human_confirmation() -> None:
    from uagent.tools import packet_send_tool

    result = _payload(
        packet_send_tool.run_tool(
            {
                "action": "udp_send",
                "target": "192.168.1.10",
                "port": 9999,
                "payload": "test",
                "dry_run": False,
                "send_confirmed": True,
            }
        )
    )

    assert result["ok"] is False
    assert result["error"]["code"] == "SEND_CONFIRMATION_REQUIRED"
