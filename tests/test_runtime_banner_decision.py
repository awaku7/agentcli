from __future__ import annotations

import gettext
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from uagent.decision import settings
from uagent.runtime import runtime_banner


@pytest.mark.parametrize(
    "provider,model",
    [
        ("none", "-"),
        ("auto", "Microsoft-Decision-1.1"),
        ("typesafe", "jev-latest"),
        ("openrouter", "~typesafe/jev-latest"),
        ("openai", "gpt-6-luna"),
        ("google", "gemini-decision-1"),
        ("laya", "laya-multilingual"),
    ],
)
def test_startup_banner_shows_resolved_decision_provider_without_initializing(
    monkeypatch, provider, model
):
    monkeypatch.setattr(
        settings, "_current_settings", settings.DecisionSettings(provider, "cli")
    )
    # A conflicting environment provider must not override the resolved CLI choice.
    monkeypatch.setenv(
        "UAGENT_DECISION_PROVIDER", "laya" if provider != "laya" else "none"
    )
    monkeypatch.setenv("UAGENT_PROVIDER", "openai")
    for name in ("TYPESAFE", "OPENROUTER", "OPENAI", "GOOGLE", "LAYA"):
        monkeypatch.delenv(f"UAGENT_DECISION_{name}_DEPNAME", raising=False)
        monkeypatch.delenv(f"UAGENT_DECISION_{name}_API_KEY", raising=False)
    monkeypatch.delenv("UAGENT_DECISION_MODEL", raising=False)
    if provider == "auto":
        monkeypatch.setenv("UAGENT_DECISION_MODEL", model)
        monkeypatch.setenv("UAGENT_PROVIDER", "azure")
    monkeypatch.setattr(runtime_banner, "_", lambda text: text)
    monkeypatch.setattr(runtime_banner, "_startup_optional_model_infos", lambda: [])

    def fail_factory(*args, **kwargs):
        raise AssertionError("banner must not initialize a decision adapter")

    import uagent.decision

    monkeypatch.setattr(uagent.decision, "create_decision_provider", fail_factory)
    banner = runtime_banner.build_startup_banner(
        core=SimpleNamespace(), workdir="workspace", workdir_source="cli"
    )
    assert (
        banner.splitlines()[1]
        == f"[INFO] Decision Provider = {provider}; model = {model}"
    )
    assert banner.count("Decision Provider") == 1


@pytest.mark.parametrize(
    "provider", ["auto", "typesafe", "openrouter", "openai", "google", "laya"]
)
@pytest.mark.parametrize(
    "value,expected", [("  custom-model  ", "custom-model"), ("  ", None)]
)
def test_decision_banner_model_override_and_blank_default(
    monkeypatch, provider, value, expected
):
    monkeypatch.setattr(
        settings, "_current_settings", settings.DecisionSettings(provider)
    )
    monkeypatch.setenv(f"UAGENT_DECISION_{provider.upper()}_DEPNAME", value)
    if provider == "auto":
        monkeypatch.delenv("UAGENT_PROVIDER", raising=False)
        monkeypatch.setenv("UAGENT_DECISION_MODEL", value)
    defaults = {
        "auto": "-",
        "typesafe": "jev-latest",
        "openrouter": "~typesafe/jev-latest",
        "openai": "gpt-6-luna",
        "google": "gemini-decision-1",
        "laya": "laya-multilingual",
    }
    assert runtime_banner._decision_model_info() == (
        provider,
        expected or defaults[provider],
    )


def test_decision_banner_uses_azure_default_model_for_auto(monkeypatch):
    monkeypatch.setattr(
        settings, "_current_settings", settings.DecisionSettings("auto")
    )
    monkeypatch.setenv("UAGENT_PROVIDER", "azure")
    monkeypatch.delenv("UAGENT_DECISION_MODEL", raising=False)

    assert runtime_banner._decision_model_info() == (
        "auto",
        "Microsoft-Decision-1.1",
    )


def test_cmd_model_shows_decision_provider_and_model(monkeypatch, capsys):
    from uagent.i18n import set_thread_lang
    from uagent.util_tools import _handle_cmd_model

    set_thread_lang("en")
    monkeypatch.setenv("UAGENT_LANG", "en")
    monkeypatch.setenv("UAGENT_PROVIDER", "openai")
    monkeypatch.setattr(
        settings, "_current_settings", settings.DecisionSettings("auto", "cli")
    )
    monkeypatch.setenv("UAGENT_DECISION_PROVIDER", "none")
    monkeypatch.setenv("UAGENT_DECISION_MODEL", "Microsoft-Decision-1.1")
    monkeypatch.setattr(runtime_banner, "_", lambda text: text)

    _handle_cmd_model(
        "",
        core=SimpleNamespace(tr=lambda text, **_kwargs: text),
        tr=lambda text: text,
    )

    output = capsys.readouterr().out
    assert "Decision:" in output
    assert "Provider: auto" in output
    assert "Microsoft-Decision-1.1" in output


