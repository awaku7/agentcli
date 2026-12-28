"""The enterprise policy's credential rules apply to provider API keys."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from uagent.auth import (
    Credential,
    CredentialDeniedError,
    CredentialKind,
    InMemoryCredentialStore,
    get_provider_api_key,
)
from uagent.auth.provider_credentials import get_provider_credential_source
from uagent.providers import util_providers
from uagent.tools import enterprise_policy
from uagent.tools.enterprise_policy import EnterprisePolicy


@pytest.fixture
def set_policy(monkeypatch):
    def apply(*denied: str) -> None:
        policy = EnterprisePolicy.from_mapping(
            {"credentials": {name: "deny" for name in denied}}
        )
        monkeypatch.setattr(enterprise_policy, "get_enterprise_policy", lambda: policy)

    apply()
    return apply


def test_denied_provider_key_is_refused_from_environment(set_policy) -> None:
    env = {"OPENAI_API_KEY": "key"}
    assert get_provider_api_key("openai", environ=env) == "key"

    set_policy("provider/openai")
    with pytest.raises(CredentialDeniedError, match="provider/openai"):
        get_provider_api_key("openai", environ=env)
    assert get_provider_credential_source("openai", environ=env) == "none"
    # Without a key there is nothing to refuse; the usual "missing" path runs.
    assert get_provider_api_key("openai", environ={}) is None


def test_denied_provider_key_is_refused_from_store(set_policy) -> None:
    store = InMemoryCredentialStore()
    store.set(
        Credential(name="provider/openai", kind=CredentialKind.API_KEY, secret="key")
    )
    set_policy("provider/openai")
    with pytest.raises(CredentialDeniedError):
        get_provider_api_key("openai", store=store, environ={})
    assert get_provider_credential_source("openai", store=store, environ={}) == "none"


def test_denial_covers_other_names_of_the_same_variable(set_policy) -> None:
    set_policy("provider/xai")
    with pytest.raises(CredentialDeniedError):
        get_provider_api_key("grok", environ={"UAGENT_GROK_API_KEY": "key"})
    assert get_provider_api_key("openai", environ={"OPENAI_API_KEY": "key"}) == "key"


def test_unreadable_policy_refuses_provider_keys(monkeypatch) -> None:
    def unavailable():
        raise ValueError("broken policy")

    monkeypatch.setattr(enterprise_policy, "get_enterprise_policy", unavailable)
    with pytest.raises(CredentialDeniedError, match="cannot be read"):
        get_provider_api_key("openai", environ={"OPENAI_API_KEY": "key"})


def test_make_client_defers_refusal_to_first_use(
    monkeypatch, capsys, set_policy
) -> None:
    built: list[str | None] = []

    class FakeOpenAI:
        def __init__(self, *, api_key=None, **_kwargs) -> None:
            built.append(api_key)
            self.responses = "ready"

    monkeypatch.setitem(sys.modules, "openai", SimpleNamespace(OpenAI=FakeOpenAI))
    monkeypatch.setattr(util_providers, "_ensure_provider_dependency", lambda _p: None)
    monkeypatch.setattr(util_providers, "get_default_credential_store", lambda: None)
    monkeypatch.setattr(util_providers, "make_httpx_client", lambda **_kw: None)
    monkeypatch.setenv("UAGENT_PROVIDER", "openai")
    monkeypatch.setenv("UAGENT_OPENAI_API_KEY", "key")
    monkeypatch.setenv("UAGENT_OPENAI_DEPNAME", "model")
    core = SimpleNamespace(
        get_env=lambda name, default=None: default,
        get_env_url=lambda name, default=None: "https://api.openai.com/v1",
    )
    core.get_env = lambda name, default=None: (
        "key" if name == "UAGENT_OPENAI_API_KEY" else default
    )

    set_policy("provider/openai")
    provider, client, model = util_providers.make_client(core)
    assert (provider, model) == ("openai", "model")
    assert "provider/openai" in capsys.readouterr().err
    with pytest.raises(CredentialDeniedError):
        client.responses
    # The SDK was never constructed, so it could not read its own variables.
    assert built == []

    # Allowing the key in the policy is enough; no restart is needed.
    set_policy()
    assert client.responses == "ready"
    assert built == ["key"]


def test_refused_client_does_not_switch_provider(monkeypatch) -> None:
    client = util_providers._RefusedCredentialClient(object(), "openai", None)
    monkeypatch.setattr(
        util_providers,
        "_build_client",
        lambda _core, _model: ("claude", SimpleNamespace(responses="x"), "m"),
    )
    with pytest.raises(CredentialDeniedError):
        client.responses


def test_embeddings_and_translation_turn_off_when_refused(
    monkeypatch, set_policy
) -> None:
    from uagent.embeddings import resolve_embedding_config
    from uagent.translate import load_translate_config

    monkeypatch.setenv("UAGENT_OPENAI_API_KEY", "key")
    monkeypatch.setenv("UAGENT_API_KEY", "generic")
    monkeypatch.setenv("UAGENT_OPENAI_EMBEDDING_DEPNAME", "embed")
    monkeypatch.setenv("UAGENT_TRANSLATE_PROVIDER", "openai")
    monkeypatch.setenv("UAGENT_TRANSLATE_DEPNAME", "model")
    monkeypatch.setenv("UAGENT_TRANSLATE_TO_LLM", "en")
    monkeypatch.setenv("UAGENT_TRANSLATE_FROM_LLM", "ja")
    assert resolve_embedding_config("openai")["api_key"] == "key"
    assert load_translate_config() is not None

    set_policy("provider/openai")
    assert resolve_embedding_config("openai") == {}
    assert load_translate_config() is None


@pytest.mark.parametrize(
    "module_name",
    ["generate_image_tool", "img2img_tool", "audio_speech_tool", "vision_openai"],
)
def test_tools_reading_the_variable_directly_are_refused(
    monkeypatch, set_policy, module_name
) -> None:
    import importlib

    module = importlib.import_module(f"uagent.tools.{module_name}")
    monkeypatch.setenv("UAGENT_OPENAI_API_KEY", "key")
    monkeypatch.setenv("UAGENT_PROVIDER", "openai")
    options = {"required": False} if module_name == "generate_image_tool" else {}
    assert module._env_first(["UAGENT_OPENAI_API_KEY"], **options) == "key"

    set_policy("provider/openai")
    with pytest.raises(CredentialDeniedError):
        module._env_first(["UAGENT_OPENAI_API_KEY"], **options)
    assert module._env_first(["UAGENT_PROVIDER"], **options) == "openai"


@pytest.fixture
def transcribe(tmp_path, monkeypatch):
    """Run a transcription up to the Google client; return its key or error."""
    from uagent.tools import audio_transcribe_tool as tool

    class ClientBuilt(Exception):
        pass

    def build(**kwargs):
        raise ClientBuilt(repr(kwargs))

    genai = SimpleNamespace(Client=build, types=SimpleNamespace())
    monkeypatch.setitem(sys.modules, "google", SimpleNamespace(genai=genai))
    monkeypatch.setitem(sys.modules, "google.genai", genai)
    for name in (
        "UAGENT_GEMINI_API_KEY",
        "UAGENT_VERTEXAI_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "a.wav").write_bytes(b"RIFF")

    def run(provider: str) -> str:
        monkeypatch.setenv("UAGENT_AUDIO_TRANSCRIBE_PROVIDER", provider)
        return tool.run_tool({"path": "a.wav"})

    return run


def test_vertexai_transcription_without_a_key_keeps_cloud_login(
    monkeypatch, set_policy, transcribe
) -> None:
    set_policy("provider/vertexai")
    result = transcribe("vertexai")
    assert "'vertexai': True" in result and "'api_key': None" in result

    monkeypatch.setenv("UAGENT_VERTEXAI_API_KEY", "key")
    assert "denies the credential" in transcribe("vertexai")


def test_gemini_transcription_does_not_leave_a_refused_key_to_the_sdk(
    monkeypatch, set_policy, transcribe
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "key")
    assert "'api_key': None" in transcribe("gemini")

    set_policy("provider/gemini")
    assert "denies the credential" in transcribe("gemini")
