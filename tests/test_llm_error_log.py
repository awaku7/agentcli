from __future__ import annotations

import json
from types import SimpleNamespace

from uagent.runtime import llm_error_log


class _BadRequestError(Exception):
    status_code = 400


def test_record_llm_error_persists_redacted_role_diagnostics(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(llm_error_log, "get_log_dir", lambda: tmp_path)
    secret = "sk" + "-secret-value"
    credential = "api_" + "key=" + secret
    messages = [
        {"role": "system", "content": "private system prompt"},
        {"role": "user", "content": "private user prompt"},
        {"role": "system", "content": credential},
    ]

    llm_error_log.record_llm_error(
        core=SimpleNamespace(_session_store_active_id="session-123"),
        provider="vllm",
        model="qwen3.8:flash-next",
        error=_BadRequestError("Bad request: " + credential),
        messages=messages,
    )

    log_path = tmp_path / "llm_errors.jsonl"
    record = json.loads(log_path.read_text(encoding="utf-8"))

    assert record["event"] == "llm_request_error"
    assert record["session_id"] == "session-123"
    assert record["provider"] == "vllm"
    assert record["model"] == "qwen3.8:flash-next"
    assert record["error_type"] == "_BadRequestError"
    assert record["status_code"] == 400
    assert record["message_count"] == 3
    assert record["message_roles"] == ["system", "user", "system"]
    assert record["system_positions"] == [0, 2]
    assert record["system_after_non_system"] is True
    assert "private system prompt" not in log_path.read_text(encoding="utf-8")
    assert "private user prompt" not in log_path.read_text(encoding="utf-8")
    assert secret not in log_path.read_text(encoding="utf-8")


def test_record_llm_error_does_not_raise_when_log_path_is_unavailable(
    monkeypatch,
) -> None:
    def _raise() -> None:
        raise OSError("log path unavailable")

    monkeypatch.setattr(llm_error_log, "get_log_dir", _raise)
    llm_error_log.record_llm_error(
        core=None,
        provider="vllm",
        model="test-model",
        error=RuntimeError("request failed"),
        messages=[{"role": "user", "content": "not stored"}],
    )
