from __future__ import annotations

import sys
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from uagent import translate
from uagent.runtime.observability import bootstrap
from uagent.translate import TranslateConfig, translate_text


class _FakeSpan:
    def __init__(self, call: dict[str, Any]) -> None:
        self.call = call

    def set_attribute(self, key: str, value: Any) -> None:
        self.call["attributes"][key] = value

    def set_status(self, status: str, description: str | None = None) -> None:
        self.call["status"] = (status, description)


class _FakeSpanManager:
    def __init__(self, call: dict[str, Any]) -> None:
        self.call = call
        self.span = _FakeSpan(call)

    def __enter__(self) -> _FakeSpan:
        return self.span

    def __exit__(self, exc_type, exc, traceback) -> bool:
        self.call["exc_type"] = exc_type
        return False


class _FakeBackend:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def start_span(
        self,
        operation: str,
        *,
        attributes: dict[str, Any] | None = None,
        root: bool = False,
    ) -> _FakeSpanManager:
        call = {
            "operation": operation,
            "attributes": dict(attributes or {}),
            "root": root,
        }
        self.calls.append(call)
        return _FakeSpanManager(call)


@pytest.fixture
def backend(monkeypatch) -> _FakeBackend:
    fake = _FakeBackend()
    monkeypatch.setattr(bootstrap, "get_observability_backend", lambda: fake)
    return fake


class _FakeStore:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def record_llm_error_event(self, session_id: str, **kwargs: Any) -> None:
        self.events.append({"session_id": session_id, **kwargs})


class _FakeCore:
    def __init__(self) -> None:
        self.session_store = _FakeStore()
        self._session_store_active_id = "sess-1"
        self.session_id = "sess-1"


def _cfg(provider: str, depname: str) -> TranslateConfig:
    return TranslateConfig(
        provider=provider,
        to_llm="en",
        from_llm="ja",
        depname=depname,
        api_key="",
        base_url="",
    )


def _chat_calls(backend: _FakeBackend) -> list[dict[str, Any]]:
    return [call for call in backend.calls if call["operation"] == "chat"]


def _install_openai(monkeypatch, create) -> None:
    module = ModuleType("openai")

    class _Client:
        def __init__(self, **kwargs: Any) -> None:
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=create))

    module.OpenAI = _Client  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "openai", module)


def _openai_response(content: str) -> SimpleNamespace:
    return SimpleNamespace(
        id="chatcmpl-1",
        model="gpt-x",
        choices=[
            SimpleNamespace(
                finish_reason="stop",
                message=SimpleNamespace(content=content),
            )
        ],
        usage=SimpleNamespace(prompt_tokens=12, completion_tokens=5),
    )


def test_openai_translation_records_span_usage_and_metadata(
    backend, monkeypatch
) -> None:
    _install_openai(monkeypatch, lambda **kwargs: _openai_response("Hello world"))

    out, diag = translate_text(
        "こんにちは世界",
        direction="to_llm",
        src_lang="ja",
        cfg=_cfg("openai", "gpt-x"),
    )

    assert (out, diag) == ("Hello world", "")
    chats = _chat_calls(backend)
    assert len(chats) == 1
    attributes = chats[0]["attributes"]
    assert attributes["uag.llm.provider"] == "openai"
    assert attributes["uag.llm.model"] == "gpt-x"
    assert attributes["uag.tokens.reported.input"] == 12
    assert attributes["uag.tokens.reported.output"] == 5
    assert attributes["uag.llm.response_model"] == "gpt-x"
    assert attributes["uag.llm.response_id"] == "chatcmpl-1"
    assert attributes["uag.llm.finish_reasons"] == ["stop"]


def test_openai_translation_failure_records_error_and_returns_original(
    backend, monkeypatch
) -> None:
    def _raise(**kwargs: Any) -> Any:
        raise RuntimeError("boom")

    _install_openai(monkeypatch, _raise)
    core = _FakeCore()

    out, diag = translate_text(
        "こんにちは世界",
        direction="to_llm",
        src_lang="ja",
        cfg=_cfg("openai", "gpt-x"),
        core=core,
    )

    assert out == "こんにちは世界"
    assert "RuntimeError" in diag
    chats = _chat_calls(backend)
    assert len(chats) == 1
    assert chats[0]["attributes"]["uag.error.type"] == "RuntimeError"
    assert chats[0]["status"] == ("error", "RuntimeError")
    events = core.session_store.events
    assert len(events) == 1
    assert events[0]["session_id"] == "sess-1"
    assert events[0]["provider"] == "openai"
    assert events[0]["model"] == "gpt-x"
    assert events[0]["error_type"] == "RuntimeError"
    assert events[0]["message_roles"] == ["system", "user"]


def test_openai_translation_failure_without_core_still_returns_original(
    backend, monkeypatch
) -> None:
    def _raise(**kwargs: Any) -> Any:
        raise RuntimeError("boom")

    _install_openai(monkeypatch, _raise)

    out, diag = translate_text(
        "こんにちは世界",
        direction="to_llm",
        src_lang="ja",
        cfg=_cfg("openai", "gpt-x"),
    )

    assert out == "こんにちは世界"
    assert "RuntimeError" in diag
    assert _chat_calls(backend)[0]["attributes"]["uag.error.type"] == "RuntimeError"
    assert _chat_calls(backend)[0]["status"] == ("error", "RuntimeError")


