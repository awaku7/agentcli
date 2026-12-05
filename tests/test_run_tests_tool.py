from __future__ import annotations

import json

from uagent.tools import run_tests_tool


def _stub_exec(monkeypatch, code: int) -> None:
    monkeypatch.setattr(
        run_tests_tool,
        "_cmd_exec_json",
        lambda command, cwd, timeout_sec: ("1 passed", "", code, None),
    )


def test_run_tests_text_report_returns_envelope(monkeypatch) -> None:
    _stub_exec(monkeypatch, 0)

    result = run_tests_tool.run_tool(
        {"framework": "pytest", "target": "tests/test_x.py", "report": "text"}
    )

    payload = json.loads(result)
    assert payload["ok"] is True
    assert "report" in payload["d"]
    assert "framework=pytest" in payload["d"]["report"]
    assert "1 passed" in payload["d"]["report"]
    assert payload["d"]["returncode"] == 0


def test_run_tests_text_report_keeps_failure_status(monkeypatch) -> None:
    _stub_exec(monkeypatch, 1)

    result = run_tests_tool.run_tool({"framework": "pytest", "report": "text"})

    payload = json.loads(result)
    assert payload["ok"] is False
    assert payload["d"]["returncode"] == 1
    assert "returncode=1" in payload["d"]["report"]
