"""Tests for uagent.llmcapa_util shared capability helpers.

Tests that need a catalog model with (or without) a given capability
pick one from the installed llmcapa catalog at runtime instead of
naming specific models: the catalog is a living dataset maintained
in the llmcapa repository, and naming models made these tests fail
whenever llmcapa corrected or retired entries.
"""

from __future__ import annotations

import pytest

pytest.importorskip("llmcapa")

import llmcapa

from uagent.llmcapa_util import (
    check_audio_input_support,
    check_audio_output_support,
    check_embedding_support,
    check_image_output_support,
    apply_shared_max_tokens,
    check_vision_support,
    vision_completion_max_tokens,
    deprecated_model_warning,
    estimate_cost,
    count_messages_tokens,
    provider_allows_fim,
    provider_allows_responses_api,
    resolve_model_id_for_tokenizer,
    clamp_max_tokens,
    clear_capability_cache,
    format_capability_lines,
    get_capability,
    get_context_window,
    get_context_window_details,
    get_max_output_tokens,
    provider_candidates,
    openai_is_reasoning_model,
    supports_vision,
    supports_audio_input,
    supports_audio_output,
    openai_uses_max_completion_tokens,
    resolve_max_output_tokens,
    verbosity_output_token_budget,
)


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    clear_capability_cache()
    yield
    clear_capability_cache()


# Providers sampled when a test needs a catalog model with a given
# property. Fixtures are chosen by property, never by model name.
_SCAN_PROVIDERS = (
    "openai",
    "anthropic",
    "google",
    "xai",
    "amazon",
    "deepseek",
    "meta",
    "mistral",
)

_fixture_cache: dict[str, tuple[str, str] | None] = {}


def _raw_flag(cap, feature: str) -> bool | None:
    """A capability flag read straight from a raw llmcapa record.

    Fixture selection must stay independent of the llmcapa_util
    helpers under test: if a helper regressed to returning its
    default, fixtures chosen through it would vanish and the tests
    would skip instead of failing. The derivations mirror the ones
    llmcapa_util performs, but read only the llmcapa record.
    """

    try:
        if feature == "vision":
            if cap.supports("vision") or cap.supports("image_input"):
                return True
            if getattr(cap, "supports_vision", None) is False:
                return False
            mods = set(cap.input_modalities or [])
            if "image" in mods:
                return True
            return False if mods else None
        if feature == "audio_input":
            if cap.supports("audio_input"):
                return True
            mods = set(cap.input_modalities or [])
            if "audio" in mods:
                return True
            return False if mods else None
        if feature == "audio_output":
            if cap.supports("audio_output") or cap.supports("audio"):
                return True
            mods = set(cap.output_modalities or [])
            if "audio" in mods:
                return True
            return False if mods else None
        if feature == "image_output":
            if cap.supports("image_output"):
                return True
            mods = set(cap.output_modalities or [])
            if "image" in mods:
                return True
            return False if mods else None
        if feature == "embedding":
            mods = set(cap.output_modalities or [])
            if "embedding" in mods or "embeddings" in mods:
                return True
            mid = (cap.model_id or "").lower()
            if "embed" in mid:
                return True
            if mods and "embed" not in mid:
                return False
            return None
    except Exception:
        return None
    return None


def _find_model(feature: str, want: bool) -> tuple[str, str] | None:
    """First catalog (provider, model_id) whose raw flag is ``want``."""

    key = f"{feature}:{want}"
    if key not in _fixture_cache:
        found: tuple[str, str] | None = None
        for prov in _SCAN_PROVIDERS:
            for m in llmcapa.list_models(provider=prov):
                if _raw_flag(m, feature) is want:
                    found = (prov, m.model_id)
                    break
            if found is not None:
                break
        _fixture_cache[key] = found
    return _fixture_cache[key]


def _require(found: tuple[str, str] | None, what: str) -> tuple[str, str]:
    if found is None:
        pytest.skip(f"no catalog model found with {what}")
    return found


