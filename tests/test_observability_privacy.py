from __future__ import annotations

from uagent.runtime.observability.otel_backend import OpenTelemetrySpan
from uagent.runtime.observability.privacy import sanitize_attributes
from uagent.runtime.observability.semantic_mapping import map_span


def test_privacy_filter_excludes_secrets_and_content_by_default() -> None:
    safe = sanitize_attributes(
        {
            "uag.tool.name": "read_file",
            "authorization": "Bearer secret",
            "gen_ai.input.messages.content": "private prompt",
            "uag.status": "ok",
        }
    )

    assert safe == {"uag.tool.name": "read_file", "uag.status": "ok"}


def test_scope_identifiers_are_exported() -> None:
    # Session/room/project/principal identifiers are ordinary correlation
    # metadata (for example gen_ai.conversation.id); the privacy filter
    # blocks credentials and personal identity claims, not opaque IDs.
    safe = sanitize_attributes(
        {
            "session_id": "session-1",
            "principal_id": "user-A",
            "room_id": "shared",
            "project_id": "project-1",
            "gen_ai.conversation.id": "session-1",
        }
    )

    assert safe == {
        "session_id": "session-1",
        "principal_id": "user-A",
        "room_id": "shared",
        "project_id": "project-1",
        "gen_ai.conversation.id": "session-1",
    }


def test_capture_content_never_allows_secret_fields() -> None:
    safe = sanitize_attributes(
        {
            "uag.content": "operator-enabled content",
            "access_token": "secret",
            "room_id": "shared",
        },
        capture_content=True,
    )

    assert safe == {"uag.content": "operator-enabled content", "room_id": "shared"}


def test_token_usage_metrics_are_preserved_while_credentials_are_blocked() -> None:
    safe = sanitize_attributes(
        {
            "uag.tokens.estimate.input": 123,
            "uag.tokens.reported.input": 120,
            "gen_ai.usage.input_tokens": 120,
            "access_token": "secret",
            "auth.token": "secret",
            "bearer-token": "secret",
        }
    )

    assert safe == {
        "uag.tokens.estimate.input": 123,
        "uag.tokens.reported.input": 120,
        "gen_ai.usage.input_tokens": 120,
    }


def test_reasoning_token_metric_survives_real_adapter_without_content() -> None:
    class RawSpan:
        def __init__(self) -> None:
            self.attributes = {}

        def set_attribute(self, key, value) -> None:
            self.attributes[key] = value

    raw = RawSpan()
    span = OpenTelemetrySpan(raw, capture_content=False)
    span.set_attribute("gen_ai.usage.output_tokens", 20)
    span.set_attribute("gen_ai.usage.reasoning.output_tokens", 12)
    span.set_attribute("gen_ai.output.messages.reasoning", "PRIVATE_REASONING")
    span.set_attribute("uag.reasoning.content", "PRIVATE_REASONING")
    assert raw.attributes == {
        "gen_ai.usage.output_tokens": 20,
        "gen_ai.usage.reasoning.output_tokens": 12,
    }
    for invalid in (True, "12", 1.5, -1, 10**12 + 1):
        invalid_span = RawSpan()
        OpenTelemetrySpan(invalid_span, capture_content=False).set_attribute(
            "gen_ai.usage.reasoning.output_tokens", invalid
        )
        assert invalid_span.attributes == {}


def test_exception_export_records_type_without_raw_message_or_stack() -> None:
    class RawSpan:
        def __init__(self) -> None:
            self.events = []
            self.raw_exception_calls = 0

        def add_event(self, name, attributes=None) -> None:
            self.events.append((name, dict(attributes or {})))

        def record_exception(self, exc) -> None:
            self.raw_exception_calls += 1

    raw_span = RawSpan()
    span = OpenTelemetrySpan(raw_span, capture_content=False)
    span.record_exception(RuntimeError("Bearer super-secret response body"))

    assert raw_span.raw_exception_calls == 0
    assert raw_span.events == [
        ("exception", {"exception.type": "builtins.RuntimeError"})
    ]


def test_semantic_mapping_isolated_from_runtime_operation_names() -> None:
    mapped = map_span(
        "chat",
        {
            "uag.llm.provider": "openai",
            "uag.llm.model": "gpt-test",
        },
    )

    assert mapped.name == "chat gpt-test"
    assert mapped.attributes["gen_ai.operation.name"] == "chat"
    assert mapped.attributes["gen_ai.request.model"] == "gpt-test"
    assert mapped.attributes["gen_ai.provider.name"] == "openai"
