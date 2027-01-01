from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from uagent.providers.grok_runtime import GrokGrpcProviderRuntime
from uagent.providers.inception_runtime import InceptionProviderRuntime
from uagent.providers.openai_compatible_runtime import OpenAICompatibleRuntime
from uagent.providers.pfn_runtime import PfnProviderRuntime
from uagent.providers.runtime_registry import (
    build_provider_runtime_registry,
    supports_provider_runtime,
)
from uagent.runtime.capability_resolver import (
    CapabilityResolver,
    ProviderCapabilitySnapshot,
)
from uagent.runtime.round_contracts import (
    RoundIdentifiers,
    RoundTransportSelection,
    SerializedRequest,
)
from uagent.llm_registry_round import _CoreInterruptCancellationToken


class _RecordingCapabilityResolver:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []
        self._fallback = CapabilityResolver()

    def resolve(
        self, provider: str, model: str = "", transport: str = "chat_completions"
    ) -> ProviderCapabilitySnapshot:
        self.calls.append((provider, model, transport))
        return self._fallback.resolve(provider, model, transport)


def _identifiers() -> RoundIdentifiers:
    return RoundIdentifiers("turn", "round", "attempt", "request", "stream", 1)


def test_registry_builds_openai_and_azure_compatible_adapters() -> None:
    for provider in (
        "openai",
        "azure",
        "nvidia",
        "openrouter",
        "perplexity",
        "moonshot",
        "alibaba",
        "sakana",
        "bedrock",
        "ollama",
        "lmstudio",
        "meta",
        "vllm",
    ):
        registry = build_provider_runtime_registry(
            provider=provider,
            client=SimpleNamespace(),
            model="gpt-test",
            identifiers=_identifiers(),
        )
        runtime = registry.resolve(provider)
        assert isinstance(runtime, OpenAICompatibleRuntime)
        assert runtime.capabilities.provider == provider
        assert runtime.capabilities.transport == "chat_completions"
        assert registry.capability_snapshot(provider) is runtime.capabilities
        assert registry.providers() == (provider,)


def test_registry_builds_grok_specialized_adapter() -> None:
    registry = build_provider_runtime_registry(
        provider="grok",
        client=SimpleNamespace(),
        model="grok-test",
        identifiers=_identifiers(),
    )

    runtime = registry.resolve("grok")
    assert isinstance(runtime, GrokGrpcProviderRuntime)
    assert runtime.capabilities.provider == "grok"
    assert supports_provider_runtime("grok") is True


def test_registry_uses_the_openai_runtime_for_grok_over_rest() -> None:
    """UAGENT_GROK_USE_XAI_SDK=0 makes an OpenAI client, without chat.create."""
    calls: list[dict] = []

    def create(**kwargs):
        calls.append(kwargs)
        message = SimpleNamespace(content="hello", tool_calls=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=None)

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
    )
    runtime = build_provider_runtime_registry(
        provider="grok",
        client=client,
        model="grok-test",
        identifiers=_identifiers(),
        streaming=False,
    ).resolve("grok")
    messages = [{"role": "user", "content": "hi"}]
    request = SerializedRequest(
        identifiers=_identifiers(),
        plan_id="plan",
        projection_id="projection",
        provider="grok",
        model="grok-test",
        payload={"model": "grok-test", "messages": messages},
    )

    events = list(runtime.run(request, SimpleNamespace(is_cancelled=lambda: False)))

    assert not isinstance(runtime, GrokGrpcProviderRuntime)
    assert [event.type for event in events] == [
        "ResponseStarted",
        "TextDelta",
        "ResponseCompleted",
    ]
    assert calls == [{"model": "grok-test", "messages": messages, "stream": False}]


def test_registry_builds_pfn_specialized_adapter() -> None:
    registry = build_provider_runtime_registry(
        provider="pfn",
        client=SimpleNamespace(),
        model="plamo-test",
        identifiers=_identifiers(),
    )

    runtime = registry.resolve("pfn")
    assert isinstance(runtime, PfnProviderRuntime)
    assert runtime.capabilities.provider == "pfn"
    assert supports_provider_runtime("pfn") is True


def test_registry_adapters_use_injected_capability_resolver() -> None:
    resolver = _RecordingCapabilityResolver()

    build_provider_runtime_registry(
        provider="openai",
        client=SimpleNamespace(),
        model="gpt-test",
        identifiers=_identifiers(),
        transport="responses",
        capability_resolver=resolver,
    )
    build_provider_runtime_registry(
        provider="inception",
        client=SimpleNamespace(),
        model="mercury-test",
        identifiers=_identifiers(),
        capability_resolver=resolver,
    )

    assert resolver.calls == [
        ("openai", "gpt-test", "responses"),
        ("inception", "mercury-test", "chat_completions"),
    ]