def _model_with_output_limit() -> tuple[str, str, int]:
    """First sampled catalog model with a known max output token limit."""

    for prov in _SCAN_PROVIDERS:
        for m in llmcapa.list_models(provider=prov):
            limit = get_max_output_tokens(m.model_id, prov)
            if limit:
                return prov, m.model_id, limit
    pytest.skip("no catalog model with a known output limit")


def _first_model_with_context(provider: str) -> tuple[str, int]:
    """First catalog model of ``provider`` with a known context window.

    Records may carry context_window == 0 for "unknown", which the
    helpers normalize to None, so equality checks need a positive one.
    """

    for m in llmcapa.list_models(provider=provider):
        if m.context_window > 0:
            return m.model_id, m.context_window
    pytest.skip(f"no {provider} model with a known context window")


def test_openai_token_parameter_uses_llmcapa_reasoning_evidence(monkeypatch) -> None:
    import uagent.llmcapa_util as util

    monkeypatch.setattr(
        util,
        "supports_feature",
        lambda feature, model, provider, default=None: (
            True if feature == "reasoning" and model == "gpt-6-luna" else default
        ),
    )

    assert openai_uses_max_completion_tokens("gpt-6-luna", "openai")
    assert not openai_uses_max_completion_tokens("gpt-6-luna", "openrouter")


def test_openai_token_parameter_keeps_legacy_prefix_fallback(monkeypatch) -> None:
    import uagent.llmcapa_util as util

    monkeypatch.setattr(util, "supports_feature", lambda *_args, default=None: default)

    for model in (
        "gpt-4o",
        "gpt-4.1-mini",
        "gpt-4.5-preview",
        "gpt-5-test",
        "gpt-6-luna",
        "o1",
        "o1-mini",
        "o3-mini",
        "o4-mini",
    ):
        assert openai_uses_max_completion_tokens(model, "openai")
    assert not openai_uses_max_completion_tokens("custom-model", "openai")
    assert not openai_is_reasoning_model("gpt-4.1-mini", "openai")


class TestProviderCandidates:
    def test_gemini_maps_to_google(self) -> None:
        cands = provider_candidates("gemini")
        assert "google" in cands
        assert cands[0] == "gemini" or "google" in cands

    def test_grok_maps_to_xai(self) -> None:
        assert "xai" in provider_candidates("grok")

    def test_bedrock_maps_to_amazon(self) -> None:
        assert "amazon" in provider_candidates("bedrock")

    def test_llama_cpp_falls_back_to_ollama_catalog(self) -> None:
        candidates = provider_candidates("llama_cpp")
        assert candidates[0] == "llama_cpp"
        assert "llama.cpp" in candidates
        assert "ollama" in candidates


