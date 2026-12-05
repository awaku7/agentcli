from __future__ import annotations

import json
from pathlib import Path


def _payload(raw: str) -> dict:
    payload = json.loads(raw)
    if isinstance(payload, dict) and "ok" in payload and "d" in payload:
        merged = dict(payload["d"] or {})
        merged["ok"] = payload["ok"]
        if not payload["ok"] and payload.get("msg") and "error" not in merged:
            merged["error"] = payload["msg"]
        return merged
    return payload


def test_detect_finds_connection_burst(tmp_path: Path, monkeypatch) -> None:
    from uagent.tools import pcap_analyze_tool

    packets = [
        {
            "src_ip": "192.168.1.10",
            "dst_ip": "192.168.1.20",
            "protocol": "tcp",
            "dst_port": 443,
            "length": 60,
            "timestamp": float(index),
        }
        for index in range(4)
    ]
    monkeypatch.setattr(pcap_analyze_tool, "_iter_packets", lambda _path: iter(packets))

    source = tmp_path / "capture.pcap"
    source.write_bytes(b"pcap")

    result = _payload(
        pcap_analyze_tool.run_tool(
            {
                "pcap_path": str(source),
                "operation": "detect",
                "rules": ["connection_burst"],
                "thresholds": {
                    "connection_burst_events": 3,
                    "connection_burst_window_seconds": 10,
                },
            }
        )
    )

    assert result["ok"] is True
    assert len(result["findings"]) == 1
    assert result["findings"][0]["category"] == "connection_burst"
    assert result["findings"][0]["event_count"] == 4


def test_connection_burst_does_not_cross_time_window(
    tmp_path: Path, monkeypatch
) -> None:
    from uagent.tools import pcap_analyze_tool

    packets = [
        {
            "src_ip": "192.168.1.10",
            "dst_ip": "192.168.1.20",
            "protocol": "udp",
            "dst_port": 53,
            "length": 60,
            "timestamp": timestamp,
        }
        for timestamp in (0.0, 1.0, 20.0)
    ]
    monkeypatch.setattr(pcap_analyze_tool, "_iter_packets", lambda _path: iter(packets))

    source = tmp_path / "capture.pcap"
    source.write_bytes(b"pcap")

    result = _payload(
        pcap_analyze_tool.run_tool(
            {
                "pcap_path": str(source),
                "operation": "detect",
                "rules": ["connection_burst"],
                "thresholds": {
                    "connection_burst_events": 3,
                    "connection_burst_window_seconds": 5,
                },
            }
        )
    )

    assert result["ok"] is True
    assert result["findings"] == []