def test_registry_uses_resolved_transport_selection_over_legacy_flags() -> None:
    selection = RoundTransportSelection.from_flags(
        use_responses_api=True,
        stream_responses=False,
    )

    registry = build_provider_runtime_registry(
        provider="openai",
        client=SimpleNamespace(),
        model="gpt-test",
        identifiers=_identifiers(),
        transport="chat_completions",
        streaming=True,
        transport_selection=selection,
    )

    runtime = registry.resolve("openai")
    assert isinstance(runtime, OpenAICompatibleRuntime)
    assert runtime._transport == "responses"
    assert runtime._streaming is False


def test_registry_keeps_inception_adapter_registration() -> None:
    registry = build_provider_runtime_registry(
        provider="inception",
        client=SimpleNamespace(),
        model="mercury-test",
        identifiers=_identifiers(),
    )

    runtime = registry.resolve("inception")
    assert isinstance(runtime, InceptionProviderRuntime)
    assert runtime.capabilities.provider == "inception"


def test_registry_rejects_an_unknown_provider() -> None:
    with pytest.raises(ValueError, match="no runtime"):
        build_provider_runtime_registry(
            provider="no-such-provider",
            client=SimpleNamespace(),
            model="some-model",
            identifiers=_identifiers(),
        )


def test_registry_support_check_is_normalized_and_has_one_source_of_truth(
    monkeypatch,
) -> None:
    assert supports_provider_runtime(" OPENAI ") is True
    assert supports_provider_runtime("Azure") is True
    assert supports_provider_runtime("inception") is True
    assert supports_provider_runtime("nvidia") is True
    assert supports_provider_runtime("gemini") is True
    assert supports_provider_runtime("vertexai") is True
    assert supports_provider_runtime("no-such-provider") is False
    assert supports_provider_runtime("openrouter") is True
    assert supports_provider_runtime("perplexity") is True
    assert supports_provider_runtime("moonshot") is True
    assert supports_provider_runtime("alibaba") is True
    assert supports_provider_runtime("sakana") is True
    assert supports_provider_runtime("bedrock") is True
    assert supports_provider_runtime("ollama") is True
    assert supports_provider_runtime("lmstudio") is True
    assert supports_provider_runtime("vllm") is True
    monkeypatch.setenv("UAGENT_LMSTUDIO_TRANSPORT", "sdk")
    assert supports_provider_runtime("lmstudio") is True
    assert supports_provider_runtime("meta") is True
    assert supports_provider_runtime("") is False


@pytest.mark.parametrize("alias", ["qwen", "qwen-cloud", "qwencloud"])
def test_qwen_cloud_aliases_resolve_to_alibaba_runtime(alias: str) -> None:
    assert supports_provider_runtime(alias) is True

    registry = build_provider_runtime_registry(
        provider=alias,
        client=SimpleNamespace(),
        model="qwen-test",
        identifiers=_identifiers(),
    )

    runtime = registry.resolve("alibaba")
    assert isinstance(runtime, OpenAICompatibleRuntime)
    assert runtime.capabilities.provider == "alibaba"


def test_openai_runtime_stops_and_closes_stream_on_core_interrupt() -> None:
    core = SimpleNamespace(interrupt_lock=threading.Lock(), interrupt_requested=False)

    class _Stream:
        closed = False
        sent = 0

        def __iter__(self):
            for index in range(20):
                self.sent += 1
                yield SimpleNamespace(
                    choices=[
                        SimpleNamespace(delta=SimpleNamespace(content=f"tok{index}"))
                    ]
                )
                if index == 1:
                    with core.interrupt_lock:
                        core.interrupt_requested = True

        def close(self):
            self.closed = True

    stream = _Stream()
    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **_: stream))
    )
    runtime = OpenAICompatibleRuntime(
        client=client,
        provider="openai",
        model="gpt-test",
        identifiers=_identifiers(),
        streaming=True,
    )
    request = SerializedRequest(
        identifiers=_identifiers(),
        plan_id="plan",
        projection_id="projection",
        provider="openai",
        model="gpt-test",
        payload={"model": "gpt-test", "messages": []},
    )

    events = list(runtime.run(request, _CoreInterruptCancellationToken(core)))

    assert [event.type for event in events].count("TextDelta") == 2
    assert events[-1].type == "ResponseCancelled"
    assert stream.sent < 20
    assert stream.closed is True
