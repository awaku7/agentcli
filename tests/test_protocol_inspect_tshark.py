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


def test_protocol_inspect_uses_tshark_when_requested(tmp_path, monkeypatch) -> None:
    from uagent.tools import protocol_inspect_tool

    source = tmp_path / "capture.pcap"
    source.write_bytes(b"pcap")
    monkeypatch.setattr(protocol_inspect_tool, "_find_tshark", lambda: "tshark.exe")
    monkeypatch.setattr(
        protocol_inspect_tool,
        "_run_tshark",
        lambda *_args, **_kwargs: [
            {"ip.src": "192.168.1.10", "ip.dst": "192.168.1.20"}
        ],
    )

    result = _payload(
        protocol_inspect_tool.run_tool(
            {
                "pcap_path": str(source),
                "backend": "tshark",
                "display_filter": "ip",
                "fields": ["ip.src", "ip.dst"],
            }
        )
    )

    assert result["ok"] is True
    assert result["backend"] == "tshark"
    assert result["packets"][0]["ip.src"] == "192.168.1.10"


def test_protocol_inspect_falls_back_when_tshark_missing(tmp_path, monkeypatch) -> None:
    from uagent.tools import protocol_inspect_tool

    source = tmp_path / "capture.pcap"
    source.write_bytes(b"pcap")
    monkeypatch.setattr(protocol_inspect_tool, "_find_tshark", lambda: None)
    monkeypatch.setattr(protocol_inspect_tool, "_iter_packets", lambda _path: iter([]))

    result = _payload(
        protocol_inspect_tool.run_tool(
            {
                "pcap_path": str(source),
                "backend": "auto",
                "display_filter": "ip",
                "fields": ["src_ip"],
            }
        )
    )

    assert result["ok"] is True
    assert result["backend"] == "scapy"
    assert result["degraded"] is True