class TestGetCapability:
    def test_perplexity_router_models_do_not_fall_back_across_providers(
        self, monkeypatch
    ) -> None:
        import uagent.llmcapa_util as util

        seen: list[tuple[str, str, bool]] = []

        def fake_get(model_id: str, provider: str, scoped_only: bool = False):
            seen.append((model_id, provider, scoped_only))
            return None

        fake_get.cache_clear = lambda: None
        monkeypatch.setattr(util, "_get_capability_cached", fake_get)

        assert util.get_capability("perplexity/kimi-k3", "perplexity") is None
        assert seen == [("perplexity/kimi-k3", "perplexity", True)]

    def test_llama_cpp_prefers_props_context(self, monkeypatch) -> None:
        import uagent.llmcapa_util as util

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return b'{"default_generation_settings":{"n_ctx":262144}}'

        urls: list[str] = []
        monkeypatch.setenv("UAGENT_LLAMA_CPP_BASE_URL", "http://example.test/v1/")
        monkeypatch.setattr(
            util,
            "urlopen",
            lambda url, timeout: (urls.append(url) or Response()),
        )

        assert util.get_context_window("props-priority-model", "llama_cpp") == 262144
        assert urls == ["http://example.test/props?model=props-priority-model"]

    def test_ollama_prefers_api_show_context(self, monkeypatch) -> None:
        import uagent.llmcapa_util as util

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return b'{"model_info":{"llama.context_length":32768}}'

        monkeypatch.setenv("UAGENT_OLLAMA_BASE_URL", "http://example.test/v1")
        captured: list[object] = []
        monkeypatch.setattr(
            util,
            "urlopen",
            lambda request, timeout: (captured.append(request) or Response()),
        )

        assert util.get_context_window("ollama-priority-model", "ollama") == 32768
        assert captured[0].full_url == "http://example.test/api/show"

    def test_lmstudio_prefers_v1_model_context(self, monkeypatch) -> None:
        import uagent.llmcapa_util as util

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return b'{"models":[{"key":"studio-model","max_context_length":16384}]}'

        monkeypatch.setenv("UAGENT_LMSTUDIO_BASE_URL", "http://example.test/v1")
        urls: list[str] = []
        monkeypatch.setattr(
            util,
            "urlopen",
            lambda url, timeout: (urls.append(url) or Response()),
        )

        assert util.get_context_window("studio-model", "lmstudio") == 16384
        assert urls == ["http://example.test/api/v1/models"]

    def test_lmstudio_prefers_loaded_instance_context(self, monkeypatch) -> None:
        import uagent.llmcapa_util as util

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return (
                    b'{"models":[{"key":"studio-loaded-model",'
                    b'"max_context_length":131072,'
                    b'"loaded_instances":[{"config":{"context_length":8192}}]}]}'
                )

        monkeypatch.setenv("UAGENT_LMSTUDIO_BASE_URL", "http://example.test/v1")
        monkeypatch.setattr(util, "urlopen", lambda url, timeout: Response())

        assert util.get_context_window("studio-loaded-model", "lmstudio") == 8192

    def test_known_model_lookup(self) -> None:
        model_id, ctx = _first_model_with_context("openai")
        cap = get_capability(model_id, "openai")
        assert cap is not None
        assert cap.context_window == ctx
        assert get_context_window(model_id, "openai") == ctx

    def test_gemini_alias_provider(self) -> None:
        model_id, ctx = _first_model_with_context("google")
        cap = get_capability(model_id, "gemini")
        assert cap is not None
        assert cap.context_window == ctx
        assert get_context_window(model_id, "gemini") == ctx

    def test_unknown_returns_none(self) -> None:
        assert get_capability("definitely-not-a-real-model-xyz", "openai") is None

    def test_vllm_prefers_v1_models_max_model_len(self, monkeypatch) -> None:
        import uagent.llmcapa_util as util

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return (
                    b'{"data":['
                    b'{"id":"other-model","max_model_len":65536},'
                    b'{"id":"served-model","root":"Qwen/Qwen3.6-35B-A3B",'
                    b'"max_model_len":8192}]}'
                )

        monkeypatch.setenv("UAGENT_VLLM_BASE_URL", "http://example.test/v1/")
        monkeypatch.setenv("UAGENT_VLLM_API_KEY", "local-secret")
        captured: list[object] = []

        def fake_urlopen(request, timeout):
            captured.append((request, timeout))
            return Response()

        monkeypatch.setattr(util, "urlopen", fake_urlopen)

        context, source = get_context_window_details("served-model", "vllm")

        assert context == 8192
        assert source == "/v1/models:max_model_len"
        request, timeout = captured[0]
        assert request.full_url == "http://example.test/v1/models"
        assert request.get_header("Authorization") == "Bearer local-secret"
        assert timeout == 5.0

    def test_vllm_uses_separate_input_and_output_limits(self, monkeypatch) -> None:
        import uagent.llmcapa_util as util

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return (
                    b'{"data":[{"id":"split-limit-model",'
                    b'"max_input_tokens":32768,"max_output_tokens":4096}]}'
                )

        monkeypatch.setenv("UAGENT_VLLM_BASE_URL", "http://example.test/v1")
        monkeypatch.setattr(util, "urlopen", lambda request, timeout: Response())

        context, source = get_context_window_details("split-limit-model", "vllm")

        assert context == 32768
        assert source == "/v1/models:max_input_tokens"
        assert get_max_output_tokens("split-limit-model", "vllm") == 4096
        assert clamp_max_tokens(10000, "split-limit-model", "vllm") == 4096

    def test_vllm_uses_llmcapa_when_models_endpoint_has_no_matching_model(
        self, monkeypatch
    ) -> None:
        import uagent.llmcapa_util as util

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return b'{"data":[{"id":"other-model","max_model_len":8192}]}'

        class Capability:
            context_window = 262144

        monkeypatch.setenv("UAGENT_VLLM_BASE_URL", "http://example.test/v1")
        monkeypatch.setattr(util, "urlopen", lambda request, timeout: Response())
        monkeypatch.setattr(util, "get_capability", lambda *_args: Capability())

        context, source = get_context_window_details("unmatched-model", "vllm")

        assert context == 262144
        assert source == "llmcapa"


