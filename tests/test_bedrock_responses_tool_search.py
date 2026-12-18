"""Bedrock Responses route: client-executed tool search on official endpoints.

The gateway Bedrock route (UAGENT_BEDROCK_API=gateway) accepts any
OpenAI-compatible gateway base URL. Client-executed tool search runs
only when the configured endpoint is Bedrock's official Responses
endpoint (bedrock-runtime / bedrock-mantle, or the explicit opt-in) AND
llmcapa records client execution on the Responses surface for the
model. Everything else keeps the #753 fail-closed selected-schemas
behavior.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

_BEDROCK_ENV = (
    "UAGENT_BEDROCK_API",
    "UAGENT_BEDROCK_TOOL_SEARCH",
    "UAGENT_BEDROCK_BASE_URL",
    "UAGENT_BEDROCK_OFFICIAL_ENDPOINT",
    "UAGENT_GPT54_TOOL_SEARCH",
)

_RUNTIME_URL = "https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1"
_MANTLE_URL = "https://bedrock-mantle.us-east-1.api.aws/openai/v1"


def _clear_bedrock_env(monkeypatch) -> None:
    for name in _BEDROCK_ENV:
        monkeypatch.delenv(name, raising=False)
    # This file covers the gateway route; pin it explicitly now that
    # Converse is the default Bedrock route. Tests for other routes set
    # UAGENT_BEDROCK_API again after clearing.
    monkeypatch.setenv("UAGENT_BEDROCK_API", "gateway")


def _spec(name: str) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": f"{name} description",
            "parameters": {"type": "object", "properties": {}},
        },
    }


def _patch_llmcapa(monkeypatch, *, supported, detail, responses_api=True) -> None:
    monkeypatch.setattr(
        "uagent.llmcapa_util.supports_feature",
        lambda feature, model, provider, default=None: supported,
    )
    monkeypatch.setattr(
        "uagent.llmcapa_util.get_capability",
        lambda model, provider: SimpleNamespace(
            tool_search=detail, supports_responses_api=responses_api
        ),
    )


# The Amazon profile after llmcapa PR #91: top-level execution is
# client-only and per-surface execution lives in extra.
_RESPONSES_PROFILE = SimpleNamespace(
    execution=("client",),
    api_surfaces=("messages", "responses"),
    extra={
        "execution_by_surface": {
            "messages": ["server", "client"],
            "responses": ["client"],
        },
    },
)

# The Amazon profile as shipped before llmcapa 0.6.22: Claude
# Messages evidence only, no Responses surface.
_MESSAGES_ONLY_PROFILE = SimpleNamespace(
    execution=("server", "client"),
    api_surfaces=("messages",),
    variants=("regex", "bm25"),
)


def _gate(
    monkeypatch, *, supported=True, detail=_RESPONSES_PROFILE, responses_api=True
):
    _patch_llmcapa(
        monkeypatch, supported=supported, detail=detail, responses_api=responses_api
    )
    from uagent.runtime.tool_discovery import bedrock_responses_tool_search_enabled

    return bedrock_responses_tool_search_enabled


# ── Endpoint identity ────────────────────────────────────────────────


def test_official_endpoint_accepts_bedrock_runtime_and_mantle_hosts() -> None:
    from uagent.providers.bedrock_api_mode import bedrock_official_responses_endpoint

    assert bedrock_official_responses_endpoint(_RUNTIME_URL) is True
    assert bedrock_official_responses_endpoint(_MANTLE_URL) is True
    assert (
        bedrock_official_responses_endpoint(
            "https://bedrock-runtime-fips.eu-west-1.amazonaws.com"
        )
        is True
    )


def test_official_endpoint_rejects_gateways_and_lookalike_hosts() -> None:
    from uagent.providers.bedrock_api_mode import bedrock_official_responses_endpoint

    assert (
        bedrock_official_responses_endpoint("https://gateway.example.com/v1") is False
    )
    assert (
        bedrock_official_responses_endpoint(
            "https://bedrock-runtime.us-east-1.amazonaws.com.evil.example"
        )
        is False
    )
    assert (
        bedrock_official_responses_endpoint("https://evil-bedrock-runtime.com") is False
    )
    assert bedrock_official_responses_endpoint("") is False
    assert bedrock_official_responses_endpoint(None) is False


def test_official_endpoint_opt_in_env(monkeypatch) -> None:
    _clear_bedrock_env(monkeypatch)
    from uagent.providers.bedrock_api_mode import bedrock_official_responses_endpoint

    monkeypatch.setenv("UAGENT_BEDROCK_OFFICIAL_ENDPOINT", "1")
    assert bedrock_official_responses_endpoint("https://proxy.example.com/v1") is True


# ── Gate ─────────────────────────────────────────────────────────────


def test_gate_accepts_responses_profile_on_official_endpoint(monkeypatch) -> None:
    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_BEDROCK_BASE_URL", _RUNTIME_URL)
    gate = _gate(monkeypatch)
    assert gate("bedrock", "openai.gpt-5.6-sol") is True


def test_gate_accepts_mantle_endpoint_and_base_url_argument(monkeypatch) -> None:
    _clear_bedrock_env(monkeypatch)
    gate = _gate(monkeypatch)
    assert gate("bedrock", "openai.gpt-5.6-sol", base_url=_MANTLE_URL) is True


def test_gate_accepts_top_level_client_execution_without_surface_map(
    monkeypatch,
) -> None:
    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_BEDROCK_BASE_URL", _RUNTIME_URL)
    detail = SimpleNamespace(execution=("client",), api_surfaces=("responses",))
    gate = _gate(monkeypatch, detail=detail)
    assert gate("bedrock", "openai.gpt-5.6-sol") is True


def test_gate_rejects_messages_only_profile(monkeypatch) -> None:
    # Claude models on the Responses route keep failing closed: their
    # llmcapa evidence covers the Messages surface only.
    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_BEDROCK_BASE_URL", _RUNTIME_URL)
    gate = _gate(monkeypatch, detail=_MESSAGES_ONLY_PROFILE)
    assert gate("bedrock", "claude-opus-4-5") is False


def test_gate_rejects_claude_family_record(monkeypatch) -> None:
    # The Amazon tool_search profile is provider-level, so a Claude
    # model's record carries the same Responses profile as an OpenAI
    # model. The model's own supports_responses_api flag (False for the
    # Claude family) keeps the gate closed for it.
    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_BEDROCK_BASE_URL", _RUNTIME_URL)
    gate = _gate(monkeypatch, responses_api=False)
    assert gate("bedrock", "anthropic.claude-sonnet-5-5") is False


def test_gate_fails_closed_without_responses_api_flag(monkeypatch) -> None:
    # A capability record that does not carry the flag at all provides
    # no family evidence: this gate requires it positive, like every
    # other record it reads.
    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_BEDROCK_BASE_URL", _RUNTIME_URL)
    monkeypatch.setattr(
        "uagent.llmcapa_util.supports_feature",
        lambda feature, model, provider, default=None: True,
    )
    monkeypatch.setattr(
        "uagent.llmcapa_util.get_capability",
        lambda model, provider: SimpleNamespace(tool_search=_RESPONSES_PROFILE),
    )
    from uagent.runtime.tool_discovery import bedrock_responses_tool_search_enabled

    assert (
        bedrock_responses_tool_search_enabled("bedrock", "openai.gpt-5.6-sol") is False
    )


def test_gate_rejects_server_only_responses_execution(monkeypatch) -> None:
    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_BEDROCK_BASE_URL", _RUNTIME_URL)
    detail = SimpleNamespace(
        execution=("server", "client"),
        api_surfaces=("messages", "responses"),
        extra={
            "execution_by_surface": {
                "messages": ["server", "client"],
                "responses": ["server"],
            }
        },
    )
    gate = _gate(monkeypatch, detail=detail)
    assert gate("bedrock", "openai.gpt-5.6-sol") is False


def test_gate_rejects_unknown_endpoint(monkeypatch) -> None:
    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_BEDROCK_BASE_URL", "https://gateway.example.com/v1")
    gate = _gate(monkeypatch)
    assert gate("bedrock", "openai.gpt-5.6-sol") is False


def test_gate_accepts_explicit_opt_in_for_proxied_endpoint(monkeypatch) -> None:
    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_BEDROCK_BASE_URL", "https://proxy.example.com/v1")
    monkeypatch.setenv("UAGENT_BEDROCK_OFFICIAL_ENDPOINT", "1")
    gate = _gate(monkeypatch)
    assert gate("bedrock", "openai.gpt-5.6-sol") is True


def test_gate_stays_closed_on_messages_route(monkeypatch) -> None:
    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_BEDROCK_API", "messages")
    monkeypatch.setenv("UAGENT_BEDROCK_BASE_URL", _RUNTIME_URL)
    gate = _gate(monkeypatch)
    assert gate("bedrock", "openai.gpt-5.6-sol") is False


def test_gate_rejects_other_providers_and_missing_model(monkeypatch) -> None:
    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_BEDROCK_BASE_URL", _RUNTIME_URL)
    gate = _gate(monkeypatch)
    assert gate("openai", "openai.gpt-5.6-sol") is False
    assert gate("bedrock", "") is False
    assert gate("bedrock", None) is False


def test_gate_fails_closed_without_llmcapa_evidence(monkeypatch) -> None:
    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_BEDROCK_BASE_URL", _RUNTIME_URL)
    gate = _gate(monkeypatch, supported=None)
    assert gate("bedrock", "openai.gpt-5.6-sol") is False
    gate = _gate(monkeypatch, supported=True, detail=None)
    assert gate("bedrock", "openai.gpt-5.6-sol") is False


def test_gate_mode_switch_conventions(monkeypatch) -> None:
    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_BEDROCK_BASE_URL", _RUNTIME_URL)
    gate = _gate(monkeypatch)
    # Non-native configured modes never enable the gate.
    for mode in ("off", "legacy"):
        assert gate("bedrock", "openai.gpt-5.6-sol", configured_mode=mode) is False
    # The shared switch applies when the dedicated one is unset.
    monkeypatch.setenv("UAGENT_GPT54_TOOL_SEARCH", "off")
    assert gate("bedrock", "openai.gpt-5.6-sol") is False
    # The dedicated switch is read first and overrides the shared one.
    monkeypatch.setenv("UAGENT_BEDROCK_TOOL_SEARCH", "native")
    assert gate("bedrock", "openai.gpt-5.6-sol") is True
    monkeypatch.setenv("UAGENT_GPT54_TOOL_SEARCH", "native")
    monkeypatch.setenv("UAGENT_BEDROCK_TOOL_SEARCH", "off")
    assert gate("bedrock", "openai.gpt-5.6-sol", configured_mode="native") is False


# ── Discovery ────────────────────────────────────────────────────────


def _tool_search_resolver():
    from uagent.runtime.capability_resolver import CapabilityResolver

    return CapabilityResolver(
        feature_lookup=lambda feature, *_: True if feature == "tool_search" else None
    )


def test_discovery_selects_native_search_for_bedrock_responses(monkeypatch) -> None:
    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_BEDROCK_BASE_URL", _RUNTIME_URL)
    _patch_llmcapa(monkeypatch, supported=True, detail=_RESPONSES_PROFILE)
    from uagent.runtime.tool_discovery import (
        ToolDiscoveryMode,
        resolve_tool_discovery,
    )

    decision = resolve_tool_discovery(
        provider="bedrock",
        depname="openai.gpt-5.6-sol",
        use_responses_api=True,
        configured_mode="native",
        capability_resolver=_tool_search_resolver(),
    )

    assert decision.mode is ToolDiscoveryMode.NATIVE_SEARCH
    assert decision.uses_native_search


def test_discovery_bedrock_unknown_endpoint_stays_selected(monkeypatch) -> None:
    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_BEDROCK_BASE_URL", "https://gateway.example.com/v1")
    _patch_llmcapa(monkeypatch, supported=True, detail=_RESPONSES_PROFILE)
    from uagent.runtime.tool_discovery import (
        ToolDiscoveryMode,
        resolve_tool_discovery,
    )

    decision = resolve_tool_discovery(
        provider="bedrock",
        depname="openai.gpt-5.6-sol",
        use_responses_api=True,
        configured_mode="native",
        capability_resolver=_tool_search_resolver(),
    )

    assert decision.mode is ToolDiscoveryMode.SELECTED_SCHEMAS
    assert decision.reason == "tool_search_unavailable"


def test_discovery_dedicated_native_overrides_shared_off(monkeypatch) -> None:
    # UAGENT_BEDROCK_TOOL_SEARCH=native must win over the shared
    # UAGENT_GPT54_TOOL_SEARCH=off that callers pass in as configured_mode:
    # otherwise discovery returns selected schemas while the request
    # builder enables native search on that narrowed set.
    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_BEDROCK_BASE_URL", _RUNTIME_URL)
    monkeypatch.setenv("UAGENT_BEDROCK_TOOL_SEARCH", "native")
    _patch_llmcapa(monkeypatch, supported=True, detail=_RESPONSES_PROFILE)
    from uagent.runtime.tool_discovery import (
        ToolDiscoveryMode,
        resolve_tool_discovery,
    )

    decision = resolve_tool_discovery(
        provider="bedrock",
        depname="openai.gpt-5.6-sol",
        use_responses_api=True,
        configured_mode="off",
        capability_resolver=_tool_search_resolver(),
    )

    assert decision.mode is ToolDiscoveryMode.NATIVE_SEARCH


def test_discovery_dedicated_off_overrides_configured_native(monkeypatch) -> None:
    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_BEDROCK_BASE_URL", _RUNTIME_URL)
    monkeypatch.setenv("UAGENT_BEDROCK_TOOL_SEARCH", "off")
    _patch_llmcapa(monkeypatch, supported=True, detail=_RESPONSES_PROFILE)
    from uagent.runtime.tool_discovery import (
        ToolDiscoveryMode,
        resolve_tool_discovery,
    )

    decision = resolve_tool_discovery(
        provider="bedrock",
        depname="openai.gpt-5.6-sol",
        use_responses_api=True,
        configured_mode="native",
        capability_resolver=_tool_search_resolver(),
    )

    assert decision.mode is ToolDiscoveryMode.SELECTED_SCHEMAS
    assert decision.reason == "disabled"


def test_narrowing_wrapper_reads_dedicated_bedrock_mode(monkeypatch) -> None:
    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_GPT54_TOOL_SEARCH", "off")
    monkeypatch.setenv("UAGENT_BEDROCK_TOOL_SEARCH", "native")
    from uagent.tools.llm_tool_narrowing import _get_gpt54_tool_search_mode

    assert _get_gpt54_tool_search_mode("bedrock") == "native"
    monkeypatch.setenv("UAGENT_BEDROCK_TOOL_SEARCH", "off")
    monkeypatch.setenv("UAGENT_GPT54_TOOL_SEARCH", "native")
    assert _get_gpt54_tool_search_mode("bedrock") == "off"


def test_discovery_bedrock_real_llmcapa_record_opens_responses_gate(
    monkeypatch,
) -> None:
    # llmcapa 0.6.22 ships the Responses-surface records for OpenAI models
    # on Bedrock, so with the real catalog the gate opens on Bedrock's
    # official endpoints. Without endpoint identification the real
    # catalog still keeps discovery fail-closed.
    _clear_bedrock_env(monkeypatch)
    from uagent.runtime.tool_discovery import (
        ToolDiscoveryMode,
        resolve_tool_discovery,
    )

    for official_url in (_RUNTIME_URL, _MANTLE_URL):
        monkeypatch.setenv("UAGENT_BEDROCK_BASE_URL", official_url)
        decision = resolve_tool_discovery(
            provider="bedrock",
            depname="openai.gpt-5.6-sol",
            use_responses_api=True,
            configured_mode="native",
        )
        assert decision.mode is ToolDiscoveryMode.NATIVE_SEARCH

    monkeypatch.setenv("UAGENT_BEDROCK_BASE_URL", "https://gateway.example.com/v1")
    decision = resolve_tool_discovery(
        provider="bedrock",
        depname="openai.gpt-5.6-sol",
        use_responses_api=True,
        configured_mode="native",
    )
    assert decision.mode is ToolDiscoveryMode.SELECTED_SCHEMAS


def test_discovery_bedrock_real_llmcapa_claude_model_stays_closed_on_responses(
    monkeypatch,
) -> None:
    # With a full model ID, the real llmcapa 0.6.22 catalog gives the
    # Claude record the same provider-level tool_search profile as the
    # OpenAI models (the depname record used elsewhere resolves to a
    # Messages-only profile, which masked this). The model's own
    # supports_responses_api flag (False for Claude models) keeps the
    # Responses route closed for them even on an official endpoint.
    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_BEDROCK_BASE_URL", _RUNTIME_URL)
    from uagent.runtime.tool_discovery import (
        ToolDiscoveryMode,
        bedrock_responses_tool_search_enabled,
        resolve_tool_discovery,
    )

    assert (
        bedrock_responses_tool_search_enabled(
            "bedrock", "anthropic.claude-sonnet-5-5", base_url=_RUNTIME_URL
        )
        is False
    )
    decision = resolve_tool_discovery(
        provider="bedrock",
        depname="anthropic.claude-sonnet-5-5",
        use_responses_api=True,
        configured_mode="native",
    )
    assert decision.mode is ToolDiscoveryMode.SELECTED_SCHEMAS


# ── Request shape ────────────────────────────────────────────────────


def test_build_request_defers_tools_and_declares_client_tool_search() -> None:
    from uagent.providers.llm_openai_responses import build_responses_request

    _, _, tools = build_responses_request(
        [{"role": "user", "content": "hi"}],
        send_tools_this_round=True,
        provider="bedrock",
        tool_specs=[_spec("read_file"), _spec("human_ask"), _spec("run_cmd")],
        model_name="openai.gpt-5.6-sol",
        bedrock_tool_search_enabled=True,
    )
    assert tools is not None
    assert tools[0] == {"type": "tool_search", "execution": "client"}
    functions = {t["name"]: t for t in tools if t.get("type") == "function"}
    assert functions["read_file"]["defer_loading"] is True
    assert functions["run_cmd"]["defer_loading"] is True
    # Always-loaded tools stay eager.
    assert "defer_loading" not in functions["human_ask"]


def test_build_request_keeps_local_computer_tool_eager() -> None:
    # The local computer tool must stay eager: the client-search result
    # helper removes eager names from search results, so a deferred
    # computer tool could never be loaded through search.
    from uagent.providers.llm_openai_responses import build_responses_request

    _, _, tools = build_responses_request(
        [{"role": "user", "content": "hi"}],
        send_tools_this_round=True,
        provider="bedrock",
        tool_specs=[_spec("read_file"), _spec("computer")],
        model_name="openai.gpt-5.6-sol",
        bedrock_tool_search_enabled=True,
    )
    assert tools is not None
    functions = {t["name"]: t for t in tools if t.get("type") == "function"}
    assert functions["read_file"]["defer_loading"] is True
    assert "defer_loading" not in functions["computer"]


def test_build_request_without_gate_keeps_upfront_tools() -> None:
    from uagent.providers.llm_openai_responses import build_responses_request

    _, _, tools = build_responses_request(
        [{"role": "user", "content": "hi"}],
        send_tools_this_round=True,
        provider="bedrock",
        tool_specs=[_spec("read_file")],
        model_name="openai.gpt-5.6-sol",
        bedrock_tool_search_enabled=False,
    )
    assert tools is not None
    assert all(t.get("type") == "function" for t in tools)
    assert all("defer_loading" not in t for t in tools)


def test_build_request_no_deferrable_tools_no_tool_search() -> None:
    from uagent.providers.llm_openai_responses import build_responses_request

    _, _, tools = build_responses_request(
        [{"role": "user", "content": "hi"}],
        send_tools_this_round=True,
        provider="bedrock",
        tool_specs=[_spec("human_ask")],
        model_name="openai.gpt-5.6-sol",
        bedrock_tool_search_enabled=True,
    )
    assert tools is not None
    assert all(t.get("type") == "function" for t in tools)


def test_build_request_bedrock_flag_ignored_for_other_providers() -> None:
    from uagent.providers.llm_openai_responses import build_responses_request

    _, _, tools = build_responses_request(
        [{"role": "user", "content": "hi"}],
        send_tools_this_round=True,
        provider="openai",
        tool_specs=[_spec("read_file")],
        model_name="gpt-5.4",
        bedrock_tool_search_enabled=True,
    )
    assert tools is not None
    assert all(t.get("type") == "function" for t in tools)
    assert all("defer_loading" not in t for t in tools)


def test_build_request_replays_search_call_and_synthesizes_output(
    monkeypatch,
) -> None:
    from uagent import tools
    from uagent.providers.llm_openai_responses import build_responses_request

    monkeypatch.setattr(
        tools,
        "get_tool_catalog",
        lambda **_kwargs: [{"name": "read_file"}],
    )
    specs = [_spec(name) for name in ("human_ask", "read_file", "tool_catalog")]
    _, replayed_input, _ = build_responses_request(
        [
            {"role": "user", "content": "Read the file"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_search_1",
                        "type": "function",
                        "function": {
                            "name": "tool_catalog",
                            "arguments": '{"query":"read a file"}',
                        },
                    }
                ],
                "_responses_output_items": [
                    {
                        "type": "tool_search_call",
                        "call_id": "call_search_1",
                        "execution": "client",
                        "arguments": {"query": "read a file"},
                    }
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "call_search_1",
                "name": "tool_catalog",
                "content": '{"ok":true,"tools":[{"name":"read_file"}]}',
            },
        ],
        send_tools_this_round=True,
        provider="bedrock",
        model_name="openai.gpt-5.6-sol",
        bedrock_tool_search_enabled=True,
        tool_specs=specs,
    )
    assert replayed_input[1] == {
        "type": "tool_search_call",
        "call_id": "call_search_1",
        "execution": "client",
        "arguments": {"query": "read a file"},
    }
    assert replayed_input[2] == {
        "type": "tool_search_output",
        "call_id": "call_search_1",
        "execution": "client",
        "tools": [
            {
                "type": "function",
                "name": "read_file",
                "description": "read_file description",
                "parameters": {"type": "object", "properties": {}},
            }
        ],
    }


def test_build_request_replays_mixed_search_and_function_call(
    monkeypatch,
) -> None:
    # A single Bedrock response can carry a client tool_search_call and
    # an ordinary (eager) function_call. Both raw items are replayed, so
    # both results must be replayed in their paired output forms: the
    # function result must not flatten to user text, which would leave
    # the replayed function_call unmatched.
    from uagent import tools
    from uagent.providers.llm_openai_responses import build_responses_request

    monkeypatch.setattr(
        tools,
        "get_tool_catalog",
        lambda **_kwargs: [{"name": "read_file"}],
    )
    specs = [_spec(name) for name in ("human_ask", "read_file", "calculator")]
    _, replayed_input, _ = build_responses_request(
        [
            {"role": "user", "content": "Read the file and add numbers"},
            {
                "role": "assistant",
                "content": "",
                "_responses_output_items": [
                    {
                        "type": "tool_search_call",
                        "call_id": "call_search_1",
                        "execution": "client",
                        "arguments": {"query": "read a file"},
                    },
                    {
                        "type": "function_call",
                        "call_id": "call_calc_1",
                        "name": "calculator",
                        "arguments": '{"expression":"1+1"}',
                    },
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "call_search_1",
                "name": "tool_catalog",
                "content": '{"ok":true,"tools":[{"name":"read_file"}]}',
            },
            {
                "role": "tool",
                "tool_call_id": "call_calc_1",
                "name": "calculator",
                "content": "2",
            },
        ],
        send_tools_this_round=True,
        provider="bedrock",
        model_name="openai.gpt-5.6-sol",
        bedrock_tool_search_enabled=True,
        tool_specs=specs,
    )
    assert {
        "type": "function_call",
        "call_id": "call_calc_1",
        "name": "calculator",
        "arguments": '{"expression":"1+1"}',
    } in replayed_input
    assert replayed_input[-1] == {
        "type": "function_call_output",
        "call_id": "call_calc_1",
        "output": "2",
    }
    assert any(
        item.get("type") == "tool_search_output"
        and item.get("call_id") == "call_search_1"
        for item in replayed_input
        if isinstance(item, dict)
    )


# ── Runtime round trip ───────────────────────────────────────────────


class _Cancellation:
    def __init__(self, cancelled: bool = False) -> None:
        self.cancelled = cancelled

    def is_cancelled(self) -> bool:
        return self.cancelled


class _Responses:
    def __init__(self, events) -> None:
        self.events = events
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return iter(self.events) if kwargs.get("stream") else self.events


class _Client:
    def __init__(self, *, events=()) -> None:
        self.responses = _Responses(events)


def _identifiers():
    from uagent.runtime.round_contracts import RoundIdentifiers

    return RoundIdentifiers("turn", "round", "attempt", "request", "stream", 1)


def test_bedrock_runtime_client_tool_search_round_trip(monkeypatch) -> None:
    _clear_bedrock_env(monkeypatch)
    monkeypatch.setattr(
        "uagent.runtime.tool_discovery.bedrock_responses_tool_search_enabled",
        lambda *_args, **_kwargs: True,
    )
    from uagent.providers.openai_compatible_runtime import OpenAICompatibleRuntime
    from uagent.runtime.context_plan_builder import build_context_plan
    from uagent.runtime.round_identity import (
        DeterministicTestWorkspaceKeyProvider,
        RoundIdentityFactory,
    )

    specs = [_spec(name) for name in ("human_ask", "read_file", "run_cmd")]
    response = SimpleNamespace(
        id="resp_bedrock_1",
        output=[
            SimpleNamespace(
                type="tool_search_call",
                id="tsc_1",
                call_id="call_search_1",
                execution="client",
                status="completed",
                arguments={"query": "read a file"},
            )
        ],
        output_text="",
        usage=None,
    )
    runtime = OpenAICompatibleRuntime(
        client=_Client(events=response),
        provider="bedrock",
        model="openai.gpt-5.6-sol",
        identifiers=_identifiers(),
        transport="responses",
        streaming=False,
        options={"previous_response_id": "resp_previous"},
    )
    plan = build_context_plan(
        workspace_id="test-workspace",
        messages=[{"role": "user", "content": "Read the file"}],
        tool_specs=specs,
        policy={"provider": "bedrock", "model": "openai.gpt-5.6-sol"},
        key_provider=DeterministicTestWorkspaceKeyProvider(),
    )
    factory = RoundIdentityFactory(
        "test-workspace", DeterministicTestWorkspaceKeyProvider()
    )
    request = runtime.serialize(runtime.project(plan, {"identity_factory": factory}))

    # The structured Responses builder replaces the flattened transcript
    # only while the gate is on.
    assert isinstance(request.payload["input"], list)
    assert request.payload["tools"][0] == {
        "type": "tool_search",
        "execution": "client",
    }
    functions = {
        t["name"]: t for t in request.payload["tools"] if t.get("type") == "function"
    }
    assert functions["read_file"]["defer_loading"] is True
    assert "defer_loading" not in functions["human_ask"]
    assert "previous_response_id" not in request.payload

    events = list(runtime.run(request, _Cancellation()))
    search_call = next(event for event in events if event.type == "ToolCallCompleted")
    assert search_call.data["name"] == "tool_catalog"
    assert search_call.data["validated_arguments"] == {"query": "read a file"}
    completed = events[-1]
    assert completed.data["_responses_output_items"][0]["type"] == "tool_search_call"


def test_bedrock_responses_stream_tool_search_call_is_emitted_and_preserved() -> None:
    from uagent.providers.openai_compatible_runtime import OpenAICompatibleRuntime

    item = SimpleNamespace(
        type="tool_search_call",
        id="tsc_stream_1",
        call_id="call_stream_1",
        execution="client",
        arguments={"query": "read a file"},
    )
    response = SimpleNamespace(
        id="resp_stream_1",
        output=[item],
        output_text="",
        usage=None,
    )
    runtime = OpenAICompatibleRuntime(
        client=_Client(),
        provider="bedrock",
        model="openai.gpt-5.6-sol",
        identifiers=_identifiers(),
        transport="responses",
        streaming=True,
    )
    events = list(
        runtime._responses_events(
            [
                SimpleNamespace(type="response.output_item.added", item=item),
                SimpleNamespace(type="response.output_item.done", item=item),
                SimpleNamespace(type="response.completed", response=response),
            ],
            _Cancellation(),
            preserve_output_items=True,
        )
    )

    tool_call = next(event for event in events if event.type == "ToolCallCompleted")
    assert tool_call.data["name"] == "tool_catalog"
    assert tool_call.data["validated_arguments"] == {"query": "read a file"}
    assert events[-1].data["_responses_output_items"][0]["type"] == "tool_search_call"


def test_bedrock_runtime_without_gate_keeps_flattened_transcript(monkeypatch) -> None:
    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_BEDROCK_BASE_URL", "https://gateway.example.com/v1")
    from uagent.providers.openai_compatible_runtime import OpenAICompatibleRuntime
    from uagent.runtime.context_plan_builder import build_context_plan
    from uagent.runtime.round_identity import (
        DeterministicTestWorkspaceKeyProvider,
        RoundIdentityFactory,
    )

    plan = build_context_plan(
        workspace_id="test-workspace",
        messages=[{"role": "user", "content": "read a file"}],
        tool_specs=(_spec("read_file"),),
        policy={"provider": "bedrock", "model": "openai.gpt-5.6-sol"},
        key_provider=DeterministicTestWorkspaceKeyProvider(),
    )
    runtime = OpenAICompatibleRuntime(
        client=_Client(),
        provider="bedrock",
        model="openai.gpt-5.6-sol",
        identifiers=_identifiers(),
        transport="responses",
    )
    factory = RoundIdentityFactory(
        "test-workspace", DeterministicTestWorkspaceKeyProvider()
    )
    request = runtime.serialize(runtime.project(plan, {"identity_factory": factory}))

    assert request.payload["input"] == "[user]\nread a file"
    assert request.payload["tools"][0]["name"] == "read_file"


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))
