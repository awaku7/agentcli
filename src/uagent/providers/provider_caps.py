"""Provider capability constants for uagent.

Centralises provider-level feature sets so that individual modules
do not need to maintain their own copies of the same lists.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

# All known provider keys. Centralised here to avoid duplication across files.
ALL_PROVIDERS: frozenset[str] = frozenset(
    {
        "azure",
        "openai",
        "meta",
        "bedrock",
        "openrouter",
        "perplexity",
        "ollama",
        "llama_cpp",
        "gemini",
        "vertexai",
        "grok",
        "claude",
        "nvidia",
        "deepseek",
        "zai",
        "alibaba",
        "moonshot",
        "mimo",
        "lmstudio",
        "foundry_local",
        "minimax",
        "sarashina",
        "hf",
        "sakana",
        "sakura",
        "novita",
        "together",
        "vercel",
        "inception",
        "pfn",
        "vllm",
        "muse_inference",
    }
)

# User-facing aliases, such as the Qwen names that route to the existing Alibaba
# Cloud DashScope integration. Keep one canonical key internally so provider-specific
# settings and transports remain consistent.
PROVIDER_ALIASES: dict[str, str] = {
    "qwen": "alibaba",
    "qwen-cloud": "alibaba",
    "qwencloud": "alibaba",
    "muse-inference": "muse_inference",
}


def canonical_provider_name(provider: str | None) -> str:
    """Normalize a provider name and resolve supported aliases."""
    name = (provider or "").strip().lower()
    return PROVIDER_ALIASES.get(name, name)


# Providers for which UAG has an OpenAI-compatible Responses transport.
# Model-level availability is resolved separately through llmcapa.
RESPONSES_PROVIDERS: frozenset[str] = frozenset(
    {
        "openai",
        "meta",
        "azure",
        "bedrock",
        "openrouter",
        "perplexity",
        "ollama",
        "alibaba",
        "lmstudio",
        "foundry_local",
        "sakana",
        "deepseek",
        "vllm",
    }
)


def supports_responses_output_item_replay(provider: str) -> bool:
    """Return whether prior Responses output items may be replayed."""
    return (provider or "").strip().lower() != "meta"


# Meta keeps the Responses session alive after image generation so that a
# follow-up turn can be sent. The others here get the whole conversation with
# every request and comment on the image. Any other provider finishes the round
# after the tool.
_GENERATE_IMAGE_CONTINUATION_PROVIDERS: frozenset[str] = frozenset(
    {
        "claude",
        "deepseek",
        "gemini",
        "meta",
        "mimo",
        "novita",
        "together",
        "vercel",
        "vertexai",
        "zai",
    }
)


def supports_generate_image_continuation(provider: str) -> bool:
    """Return whether image generation may be followed by another LLM turn."""
    return (provider or "").strip().lower() in _GENERATE_IMAGE_CONTINUATION_PROVIDERS


# Chat Completions providers without extensions of their own. UAG asks them for
# one complete reply (no streaming) and sends no reasoning_effort.
COLLECTED_CHAT_PROVIDERS: frozenset[str] = frozenset(
    {"hf", "llama_cpp", "minimax", "sakura"}
)


# Chat Completions providers whose adapter builds the request options itself.
# Their replies are streamed and their reasoning is shown while it arrives.
REASONING_CHAT_PROVIDERS: frozenset[str] = frozenset(
    {"deepseek", "mimo", "novita", "together", "vercel", "zai"}
)


# Providers whose documentation asks for the reasoning of earlier replies in the
# next Chat Completions request. DeepSeek and MiMo answer 400 without it.
REASONING_REPLAY_PROVIDERS: frozenset[str] = frozenset({"deepseek", "mimo", "zai"})


def reasoning_history_fields(provider: str, reasoning: str) -> dict[str, str]:
    """The fields that keep a reply's reasoning in the conversation.

    Hosts show it when they redraw a conversation. ``project_messages_for_provider``
    decides which providers get it back. Sarashina's is an opaque token.
    """
    name = (provider or "").strip().lower()
    if not reasoning:
        return {}
    if name == "sarashina":
        return {"reasoning": reasoning}
    if name in COLLECTED_CHAT_PROVIDERS or name in REASONING_CHAT_PROVIDERS:
        return {"reasoning_content": reasoning}
    return {}


# Provider-specific sampling overrides are metadata, not orchestration logic.
# Keep the environment-variable mapping here so the round runner does not
# need a provider-name if/elif chain.
_TEMPERATURE_ENV_NAMES: dict[str, str] = {
    name: f"UAGENT_{name.upper()}_TEMPERATURE"
    for name in (
        "openai",
        "pfn",
        "azure",
        "openrouter",
        "perplexity",
        "bedrock",
        "nvidia",
        "grok",
        "zai",
        "sakana",
        "sakura",
        "novita",
        "together",
        "vercel",
        "inception",
        "sarashina",
        "vllm",
        "muse_inference",
    )
}


def temperature_env_name(provider: str) -> str | None:
    """Return the provider-specific temperature environment variable."""
    return _TEMPERATURE_ENV_NAMES.get((provider or "").strip().lower())


# Providers that can accept image inputs on the main chat path without
# requiring the OpenAI Responses API.  Each has provider-layer conversion:
# - openai/azure/openrouter: Chat Completions `image_url` parts
# - grok: `build_xai_messages` (`input_image` / `image_url`)
# - claude: Anthropic `image` base64 blocks from `image_url` data URLs
# - gemini/vertexai: `attachments` → Gemini image Parts
# - deepseek: DeepSeek Chat Completions `image_url` parts (vision model only)
# - muse_inference: `image_url` parts, only when images are enabled in settings
#
# Responses-only providers (bedrock, alibaba, ollama, lmstudio, sakana, …)
# remain gated by UAGENT_RESPONSES + RESPONSES_PROVIDERS at the call site.
_CHAT_VISION_FORMATS: dict[str, str] = {
    "openai": "image_url",
    "azure": "image_url",
    "openrouter": "image_url",
    "grok": "image_url",
    "claude": "image_url",
    "gemini": "attachments",
    "vertexai": "attachments",
    "deepseek": "image_url",
    "llama_cpp": "image_url",
    "muse_inference": "image_url",
}


# Structured-output model support belongs to llmcapa. This mapping only records
# wire formats that UAG has an explicit adapter for, so provider names do not
# leak into the shared structured-output orchestration code.
_STRUCTURED_OUTPUT_WIRE_FORMATS: dict[str, frozenset[str]] = {
    **{
        provider: frozenset({"chat_completions", "responses"})
        for provider in (
            "openai",
            "azure",
            "openrouter",
            "perplexity",
            "deepseek",
            "vllm",
        )
    },
    # Sarashina documents response_format/json_schema only on Chat Completions.
    "sarashina": frozenset({"chat_completions"}),
}


def supports_structured_output_wire(provider: str, transport: str) -> bool:
    """Return whether UAG implements native structured output on this wire."""
    name = (provider or "").strip().lower()
    normalized_transport = (transport or "").strip().lower()
    return normalized_transport in _STRUCTURED_OUTPUT_WIRE_FORMATS.get(
        name, frozenset()
    )


# Providers backed by a locally configured endpoint rather than a cloud API key.
LOCAL_ENDPOINT_PROVIDERS: frozenset[str] = frozenset(
    {"ollama", "llama_cpp", "lmstudio", "foundry_local", "vllm", "muse_inference"}
)

CLOUD_CREDENTIAL_PROVIDERS: frozenset[str] = frozenset({"bedrock", "vertexai"})


# Providers that support Fill-in-the-Middle (FIM) code completion.
FIM_SUPPORTED_PROVIDERS: frozenset[str] = frozenset(
    {
        "ollama",
        "deepseek",
    }
)


@dataclass(frozen=True)
class ProviderSpec:
    name: str
    capabilities: frozenset[str]
    supports_tools: bool
    supports_streaming: bool
    supports_vision: bool
    chat_vision_format: str | None = None
    credential_sources: tuple[str, ...] = ()
    cost_hint: str | None = None
    context_limit: int | None = None
    routing_policy: str = "default"
    auth_requirement: str = "api_key"


class ProviderRegistry(Protocol):
    def resolve(self, provider: str, model: str | None = None) -> ProviderSpec: ...

    def list(self) -> tuple[ProviderSpec, ...]: ...


class StaticProviderRegistry:
    """Deterministic provider capability lookup used by runtime and UI code."""

    def resolve(self, provider: str, model: str | None = None) -> ProviderSpec:
        name = canonical_provider_name(provider)
        if name not in ALL_PROVIDERS:
            return ProviderSpec(
                name=name or "unknown",
                capabilities=frozenset({"unknown"}),
                supports_tools=False,
                supports_streaming=False,
                supports_vision=False,
                auth_requirement="unknown",
            )
        capabilities = {"chat", "streaming"}
        if name in LOCAL_ENDPOINT_PROVIDERS:
            auth_requirement = "local_endpoint"
        elif name in CLOUD_CREDENTIAL_PROVIDERS:
            auth_requirement = "cloud_credentials"
        else:
            auth_requirement = "api_key"
        if name in RESPONSES_PROVIDERS:
            capabilities.add("responses")
        chat_vision_format = _CHAT_VISION_FORMATS.get(name)
        if chat_vision_format is not None:
            capabilities.add("vision")
        if name in FIM_SUPPORTED_PROVIDERS:
            capabilities.add("fim")
        if name != "hf":
            capabilities.add("tools")
        return ProviderSpec(
            name=name,
            capabilities=frozenset(capabilities),
            supports_tools="tools" in capabilities,
            supports_streaming=True,
            supports_vision="vision" in capabilities,
            chat_vision_format=chat_vision_format,
            credential_sources=("credential_store", "environment"),
            auth_requirement=auth_requirement,
        )

    def list(self) -> tuple[ProviderSpec, ...]:
        """Return all known provider specifications in deterministic order."""
        return tuple(self.resolve(name) for name in sorted(ALL_PROVIDERS))


DEFAULT_PROVIDER_REGISTRY = StaticProviderRegistry()