def test_openai_translation_empty_response_is_not_an_error_event(
    backend, monkeypatch
) -> None:
    _install_openai(monkeypatch, lambda **kwargs: _openai_response(""))
    core = _FakeCore()

    out, diag = translate_text(
        "こんにちは世界",
        direction="to_llm",
        src_lang="ja",
        cfg=_cfg("openai", "gpt-x"),
        core=core,
    )

    assert out == "こんにちは世界"
    assert diag == "translation model returned empty text"
    assert core.session_store.events == []


def test_gemini_translation_records_usage_and_response_id(backend, monkeypatch) -> None:
    response = SimpleNamespace(
        text="こんにちは",
        model_version="gemini-x",
        response_id="gem-1",
        candidates=[SimpleNamespace(finish_reason="STOP")],
        usage_metadata=SimpleNamespace(
            prompt_token_count=9,
            candidates_token_count=4,
            thoughts_token_count=3,
        ),
    )

    class _Models:
        def generate_content(self, **kwargs: Any) -> Any:
            return response

    class _Client:
        def __init__(self, **kwargs: Any) -> None:
            self.models = _Models()

    types_module = ModuleType("google.genai.types")
    types_module.GenerateContentConfig = (  # type: ignore[attr-defined]
        lambda **kwargs: SimpleNamespace(**kwargs)
    )
    types_module.AutomaticFunctionCallingConfig = (  # type: ignore[attr-defined]
        lambda **kwargs: SimpleNamespace(**kwargs)
    )
    genai_module = ModuleType("google.genai")
    genai_module.Client = _Client  # type: ignore[attr-defined]
    genai_module.types = types_module  # type: ignore[attr-defined]
    google_module = ModuleType("google")
    google_module.genai = genai_module  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "google", google_module)
    monkeypatch.setitem(sys.modules, "google.genai", genai_module)
    monkeypatch.setitem(sys.modules, "google.genai.types", types_module)

    out, diag = translate_text(
        "Hello there",
        direction="from_llm",
        src_lang="en",
        cfg=_cfg("gemini", "gemini-x"),
    )

    assert (out, diag) == ("こんにちは", "")
    attributes = _chat_calls(backend)[0]["attributes"]
    assert attributes["uag.llm.provider"] == "gemini"
    assert attributes["uag.tokens.reported.input"] == 9
    # Candidates plus thoughts, matching the main Gemini accounting.
    assert attributes["uag.tokens.reported.output"] == 7
    assert attributes["uag.llm.response_model"] == "gemini-x"
    assert attributes["uag.llm.response_id"] == "gem-1"
    assert attributes["uag.llm.finish_reasons"] == ["STOP"]


def test_claude_translation_records_usage_with_cache_tokens(
    backend, monkeypatch
) -> None:
    response = SimpleNamespace(
        id="msg-1",
        model="claude-x",
        stop_reason="end_turn",
        content=[SimpleNamespace(type="text", text="Bonjour")],
        usage=SimpleNamespace(
            input_tokens=10,
            cache_read_input_tokens=3,
            cache_creation_input_tokens=2,
            output_tokens=6,
        ),
    )

    class _Messages:
        def create(self, **kwargs: Any) -> Any:
            return response

    class _Client:
        def __init__(self, **kwargs: Any) -> None:
            self.messages = _Messages()

    module = ModuleType("anthropic")
    module.Anthropic = _Client  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "anthropic", module)

    out, diag = translate_text(
        "Hello there",
        direction="from_llm",
        src_lang="en",
        cfg=_cfg("claude", "claude-x"),
    )

    assert (out, diag) == ("Bonjour", "")
    attributes = _chat_calls(backend)[0]["attributes"]
    assert attributes["uag.llm.provider"] == "claude"
    # Input includes cache tokens, matching the main Claude accounting.
    assert attributes["uag.tokens.reported.input"] == 15
    assert attributes["uag.tokens.reported.output"] == 6
    assert attributes["uag.llm.response_id"] == "msg-1"
    assert attributes["uag.llm.finish_reasons"] == ["end_turn"]


def test_translation_disabled_records_nothing(backend, monkeypatch) -> None:
    monkeypatch.delenv("UAGENT_TRANSLATE_PROVIDER", raising=False)

    out, diag = translate_text("Hello", direction="to_llm", src_lang="")

    assert (out, diag) == ("Hello", "")
    assert backend.calls == []


def test_broken_backend_never_breaks_translation(monkeypatch) -> None:
    def _broken() -> Any:
        raise RuntimeError("no backend")

    monkeypatch.setattr(bootstrap, "get_observability_backend", _broken)
    _install_openai(monkeypatch, lambda **kwargs: _openai_response("Hello world"))

    out, diag = translate_text(
        "こんにちは世界",
        direction="to_llm",
        src_lang="ja",
        cfg=_cfg("openai", "gpt-x"),
    )

    assert (out, diag) == ("Hello world", "")


def test_translate_module_imports_without_observability() -> None:
    # The helpers resolve observability lazily; the module itself must
    # stay importable in minimal environments.
    assert translate.translate_text is translate_text