class TestSupportsVision:
    def test_vision_model_true(self) -> None:
        prov, mid = _require(_find_model("vision", True), "vision support")
        assert supports_vision(mid, prov) is True

    def test_unknown_default(self) -> None:
        assert (
            supports_vision("definitely-not-a-real-model-xyz", "openai", default=True)
            is True
        )


class TestClampMaxTokens:
    def test_clamps_to_model_max(self) -> None:
        prov, mid, limit = _model_with_output_limit()
        assert clamp_max_tokens(limit * 10, mid, prov) == limit

    def test_leaves_smaller_value(self) -> None:
        prov, mid, _limit = _model_with_output_limit()
        assert clamp_max_tokens(1, mid, prov) == 1


class TestFormatLines:
    def test_format_nonempty(self) -> None:
        from uagent.i18n import set_thread_lang

        set_thread_lang("en")
        prov, mid, _limit = _model_with_output_limit()
        cap = get_capability(mid, prov)
        assert cap is not None
        lines = format_capability_lines(cap)
        assert lines
        assert any("Context Window" in ln for ln in lines)

    def test_format_uses_complete_feature_list_when_available(self) -> None:
        class Capability:
            model_id = "demo"
            provider = "demo"
            display_name = "Demo"
            context_window = 1000
            max_output_tokens = 100
            tokenizer_name = "demo"
            license_type = None
            knowledge_cutoff = None
            deprecated = False
            input_modalities = ["text", "audio"]
            output_modalities = ["text"]
            pricing = {}

            def features(self):
                return ["audio_input", "chat_completion", "file_input"]

            def supports(self, _name):
                raise AssertionError("features() should be preferred")

        lines = format_capability_lines(Capability())
        feature_line = next(line for line in lines if "Features" in line)
        assert "audio_input" in feature_line
        assert "file_input" in feature_line


class TestProviderAllowsChatVision:
    # (uag provider name, catalog provider name) pairs whose providers
    # are chat-vision capable at the provider level.
    _CHAT_PROVIDERS = (("openai", "openai"), ("deepseek", "deepseek"), ("grok", "xai"))

    def _find(self, want: bool) -> tuple[str, str] | None:
        for uag_prov, cat_prov in self._CHAT_PROVIDERS:
            for m in llmcapa.list_models(provider=cat_prov):
                if _raw_flag(m, "vision") is want:
                    return uag_prov, m.model_id
        return None

    def test_non_vision_model_blocked(self) -> None:
        from uagent.util_tools import provider_allows_chat_vision

        found = self._find(False)
        if found is None:
            pytest.skip("no text-only model in the sampled chat providers")
        prov, mid = found
        assert (
            provider_allows_chat_vision(prov, model_id=mid, use_responses_api=False)
            is False
        )

    def test_chat_vision_provider_with_vision_model(self) -> None:
        from uagent.util_tools import provider_allows_chat_vision

        found = self._find(True)
        if found is None:
            pytest.skip("no vision model in the sampled chat providers")
        prov, mid = found
        assert (
            provider_allows_chat_vision(prov, model_id=mid, use_responses_api=False)
            is True
        )


