"""Bedrock Messages (InvokeModel) route: opt-in switch, gate, request shape.

The default Bedrock route is the Converse API; the Anthropic Messages
route through AnthropicBedrock is selected only with
UAGENT_BEDROCK_API=messages, mirroring the OpenRouter/DeepSeek opt-ins.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

_BEDROCK_ENV = (
    "UAGENT_BEDROCK_API",
    "UAGENT_BEDROCK_TOOL_SEARCH",
    "UAGENT_BEDROCK_REGION",
    "UAGENT_BEDROCK_BASE_URL",
    "UAGENT_BEDROCK_API_KEY",
    "UAGENT_BEDROCK_DEPNAME",
    "AWS_REGION",
    "AWS_DEFAULT_REGION",
    "AWS_PROFILE",
    "AWS_DEFAULT_PROFILE",
    "AWS_CONFIG_FILE",
    "AWS_SHARED_CREDENTIALS_FILE",
    "UAGENT_EMBEDDING_PROVIDER",
)


def _clear_bedrock_env(monkeypatch) -> None:
    for name in _BEDROCK_ENV:
        monkeypatch.delenv(name, raising=False)


def _spec(name: str) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": f"Description for {name}",
            "parameters": {
                "type": "object",
                "properties": {"value": {"type": "string"}},
                "required": ["value"],
            },
        },
    }


class _Block:
    def __init__(self, block_type: str, **values) -> None:
        self.type = block_type
        for key, value in values.items():
            setattr(self, key, value)


class _Response:
    def __init__(self, content) -> None:
        self.content = content
        self.usage = None
        self.id = "msg_test"


class _Messages:
    def __init__(self, responses) -> None:
        self.responses = iter(responses)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return next(self.responses)


class _Client:
    def __init__(self, responses) -> None:
        self.messages = _Messages(responses)


def _patch_llmcapa(monkeypatch, *, supported, detail) -> None:
    monkeypatch.setattr(
        "uagent.llmcapa_util.supports_feature",
        lambda feature, model, provider, default=None: supported,
    )
    monkeypatch.setattr(
        "uagent.llmcapa_util.get_capability",
        lambda model, provider: SimpleNamespace(tool_search=detail),
    )


_AMAZON_PROFILE = SimpleNamespace(
    execution=("server", "client"),
    api_surfaces=("messages",),
    variants=("regex", "bm25"),
)


# The Amazon profile after llmcapa PR #91: the top level keeps only the
# cross-surface intersection (client execution, no variants) and the
# per-surface detail lives in extra. Modeled on the resolved record for
# anthropic.claude-opus-4-6-v1 in llmcapa main.
_AMAZON_PROFILE_PER_SURFACE = SimpleNamespace(
    execution=("client",),
    api_surfaces=("messages", "responses"),
    variants=None,
    extra={
        "execution_by_surface": {
            "messages": ["server", "client"],
            "responses": ["client"],
        },
        "variants_by_surface": {"messages": ["regex", "bm25"]},
    },
)


# ── Route switch ──────────────────────────────────────────────────────


def test_bedrock_messages_api_is_opt_in(monkeypatch) -> None:
    from uagent.runtime.tool_discovery import provider_messages_api_enabled

    _clear_bedrock_env(monkeypatch)
    assert provider_messages_api_enabled("bedrock") is False

    monkeypatch.setenv("UAGENT_BEDROCK_API", "messages")
    assert provider_messages_api_enabled("bedrock") is True
    monkeypatch.setenv("UAGENT_BEDROCK_API", "anthropic_messages")
    assert provider_messages_api_enabled("bedrock") is True

    # Anything else is not the Messages route.
    monkeypatch.setenv("UAGENT_BEDROCK_API", "responses")
    assert provider_messages_api_enabled("bedrock") is False


def test_bedrock_region_resolution_order(monkeypatch) -> None:
    from uagent.providers.bedrock_api_mode import bedrock_region

    _clear_bedrock_env(monkeypatch)
    assert bedrock_region() == ""

    monkeypatch.setenv("AWS_DEFAULT_REGION", "eu-west-1")
    assert bedrock_region() == "eu-west-1"
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    assert bedrock_region() == "us-east-1"
    monkeypatch.setenv("UAGENT_BEDROCK_REGION", "ap-northeast-1")
    assert bedrock_region() == "ap-northeast-1"


def test_bedrock_region_from_aws_profile_config(monkeypatch, tmp_path) -> None:
    from uagent.providers.bedrock_api_mode import bedrock_region

    _clear_bedrock_env(monkeypatch)
    config_file = tmp_path / "config"
    credentials_file = tmp_path / "credentials"
    monkeypatch.setenv("AWS_CONFIG_FILE", str(config_file))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(credentials_file))

    # No profile configuration anywhere: still empty.
    assert bedrock_region() == ""

    # The default profile's region in the shared config file resolves,
    # mirroring the boto3 session AnthropicBedrock builds.
    config_file.write_text("[default]\nregion = us-west-2\n", encoding="utf-8")
    assert bedrock_region() == "us-west-2"

    # A named profile selected through AWS_PROFILE uses its own section.
    config_file.write_text(
        "[default]\nregion = us-west-2\n\n[profile dev]\nregion = eu-central-1\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("AWS_PROFILE", "dev")
    assert bedrock_region() == "eu-central-1"
    monkeypatch.delenv("AWS_PROFILE")

    # Environment variables keep precedence over the profile.
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    assert bedrock_region() == "us-east-1"
    monkeypatch.delenv("AWS_REGION")

    # The shared credentials file is the remaining fallback.
    config_file.write_text("[default]\n", encoding="utf-8")
    credentials_file.write_text("[default]\nregion = ap-south-1\n", encoding="utf-8")
    assert bedrock_region() == "ap-south-1"


# ── SDK dependency selection ──────────────────────────────────────────


def test_bedrock_sdk_selection_follows_the_route(monkeypatch) -> None:
    from uagent.providers import util_providers

    _clear_bedrock_env(monkeypatch)
    # Converse route (the default): boto3 alone.
    assert util_providers.provider_sdk_module("bedrock") == "boto3"
    assert util_providers.provider_sdk_package("bedrock") == "boto3"
    assert util_providers.provider_sdk_package("bedrock", "boto3") == "boto3"

    # Gateway route: the OpenAI-compatible client and its SDK.
    monkeypatch.setenv("UAGENT_BEDROCK_API", "gateway")
    assert util_providers.provider_sdk_module("bedrock") == "openai"
    assert util_providers.provider_sdk_package("bedrock") == "openai"

    # Messages route: AnthropicBedrock, including its AWS dependencies.
    monkeypatch.setenv("UAGENT_BEDROCK_API", "messages")
    assert util_providers.provider_sdk_module("bedrock") == "anthropic"
    assert util_providers.provider_sdk_package("bedrock") == "anthropic[bedrock]"
    assert (
        util_providers.provider_sdk_package("bedrock", "anthropic")
        == "anthropic[bedrock]"
    )

    # The direct Anthropic Messages routes keep the plain package.
    assert util_providers.provider_sdk_package("claude") == "anthropic"
    assert util_providers.provider_sdk_package("openrouter", "anthropic") == (
        "anthropic"
    )


def test_ensure_provider_dependency_prepares_bedrock_dependencies(
    monkeypatch,
) -> None:
    from uagent import _pip_auto
    from uagent.providers import util_providers

    _clear_bedrock_env(monkeypatch)
    calls = []

    def _fake_install(package_name, module_name=None, **kwargs):
        calls.append((package_name, module_name, kwargs))
        return True

    monkeypatch.setattr(_pip_auto, "install_with_status", _fake_install)

    # Converse route (the default) prepares boto3 on its own, so the
    # lazy install works even when anthropic is never used.
    util_providers._ensure_provider_dependency("bedrock")
    assert calls[-1] == ("boto3", "boto3", {"verify_submodule": None})

    # Gateway route prepares only the OpenAI SDK.
    monkeypatch.setenv("UAGENT_BEDROCK_API", "gateway")
    util_providers._ensure_provider_dependency("bedrock")
    assert calls[-1] == ("openai", "openai", {"verify_submodule": None})

    # Messages route prepares anthropic[bedrock] and verifies boto3, so
    # an anthropic-only install is upgraded instead of passing the check
    # and failing later inside AnthropicBedrock.
    monkeypatch.setenv("UAGENT_BEDROCK_API", "messages")
    util_providers._ensure_provider_dependency("bedrock")
    assert calls[-1] == (
        "anthropic[bedrock]",
        "anthropic",
        {"verify_submodule": "boto3"},
    )


# ── Tool search gate ──────────────────────────────────────────────────


def test_bedrock_messages_variant_uses_llmcapa_amazon_metadata(monkeypatch) -> None:
    from uagent.runtime.tool_discovery import anthropic_messages_tool_search_variant

    _clear_bedrock_env(monkeypatch)
    _patch_llmcapa(monkeypatch, supported=True, detail=_AMAZON_PROFILE)

    assert (
        anthropic_messages_tool_search_variant("bedrock", "anthropic.claude-x")
        == "bm25"
    )
    assert (
        anthropic_messages_tool_search_variant(
            "bedrock", "anthropic.claude-x", configured_mode="regex"
        )
        == "regex"
    )
    assert (
        anthropic_messages_tool_search_variant(
            "bedrock", "anthropic.claude-x", configured_mode="off"
        )
        is None
    )

    # The per-provider switch disables search without touching the route.
    monkeypatch.setenv("UAGENT_BEDROCK_TOOL_SEARCH", "off")
    assert (
        anthropic_messages_tool_search_variant("bedrock", "anthropic.claude-x") is None
    )
    monkeypatch.delenv("UAGENT_BEDROCK_TOOL_SEARCH")

    # Without the dedicated switch, the shared mode switch still applies
    # (the gateway route has always followed it).
    monkeypatch.setenv("UAGENT_GPT54_TOOL_SEARCH", "off")
    assert (
        anthropic_messages_tool_search_variant("bedrock", "anthropic.claude-x") is None
    )
    monkeypatch.delenv("UAGENT_GPT54_TOOL_SEARCH")

    # Unknown capability data fails closed.
    _patch_llmcapa(monkeypatch, supported=None, detail=_AMAZON_PROFILE)
    assert (
        anthropic_messages_tool_search_variant("bedrock", "anthropic.claude-x") is None
    )
    _patch_llmcapa(monkeypatch, supported=True, detail=None)
    assert (
        anthropic_messages_tool_search_variant("bedrock", "anthropic.claude-x") is None
    )


def test_bedrock_messages_variant_requires_server_on_messages(monkeypatch) -> None:
    from uagent.runtime.tool_discovery import anthropic_messages_tool_search_variant

    _clear_bedrock_env(monkeypatch)
    _patch_llmcapa(
        monkeypatch,
        supported=True,
        detail=SimpleNamespace(
            execution=("client",), api_surfaces=("messages",), variants=("bm25",)
        ),
    )
    assert (
        anthropic_messages_tool_search_variant("bedrock", "anthropic.claude-x") is None
    )
    _patch_llmcapa(
        monkeypatch,
        supported=True,
        detail=SimpleNamespace(
            execution=("server",), api_surfaces=("responses",), variants=("bm25",)
        ),
    )
    assert (
        anthropic_messages_tool_search_variant("bedrock", "anthropic.claude-x") is None
    )


def test_bedrock_messages_variant_accepts_per_surface_profile(monkeypatch) -> None:
    # The post-PR-#91 Amazon profile: server execution and the variants
    # are recorded per surface in extra, not at the top level. The gate
    # must find the Messages evidence there.
    from uagent.runtime.tool_discovery import anthropic_messages_tool_search_variant

    _clear_bedrock_env(monkeypatch)
    _patch_llmcapa(monkeypatch, supported=True, detail=_AMAZON_PROFILE_PER_SURFACE)

    assert (
        anthropic_messages_tool_search_variant("bedrock", "anthropic.claude-x")
        == "bm25"
    )
    assert (
        anthropic_messages_tool_search_variant(
            "bedrock", "anthropic.claude-x", configured_mode="regex"
        )
        == "regex"
    )
    assert (
        anthropic_messages_tool_search_variant(
            "bedrock", "anthropic.claude-x", configured_mode="off"
        )
        is None
    )

    # The same evidence in dict form resolves identically.
    _patch_llmcapa(
        monkeypatch,
        supported=True,
        detail={
            "execution": ["client"],
            "api_surfaces": ["messages", "responses"],
            "variants": None,
            "extra": {
                "execution_by_surface": {
                    "messages": ["server", "client"],
                    "responses": ["client"],
                },
                "variants_by_surface": {"messages": ["regex", "bm25"]},
            },
        },
    )
    assert (
        anthropic_messages_tool_search_variant("bedrock", "anthropic.claude-x")
        == "bm25"
    )


def test_bedrock_messages_variant_per_surface_record_wins(monkeypatch) -> None:
    # A per-surface Messages record is authoritative: when it lacks
    # server execution, the gate stays closed even if the top level
    # still lists server.
    from uagent.runtime.tool_discovery import anthropic_messages_tool_search_variant

    _clear_bedrock_env(monkeypatch)
    _patch_llmcapa(
        monkeypatch,
        supported=True,
        detail=SimpleNamespace(
            execution=("server", "client"),
            api_surfaces=("messages", "responses"),
            variants=("regex", "bm25"),
            extra={
                "execution_by_surface": {
                    "messages": ["client"],
                    "responses": ["client"],
                },
                "variants_by_surface": {"messages": ["regex", "bm25"]},
            },
        ),
    )
    assert (
        anthropic_messages_tool_search_variant("bedrock", "anthropic.claude-x") is None
    )

    # Same for variants: an empty per-surface Messages variant list
    # closes the gate even when the top level still lists variants.
    _patch_llmcapa(
        monkeypatch,
        supported=True,
        detail=SimpleNamespace(
            execution=("server", "client"),
            api_surfaces=("messages",),
            variants=("regex", "bm25"),
            extra={
                "execution_by_surface": {"messages": ["server", "client"]},
                "variants_by_surface": {"messages": []},
            },
        ),
    )
    assert (
        anthropic_messages_tool_search_variant("bedrock", "anthropic.claude-x") is None
    )


def test_bedrock_messages_variant_per_surface_fallback_and_absence(
    monkeypatch,
) -> None:
    from uagent.runtime.tool_discovery import anthropic_messages_tool_search_variant

    _clear_bedrock_env(monkeypatch)
    # A by-surface map with no Messages entry leaves the top-level
    # record in charge.
    _patch_llmcapa(
        monkeypatch,
        supported=True,
        detail=SimpleNamespace(
            execution=("server", "client"),
            api_surfaces=("messages", "responses"),
            variants=("regex", "bm25"),
            extra={"execution_by_surface": {"responses": ["client"]}},
        ),
    )
    assert (
        anthropic_messages_tool_search_variant("bedrock", "anthropic.claude-x")
        == "bm25"
    )

    # No per-surface detail and a client-only top level (the new
    # profile shape with its extra missing) provides no Messages
    # evidence: the gate stays closed.
    _patch_llmcapa(
        monkeypatch,
        supported=True,
        detail=SimpleNamespace(
            execution=("client",),
            api_surfaces=("messages", "responses"),
            variants=None,
        ),
    )
    assert (
        anthropic_messages_tool_search_variant("bedrock", "anthropic.claude-x") is None
    )


def test_bedrock_messages_variant_real_llmcapa_record() -> None:
    # Uses the installed llmcapa catalog (>= 0.6.22): the Amazon profile
    # documents InvokeModel Messages tool search for current Claude models.
    from uagent.runtime.tool_discovery import anthropic_messages_tool_search_variant

    assert (
        anthropic_messages_tool_search_variant("bedrock", "anthropic.claude-sonnet-5-5")
        == "bm25"
    )
    # Regional inference-profile aliases resolve to the same record.
    assert (
        anthropic_messages_tool_search_variant(
            "bedrock", "us.anthropic.claude-sonnet-5-5"
        )
        == "bm25"
    )
    # A catalogued model without a tool_search record fails closed.
    assert (
        anthropic_messages_tool_search_variant(
            "bedrock", "anthropic.claude-3-haiku-20240307-v1:0"
        )
        is None
    )
    assert anthropic_messages_tool_search_variant("bedrock", "no-such-model") is None


def test_bedrock_messages_variant_real_llmcapa_openai_model_closed() -> None:
    # The Amazon tool_search profile is provider-level, so with a full
    # model ID an OpenAI model on Bedrock carries the same Messages
    # evidence as the Claude models. OpenAI models are never served
    # through InvokeModel Messages; the model's own
    # supports_responses_api flag (True for the OpenAI family) keeps
    # this gate closed for them.
    from uagent.runtime.tool_discovery import anthropic_messages_tool_search_variant

    assert (
        anthropic_messages_tool_search_variant("bedrock", "openai.gpt-5.6-sol") is None
    )


def test_bedrock_messages_variant_rejects_openai_family_record(monkeypatch) -> None:
    # Same family check against a mocked record: full Messages evidence
    # plus supports_responses_api=True yields no variant.
    from uagent.runtime.tool_discovery import anthropic_messages_tool_search_variant

    _clear_bedrock_env(monkeypatch)
    monkeypatch.setattr(
        "uagent.llmcapa_util.supports_feature",
        lambda feature, model, provider, default=None: True,
    )
    monkeypatch.setattr(
        "uagent.llmcapa_util.get_capability",
        lambda model, provider: SimpleNamespace(
            tool_search=_AMAZON_PROFILE_PER_SURFACE, supports_responses_api=True
        ),
    )
    assert (
        anthropic_messages_tool_search_variant("bedrock", "openai.gpt-5.6-sol") is None
    )


def test_bedrock_variant_from_environment_requires_opt_in(monkeypatch) -> None:
    from uagent.runtime.tool_discovery import (
        anthropic_messages_tool_search_variant_from_environment,
    )

    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_PROVIDER", "bedrock")
    monkeypatch.setenv("UAGENT_BEDROCK_DEPNAME", "anthropic.claude-sonnet-5-5")

    # The llmcapa record alone never enables the Messages route.
    assert anthropic_messages_tool_search_variant_from_environment() is None

    monkeypatch.setenv("UAGENT_BEDROCK_API", "messages")
    assert anthropic_messages_tool_search_variant_from_environment() == "bm25"


def test_bedrock_responses_discovery_stays_fail_closed(monkeypatch) -> None:
    # resolve_tool_discovery governs the Responses route only; even with
    # the Messages opt-in set it must never claim native search there.
    from uagent.runtime.tool_discovery import (
        ToolDiscoveryMode,
        resolve_tool_discovery,
    )

    _clear_bedrock_env(monkeypatch)
    for api_value in (None, "messages"):
        if api_value is None:
            monkeypatch.delenv("UAGENT_BEDROCK_API", raising=False)
        else:
            monkeypatch.setenv("UAGENT_BEDROCK_API", api_value)
        decision = resolve_tool_discovery(
            provider="bedrock",
            depname="anthropic.claude-sonnet-5-5",
            use_responses_api=True,
            configured_mode="native",
        )
        assert decision.mode is ToolDiscoveryMode.SELECTED_SCHEMAS
        assert decision.reason == "tool_search_unavailable"


# ── Request shape through the shared Messages builder ─────────────────


def test_bedrock_messages_request_defers_and_passes_model_through(
    monkeypatch,
) -> None:
    from uagent import tools
    from uagent.providers import llm_claude
    from uagent.runtime import execution_broker, tool_discovery

    _clear_bedrock_env(monkeypatch)
    all_specs = [
        _spec(name)
        for name in (
            "human_ask",
            "calculator",
            "fetch_url",
            "search_web",
            "python_exec",
            "tool_catalog",
            "tool_load",
            "unload_tool",
            "local_tool_a",
            "local_tool_b",
        )
    ]
    monkeypatch.setattr(tools, "get_tool_specs", lambda: all_specs)
    monkeypatch.setattr(
        tool_discovery,
        "anthropic_messages_tool_search_variant",
        lambda *_a, **_k: "bm25",
    )
    monkeypatch.setattr(execution_broker, "computer_use_allowed", lambda: False)
    monkeypatch.setattr(
        execution_broker, "is_computer_use_tool_spec", lambda _spec: False
    )

    server_use = _Block(
        "server_tool_use",
        id="srvtoolu_search",
        name="tool_search_tool_bm25",
        input={"query": "find the local tool"},
    )
    search_result = _Block(
        "tool_search_tool_result",
        tool_use_id="srvtoolu_search",
        content={
            "type": "tool_search_tool_search_result",
            "tool_references": [
                {"type": "tool_reference", "tool_name": "local_tool_a"}
            ],
        },
    )
    local_use = _Block(
        "tool_use", id="toolu_local", name="local_tool_a", input={"value": "x"}
    )
    client = _Client(
        [
            _Response(
                [
                    _Block("text", text="I found a tool."),
                    server_use,
                    search_result,
                    local_use,
                ]
            )
        ]
    )
    core = SimpleNamespace(context_tool_specs=[_spec("context_limited_tool")])

    assistant_text, calls = llm_claude.claude_chat_with_tools(
        client,
        "us.anthropic.claude-sonnet-5-5",
        [{"role": "user", "content": "do it"}],
        provider="bedrock",
        core=core,
    )

    request = client.messages.calls[0]
    # The Bedrock model ID is sent unchanged (inference profile included).
    assert request["model"] == "us.anthropic.claude-sonnet-5-5"
    request_tools = request["tools"]
    assert request_tools[0] == {
        "type": "tool_search_tool_bm25_20251119",
        "name": "tool_search_tool_bm25",
    }
    function_tools = {item["name"]: item for item in request_tools[1:]}
    assert function_tools["local_tool_a"]["defer_loading"] is True
    assert function_tools["local_tool_b"]["defer_loading"] is True
    assert "defer_loading" not in function_tools["human_ask"]
    assert [call["function"]["name"] for call in calls] == ["local_tool_a"]
    assert assistant_text == "I found a tool."

    # Direct-Anthropic-only features stay off on the Bedrock route: no
    # prompt-cache directives anywhere in the request.
    assert "cache_control" not in request
    assert all("cache_control" not in tool for tool in request_tools)
    assert all(
        "cache_control" not in block
        for block in request.get("system", [])
        if isinstance(block, dict)
    )

    # Server search blocks are retained for verbatim replay.
    assert [block["type"] for block in core._last_claude_content_blocks] == [
        "text",
        "server_tool_use",
        "tool_search_tool_result",
        "tool_use",
    ]


def test_bedrock_messages_request_without_search_sends_selected_specs(
    monkeypatch,
) -> None:
    from uagent import tools
    from uagent.providers import llm_claude
    from uagent.runtime import tool_discovery

    _clear_bedrock_env(monkeypatch)
    monkeypatch.setattr(tools, "get_tool_specs", lambda: [_spec("full_catalog_tool")])
    monkeypatch.setattr(
        tool_discovery, "anthropic_messages_tool_search_variant", lambda *_a, **_k: None
    )
    client = _Client([_Response([_Block("text", text="ok")])])
    core = SimpleNamespace(context_tool_specs=[_spec("selected_tool")])

    llm_claude.claude_chat_with_tools(
        client,
        "anthropic.claude-sonnet-5-5",
        [{"role": "user", "content": "hello"}],
        provider="bedrock",
        core=core,
    )
    request_tools = client.messages.calls[0]["tools"]
    assert [tool["name"] for tool in request_tools] == ["selected_tool"]
    assert all("defer_loading" not in tool for tool in request_tools)


# ── Client creation ───────────────────────────────────────────────────


def _patch_make_client_basics(monkeypatch, *, provider: str, model: str) -> None:
    from uagent.providers import util_providers

    monkeypatch.setattr(util_providers, "detect_provider", lambda: provider)
    monkeypatch.setattr(util_providers, "get_model_name", lambda: model)
    monkeypatch.setattr(util_providers, "_ensure_provider_dependency", lambda _p: None)


def test_make_client_bedrock_messages_route_builds_anthropic_bedrock(
    monkeypatch,
) -> None:
    from uagent.providers import util_providers

    _clear_bedrock_env(monkeypatch)
    _patch_make_client_basics(
        monkeypatch, provider="bedrock", model="anthropic.claude-sonnet-5-5"
    )
    constructed = []
    monkeypatch.setattr(
        util_providers,
        "_make_anthropic_bedrock_client",
        lambda **kwargs: constructed.append(kwargs) or "bedrock-messages-client",
    )
    monkeypatch.setenv("UAGENT_BEDROCK_API", "messages")
    monkeypatch.setenv("UAGENT_BEDROCK_REGION", "ap-northeast-1")
    core = SimpleNamespace(get_env_url=lambda _name, default=None: default)

    provider, client, model = util_providers.make_client(core)

    assert (provider, client, model) == (
        "bedrock",
        "bedrock-messages-client",
        "anthropic.claude-sonnet-5-5",
    )
    assert constructed == [{"region": "ap-northeast-1", "core": core}]

    # AWS_REGION is the fallback when UAG's own setting is absent.
    monkeypatch.delenv("UAGENT_BEDROCK_REGION")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    util_providers.make_client(core)
    assert constructed[-1] == {"region": "us-east-1", "core": core}


def test_anthropic_bedrock_client_passes_configured_api_key(monkeypatch) -> None:
    import anthropic

    from uagent.providers import util_providers

    _clear_bedrock_env(monkeypatch)
    constructed = []

    class _FakeAnthropicBedrock:
        def __init__(self, **kwargs):
            constructed.append(kwargs)

    monkeypatch.setattr(anthropic, "AnthropicBedrock", _FakeAnthropicBedrock)
    monkeypatch.setenv("UAGENT_BEDROCK_API_KEY", "test-bedrock-key")
    core = SimpleNamespace(credential_store=SimpleNamespace(get=lambda name: None))

    client = util_providers._make_anthropic_bedrock_client(
        region="us-east-1", core=core
    )

    assert isinstance(client, _FakeAnthropicBedrock)
    assert constructed[0]["aws_region"] == "us-east-1"
    assert constructed[0]["api_key"] == "test-bedrock-key"


def test_anthropic_bedrock_client_without_key_uses_aws_chain(monkeypatch) -> None:
    import anthropic

    from uagent.providers import util_providers

    _clear_bedrock_env(monkeypatch)
    constructed = []

    class _FakeAnthropicBedrock:
        def __init__(self, **kwargs):
            constructed.append(kwargs)

    monkeypatch.setattr(anthropic, "AnthropicBedrock", _FakeAnthropicBedrock)
    core = SimpleNamespace(credential_store=SimpleNamespace(get=lambda name: None))

    util_providers._make_anthropic_bedrock_client(region="", core=core)

    assert "api_key" not in constructed[0]
    assert "aws_region" not in constructed[0]


def test_make_client_bedrock_gateway_route_stays_gateway(monkeypatch) -> None:
    from uagent.providers import util_providers

    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_BEDROCK_API", "gateway")
    _patch_make_client_basics(
        monkeypatch, provider="bedrock", model="openai.gpt-oss-120b"
    )
    monkeypatch.setattr(
        util_providers,
        "_provider_api_key",
        lambda _core, _provider: "gw-key",
    )

    def _fail_bedrock_client(**_kwargs):  # pragma: no cover - guard
        raise AssertionError("AnthropicBedrock must not be built on the gateway route")

    monkeypatch.setattr(
        util_providers, "_make_anthropic_bedrock_client", _fail_bedrock_client
    )

    created = {}

    class _FakeOpenAI:
        def __init__(self, **kwargs) -> None:
            created.update(kwargs)

    monkeypatch.setattr("openai.OpenAI", _FakeOpenAI)
    core = SimpleNamespace(
        get_env_url=lambda _name, default=None: "https://gateway.example/v1"
    )

    provider, client, model = util_providers.make_client(core)

    assert provider == "bedrock"
    assert isinstance(client, _FakeOpenAI)
    assert model == "openai.gpt-oss-120b"
    assert created["base_url"] == "https://gateway.example/v1"
    assert created["api_key"] == "gw-key"


# ── Round dispatch ────────────────────────────────────────────────────


def _legacy_round_kwargs(**overrides):
    kwargs = {
        "client": object(),
        "depname": "anthropic.claude-sonnet-5-5",
        "call_messages": [{"role": "user", "content": "hi"}],
        "messages": [],
        "gemini_cache_name": None,
        "core": SimpleNamespace(_last_claude_content_blocks=None),
        "make_client_fn": lambda core: (None, None, None),
        "call_maybe_thread_fn": lambda fn: fn(),
        "append_result_to_outfile_fn": lambda *_a, **_k: None,
        "try_open_images_from_text_fn": lambda *_a, **_k: None,
        "empty_no_tool_rounds": 0,
        "empty_no_tool_max": 3,
        "tr_cfg": None,
        "use_responses_api": False,
        "stream_responses": False,
        "send_tools_this_round": True,
        "max_retries_429": 0,
        "retry_base": 0.0,
        "retry_cap": 0.0,
        "judgment_mode": False,
        "interrupt_cleanup_fn": lambda _core: None,
        "translate_assistant_fn": lambda *, assistant_text, **_k: assistant_text,
        "should_keep_assistant_message_fn": lambda _text, _calls: False,
        "append_assistant_message_fn": lambda **_k: None,
        "handle_empty_no_tool_fn": lambda **_k: ("break", 0),
        "emit_final_answer_fn": lambda **_k: None,
    }
    kwargs.update(overrides)
    return kwargs


def test_legacy_claude_round_bedrock_gate(monkeypatch) -> None:
    from uagent.runtime import legacy_claude_round

    _clear_bedrock_env(monkeypatch)
    # Converse (default) mode: the Claude round does not own Bedrock.
    assert (
        legacy_claude_round.run_legacy_claude_round(
            provider="bedrock", **_legacy_round_kwargs()
        )
        is None
    )

    monkeypatch.setenv("UAGENT_BEDROCK_API", "messages")
    dispatched = []

    def _fake_call(**kwargs):
        dispatched.append(kwargs)
        return True, kwargs["client"], "done", []

    monkeypatch.setattr(legacy_claude_round, "call_legacy_claude_round", _fake_call)
    result = legacy_claude_round.run_legacy_claude_round(
        provider="bedrock", **_legacy_round_kwargs()
    )

    assert dispatched and dispatched[0]["provider"] == "bedrock"
    assert result is not None
    assert result[0] == "break"
    assert result[4] == "done"


def test_legacy_registry_bedrock_falls_through_on_gateway_route(monkeypatch) -> None:
    from uagent.runtime.legacy_round_registry import run_legacy_provider_round

    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_BEDROCK_API", "gateway")
    assert (
        run_legacy_provider_round(provider="bedrock", **_legacy_round_kwargs()) is None
    )


# ── Startup env validation ────────────────────────────────────────────


def test_env_validate_bedrock_gateway_route_requirements(monkeypatch) -> None:
    from uagent.env_validate import validate_startup_env

    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_PROVIDER", "bedrock")
    monkeypatch.setenv("UAGENT_BEDROCK_API", "gateway")

    _provider, missing, warnings = validate_startup_env()
    names = {item.name for item in missing}
    assert "UAGENT_BEDROCK_BASE_URL" in names
    assert "UAGENT_BEDROCK_API_KEY" in names
    assert not warnings


def test_env_validate_bedrock_messages_route_requires_region_only(
    monkeypatch, tmp_path
) -> None:
    from uagent.env_validate import validate_startup_env

    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_PROVIDER", "bedrock")
    monkeypatch.setenv("UAGENT_BEDROCK_API", "messages")

    _provider, missing, _warnings = validate_startup_env()
    names = {item.name for item in missing}
    assert "UAGENT_BEDROCK_REGION" in names
    assert "UAGENT_BEDROCK_BASE_URL" not in names
    assert "UAGENT_BEDROCK_API_KEY" not in names

    # A standard AWS region variable satisfies the requirement.
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    _provider, missing, _warnings = validate_startup_env()
    assert not any(item.name.startswith("UAGENT_BEDROCK") for item in missing)

    # A region configured only in the AWS profile satisfies it too:
    # AnthropicBedrock resolves the profile region through boto3, so
    # validation must not exit before client construction.
    monkeypatch.delenv("AWS_REGION")
    config_file = tmp_path / "config"
    config_file.write_text("[default]\nregion = us-west-2\n", encoding="utf-8")
    monkeypatch.setenv("AWS_CONFIG_FILE", str(config_file))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "credentials"))
    _provider, missing, _warnings = validate_startup_env()
    assert not any(item.name.startswith("UAGENT_BEDROCK") for item in missing)


def test_env_validate_bedrock_unknown_api_value_warns(monkeypatch) -> None:
    from uagent.env_validate import validate_startup_env

    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_PROVIDER", "bedrock")
    monkeypatch.setenv("UAGENT_BEDROCK_API", "mesages")  # typo
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("UAGENT_BEDROCK_BASE_URL", "https://gateway.example/v1")
    monkeypatch.setenv("UAGENT_BEDROCK_API_KEY", "gw-key")

    _provider, missing, warnings = validate_startup_env()
    assert not missing
    assert any("UAGENT_BEDROCK_API" in warning for warning in warnings)


# ── Auxiliary callers follow the Messages transport ───────────────────


def _chat_client(text: str):
    response = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
        usage=None,
    )
    return SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=lambda **kwargs: response)
        )
    )


def test_sub_agent_single_round_uses_messages_on_bedrock_messages_route(
    monkeypatch,
) -> None:
    from uagent.tools.sub_agent_tool import SubAgentRunner

    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_BEDROCK_API", "messages")
    client = _Client([_Response([_Block("text", text="sub-answer")])])

    text, _usage = SubAgentRunner()._call_llm_single_round(
        "bedrock", client, "us.anthropic.claude-test", "sys", "user", 0
    )

    assert text == "sub-answer"
    assert client.messages.calls[0]["model"] == "us.anthropic.claude-test"


def test_sub_agent_single_round_uses_chat_on_bedrock_gateway_route(
    monkeypatch,
) -> None:
    from uagent.tools.sub_agent_tool import SubAgentRunner

    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_BEDROCK_API", "gateway")
    client = _chat_client("gateway-answer")

    text, _usage = SubAgentRunner()._call_llm_single_round(
        "bedrock", client, "bedrock-gateway-model", "sys", "user", 0
    )

    assert text == "gateway-answer"


def test_sub_agent_multi_turn_with_tools_stays_off_native_chat_on_messages_route(
    monkeypatch,
) -> None:
    from uagent.tools.sub_agent_tool import SubAgentRunner

    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_BEDROCK_API", "messages")
    client = _Client([_Response([_Block("text", text="multi-answer")])])

    raw, _retries, _usage, _evidence = SubAgentRunner()._run_llm_multi_turn(
        None,
        "bedrock",
        client,
        "us.anthropic.claude-test",
        "sys",
        "user",
        0,
        0,
        "",
        "read_only",
        3,
    )

    assert raw == "multi-answer"
    assert client.messages.calls


def test_profile_simple_text_uses_messages_on_bedrock_messages_route(
    monkeypatch,
) -> None:
    from uagent.profile_manager import _llm_simple_text

    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_BEDROCK_API", "messages")
    client = _Client([_Response([_Block("text", text="profile-answer")])])

    out = _llm_simple_text(
        provider="bedrock",
        client=client,
        model_name="us.anthropic.claude-test",
        system_prompt="sys",
        user_prompt="user",
    )

    assert out == "profile-answer"
    assert client.messages.calls


def test_profile_simple_text_uses_chat_on_bedrock_gateway_route(monkeypatch) -> None:
    from uagent.profile_manager import _llm_simple_text

    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_BEDROCK_API", "gateway")
    client = _chat_client("gateway-profile")

    out = _llm_simple_text(
        provider="bedrock",
        client=client,
        model_name="bedrock-gateway-model",
        system_prompt="sys",
        user_prompt="user",
    )

    assert out == "gateway-profile"


class _StrictMessages:
    """Messages surface with the anthropic 2.x SDK signature.

    The real ``Messages.create`` (incl. ``AnthropicBedrock``) has no
    ``temperature`` parameter and no ``**kwargs``, so passing one raises
    ``TypeError`` before any request is made.
    """

    def __init__(self, responses) -> None:
        self.responses = iter(responses)
        self.calls = []

    def create(self, *, model, max_tokens, messages, system=None, timeout=None):
        self.calls.append(
            {
                "model": model,
                "max_tokens": max_tokens,
                "messages": messages,
                "system": system,
                "timeout": timeout,
            }
        )
        return next(self.responses)


class _StrictClient:
    def __init__(self, responses) -> None:
        self.messages = _StrictMessages(responses)


def test_sub_agent_single_round_omits_temperature_for_strict_sdk_signature(
    monkeypatch,
) -> None:
    from uagent.tools.sub_agent_tool import SubAgentRunner

    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_BEDROCK_API", "messages")
    client = _StrictClient([_Response([_Block("text", text="sub-strict")])])

    text, _usage = SubAgentRunner()._call_llm_single_round(
        "bedrock", client, "us.anthropic.claude-test", "sys", "user", 0
    )

    assert text == "sub-strict"
    assert client.messages.calls[0]["model"] == "us.anthropic.claude-test"


def test_profile_simple_text_omits_temperature_for_strict_sdk_signature(
    monkeypatch,
) -> None:
    from uagent.profile_manager import _llm_simple_text

    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_BEDROCK_API", "messages")
    client = _StrictClient([_Response([_Block("text", text="profile-strict")])])

    out = _llm_simple_text(
        provider="bedrock",
        client=client,
        model_name="us.anthropic.claude-test",
        system_prompt="sys",
        user_prompt="user",
    )

    assert out == "profile-strict"
    assert client.messages.calls


def test_skill_object_single_round_omits_temperature_for_strict_sdk_signature(
    monkeypatch,
) -> None:
    from uagent.runtime.skill_object_executor import _call_single_round

    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_BEDROCK_API", "messages")
    client = _StrictClient([_Response([_Block("text", text="skill-strict")])])

    out = _call_single_round(
        "bedrock", client, "us.anthropic.claude-test", "sys", "user", 0
    )

    assert out == "skill-strict"
    assert client.messages.calls


def test_auxiliary_messages_calls_keep_temperature_when_signature_accepts_it(
    monkeypatch,
) -> None:
    from uagent.profile_manager import _llm_simple_text
    from uagent.tools.sub_agent_tool import SubAgentRunner

    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_BEDROCK_API", "messages")

    sub_client = _Client([_Response([_Block("text", text="sub-answer")])])
    SubAgentRunner()._call_llm_single_round(
        "bedrock", sub_client, "us.anthropic.claude-test", "sys", "user", 0
    )
    assert sub_client.messages.calls[0].get("temperature") == 0.2

    profile_client = _Client([_Response([_Block("text", text="profile-answer")])])
    _llm_simple_text(
        provider="bedrock",
        client=profile_client,
        model_name="us.anthropic.claude-test",
        system_prompt="sys",
        user_prompt="user",
    )
    assert profile_client.messages.calls[0].get("temperature") == 0.0


def test_history_summary_uses_messages_on_bedrock_messages_route(monkeypatch) -> None:
    from uagent import core
    from uagent import llm_message_helpers as lmh

    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_BEDROCK_API", "messages")
    monkeypatch.setattr(
        "uagent.providers.util_providers.detect_provider", lambda: "bedrock"
    )
    seen: dict = {}

    def fake_claude_chat_with_tools(**kwargs):
        seen.update(kwargs)
        return "BEDROCK_HISTORY_SUMMARY", []

    monkeypatch.setattr(
        "uagent.providers.llm_claude.claude_chat_with_tools",
        fake_claude_chat_with_tools,
    )
    messages: list[dict] = [{"role": "system", "content": "SYSTEM_PROMPT"}]
    for i in range(6):
        messages.append({"role": "user", "content": f"user-{i} fact-{i}"})
        messages.append({"role": "assistant", "content": f"assistant-{i} answer-{i}"})
    client = _Client([])

    out = core.compress_history_with_llm(
        client=client,
        depname="us.anthropic.claude-test",
        messages=messages,
        keep_last=4,
        use_responses_api=False,
    )

    assert seen.get("provider") == "bedrock"
    summaries = [m for m in out if lmh._is_history_summary_message(m)]
    assert len(summaries) == 1
    assert "BEDROCK_HISTORY_SUMMARY" in summaries[0]["content"]


def test_bedrock_messages_route_allows_chat_vision_with_image_url_parts(
    monkeypatch, tmp_path
) -> None:
    """Images ride the Messages route as image_url parts, not input_image.

    Without this, chat vision was gated off unless UAGENT_RESPONSES was
    set, and with it set the parts were Responses-shaped input_image
    items the Messages adapter silently drops.
    """
    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_BEDROCK_API", "messages")
    from uagent.util_image import (
        build_multimodal_user_message,
        provider_allows_chat_vision,
    )

    assert provider_allows_chat_vision(
        "bedrock", use_responses_api=False, model_id="us.anthropic.claude-test"
    )
    png = tmp_path / "x.png"
    png.write_bytes(
        bytes.fromhex(
            "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
            "1f15c4890000000a49444154789c6360000000020001e221bc3300000000"
            "49454e44ae426082"
        )
    )
    msg = build_multimodal_user_message(
        "look", [str(png)], provider="bedrock", use_responses_api=True
    )
    kinds = [part["type"] for part in msg["content"]]
    assert kinds == ["text", "image_url"]


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))