LOCALE_ROOT = Path(__file__).resolve().parents[1] / "src/uagent/locales"


@pytest.mark.parametrize(
    "locale", sorted(p.name for p in LOCALE_ROOT.iterdir() if p.is_dir())
)
def test_decision_banner_uses_shipped_translation_for_every_locale(monkeypatch, locale):
    from uagent import i18n

    catalog = LOCALE_ROOT / locale / "LC_MESSAGES/uag.mo"
    with catalog.open("rb") as stream:
        translation = gettext.GNUTranslations(stream)
    label = translation.gettext("Decision Provider")
    assert label
    if locale != "en":
        assert label != "Decision Provider"
    po_text = catalog.with_suffix(".po").read_text(encoding="utf-8")
    assert (
        'msgid "Decision Provider"\nmsgstr ' + json.dumps(label, ensure_ascii=False)
        in po_text
    )
    template = "[INFO] %(label)s = %(provider)s; model = %(model)s"
    expected = translation.gettext(template) % {
        "label": label,
        "provider": "openrouter",
        "model": "typesafe/jev-1.13",
    }
    monkeypatch.setattr(
        settings, "_current_settings", settings.DecisionSettings("openrouter")
    )
    monkeypatch.setenv("UAGENT_PROVIDER", "openai")
    monkeypatch.setenv("UAGENT_DECISION_OPENROUTER_DEPNAME", "typesafe/jev-1.13")
    monkeypatch.setattr(runtime_banner, "_startup_optional_model_infos", lambda: [])
    token = i18n.set_contextvar_locale(locale)
    i18n._get_translation.cache_clear()
    try:
        banner = runtime_banner.build_startup_banner(
            core=SimpleNamespace(), workdir="workspace", workdir_source="cli"
        )
        assert banner.splitlines()[1] == expected
        if locale == "ja":
            assert (
                expected
                == "[INFO] 判定プロバイダー = openrouter; モデル = typesafe/jev-1.13"
            )
    finally:
        i18n.reset_contextvar_locale(token)
        i18n._get_translation.cache_clear()


def test_startup_banner_llmcapa_timing_uses_existing_flag(monkeypatch, capsys):
    from uagent import llmcapa_util

    monkeypatch.setenv("UAGENT_STARTUP_TIMING", "1")
    monkeypatch.setenv("UAGENT_PROVIDER", "openai")
    monkeypatch.setenv("UAGENT_RESPONSES", "1")
    monkeypatch.setattr(runtime_banner, "_", lambda text: text)
    monkeypatch.setattr(runtime_banner, "_startup_optional_model_infos", lambda: [])
    monkeypatch.setattr(llmcapa_util, "current_model", lambda *_: "test-model")
    monkeypatch.setattr(llmcapa_util, "provider_allows_responses_api", lambda *_: True)
    monkeypatch.setattr(llmcapa_util, "deprecated_model_warning", lambda *_: None)

    banner = runtime_banner.build_startup_banner(
        core=SimpleNamespace(), workdir="workspace", workdir_source="cli"
    )

    output = capsys.readouterr().err
    for detail in (
        "banner.llmcapa.import",
        "banner.llmcapa.current_model",
        "banner.llmcapa.responses_support",
        "banner.llmcapa.deprecation",
        "banner.llmcapa.total",
    ):
        assert f"[startup-timing] detail.{detail}=" in output
    assert "LLM API mode = Responses (UAGENT_RESPONSES is enabled)" in banner