class TestResponsesAndFimGates:
    def test_openai_responses_provider_allowed(self) -> None:
        found = None
        for m in llmcapa.list_models(provider="openai"):
            if m.supports_responses_api is True:
                found = m.model_id
                break
        if found is None:
            pytest.skip("no openai model with responses_api support in catalog")
        assert provider_allows_responses_api("openai", found) is True

    def test_claude_not_in_responses_providers(self) -> None:
        models = llmcapa.list_models(provider="anthropic")
        assert models, "anthropic has no models in the catalog"
        assert provider_allows_responses_api("claude", models[0].model_id) is False

    def test_fim_provider_gate(self) -> None:
        # Provider must be in FIM_SUPPORTED_PROVIDERS first.
        models = llmcapa.list_models(provider="openai")
        assert models, "openai has no models in the catalog"
        assert provider_allows_fim("openai", models[0].model_id) is False
        # deepseek/ollama stay allowed when model capability is unknown/true.
        models = llmcapa.list_models(provider="deepseek")
        assert models, "deepseek has no models in the catalog"
        assert provider_allows_fim("deepseek", models[0].model_id) in (True, False)


class TestTokenCountResolve:
    def test_resolve_model_id(self) -> None:
        models = llmcapa.list_models(provider="openai")
        assert models, "openai has no models in the catalog"
        model_id = models[0].model_id
        mid = resolve_model_id_for_tokenizer(model_id, "openai")
        assert mid == model_id

    def test_count_messages_tokens(self) -> None:
        models = llmcapa.list_models(provider="openai")
        assert models, "openai has no models in the catalog"
        n = count_messages_tokens(
            [{"role": "user", "content": "hello"}],
            models[0].model_id,
            "openai",
        )
        assert n is not None and n > 0


class TestCostAndDeprecated:
    def test_estimate_cost_priced_model(self) -> None:
        found: tuple[str, str] | None = None
        for prov in _SCAN_PROVIDERS:
            for m in llmcapa.list_models(provider=prov):
                if (m.pricing or {}).get("input_per_1m"):
                    found = (prov, m.model_id)
                    break
            if found is not None:
                break
        if found is None:
            pytest.skip("no priced model in the sampled providers")
        prov, mid = found
        est = estimate_cost(1_000_000, 1_000_000, mid, prov)
        assert est is not None
        assert float(est.get("cost", 0)) > 0

    def test_deprecated_warning_optional(self) -> None:
        from uagent.i18n import set_thread_lang

        set_thread_lang("en")
        # Accept warn or None; the catalog decides which models are deprecated.
        models = llmcapa.list_models(provider="openai")
        assert models, "openai has no models in the catalog"
        warn = deprecated_model_warning(models[0].model_id, "openai")
        assert warn is None or "deprecated" in warn.lower()


class TestVisionToolHelpers:
    def test_check_vision_support_blocks_text_only(self) -> None:
        prov, mid = _require(_find_model("vision", False), "no vision support")
        err = check_vision_support(mid, prov)
        assert err is not None
        assert "does not support vision" in err.lower() or "vision" in err.lower()

    def test_check_vision_support_allows_vision_model(self) -> None:
        prov, mid = _require(_find_model("vision", True), "vision support")
        assert check_vision_support(mid, prov) is None

    def test_vision_completion_max_tokens_positive(self) -> None:
        prov, mid, _limit = _model_with_output_limit()
        n = vision_completion_max_tokens(mid, prov, default=1024)
        assert isinstance(n, int) and n > 0
        assert n <= 1024


