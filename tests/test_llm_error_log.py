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


def test_record_tool_error_persists_redacted_event(tmp_path) -> None:
    from uagent.tools.context import ToolCallbacks, get_callbacks, init_callbacks

    store, session_id, _core = _core_with_store(tmp_path)
    secret = "sk" + "-tool-secret"
    previous = get_callbacks()
    init_callbacks(ToolCallbacks(session_store=store, session_id=session_id))
    try:
        llm_error_log.record_tool_error(
            provider="grok",
            model="grok-tts",
            error=_BadRequestError("TTS failed: api_" + "key=" + secret),
        )
    finally:
        init_callbacks(previous)

    events = store.list_llm_error_events(session_id)
    assert len(events) == 1
    event = events[0]
    assert event["provider"] == "grok"
    assert event["model"] == "grok-tts"
    assert event["error_type"] == "_BadRequestError"
    assert event["status_code"] == "400"
    # Tool calls carry no conversation diagnostics.
    assert event["message_count"] == 0
    assert event["message_roles"] == []
    assert event["system_positions"] == []
    assert event["system_after_non_system"] is False
    assert secret not in repr(event)
    assert store.list_messages(session_id) == []
    store.close()


def test_record_tool_error_uses_private_web_turn_session(tmp_path) -> None:
    from uagent.runtime.identity_context import (
        IdentityContext,
        TurnContext,
        bind_turn_context,
    )
    from uagent.tools.context import ToolCallbacks, get_callbacks, init_callbacks

    store, startup_id, _core = _core_with_store(tmp_path)
    private = store.create_session(project="private", entry_point="web")
    previous = get_callbacks()
    # Callbacks still carry the startup session, as in a private Web
    # room turn before the worker binding is applied.
    init_callbacks(ToolCallbacks(session_store=store, session_id=startup_id))
    turn = TurnContext(
        principal_id="local",
        room_id="private-room",
        project_id="demo",
        session_id=private.session_id,
        entry_point="web",
        authenticated=True,
        authn_kind="local",
        private_session=True,
    )
    identity = IdentityContext(
        principal_id="local", authenticated=True, authn_kind="local"
    )
    try:
        with bind_turn_context(turn, identity_context=identity):
            llm_error_log.record_tool_error(
                provider="grok",
                model="grok-tts",
                error=RuntimeError("tts exploded"),
            )
    finally:
        init_callbacks(previous)

    assert store.list_llm_error_events(startup_id) == []
    events = store.list_llm_error_events(private.session_id)
    assert len(events) == 1
    assert events[0]["error_type"] == "RuntimeError"
    store.close()


def test_record_tool_error_without_a_store_or_session_is_a_noop(
    tmp_path,
) -> None:
    from uagent.tools.context import ToolCallbacks, get_callbacks, init_callbacks

    store, session_id, _core = _core_with_store(tmp_path)
    previous = get_callbacks()
    try:
        init_callbacks(ToolCallbacks())
        llm_error_log.record_tool_error(
            provider="grok",
            model="grok-tts",
            error=RuntimeError("request failed"),
        )
        init_callbacks(ToolCallbacks(session_store=store))
        llm_error_log.record_tool_error(
            provider="grok",
            model="grok-tts",
            error=RuntimeError("request failed"),
        )
    finally:
        init_callbacks(previous)

    assert store.list_llm_error_events(session_id) == []
    store.close()


def test_audio_speech_tool_failure_records_event(tmp_path, monkeypatch) -> None:
    from uagent.tools import audio_speech_tool
    from uagent.tools.context import ToolCallbacks, get_callbacks, init_callbacks

    store, session_id, _core = _core_with_store(tmp_path)

    def _explode(**_kwargs):
        raise RuntimeError("tts exploded")

    monkeypatch.setattr(audio_speech_tool, "_provider", lambda: "grok")
    monkeypatch.setattr(audio_speech_tool, "_model", lambda provider: "grok-tts")
    monkeypatch.setattr(
        audio_speech_tool, "check_audio_output_support", lambda model, provider: None
    )
    monkeypatch.setattr(
        audio_speech_tool,
        "ensure_within_workdir",
        lambda path: str(tmp_path / "speech.mp3"),
    )
    monkeypatch.setattr(audio_speech_tool, "_grok_tts_bytes", _explode)

    previous = get_callbacks()
    init_callbacks(ToolCallbacks(session_store=store, session_id=session_id))
    try:
        result = audio_speech_tool.run_tool(
            {"text": "hello", "output_path": "speech.mp3"}
        )
    finally:
        init_callbacks(previous)

    assert '"ok": false' in result or '"ok":false' in result
    events = store.list_llm_error_events(session_id)
    assert len(events) == 1
    event = events[0]
    assert event["provider"] == "grok"
    assert event["model"] == "grok-tts"
    assert event["error_type"] == "RuntimeError"
    assert "tts exploded" in event["error"]
    store.close()


def test_vision_ollama_http_error_records_event(tmp_path, monkeypatch) -> None:
    from types import SimpleNamespace

    from uagent.tools import vision_ollama
    from uagent.tools.context import ToolCallbacks, get_callbacks, init_callbacks

    store, session_id, _core = _core_with_store(tmp_path)
    image = tmp_path / "img.png"
    image.write_bytes(b"fake-png")

    monkeypatch.setenv("UAGENT_PROVIDER", "ollama")
    monkeypatch.setenv("UAGENT_OLLAMA_DEPNAME", "test-vision-model")
    monkeypatch.setattr(
        "uagent.llmcapa_util.check_vision_support",
        lambda model, provider: None,
    )
    monkeypatch.setattr(
        vision_ollama.requests,
        "post",
        lambda *args, **kwargs: SimpleNamespace(
            status_code=404, text="model not found"
        ),
    )

    previous = get_callbacks()
    init_callbacks(ToolCallbacks(session_store=store, session_id=session_id))
    try:
        with pytest.raises(RuntimeError, match="HTTP 404"):
            vision_ollama.analyze_image_ollama(image_path=str(image), prompt="describe")
    finally:
        init_callbacks(previous)

    events = store.list_llm_error_events(session_id)
    assert len(events) == 1
    event = events[0]
    assert event["provider"] == "ollama"
    assert event["model"] == "test-vision-model"
    assert event["error_type"] == "RuntimeError"
    assert event["status_code"] == "404"
    assert "HTTP 404" in event["error"]
    store.close()


def test_mark_active_tool_span_failed_marks_span_without_message() -> None:
    from uagent.runtime.observability import runtime as obs_runtime

    class _FakeSpan:
        def __init__(self) -> None:
            self.attributes: dict[str, str] = {}
            self.status: tuple[str, str | None] | None = None
            self.events: list[str] = []

        def set_attribute(self, key, value) -> None:
            self.attributes[key] = value

        def set_status(self, status, description=None) -> None:
            self.status = (status, description)

        def add_event(self, name) -> None:
            self.events.append(name)

    span = _FakeSpan()
    active = obs_runtime._ActiveToolSpan(
        manager=None, span=span, tool_name="audio_speech"
    )
    token = obs_runtime._ACTIVE_TOOL_SPANS.set((active,))
    try:
        obs_runtime.mark_active_tool_span_failed("RuntimeError")
    finally:
        obs_runtime._ACTIVE_TOOL_SPANS.reset(token)

    assert active.failed is True
    assert span.attributes == {
        "uag.status": "error",
        "uag.error.type": "RuntimeError",
    }
    assert span.status == ("error", "RuntimeError")
    assert span.events == ["tool.failed"]
    # No active span: a silent no-op.
    obs_runtime.mark_active_tool_span_failed("RuntimeError")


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
