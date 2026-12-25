"""Construction helpers for the incremental provider runtime registry."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Mapping

from ..env_utils import env_get
from .provider_caps import (
    COLLECTED_CHAT_PROVIDERS,
    REASONING_CHAT_PROVIDERS,
    canonical_provider_name,
)

if TYPE_CHECKING:
    from ..runtime.capability_resolver import CapabilityResolverPort

from ..runtime.round_contracts import (
    ProviderRuntimeRegistry,
    RoundIdentifiers,
    RoundTransportSelection,
)
from ..runtime.tool_discovery import native_message_api
from .claude_runtime import ClaudeRuntime
from .collected_chat_runtime import CollectedChatRuntime
from .foundry_local_runtime import FoundryLocalRuntime
from .gemini_round import GEMINI_PROVIDERS, GeminiRoundState
from .grok_runtime import GrokGrpcProviderRuntime
from .inception_runtime import InceptionProviderRuntime
from .openai_compatible_runtime import OpenAICompatibleRuntime
from .pfn_runtime import PfnProviderRuntime
from .reasoning_chat_runtime import ReasoningChatRuntime

_SUPPORTED = (
    COLLECTED_CHAT_PROVIDERS
    | REASONING_CHAT_PROVIDERS
    | frozenset(
        {
            "inception",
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
            "foundry_local",
            "meta",
            "pfn",
            "claude",
            "gemini",
            "grok",
            "sarashina",
            "vertexai",
            "vllm",
            "muse_inference",
        }
    )
)


def supports_provider_runtime(provider: str) -> bool:
    """Return whether the incremental runtime registry owns ``provider``.

    This is the single eligibility check for callers that must decide whether
    to enter the registry path. Keeping it next to the registry's supported
    set avoids duplicating a provider allow-list in the round loop.
    """

    provider_key = canonical_provider_name(provider)
    if provider_key == "lmstudio":
        transport = (env_get("UAGENT_LMSTUDIO_TRANSPORT", "") or "").strip().lower()
        return transport != "sdk" and provider_key in _SUPPORTED
    return provider_key in _SUPPORTED


def _foundry_local_options(options: Mapping[str, Any] | None) -> dict[str, Any]:
    """Remove request options unsupported by Foundry Local Chat Completions."""

    normalized = dict(options or {})
    normalized.pop("reasoning_effort", None)
    return normalized


def build_provider_runtime_registry(
    *,
    provider: str,
    client: Any,
    model: str,
    identifiers: RoundIdentifiers,
    transport: str = "chat_completions",
    streaming: bool = True,
    options: Mapping[str, Any] | None = None,
    capability_resolver: CapabilityResolverPort | None = None,
    transport_selection: RoundTransportSelection | None = None,
    core: Any = None,
    call_maybe_thread_fn: Any = None,
    gemini_state: GeminiRoundState | None = None,
) -> ProviderRuntimeRegistry:
    """Build a registry for one migrated provider family.

    Providers outside the migrated set are deliberately rejected rather than
    silently routed through a partially compatible adapter. Their legacy path
    remains the caller's responsibility until a dedicated runtime is added.
    """
    provider_key = canonical_provider_name(provider)
    if not supports_provider_runtime(provider_key):
        raise ValueError(
            f"provider runtime is not migrated: {provider_key or '<empty>'}"
        )

    if transport_selection is not None:
        transport = transport_selection.transport
        streaming = transport_selection.streaming

    message_api = "" if transport == "responses" else native_message_api(provider_key)
    if provider_key == "inception":
        runtime = InceptionProviderRuntime(
            client=client,
            model=model,
            identifiers=identifiers,
            options=options,
            capability_resolver=capability_resolver,
        )
    elif provider_key == "grok":
        runtime = GrokGrpcProviderRuntime(
            client=client,
            provider=provider_key,
            model=model,
            identifiers=identifiers,
            transport=transport,
            streaming=streaming,
            options=options,
            capability_resolver=capability_resolver,
            core=core,
        )
    elif provider_key == "pfn":
        runtime = PfnProviderRuntime(
            client=client,
            provider=provider_key,
            model=model,
            identifiers=identifiers,
            transport=transport,
            streaming=streaming,
            options=options,
            capability_resolver=capability_resolver,
        )
    elif provider_key == "foundry_local":
        runtime = FoundryLocalRuntime(
            client=client,
            provider=provider_key,
            model=model,
            identifiers=identifiers,
            transport=transport,
            streaming=streaming,
            options=_foundry_local_options(options),
            capability_resolver=capability_resolver,
        )
    elif message_api:
        if message_api == "converse":
            # Only these rounds need this module.
            from .converse_runtime import ConverseRuntime as runtime_class
        else:
            runtime_class = ClaudeRuntime
        runtime = runtime_class(
            client=client,
            provider=provider_key,
            model=model,
            identifiers=identifiers,
            transport="chat_completions",
            options=options,
            capability_resolver=capability_resolver,
            call_maybe_thread_fn=call_maybe_thread_fn,
            core=core,
        )
    elif provider_key in GEMINI_PROVIDERS:
        # Only these rounds need this module and its SDK helpers.
        from .gemini_runtime import GeminiRuntime

        runtime = GeminiRuntime(
            client=client,
            provider=provider_key,
            model=model,
            identifiers=identifiers,
            transport="chat_completions",
            streaming=streaming,
            options=options,
            capability_resolver=capability_resolver,
            call_maybe_thread_fn=call_maybe_thread_fn,
            core=core,
            round_state=gemini_state,
        )
    elif provider_key in COLLECTED_CHAT_PROVIDERS:
        runtime = CollectedChatRuntime(
            client=client,
            provider=provider_key,
            model=model,
            identifiers=identifiers,
            transport="chat_completions",
            options=options,
            capability_resolver=capability_resolver,
            call_maybe_thread_fn=call_maybe_thread_fn,
        )
    elif provider_key in REASONING_CHAT_PROVIDERS and transport != "responses":
        runtime = ReasoningChatRuntime(
            client=client,
            provider=provider_key,
            model=model,
            identifiers=identifiers,
            transport="chat_completions",
            streaming=streaming,
            options=options,
            capability_resolver=capability_resolver,
            call_maybe_thread_fn=call_maybe_thread_fn,
        )
    else:
        runtime = OpenAICompatibleRuntime(
            client=client,
            provider=provider_key,
            model=model,
            identifiers=identifiers,
            transport=transport,
            streaming=streaming,
            options=options,
            capability_resolver=capability_resolver,
            call_maybe_thread_fn=(
                call_maybe_thread_fn if provider_key == "deepseek" else None
            ),
        )

    registry = ProviderRuntimeRegistry()
    registry.register(provider_key, runtime)
    return registry


__all__ = ["build_provider_runtime_registry", "supports_provider_runtime"]
