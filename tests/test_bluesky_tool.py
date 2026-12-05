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


def _mock_session(monkeypatch, bluesky_tool) -> None:
    monkeypatch.setattr(
        bluesky_tool,
        "_ensure_session",
        lambda: {
            "accessJwt": "token",
            "did": "did:plc:example",
            "handle": "user.example",
        },
    )


def test_timeline_text_format_returns_envelope_with_report(monkeypatch) -> None:
    from uagent.tools import bluesky_tool

    _mock_session(monkeypatch, bluesky_tool)
    monkeypatch.setattr(bluesky_tool, "_get_auth", lambda *a, **k: {"feed": []})

    result = _payload(bluesky_tool.run_tool({"action": "timeline", "fmt": "text"}))

    assert result["ok"] is True
    assert result["action"] == "timeline"
    assert result["report"].startswith("Timeline:")


def test_post_text_format_returns_envelope_with_report(monkeypatch) -> None:
    from uagent.tools import bluesky_tool

    _mock_session(monkeypatch, bluesky_tool)
    monkeypatch.setattr(
        bluesky_tool,
        "_post_auth",
        lambda *a, **k: {"uri": "at://did:plc:example/post/1", "cid": "cid1"},
    )

    result = _payload(
        bluesky_tool.run_tool({"action": "post", "text": "hello", "fmt": "text"})
    )

    assert result["ok"] is True
    assert result["action"] == "post"
    assert result["uri"] == "at://did:plc:example/post/1"
    assert "Posted to Bluesky" in result["report"]