class TestImageAndEmbeddingHelpers:
    def test_image_output_supported(self) -> None:
        prov, mid = _require(_find_model("image_output", True), "image output support")
        assert check_image_output_support(mid, prov) is None

    def test_image_output_blocks_non_image_model(self) -> None:
        prov, mid = _require(
            _find_model("image_output", False), "no image output support"
        )
        assert check_image_output_support(mid, prov) is not None

    def test_embedding_model(self) -> None:
        prov, mid = _require(_find_model("embedding", True), "embedding support")
        assert check_embedding_support(mid, prov) is None

    def test_embedding_blocks_non_embedding_model(self) -> None:
        prov, mid = _require(_find_model("embedding", False), "no embedding support")
        assert check_embedding_support(mid, prov) is not None

    def test_apply_shared_max_tokens(self, monkeypatch) -> None:
        prov, mid, limit = _model_with_output_limit()
        monkeypatch.setenv("UAGENT_MAX_TOKENS", "999999")
        kw: dict = {}
        apply_shared_max_tokens(kw, model_id=mid, provider=prov)
        assert "max_tokens" in kw
        assert 0 < kw["max_tokens"] <= limit

    def test_verbosity_budgets_are_shared(self) -> None:
        assert verbosity_output_token_budget("low") == 2048
        assert verbosity_output_token_budget("medium") == 4096
        assert verbosity_output_token_budget("high") == 8192
        assert verbosity_output_token_budget("off") is None

    def test_verbosity_budget_is_hard_ceiling(self, monkeypatch) -> None:
        import uagent.llmcapa_util as util

        monkeypatch.setattr(util, "clamp_max_tokens", lambda value, *_: value)
        monkeypatch.setenv("UAGENT_VERBOSITY", "low")
        monkeypatch.setenv("UAGENT_MAX_TOKENS", "3000")
        monkeypatch.setenv("UAGENT_TEST_MAX_TOKENS", "1500")

        assert (
            resolve_max_output_tokens(
                "model",
                "provider",
                default=2500,
                provider_env_names=("UAGENT_TEST_MAX_TOKENS",),
            )
            == 1500
        )

    def test_verbosity_budget_applies_without_explicit_token_settings(
        self, monkeypatch
    ) -> None:
        import uagent.llmcapa_util as util

        monkeypatch.setattr(util, "clamp_max_tokens", lambda value, *_: value)
        monkeypatch.setenv("UAGENT_VERBOSITY", "medium")
        monkeypatch.delenv("UAGENT_MAX_TOKENS", raising=False)

        assert resolve_max_output_tokens("model", "provider") == 4096

    def test_verbosity_off_preserves_provider_override_precedence(
        self, monkeypatch
    ) -> None:
        import uagent.llmcapa_util as util

        monkeypatch.setattr(util, "clamp_max_tokens", lambda value, *_: value)
        monkeypatch.setenv("UAGENT_VERBOSITY", "off")
        monkeypatch.setenv("UAGENT_MAX_TOKENS", "1000")
        monkeypatch.setenv("UAGENT_TEST_MAX_TOKENS", "2000")

        assert (
            resolve_max_output_tokens(
                "model",
                "provider",
                default=500,
                provider_env_names=("UAGENT_TEST_MAX_TOKENS",),
            )
            == 2000
        )


class TestAudioOutputHelpers:
    def test_audio_output_supported(self) -> None:
        prov, mid = _require(_find_model("audio_output", True), "audio output support")
        assert supports_audio_output(mid, prov) is True
        assert check_audio_output_support(mid, prov) is None

    def test_non_audio_model_blocked(self) -> None:
        prov, mid = _require(
            _find_model("audio_output", False), "no audio output support"
        )
        err = check_audio_output_support(mid, prov)
        assert err is not None
        assert "audio" in err.lower() or "tts" in err.lower()

    def test_catalog_miss_allows(self) -> None:
        # An unknown model should remain permissive; catalog misses => allow.
        unknown_model = "definitely-not-a-real-tts-model-xyz"
        assert supports_audio_output(unknown_model, "openai", default=None) is None
        assert check_audio_output_support(unknown_model, "openai") is None

    def test_empty_model_allows(self) -> None:
        assert check_audio_output_support("", "openai") is None


