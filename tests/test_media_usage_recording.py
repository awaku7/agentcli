from __future__ import annotations

import sys
from types import SimpleNamespace

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from uagent.runtime.observability import runtime
from uagent.runtime.observability.image_generation import (
    record_active_tool_response_usage,
)
from uagent.runtime.observability.otel_backend import OpenTelemetryBackend
from uagent.runtime.observability.settings import ObservabilitySettings


def _run_tool_span(monkeypatch, tool_name: str, runner) -> dict:
    from uagent import tools

    settings = ObservabilitySettings(
        enabled=True,
        capture_content=False,
        capture_categories=frozenset(),
    )
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    backend = OpenTelemetryBackend(
        tracer=provider.get_tracer(__name__), provider=provider, settings=settings
    )
    monkeypatch.setattr(runtime, "get_observability_backend", lambda: backend)
    runtime._reset_runtime_observability_for_tests()
    try:
        tools._call_tool_runner(tool_name, runner, {}, tool_call_id="call-media-1")
        spans = exporter.get_finished_spans()
        assert len(spans) == 1
        return dict(spans[0].attributes)
    finally:
        runtime._reset_runtime_observability_for_tests()
        backend.shutdown()


def test_openai_shaped_usage_is_recorded(monkeypatch) -> None:
    def runner(args):
        record_active_tool_response_usage(
            SimpleNamespace(usage=SimpleNamespace(input_tokens=11, output_tokens=23))
        )
        return "ok"

    attrs = _run_tool_span(monkeypatch, "img2img", runner)
    assert attrs["gen_ai.usage.input_tokens"] == 11
    assert attrs["gen_ai.usage.output_tokens"] == 23


def test_usage_accumulates_across_calls_in_one_run(monkeypatch) -> None:
    def runner(args):
        record_active_tool_response_usage(
            SimpleNamespace(usage={"input_tokens": 11, "output_tokens": 23})
        )
        record_active_tool_response_usage(
            SimpleNamespace(usage={"input_tokens": 2, "output_tokens": 3})
        )
        return "ok"

    attrs = _run_tool_span(monkeypatch, "img2img", runner)
    assert attrs["gen_ai.usage.input_tokens"] == 13
    assert attrs["gen_ai.usage.output_tokens"] == 26


def test_gemini_shaped_usage_via_metadata_field(monkeypatch) -> None:
    def runner(args):
        record_active_tool_response_usage(
            SimpleNamespace(
                usage_metadata=SimpleNamespace(
                    prompt_token_count=7, candidates_token_count=5
                )
            ),
            field="usage_metadata",
        )
        return "ok"

    attrs = _run_tool_span(monkeypatch, "audio_transcribe", runner)
    assert attrs["gen_ai.usage.input_tokens"] == 7
    assert attrs["gen_ai.usage.output_tokens"] == 5


def test_unreported_usage_leaves_attributes_absent(monkeypatch) -> None:
    def runner(args):
        record_active_tool_response_usage(SimpleNamespace())
        record_active_tool_response_usage({"no_usage": True})
        return "ok"

    attrs = _run_tool_span(monkeypatch, "img2img", runner)
    assert "gen_ai.usage.input_tokens" not in attrs
    assert "gen_ai.usage.output_tokens" not in attrs


def test_zero_usage_leaves_attributes_absent(monkeypatch) -> None:
    def runner(args):
        record_active_tool_response_usage(
            SimpleNamespace(usage={"input_tokens": 0, "output_tokens": 0})
        )
        return "ok"

    attrs = _run_tool_span(monkeypatch, "img2img", runner)
    assert "gen_ai.usage.input_tokens" not in attrs
    assert "gen_ai.usage.output_tokens" not in attrs


def test_img2img_gemini_loop_accumulates_usage(monkeypatch, tmp_path) -> None:
    class _Part:
        @classmethod
        def from_bytes(cls, *, data, mime_type):
            return SimpleNamespace(data=data, mime_type=mime_type)

    class _Config:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    types_module = SimpleNamespace(
        Part=_Part,
        GenerateContentConfig=_Config,
        AutomaticFunctionCallingConfig=None,
    )
    genai_module = SimpleNamespace(types=types_module)
    monkeypatch.setitem(sys.modules, "google", SimpleNamespace(genai=genai_module))
    monkeypatch.setitem(sys.modules, "google.genai", genai_module)
    monkeypatch.setitem(sys.modules, "google.genai.types", types_module)

    from uagent.tools import img2img_tool

    response = SimpleNamespace(
        candidates=[
            SimpleNamespace(
                content=SimpleNamespace(
                    parts=[
                        SimpleNamespace(inline_data=SimpleNamespace(data=b"png-bytes"))
                    ]
                )
            )
        ],
        usage_metadata=SimpleNamespace(prompt_token_count=10, candidates_token_count=4),
    )
    client = SimpleNamespace(
        models=SimpleNamespace(generate_content=lambda **kwargs: response)
    )
    monkeypatch.setattr(img2img_tool, "_make_gemini_client", lambda provider: client)

    src = tmp_path / "src.png"
    src.write_bytes(b"fake-png")

    def runner(args):
        return img2img_tool._run_gemini_img2img("gemini", "gemini-img", src, "edit", 2)

    attrs = _run_tool_span(monkeypatch, "img2img", runner)
    # Two provider calls (n=2), each reporting 10 input / 4 output.
    assert attrs["gen_ai.usage.input_tokens"] == 20
    assert attrs["gen_ai.usage.output_tokens"] == 8
