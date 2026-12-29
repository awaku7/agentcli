"""A denied provider also refuses keys that are set for one feature only."""

from __future__ import annotations

import json
import os

import pytest

from uagent.auth.provider_credentials import (
    CredentialDeniedError,
    require_env_key_allowed,
    require_provider_key_allowed,
)


@pytest.fixture
def deny(monkeypatch, tmp_path):
    """Deny the API keys of the given providers; no other key is configured."""
    from uagent.tools import enterprise_policy

    for name in list(os.environ):
        if name.endswith(("_API_KEY", "_API_TOKEN")):
            monkeypatch.delenv(name)
    path = tmp_path / "policy.yaml"
    monkeypatch.setenv("UAGENT_POLICY_FILE", str(path))

    def write(*providers: str) -> None:
        rules = {f"provider/{name}": "deny" for name in providers}
        path.write_text(json.dumps({"credentials": rules}), encoding="utf-8")
        monkeypatch.setattr(enterprise_policy, "_DEFAULT_POLICY", None)

    write()
    return write


def test_provider_and_its_aliases_are_checked(deny) -> None:
    deny("xai")
    for provider in ("xai", "grok", " Grok "):
        with pytest.raises(CredentialDeniedError):
            require_provider_key_allowed(provider)
    for provider in ("openai", "unlisted", ""):
        require_provider_key_allowed(provider)
    deny("unlisted")
    with pytest.raises(CredentialDeniedError):
        require_provider_key_allowed("unlisted")


@pytest.mark.parametrize(
    "name", ["IMG_GENERATE", "IMG_EDIT", "IMG_ANALYSIS", "EMBEDDING"]
)
def test_feature_key_named_after_the_provider(deny, name) -> None:
    require_env_key_allowed(f"UAGENT_GROK_{name}_API_KEY")
    deny("grok")
    with pytest.raises(CredentialDeniedError):
        require_env_key_allowed(f"UAGENT_GROK_{name}_API_KEY")
    require_env_key_allowed(f"UAGENT_ZAI_{name}_API_KEY")


@pytest.mark.parametrize("key", ["UAGENT_TRANSLATE_API_KEY", "UAGENT_API_KEY"])
def test_translation(deny, monkeypatch, key) -> None:
    from uagent.translate import load_translate_config

    monkeypatch.setenv("UAGENT_TRANSLATE_PROVIDER", "openai")
    monkeypatch.setenv(key, "secret")
    config = load_translate_config()
    assert config is not None and config.api_key == "secret"
    deny("openai")
    assert load_translate_config() is None
    # The key itself is not banned, only its use for the denied provider.
    monkeypatch.setenv("UAGENT_TRANSLATE_PROVIDER", "gemini")
    config = load_translate_config()
    assert config is not None and config.api_key == "secret"


@pytest.mark.parametrize("key", ["UAGENT_OPENAI_EMBEDDING_API_KEY", "UAGENT_API_KEY"])
def test_embedding(deny, monkeypatch, key) -> None:
    from uagent.embeddings import resolve_embedding_config

    monkeypatch.setenv("UAGENT_OPENAI_EMBEDDING_DEPNAME", "model")
    monkeypatch.setenv("UAGENT_OPENAI_EMBEDDING_BASE_URL", "https://example.test/v1")
    monkeypatch.setenv(key, "secret")
    assert resolve_embedding_config("openai")["api_key"] == "secret"
    deny("openai")
    assert resolve_embedding_config("openai") == {}


def test_fim(deny, monkeypatch) -> None:
    from uagent.core_impl.fim import fim

    monkeypatch.setenv("UAGENT_FIM_PROVIDER", "deepseek")
    monkeypatch.setenv("UAGENT_FIM_DEPNAME", "model")
    monkeypatch.setenv("UAGENT_FIM_API_KEY", "secret")
    deny("deepseek")
    with pytest.raises(CredentialDeniedError):
        fim("prefix", "suffix")


def test_generic_image_key(deny, monkeypatch) -> None:
    from uagent.tools.vision_openai import _img_env

    monkeypatch.setenv("UAGENT_IMG_ANALYSIS_API_KEY", "secret")
    assert _img_env("openai", "analysis", "api_key") == "secret"
    deny("openai")
    with pytest.raises(CredentialDeniedError):
        _img_env("openai", "analysis", "api_key")


@pytest.mark.parametrize(
    "provider, key",
    [
        ("openai", "UAGENT_DECISION_OPENAI_API_KEY"),
        ("google", "UAGENT_DECISION_GOOGLE_API_KEY"),
        ("openrouter", "UAGENT_DECISION_OPENROUTER_API_KEY"),
        ("typesafe", "UAGENT_DECISION_TYPESAFE_API_KEY"),
        ("vllm", "UAGENT_DECISION_VLLM_API_KEY"),
        ("alibaba", "DASHSCOPE_API_KEY"),
        ("cloudflare", "CLOUDFLARE_API_TOKEN"),
    ],
)
def test_decision_adapter(deny, monkeypatch, provider, key) -> None:
    from types import SimpleNamespace

    from uagent.decision import registry
    from uagent.decision.settings import DecisionSettings

    created = []
    fake = SimpleNamespace(Adapter=lambda **kwargs: created.append(kwargs) or "made")
    monkeypatch.setitem(registry._ADAPTERS, provider, ("fake", "Adapter"))
    monkeypatch.setattr(registry.importlib, "import_module", lambda _name: fake)
    settings = DecisionSettings(provider=provider)

    # Some adapters hand their key to the OpenAI one; that name must not matter.
    deny("another")
    monkeypatch.setenv(key, "secret")
    assert registry.create_decision_provider(settings) == "made"
    deny(provider)
    with pytest.raises(CredentialDeniedError):
        registry.create_decision_provider(settings)
    assert len(created) == 1
    # Nothing is refused when the adapter would run without a key.
    assert registry.create_decision_provider(settings, environ={}) == "made"


@pytest.mark.parametrize(
    "provider, denied",
    [("openai", "openai"), ("microsoft", "azure"), ("microsoft", "microsoft")],
)
def test_decision_catalog_key(deny, provider, denied) -> None:
    pytest.importorskip("httpx")
    from uagent.decision.catalog import _resolve_api_key

    def resolve():
        return _resolve_api_key(
            provider=provider,
            adapter="typesafe",
            environ={"UAGENT_DECISION_API_KEY": "secret"},
            use_credential_store=False,
        )

    deny("typesafe")
    assert resolve() == "secret"
    deny(denied)
    with pytest.raises(CredentialDeniedError):
        resolve()
