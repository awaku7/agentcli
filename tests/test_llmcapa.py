"""Integration smoke tests for llmcapa.

These tests verify that the installed llmcapa loads and that its API
behaves the way uag's integration relies on. They deliberately do NOT
verify catalog data (which models exist, how many there are, or their
spec values): the catalog is a living dataset maintained in the
llmcapa repository, and data correctness is covered by llmcapa's own
test suite. Pinning data here made agentcli's CI fail whenever
llmcapa corrected or retired catalog entries, without either codebase
being wrong. Models used below are picked from the catalog at runtime
by the property each test needs.
"""

from __future__ import annotations

import pytest

pytest.importorskip("llmcapa")

import llmcapa

# Providers uag talks to directly; used as a sample for API checks.
_SAMPLE_PROVIDERS = ("openai", "anthropic", "google", "xai", "deepseek")


def _sample_models() -> list[tuple[str, str]]:
    """One (provider, model_id) per sampled provider that has models."""

    sample: list[tuple[str, str]] = []
    for provider in _SAMPLE_PROVIDERS:
        models = llmcapa.list_models(provider=provider)
        if models:
            sample.append((provider, models[0].model_id))
    return sample


class TestLlmcapaProviders:
    """llmcapa loads and lists providers."""

    def test_providers_list_nonempty(self) -> None:
        providers = llmcapa.providers()
        assert providers, "llmcapa returned no providers"


class TestLlmcapaCountTokens:
    """Token counting works for models sampled from the catalog."""

    def test_count_messages_simple(self) -> None:
        sample = _sample_models()
        assert sample, "no models available to count tokens for"
        messages = [
            {"role": "user", "content": "Hello"},
            {"role": "assistant", "content": "Hi there"},
        ]
        n = llmcapa.count_messages_tokens(messages, sample[0][1])
        assert n > 0, f"Expected positive token count, got {n}"
        assert n < 100, f"Expected reasonable count, got {n}"

    def test_count_tokens_model_id(self) -> None:
        sample = _sample_models()
        assert sample, "no models available to count tokens for"
        n = llmcapa.count_tokens("Hello, world!", sample[0][1])
        assert n > 0, f"Expected positive token count, got {n}"

    def test_count_tokens_sampled_models(self) -> None:
        sample = _sample_models()
        assert sample, "no models available to count tokens for"
        for provider, model_id in sample:
            n = llmcapa.count_tokens("This is a test sentence.", model_id)
            assert n > 0, f"{provider}/{model_id}: expected positive count, got {n}"


class TestAllProviders:
    """Every provider in llmcapa has sane model data."""

    def test_all_providers_have_models(self) -> None:
        providers = llmcapa.providers()
        assert providers, "llmcapa returned no providers"
        for p in providers:
            models = llmcapa.list_models(provider=p)
            assert len(models) >= 1, f"{p} has 0 models"

    def test_core_providers_have_positive_context_models(self) -> None:
        """Core providers used by uag expose at least one model with ctx > 0."""
        core = (
            "openai",
            "anthropic",
            "google",
            "deepseek",
            "meta",
            "mistral",
            "amazon",
            "microsoft",
            "xai",
            "openrouter",
        )
        for p in core:
            models = llmcapa.list_models(provider=p)
            assert models, f"{p} has 0 models"
            assert any(
                m.context_window > 0 for m in models
            ), f"{p}: no models with positive context_window"

    def test_all_models_have_nonnegative_output(self) -> None:
        providers = llmcapa.providers()
        bad: list[str] = []
        for p in providers:
            for m in llmcapa.list_models(provider=p):
                if m.max_output_tokens < 0:
                    bad.append(f"{p}/{m.model_id}: out={m.max_output_tokens}")
        assert not bad, "Models with negative max_output_tokens:\n" + "\n".join(
            bad[:20]
        )
