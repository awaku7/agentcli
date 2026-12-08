import sys
import types

import pytest

from uagent.decision import (
    DecisionAnswer,
    DecisionConfigurationError,
    DecisionQuestion,
    DecisionRequest,
    DecisionResult,
    DecisionSettings,
    configure_decision_settings,
    get_decision_settings,
    resolve_decision_settings,
)
from uagent.decision import registry
from uagent.util_common import parse_startup_args


@pytest.fixture(autouse=True)
def _reset_decision_settings():
    configure_decision_settings(environ={})
    yield
    configure_decision_settings(environ={})


def test_default_decision_provider_is_none():
    settings = resolve_decision_settings(environ={})

    assert settings == DecisionSettings(provider="none", source="default")


def test_vllm_main_provider_with_decision_model_but_no_base_url_keeps_none_default():
    settings = resolve_decision_settings(
        environ={
            "UAGENT_PROVIDER": "vllm",
            "UAGENT_DECISION_OPENAI_DEPNAME": "clef:27b",
        }
    )

    assert settings == DecisionSettings(provider="none", source="default")
    assert settings.enabled is False


def test_openai_main_provider_selects_openai_decision_provider_by_default():
    settings = resolve_decision_settings(environ={"UAGENT_PROVIDER": "openai"})

    assert settings == DecisionSettings(provider="openai", source="provider_default")
    assert settings.enabled is True


def test_alibaba_main_provider_selects_alibaba_decision_provider_by_default():
    settings = resolve_decision_settings(environ={"UAGENT_PROVIDER": "alibaba"})

    assert settings == DecisionSettings(provider="alibaba", source="provider_default")
    assert settings.enabled is True


def test_vllm_decision_provider_resolves_from_environment():
    settings = resolve_decision_settings(environ={"UAGENT_DECISION_PROVIDER": "vllm"})

    assert settings == DecisionSettings(provider="vllm", source="env")
    assert settings.enabled is True


def test_vllm_main_provider_infers_openai_decision_adapter_from_decision_model():
    settings = resolve_decision_settings(
        environ={
            "UAGENT_PROVIDER": "vllm",
            "UAGENT_VLLM_BASE_URL": "http://aispark1.example.test/v1",
            "UAGENT_DECISION_OPENAI_DEPNAME": "clef:27b",
        }
    )

    assert settings == DecisionSettings(provider="openai", source="provider_default")


def test_vllm_main_provider_infers_vllm_decision_adapter_from_vllm_model_setting():
    settings = resolve_decision_settings(
        environ={
            "UAGENT_PROVIDER": "vllm",
            "UAGENT_VLLM_BASE_URL": "http://aispark1.example.test/v1",
            "UAGENT_DECISION_VLLM_DEPNAME": "clef:27b",
        }
    )

    assert settings == DecisionSettings(provider="vllm", source="provider_default")


def test_vllm_main_provider_without_decision_model_keeps_none_default():
    settings = resolve_decision_settings(environ={"UAGENT_PROVIDER": "vllm"})

    assert settings == DecisionSettings(provider="none", source="default")


def test_cloudflare_decision_provider_resolves_from_environment():
    settings = resolve_decision_settings(
        environ={"UAGENT_DECISION_PROVIDER": "cloudflare"}
    )

    assert settings == DecisionSettings(provider="cloudflare", source="env")
    assert settings.enabled is True


def test_gemini_main_provider_selects_google_decision_provider_by_default():
    settings = resolve_decision_settings(environ={"UAGENT_PROVIDER": "gemini"})

    assert settings == DecisionSettings(provider="google", source="provider_default")
    assert settings.enabled is True


def test_unconfigured_non_decision_main_provider_keeps_none_as_the_default():
    settings = resolve_decision_settings(environ={"UAGENT_PROVIDER": "claude"})

    assert settings == DecisionSettings(provider="none", source="default")


def test_azure_foundry_endpoint_selects_catalog_decision_provider_by_default():
    settings = resolve_decision_settings(
        environ={
            "UAGENT_PROVIDER": "azure",
            "UAGENT_AZURE_BASE_URL": "https://resource.services.ai.azure.com",
        }
    )

    assert settings == DecisionSettings(provider="auto", source="provider_default")


def test_azure_openai_endpoint_does_not_infer_foundry_decisions():
    settings = resolve_decision_settings(
        environ={
            "UAGENT_PROVIDER": "azure",
            "UAGENT_AZURE_BASE_URL": "https://resource.openai.azure.com",
        }
    )

    assert settings == DecisionSettings(provider="none", source="default")


def test_azure_explicit_decision_endpoint_selects_catalog_provider():
    settings = resolve_decision_settings(
        environ={
            "UAGENT_PROVIDER": "azure",
            "UAGENT_DECISION_ENDPOINT": (
                "https://resource.example/providers/microsoft/v1/systemone"
            ),
        }
    )

    assert settings == DecisionSettings(provider="auto", source="provider_default")


def test_explicit_none_disables_openai_provider_default():
    settings = resolve_decision_settings(
        environ={
            "UAGENT_PROVIDER": "openai",
            "UAGENT_DECISION_PROVIDER": "none",
        }
    )

    assert settings == DecisionSettings(provider="none", source="env")


