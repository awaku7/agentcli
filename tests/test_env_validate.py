from __future__ import annotations

import pytest

from uagent.env_validate import validate_startup_env


def test_lmstudio_does_not_require_api_key(monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_PROVIDER", "lmstudio")
    monkeypatch.delenv("UAGENT_LMSTUDIO_API_KEY", raising=False)

    provider, missing, warnings = validate_startup_env()

    assert provider == "lmstudio"
    assert not any(item.name == "UAGENT_LMSTUDIO_API_KEY" for item in missing)
    assert not warnings


def test_inception_accepts_official_api_key_name(monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_PROVIDER", "inception")
    monkeypatch.delenv("UAGENT_INCEPTION_API_KEY", raising=False)
    monkeypatch.setenv("INCEPTION_API_KEY", "test-key")

    provider, missing, warnings = validate_startup_env()

    assert provider == "inception"
    assert not any(item.name == "UAGENT_INCEPTION_API_KEY" for item in missing)
    assert not warnings


def test_ollama_does_not_require_api_key(monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_PROVIDER", "ollama")
    monkeypatch.delenv("UAGENT_OLLAMA_API_KEY", raising=False)

    provider, missing, warnings = validate_startup_env()

    assert provider == "ollama"
    assert not any(item.name == "UAGENT_OLLAMA_API_KEY" for item in missing)
    assert not warnings


def test_perplexity_requires_router_api_key(monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_PROVIDER", "perplexity")
    monkeypatch.delenv("UAGENT_PERPLEXITY_API_KEY", raising=False)

    provider, missing, warnings = validate_startup_env()

    assert provider == "perplexity"
    assert any(item.name == "UAGENT_PERPLEXITY_API_KEY" for item in missing)
    assert not warnings


def test_perplexity_accepts_official_api_key_environment_name(monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_PROVIDER", "perplexity")
    monkeypatch.delenv("UAGENT_PERPLEXITY_API_KEY", raising=False)
    monkeypatch.setenv("PERPLEXITY_API_KEY", "router-key")

    provider, missing, warnings = validate_startup_env()

    assert provider == "perplexity"
    assert not any(item.name == "UAGENT_PERPLEXITY_API_KEY" for item in missing)
    assert not warnings


@pytest.mark.parametrize("provider", ["qwen", "qwen-cloud", "qwencloud"])
def test_qwen_cloud_provider_aliases_validate_as_alibaba(monkeypatch, provider) -> None:
    monkeypatch.setenv("UAGENT_PROVIDER", provider)
    monkeypatch.setenv("UAGENT_ALIBABA_API_KEY", "test-key")

    resolved_provider, missing, warnings = validate_startup_env()

    assert resolved_provider == "alibaba"
    assert not missing
    assert not warnings
