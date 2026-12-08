from __future__ import annotations

from uagent.decision import (
    DecisionKind,
    DecisionQuestion,
    DecisionRequest,
    DecisionSettings,
    create_decision_provider,
)
from uagent.decision.alibaba import AlibabaDecisionProvider
from uagent.decision.typesafe import (
    TypeSafeDecisionConfig,
    TypeSafeDecisionConfigurationError,
)


class FakeResponse:
    status_code = 200

    def json(self):
        return {
            "model": "decision-model-preview",
            "answers": {
                "route": {
                    "type": "choice",
                    "choice": "support",
                    "confidence": 0.91,
                    "probabilities": {"support": 0.91, "billing": 0.09},
                }
            },
        }


class FakeClient:
    def __init__(self):
        self.calls = []

    def post(self, url, *, headers, json):
        self.calls.append({"url": url, "headers": headers, "json": json})
        return FakeResponse()


def _request():
    return DecisionRequest(
        state={"ticket": "My payment has not arrived."},
        questions=(
            DecisionQuestion(
                id="route",
                kind=DecisionKind.CHOICE,
                instruction="Which team should handle this?",
                choices=("support", "billing"),
            ),
        ),
    )


def test_alibaba_config_builds_workspace_scoped_systemone_endpoint():
    config = TypeSafeDecisionConfig.from_environment(
        {
            "UAGENT_DECISION_ALIBABA_WORKSPACE_ID": "workspace-123",
            "UAGENT_DECISION_ALIBABA_REGION": "ap-southeast-1",
            "DASHSCOPE_API_KEY": "test-key",
        },
        provider="alibaba",
    )

    assert config.model == "decision-model-preview"
    assert config.endpoint == (
        "https://workspace-123.ap-southeast-1.maas.aliyuncs.com"
        "/compatible-mode/v1/systemone"
    )
    assert config.api_key == "test-key"
    assert "test-key" not in repr(config)


def test_alibaba_config_accepts_full_endpoint_and_stable_model():
    config = TypeSafeDecisionConfig.from_environment(
        {
            "UAGENT_DECISION_ALIBABA_ENDPOINT": "https://workspace.maas.example/compatible-mode/v1/systemone",
            "UAGENT_DECISION_ALIBABA_DEPNAME": "decision-model",
            "UAGENT_DECISION_ALIBABA_API_KEY": "test-key",
        },
        provider="alibaba",
    )

    assert config.model == "decision-model"
    assert (
        config.endpoint == "https://workspace.maas.example/compatible-mode/v1/systemone"
    )


def test_alibaba_config_rejects_unknown_region():
    try:
        TypeSafeDecisionConfig.from_environment(
            {
                "UAGENT_DECISION_ALIBABA_WORKSPACE_ID": "workspace-123",
                "UAGENT_DECISION_ALIBABA_REGION": "unknown-region",
                "UAGENT_DECISION_ALIBABA_API_KEY": "test-key",
            },
            provider="alibaba",
        )
    except TypeSafeDecisionConfigurationError as exc:
        assert "region" in str(exc)
    else:
        raise AssertionError("expected invalid Alibaba region to be rejected")


def test_alibaba_registry_adapter_posts_systemone_request(monkeypatch):
    monkeypatch.setattr(
        "uagent.decision.capabilities.get_capability", lambda *_a, **_k: None
    )
    client = FakeClient()
    provider = create_decision_provider(
        DecisionSettings("alibaba"),
        environ={
            "UAGENT_DECISION_ALIBABA_WORKSPACE_ID": "workspace-123",
            "UAGENT_DECISION_ALIBABA_REGION": "cn-beijing",
            "UAGENT_DECISION_ALIBABA_API_KEY": "test-key",
        },
        client=client,
    )

    assert isinstance(provider, AlibabaDecisionProvider)
    result = provider.decide(_request())

    assert provider.name == "alibaba"
    assert provider.model == "decision-model-preview"
    assert result.provider == "alibaba"
    assert result.answers["route"].value == "support"
    assert result.answers["route"].confidence == 0.91
    call = client.calls[0]
    assert call["url"] == (
        "https://workspace-123.cn-beijing.maas.aliyuncs.com"
        "/compatible-mode/v1/systemone"
    )
    assert call["headers"]["Authorization"] == "Bearer test-key"
    assert call["json"] == {
        "state": {"ticket": "My payment has not arrived."},
        "model": "decision-model-preview",
        "questions": {
            "route": {
                "type": "choice",
                "instructions": "Which team should handle this?",
                "criteria": {"support": None, "billing": None},
            }
        },
    }
    provider.close()
