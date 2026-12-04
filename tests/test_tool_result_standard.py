"""Tests for the standard tool-result envelope.

The envelope (see tools/response_util.py) is the contract that lets the
result classifier read the outcome from fields instead of guessing from
text: {"ok": bool, "status": one of success/failed/timeout/cancelled,
"message": str, "data": ...}. Tools whose every return follows it carry
"std": 1 in their TOOL_SPEC.
"""

from __future__ import annotations

import json
import subprocess
import urllib.error

import pytest

from uagent.llm_flow_helpers import _tool_result_status
from uagent.tools import fetch_url_tool, usb_camera_tool
from uagent.tools.response_util import make_response


def test_make_response_without_status_keeps_legacy_shape() -> None:
    assert json.loads(make_response(True, "done")) == {"ok": True, "message": "done"}
    assert json.loads(make_response(False, "nope", {"x": 1})) == {
        "ok": False,
        "message": "nope",
        "data": {"x": 1},
    }


def test_make_response_includes_status_when_given() -> None:
    payload = json.loads(make_response(False, "too slow", status="timeout"))
    assert payload == {"ok": False, "message": "too slow", "status": "timeout"}


def test_make_response_rejects_unknown_status() -> None:
    with pytest.raises(ValueError):
        make_response(False, "boom", status="exploded")


def test_classifier_prefers_standard_status_over_ok_and_error() -> None:
    # The standard envelope: "status" decides, even when ok/error disagree
    # or an error object is present (the ECHONET monitor timeout shape).
    assert (
        _tool_result_status(
            {"ok": False, "status": "timeout", "error": {"code": "timeout"}}
        )
        == "timeout"
    )
    assert _tool_result_status({"ok": False, "status": "cancelled"}) == "cancelled"
    assert _tool_result_status({"ok": False, "status": "failed"}) == "failed"
    assert _tool_result_status({"ok": True, "status": "success"}) == "success"
    # Legacy shapes keep their previous classification.
    assert _tool_result_status({"ok": False, "error": "nope"}) == "failed"
    assert _tool_result_status({"timed_out": True, "cancelled": True}) == "timeout"


def test_usb_camera_spec_carries_std_mark() -> None:
    assert usb_camera_tool.TOOL_SPEC.get("std") == 1


def test_usb_camera_capture_timeout_has_timeout_status(monkeypatch, tmp_path) -> None:
    def fake_run(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="ffmpeg", timeout=15)

    monkeypatch.setattr(usb_camera_tool.subprocess, "run", fake_run)
    result = usb_camera_tool._capture(None, 0, None, None, None, str(tmp_path))
    assert result["ok"] is False
    assert result["status"] == "timeout"
    assert _tool_result_status(result) == "timeout"


def test_usb_camera_list_timeout_is_reported_as_timeout(monkeypatch) -> None:
    def fake_run(cmd, *args, **kwargs):
        if "-version" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=10)

    monkeypatch.setattr(usb_camera_tool, "SYSTEM", "Windows")
    monkeypatch.setattr(usb_camera_tool.subprocess, "run", fake_run)
    payload = json.loads(usb_camera_tool.run_tool({"action": "list"}))
    assert payload["ok"] is False
    assert payload["status"] == "timeout"
    assert _tool_result_status(payload) == "timeout"


def test_fetch_url_timeout_has_timeout_status(monkeypatch) -> None:
    def fake_urlopen(req, *args, **kwargs):
        raise urllib.error.URLError(TimeoutError("timed out"))

    monkeypatch.setattr(fetch_url_tool, "urlopen", fake_urlopen)
    payload = json.loads(fetch_url_tool.run_tool({"url": "http://192.0.2.1/"}))
    assert payload["ok"] is False
    assert payload["status"] == "timeout"
    assert _tool_result_status(payload) == "timeout"


def test_fetch_url_plain_url_error_has_no_status(monkeypatch) -> None:
    def fake_urlopen(req, *args, **kwargs):
        raise urllib.error.URLError("Name or service not known")

    monkeypatch.setattr(fetch_url_tool, "urlopen", fake_urlopen)
    payload = json.loads(
        fetch_url_tool.run_tool({"url": "http://nonexistent.invalid/"})
    )
    assert payload["ok"] is False
    assert "status" not in payload
    assert _tool_result_status(payload) == "failed"
