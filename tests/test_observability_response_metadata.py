from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

from uagent.runtime.observability import runtime as observability_runtime
from uagent.runtime.observability.semantic_mapping import map_span
from uagent.runtime.observability.runtime import (
    response_metadata_attributes,
    response_metadata_snapshot,
)


def test_extractor_reads_chat_completions_object() -> None:
    response = SimpleNamespace(
        model="gpt-5.1-2026-01-01",
        id="chatcmpl-123",
        choices=[SimpleNamespace(finish_reason="stop")],
    )
    assert response_metadata_attributes(response) == {
        "uag.llm.response_model": "gpt-5.1-2026-01-01",
        "uag.llm.response_id": "chatcmpl-123",
        "uag.llm.finish_reasons": ["stop"],
    }


def test_extractor_reads_mapping_shape() -> None:
    response = {
        "model": "deepseek-chat",
        "id": "ds-1",
        "choices": [{"finish_reason": "tool_calls"}, {"finish_reason": "stop"}],
    }
    assert response_metadata_attributes(response) == {
        "uag.llm.response_model": "deepseek-chat",
        "uag.llm.response_id": "ds-1",
        "uag.llm.finish_reasons": ["tool_calls", "stop"],
    }


def test_extractor_responses_shape_has_no_finish_reasons() -> None:
    response = SimpleNamespace(model="gpt-5.1", id="resp_123", output=[])
    attributes = response_metadata_attributes(response)
    assert attributes == {
        "uag.llm.response_model": "gpt-5.1",
        "uag.llm.response_id": "resp_123",
    }


def test_extractor_reads_gemini_shape() -> None:
    response = SimpleNamespace(
        model_version="gemini-3-pro",
        response_id="gemini-resp-1",
        candidates=[SimpleNamespace(finish_reason="STOP")],
    )
    assert response_metadata_attributes(response) == {
        "uag.llm.response_model": "gemini-3-pro",
        "uag.llm.response_id": "gemini-resp-1",
        "uag.llm.finish_reasons": ["STOP"],
    }


def test_extractor_reads_anthropic_stop_reason() -> None:
    response = SimpleNamespace(
        model="claude-sonnet-4-5", id="msg_123", stop_reason="end_turn"
    )
    assert response_metadata_attributes(response) == {
        "uag.llm.response_model": "claude-sonnet-4-5",
        "uag.llm.response_id": "msg_123",
        "uag.llm.finish_reasons": ["end_turn"],
    }


def test_extractor_omits_anything_not_reported() -> None:
    assert response_metadata_attributes(None) == {}
    assert response_metadata_attributes(SimpleNamespace()) == {}
    assert response_metadata_attributes({"model": "", "id": 7}) == {}


def test_snapshot_uses_short_keys() -> None:
    response = SimpleNamespace(
        model="gpt-5.1",
        id="chatcmpl-9",
        choices=[SimpleNamespace(finish_reason="length")],
    )
    assert response_metadata_snapshot(response) == {
        "response_model": "gpt-5.1",
        "response_id": "chatcmpl-9",
        "finish_reasons": ["length"],
    }


def test_semantic_mapping_exports_genai_response_attributes() -> None:
    mapped = map_span(
        "chat",
        {
            "uag.llm.provider": "openai",
            "uag.llm.model": "gpt-5.1",
            "uag.llm.response_model": "gpt-5.1-2026-01-01",
            "uag.llm.response_id": "chatcmpl-123",
            "uag.llm.finish_reasons": ["stop"],
        },
    )
    assert mapped.attributes["gen_ai.response.model"] == "gpt-5.1-2026-01-01"
    assert mapped.attributes["gen_ai.response.id"] == "chatcmpl-123"
    assert mapped.attributes["gen_ai.response.finish_reasons"] == ["stop"]
    assert "uag.llm.response_model" not in mapped.attributes
    assert "uag.llm.response_id" not in mapped.attributes
    assert "uag.llm.finish_reasons" not in mapped.attributes


class _Span:
    def __init__(self) -> None:
        self.attributes = {}

    def set_attribute(self, key, value) -> None:
        self.attributes[key] = value

    def add_event(self, name, attributes=None) -> None:
        return None

    def record_exception(self, exc) -> None:
        return None

    def set_status(self, status, description=None) -> None:
        return None


class _Backend:
    enabled = True

    def __init__(self) -> None:
        self.spans = []

    @contextmanager
    def start_span(self, operation, *, attributes=None, root=False):
        span = _Span()
        self.spans.append(span)
        yield span

    def record_event(self, name, attributes=None):
        return None

    def current_trace_ids(self):
        return None