@pytest.mark.parametrize(
    "bedrock_api,expected",
    [
        (None, "Bedrock Converse"),
        ("converse", "Bedrock Converse"),
        ("messages", "Bedrock Messages API (InvokeModel)"),
        ("gateway", "ChatCompletions (UAGENT_RESPONSES is disabled)"),
    ],
)
def test_startup_banner_shows_bedrock_api_mode(monkeypatch, bedrock_api, expected):
    from uagent import llmcapa_util

    monkeypatch.setenv("UAGENT_PROVIDER", "bedrock")
    monkeypatch.setenv("UAGENT_RESPONSES", "0")
    if bedrock_api is None:
        monkeypatch.delenv("UAGENT_BEDROCK_API", raising=False)
    else:
        monkeypatch.setenv("UAGENT_BEDROCK_API", bedrock_api)
    monkeypatch.setattr(runtime_banner, "_", lambda text: text)
    monkeypatch.setattr(runtime_banner, "_startup_optional_model_infos", lambda: [])
    monkeypatch.setattr(llmcapa_util, "current_model", lambda *_: "test-model")
    monkeypatch.setattr(llmcapa_util, "provider_allows_responses_api", lambda *_: False)
    monkeypatch.setattr(llmcapa_util, "deprecated_model_warning", lambda *_: None)

    banner = runtime_banner.build_startup_banner(
        core=SimpleNamespace(), workdir="workspace", workdir_source="cli"
    )

    assert f"LLM API mode = {expected}" in banner


_AUTH_ENV_NAMES = (
    "UAGENT_BEDROCK_API_KEY",
    "AWS_BEARER_TOKEN_BEDROCK",
    "UAGENT_VERTEXAI_API_KEY",
    "VERTEXAI_API_KEY",
    "UAGENT_GOOGLE_CREDENTIALS",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "UAGENT_AZURE_API_KEY",
    "AZURE_OPENAI_API_KEY",
)


@pytest.mark.parametrize(
    "provider,env,expected",
    [
        ("bedrock", {"UAGENT_BEDROCK_API_KEY": "k"}, "API key (Bearer)"),
        ("bedrock", {"AWS_BEARER_TOKEN_BEDROCK": "k"}, "API key (Bearer)"),
        ("bedrock", {}, "AWS credential chain (SigV4)"),
        ("vertexai", {"UAGENT_VERTEXAI_API_KEY": "k"}, "API key"),
        ("vertexai", {"UAGENT_GOOGLE_CREDENTIALS": "/tmp/sa.json"}, "credentials file"),
        (
            "vertexai",
            {"GOOGLE_APPLICATION_CREDENTIALS": "/tmp/sa.json"},
            "credentials file (ADC)",
        ),
        ("vertexai", {}, "ADC (Google Cloud credentials)"),
        ("azure", {"UAGENT_AZURE_API_KEY": "k"}, "API key"),
        ("azure", {}, None),
    ],
)
def test_startup_banner_shows_provider_auth_method(
    monkeypatch, provider, env, expected
):
    from uagent import llmcapa_util

    monkeypatch.setenv("UAGENT_PROVIDER", provider)
    monkeypatch.setenv("UAGENT_RESPONSES", "0")
    for name in _AUTH_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(runtime_banner, "_", lambda text: text)
    monkeypatch.setattr(runtime_banner, "_startup_optional_model_infos", lambda: [])
    monkeypatch.setattr(llmcapa_util, "current_model", lambda *_: "test-model")
    monkeypatch.setattr(llmcapa_util, "provider_allows_responses_api", lambda *_: False)
    monkeypatch.setattr(llmcapa_util, "deprecated_model_warning", lambda *_: None)

    # An empty credential store keeps the lookup on the (patched) env.
    core = SimpleNamespace(credential_store=SimpleNamespace(get=lambda name: None))
    banner = runtime_banner.build_startup_banner(
        core=core, workdir="workspace", workdir_source="cli"
    )

    if expected is None:
        assert "auth =" not in banner
    else:
        assert f"auth = {expected}" in banner