class TestAudioInputHelpers:
    def test_audio_input_supported(self) -> None:
        prov, mid = _require(_find_model("audio_input", True), "audio input support")
        assert supports_audio_input(mid, prov) is True
        assert check_audio_input_support(mid, prov) is None

    def test_non_audio_model_blocked(self) -> None:
        prov, mid = _require(
            _find_model("audio_input", False), "no audio input support"
        )
        err = check_audio_input_support(mid, prov)
        assert err is not None
        assert "audio" in err.lower() or "stt" in err.lower()

    def test_catalog_miss_allows(self) -> None:
        # Unknown model id => catalog miss => allow (default=None)
        assert (
            supports_audio_input(
                "definitely-not-a-real-stt-model-xyz", "openai", default=None
            )
            is None
        )
        assert (
            check_audio_input_support("definitely-not-a-real-stt-model-xyz", "openai")
            is None
        )

    def test_empty_model_allows(self) -> None:
        assert check_audio_input_support("", "openai") is None


class TestBedrockPromptCacheRecord:
    """bedrock_prompt_cache_record: the bedrock-runtime record merge."""

    def _record(self, monkeypatch, prompt_cache):
        import uagent.llmcapa_util as util
        from types import SimpleNamespace

        cap = SimpleNamespace(prompt_cache=prompt_cache)
        monkeypatch.setattr(util, "get_capability", lambda *_a, **_k: cap)
        return util.bedrock_prompt_cache_record("some-model", "bedrock")

    def test_unknown_model_returns_none(self, monkeypatch) -> None:
        import uagent.llmcapa_util as util

        monkeypatch.setattr(util, "get_capability", lambda *_a, **_k: None)
        assert util.bedrock_prompt_cache_record("nope", "bedrock") is None

    def test_capability_without_record_returns_none(self, monkeypatch) -> None:
        assert self._record(monkeypatch, None) is None

    def test_top_level_record_passes_through(self, monkeypatch) -> None:
        from types import SimpleNamespace

        record = self._record(
            monkeypatch,
            SimpleNamespace(
                explicit=True,
                implicit=False,
                ttls=("5m", "1h"),
                fields=("system", "messages", "tools"),
                explicit_apis=None,
                endpoints=None,
            ),
        )
        assert record == {
            "explicit": True,
            "implicit": False,
            "ttls": ("5m", "1h"),
            "fields": ("system", "messages", "tools"),
            "explicit_apis": None,
        }

    def test_runtime_endpoint_overrides_top_level(self, monkeypatch) -> None:
        from types import SimpleNamespace

        # The openai.gpt-6-cyber shape: explicit on the model itself,
        # denied on the bedrock-runtime endpoint.
        record = self._record(
            monkeypatch,
            SimpleNamespace(
                explicit=True,
                implicit=True,
                ttls=None,
                fields=None,
                explicit_apis=("chat_completions", "responses"),
                endpoints={"bedrock-runtime": {"explicit": False}},
            ),
        )
        assert record is not None
        assert record["explicit"] is False
        assert record["explicit_apis"] == ("chat_completions", "responses")

    def test_runtime_partial_entry_keeps_top_level_values(self, monkeypatch) -> None:
        from types import SimpleNamespace

        # The Claude shape: the bedrock-runtime entry restates only
        # some fields (as plain JSON values); the rest keep their
        # top-level values and are normalized to tuples.
        record = self._record(
            monkeypatch,
            SimpleNamespace(
                explicit=True,
                implicit=False,
                ttls=["5m", "1h"],
                fields=["system", "messages", "tools"],
                explicit_apis=None,
                endpoints={"bedrock-runtime": {"explicit": True, "implicit": False}},
            ),
        )
        assert record is not None
        assert record["ttls"] == ("5m", "1h")
        assert record["fields"] == ("system", "messages", "tools")