def test_fallback_chat_span_exports_response_metadata(monkeypatch) -> None:
    backend = _Backend()
    monkeypatch.setattr(
        observability_runtime, "get_observability_backend", lambda: backend
    )
    core = SimpleNamespace(_last_responses_usage={"input_tokens": 3})
    with observability_runtime.fallback_chat_span(
        provider="deepseek",
        model="deepseek-chat",
        request_input=[{"role": "user", "content": "hello"}],
        core=core,
    ):
        core._last_responses_usage = {
            "input_tokens": 10,
            "output_tokens": 5,
            "total_tokens": 15,
            "response_model": "deepseek-chat",
            "response_id": "ds-42",
            "finish_reasons": ["stop"],
        }
    span = backend.spans[0]
    assert span.attributes["uag.tokens.reported.input"] == 10
    assert span.attributes["uag.llm.response_model"] == "deepseek-chat"
    assert span.attributes["uag.llm.response_id"] == "ds-42"
    assert span.attributes["uag.llm.finish_reasons"] == ["stop"]


def test_orchestrator_sets_response_metadata_from_terminal_data(
    monkeypatch,
) -> None:
    from uagent.runtime.round_contracts import (
        ContextPlan,
        ProviderProjection,
        ProviderRuntimeRegistry,
        RoundIdentifiers,
        SerializedRequest,
        StreamEvent,
    )
    from uagent.runtime.round_orchestrator import RoundOrchestrator

    class _Runtime:
        def project(self, plan, session):
            return ProviderProjection(
                plan.plan_id, "projection", "fake", "model", "chat", plan.messages
            )

        def serialize(self, projection):
            return SerializedRequest(
                RoundIdentifiers("turn", "round", "attempt", "request", "stream", 0),
                projection.plan_id,
                projection.projection_id,
                "fake",
                "model",
                {},
            )

        def run(self, request, cancellation):
            yield StreamEvent(
                "ResponseStarted",
                request.identifiers,
                0,
                0.0,
                {"stream_mode": "delta"},
            )
            yield StreamEvent(
                "TextDelta", request.identifiers, 1, 0.0, {"text": "hello"}
            )
            yield StreamEvent(
                "ResponseCompleted",
                request.identifiers,
                2,
                0.0,
                {
                    "response_id": "chatcmpl-77",
                    "response_model": "fake-model-2026",
                    "finish_reasons": ["stop"],
                    "usage": {"input_tokens": 4, "output_tokens": 2},
                },
            )

    class _Cancellation:
        def is_cancelled(self):
            return False

    span = _Span()

    class _OrchestratorBackend:
        enabled = True

        @contextmanager
        def start_span(self, operation, *, attributes=None, root=False):
            yield span

        def record_event(self, name, attributes=None):
            return None

        def current_trace_ids(self):
            return None

    monkeypatch.setattr(
        "uagent.runtime.round_orchestrator.get_observability_backend",
        lambda: _OrchestratorBackend(),
    )
    registry = ProviderRuntimeRegistry()
    registry.register("fake", _Runtime())
    orchestrated = RoundOrchestrator(registry).run(
        ContextPlan("plan", ({"role": "user", "content": "hi"},)),
        provider="fake",
        session={},
        cancellation=_Cancellation(),
    )
    # The chat response ID is telemetry only: it must not become a
    # Responses continuation update.
    assert orchestrated.result.continuation_update == {}
    assert span.attributes["uag.llm.response_id"] == "chatcmpl-77"
    assert span.attributes["uag.llm.response_model"] == "fake-model-2026"
    assert span.attributes["uag.llm.finish_reasons"] == ["stop"]


def test_sub_agent_span_response_helper_sets_attributes() -> None:
    from uagent.tools.sub_agent_tool import _record_sub_agent_span_response

    span = _Span()
    response = SimpleNamespace(
        model="gpt-5.1",
        id="resp_9",
        choices=[SimpleNamespace(finish_reason="tool_calls")],
    )
    _record_sub_agent_span_response(span, response)
    assert span.attributes["uag.llm.response_model"] == "gpt-5.1"
    assert span.attributes["uag.llm.response_id"] == "resp_9"
    assert span.attributes["uag.llm.finish_reasons"] == ["tool_calls"]
    _record_sub_agent_span_response(None, response)
    _record_sub_agent_span_response(span, None)