def test_explicit_none_disables_gemini_provider_default():
    settings = resolve_decision_settings(
        environ={
            "UAGENT_PROVIDER": "gemini",
            "UAGENT_DECISION_PROVIDER": "none",
        }
    )

    assert settings == DecisionSettings(provider="none", source="env")


def test_decision_provider_resolves_from_environment():
    settings = resolve_decision_settings(environ={"UAGENT_DECISION_PROVIDER": "laya"})

    assert settings.provider == "laya"
    assert settings.source == "env"
    assert settings.enabled is True


def test_catalog_auto_provider_resolves_from_environment():
    settings = resolve_decision_settings(environ={"UAGENT_DECISION_PROVIDER": "auto"})

    assert settings == DecisionSettings(provider="auto", source="env")
    assert settings.enabled is True


def test_cli_decision_provider_overrides_environment():
    settings = resolve_decision_settings(
        cli_provider="typesafe",
        environ={"UAGENT_DECISION_PROVIDER": "laya"},
    )

    assert settings.provider == "typesafe"
    assert settings.source == "cli"


def test_cli_none_overrides_inferred_openai_decision_provider():
    settings = resolve_decision_settings(
        cli_provider="none",
        environ={"UAGENT_PROVIDER": "openai"},
    )

    assert settings == DecisionSettings(provider="none", source="cli")


def test_invalid_environment_decision_provider_is_rejected():
    with pytest.raises(DecisionConfigurationError):
        resolve_decision_settings(
            environ={"UAGENT_DECISION_PROVIDER": "unknown-provider"},
        )


def test_inactive_provider_specific_settings_are_ignored():
    settings = resolve_decision_settings(
        environ={
            "UAGENT_DECISION_TYPESAFE_API_KEY": "not-used",
            "UAGENT_DECISION_LAYA_DEPNAME": "laya-multilingual",
        },
    )

    assert settings.provider == "none"


def test_configured_settings_are_shared_process_state():
    configured = configure_decision_settings(
        cli_provider="laya",
        environ={"UAGENT_DECISION_PROVIDER": "typesafe"},
    )

    assert get_decision_settings() is configured
    assert get_decision_settings().provider == "laya"


def test_none_factory_does_not_import_any_adapter(monkeypatch):
    def fail_import(_name):
        raise AssertionError("adapter import must not happen for provider=none")

    monkeypatch.setattr(registry.importlib, "import_module", fail_import)

    assert (
        registry.create_decision_provider(
            DecisionSettings(provider="none", source="default")
        )
        is None
    )


@pytest.mark.parametrize(
    ("provider_name", "module_name", "class_name"),
    [
        (
            "cloudflare",
            "uagent.decision.cloudflare",
            "CloudflareDecisionProvider",
        ),
        (
            "vllm",
            "uagent.decision.vllm",
            "VLLMDecisionProvider",
        ),
        (
            "auto",
            "uagent.decision.catalog",
            "CatalogDecisionProvider",
        ),
        (
            "typesafe",
            "uagent.decision.typesafe",
            "TypeSafeDecisionProvider",
        ),
        (
            "openrouter",
            "uagent.decision.openrouter",
            "OpenRouterDecisionProvider",
        ),
        ("openai", "uagent.decision.openai", "OpenAIDecisionProvider"),
        ("google", "uagent.decision.google", "GoogleDecisionProvider"),
        ("laya", "uagent.decision.laya", "LayaDecisionProvider"),
    ],
)
def test_non_none_factory_imports_only_selected_adapter(
    monkeypatch,
    provider_name,
    module_name,
    class_name,
):
    imported = []

    class FakeProvider:
        def __init__(self, *, settings, marker=None):
            self.settings = settings
            self.marker = marker

    def fake_import(name):
        imported.append(name)
        assert name == module_name
        return types.SimpleNamespace(**{class_name: FakeProvider})

    monkeypatch.setattr(registry.importlib, "import_module", fake_import)

    settings = DecisionSettings(provider=provider_name, source="env")
    provider = registry.create_decision_provider(settings, marker="ok")

    assert imported == [module_name]
    assert provider.settings is settings
    assert provider.marker == "ok"


def test_decision_result_serialization_omits_raw_by_default():
    question = DecisionQuestion(
        id="goal_status",
        kind="choice",
        instruction="Choose the current goal status.",
        choices=("COMPLETE", "CONTINUE"),
    )
    request = DecisionRequest(
        state={"goal": "finish the task"},
        questions=(question,),
    )
    result = DecisionResult(
        provider="laya",
        model="laya-multilingual",
        answers={
            "goal_status": DecisionAnswer(
                value="CONTINUE",
                confidence=0.7,
                calibrated=False,
            )
        },
        latency_ms=12.5,
        raw=object(),
    )

    assert request.to_dict()["questions"][0]["kind"] == "choice"
    payload = result.to_dict()
    assert payload["answers"]["goal_status"]["value"] == "CONTINUE"
    assert "raw" not in payload


@pytest.mark.parametrize(
    "provider_name", ["laya", "openai", "google", "auto", "cloudflare", "vllm"]
)
def test_parse_startup_args_accepts_decision_provider(monkeypatch, provider_name):
    monkeypatch.setattr(
        sys,
        "argv",
        ["uag", "--decision-provider", provider_name],
    )

    args, unknown = parse_startup_args()

    assert args["decision_provider"] == provider_name
    assert unknown == []
