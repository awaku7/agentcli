from __future__ import annotations

from types import SimpleNamespace

import pytest

from uagent.runtime import llm_error_log
from uagent.runtime.session_store import SessionStore, SessionStoreError


class _BadRequestError(Exception):
    status_code = 400


def _core_with_store(tmp_path):
    store = SessionStore(tmp_path / "sessions.sqlite3")
    session = store.create_session(project="demo", entry_point="test")
    core = SimpleNamespace(
        session_store=store,
        _session_store_active_id=session.session_id,
    )
    return store, session.session_id, core


def test_record_llm_error_persists_redacted_role_diagnostics(tmp_path) -> None:
    store, session_id, core = _core_with_store(tmp_path)
    secret = "sk" + "-secret-value"
    credential = "api_" + "key=" + secret
    messages = [
        {"role": "system", "content": "private system prompt"},
        {"role": "user", "content": "private user prompt"},
        {"role": "system", "content": credential},
    ]

    llm_error_log.record_llm_error(
        core=core,
        provider="vllm",
        model="qwen3.8:flash-next",
        error=_BadRequestError("Bad request: " + credential),
        messages=messages,
    )

    events = store.list_llm_error_events(session_id)
    assert len(events) == 1
    event = events[0]
    assert event["provider"] == "vllm"
    assert event["model"] == "qwen3.8:flash-next"
    assert event["error_type"] == "_BadRequestError"
    assert event["status_code"] == "400"
    assert event["message_count"] == 3
    assert event["message_roles"] == ["system", "user", "system"]
    assert event["system_positions"] == [0, 2]
    assert event["system_after_non_system"] is True
    stored_text = repr(event)
    assert "private system prompt" not in stored_text
    assert "private user prompt" not in stored_text
    assert secret not in stored_text
    # Error events live outside the message stream.
    assert store.list_messages(session_id) == []
    store.close()


def test_record_llm_error_masks_long_quoted_secret_before_truncating(
    tmp_path,
) -> None:
    store, session_id, core = _core_with_store(tmp_path)
    # A quoted secret longer than the exception summary limit: cutting
    # the text first would remove the closing quote, the masker would
    # cover only the first word, and the remaining words would persist.
    value = " ".join(["secretword"] * 80)
    error = _BadRequestError('auth failed: password="' + value + '" end')

    llm_error_log.record_llm_error(
        core=core,
        provider="openai",
        model="gpt-test",
        error=error,
        messages=[{"role": "user", "content": "not stored"}],
    )

    events = store.list_llm_error_events(session_id)
    assert len(events) == 1
    assert "secretword" not in events[0]["error"]
    store.close()


def test_record_llm_error_masks_authorization_header_before_flattening(
    tmp_path,
) -> None:
    store, session_id, core = _core_with_store(tmp_path)
    # The masker recognizes the header credential only at a line
    # boundary: flattening the newlines before masking would persist
    # the token in plaintext.
    token = "abc123" + "def456tokenXYZ"
    error = _BadRequestError(
        "Authentication failed\nAuthorization: Bearer "
        + token
        + "\nUpstream rejected request"
    )

    llm_error_log.record_llm_error(
        core=core,
        provider="openai",
        model="gpt-test",
        error=error,
        messages=[{"role": "user", "content": "not stored"}],
    )

    events = store.list_llm_error_events(session_id)
    assert len(events) == 1
    assert token not in events[0]["error"]
    assert "\n" not in events[0]["error"]
    store.close()


def test_record_llm_error_without_a_store_is_a_noop() -> None:
    llm_error_log.record_llm_error(
        core=None,
        provider="vllm",
        model="test-model",
        error=RuntimeError("request failed"),
        messages=[{"role": "user", "content": "not stored"}],
    )
    llm_error_log.record_llm_error(
        core=SimpleNamespace(session_id="orphan"),
        provider="vllm",
        model="test-model",
        error=RuntimeError("request failed"),
        messages=[],
    )


def test_record_llm_error_skips_when_session_writes_are_disabled(
    tmp_path,
) -> None:
    store, session_id, core = _core_with_store(tmp_path)
    core._session_store_write_disabled = True

    llm_error_log.record_llm_error(
        core=core,
        provider="vllm",
        model="test-model",
        error=RuntimeError("request failed"),
        messages=[],
    )

    assert store.list_llm_error_events(session_id) == []
    store.close()


def test_deepseek_round_records_terminal_failure(tmp_path) -> None:
    from uagent.providers.llm_deepseek import deepseek_chat_with_tools

    store, session_id, core = _core_with_store(tmp_path)

    def _create(**_kwargs):
        raise RuntimeError("provider exploded")

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=_create))
    )

    ok, _client, _text, _reasoning, _calls = deepseek_chat_with_tools(
        client,
        "deepseek-chat",
        [{"role": "user", "content": "hello"}],
        core=core,
        make_client_fn=lambda c: (None, client),
        call_maybe_thread_fn=lambda fn: fn(),
        send_tools_this_round=False,
        max_retries_429=0,
        retry_base=0.01,
        retry_cap=0.01,
        stream=False,
    )

    assert ok is False
    events = store.list_llm_error_events(session_id)
    assert len(events) == 1
    event = events[0]
    assert event["provider"] == "deepseek"
    assert event["model"] == "deepseek-chat"
    assert event["error_type"] == "RuntimeError"
    assert "provider exploded" in event["error"]
    store.close()


def test_llm_error_events_are_deleted_with_the_session(tmp_path) -> None:
    store, session_id, core = _core_with_store(tmp_path)
    llm_error_log.record_llm_error(
        core=core,
        provider="vllm",
        model="test-model",
        error=RuntimeError("request failed"),
        messages=[],
    )
    assert len(store.list_llm_error_events(session_id)) == 1

    store.delete_session(session_id)

    with pytest.raises(SessionStoreError):
        store.list_llm_error_events(session_id)
    store.close()