@pytest.mark.parametrize(
    "bedrock_api,env,expected",
    [
        # Converse (default): the configured key is the bearer token.
        (None, {"UAGENT_BEDROCK_API_KEY": "k"}, "API key (Bearer)"),
        ("converse", {"AWS_BEARER_TOKEN_BEDROCK": "k"}, "API key (Bearer)"),
        ("converse", {}, "AWS credential chain (SigV4)"),
        # Messages: the configured key reaches the AnthropicBedrock
        # client, and the SDK itself reads AWS_BEARER_TOKEN_BEDROCK,
        # so this route reports the same methods as Converse.
        ("messages", {"UAGENT_BEDROCK_API_KEY": "k"}, "API key (Bearer)"),
        ("messages", {"AWS_BEARER_TOKEN_BEDROCK": "k"}, "API key (Bearer)"),
        ("messages", {}, "AWS credential chain (SigV4)"),
        # Gateway: the OpenAI client sends the configured key; a lone
        # AWS_BEARER_TOKEN_BEDROCK is never read on this route, and
        # with no configured key the client falls back to a dummy key,
        # so there is no auth method to report.
        ("gateway", {"UAGENT_BEDROCK_API_KEY": "k"}, "API key (Bearer)"),
        ("gateway", {"AWS_BEARER_TOKEN_BEDROCK": "k"}, None),
        ("gateway", {}, None),
    ],
)
def test_startup_banner_bedrock_auth_method_is_route_aware(
    monkeypatch, bedrock_api, env, expected
):
    from uagent import llmcapa_util

    monkeypatch.setenv("UAGENT_PROVIDER", "bedrock")
    monkeypatch.setenv("UAGENT_RESPONSES", "0")
    if bedrock_api is None:
        monkeypatch.delenv("UAGENT_BEDROCK_API", raising=False)
    else:
        monkeypatch.setenv("UAGENT_BEDROCK_API", bedrock_api)
    for name in _AUTH_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(runtime_banner, "_", lambda text: text)
    monkeypatch.setattr(runtime_banner, "_startup_optional_model_infos", lambda: [])
    monkeypatch.setattr(llmcapa_util, "current_model", lambda *_: "test-model")
    monkeypatch.setattr(llmcapa_util, "provider_allows_responses_api", lambda *_: False)
    monkeypatch.setattr(llmcapa_util, "deprecated_model_warning", lambda *_: None)

    core = SimpleNamespace(credential_store=SimpleNamespace(get=lambda name: None))
    banner = runtime_banner.build_startup_banner(
        core=core, workdir="workspace", workdir_source="cli"
    )

    if expected is None:
        assert "auth =" not in banner
    else:
        assert f"auth = {expected}" in banner


@pytest.mark.parametrize(
    "provider,google_mode,expected",
    [
        ("gemini", "interactions", "Gemini Interactions API"),
        ("gemini", "generate_content", "Gemini GenerateContent API"),
        ("vertexai", "interactions", "Vertex AI Interactions API"),
        ("vertexai", "generate_content", "Vertex AI GenerateContent API"),
        ("claude", "unused", "Anthropic Messages API"),
    ],
)
def test_startup_banner_shows_google_and_anthropic_api_mode(
    monkeypatch, provider, google_mode, expected
):
    from uagent import llmcapa_util
    from uagent.providers import gemini_api_mode

    monkeypatch.setenv("UAGENT_PROVIDER", provider)
    monkeypatch.setenv("UAGENT_RESPONSES", "0")
    monkeypatch.setattr(runtime_banner, "_", lambda text: text)
    monkeypatch.setattr(runtime_banner, "_startup_optional_model_infos", lambda: [])
    monkeypatch.setattr(llmcapa_util, "current_model", lambda *_: "test-model")
    monkeypatch.setattr(llmcapa_util, "provider_allows_responses_api", lambda *_: False)
    monkeypatch.setattr(llmcapa_util, "deprecated_model_warning", lambda *_: None)
    monkeypatch.setattr(
        gemini_api_mode,
        "gemini_api_mode",
        lambda *_args: google_mode,
    )

    banner = runtime_banner.build_startup_banner(
        core=SimpleNamespace(), workdir="workspace", workdir_source="cli"
    )

    assert f"LLM API mode = {expected}" in banner


def test_startup_banner_without_llmcapa_checks_skips_catalog_lookups(monkeypatch):
    import uagent.llmcapa_util as llmcapa_util

    monkeypatch.setattr(
        settings, "_current_settings", settings.DecisionSettings("none", "cli")
    )
    monkeypatch.setenv("UAGENT_PROVIDER", "openai")
    monkeypatch.setattr(runtime_banner, "_", lambda text: text)
    monkeypatch.setattr(runtime_banner, "_startup_optional_model_infos", lambda: [])

    calls = []
    monkeypatch.setattr(
        llmcapa_util,
        "provider_allows_responses_api",
        lambda *args, **kwargs: calls.append("responses") or True,
    )
    monkeypatch.setattr(
        llmcapa_util,
        "deprecated_model_warning",
        lambda *args, **kwargs: calls.append("deprecation") or "deprecated",
    )

    banner = runtime_banner.build_startup_banner(
        core=SimpleNamespace(),
        workdir="workspace",
        workdir_source="cli",
        llmcapa_checks=False,
    )

    assert banner.startswith("[INFO] workdir = workspace (source: cli)")
    assert calls == []
