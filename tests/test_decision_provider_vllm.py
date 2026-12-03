from __future__ import annotations

import pytest

from uagent.decision import (
    DecisionKind,
    DecisionQuestion,
    DecisionRequest,
    DecisionSettings,
    create_decision_provider,
)
from uagent.decision.vllm import (
    VLLMDecisionConfigurationError,
    VLLMDecisionProvider,
    VLLMDecisionConfig,
)


class FakeResponse:
    def __init__(self, payload, *, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def json(self):
        return self._payload


class FakeClient:
    def __init__(self, response):
        self.response = response
        self.calls = []
        self.closed = False

    def post(self, url, *, headers, json):
        self.calls.append({"url": url, "headers": dict(headers), "json": json})
        return self.response

    def close(self):
        self.closed = True


def _settings():
    return DecisionSettings(provider="vllm", source="env")


def _environ(**overrides):
    values = {
        "UAGENT_DECISION_VLLM_DEPNAME": "clef:27b",
        "UAGENT_DECISION_VLLM_BASE_URL": "http://aispark1.example.test/v1",
    }
    values.update(overrides)
    return values


def _request():
    return DecisionRequest(
        state="Synthetic test ticket: checkout is unavailable for all customers.",
        questions=(
            DecisionQuestion(
                id="urgent",
                kind=DecisionKind.BOOLEAN,
                instruction="Does this report indicate an urgent outage?",
            ),
        ),
    )


def _response():
    return FakeResponse(
        {
            "model": "clef-27b",
            "answers": [
                {
                    "type": "predicate",
                    "name": "urgent",
                    "probability": 0.976,
                }
            ],
        }
    )


def test_vllm_config_requires_model_and_base_url():
    with pytest.raises(VLLMDecisionConfigurationError, match="DEPNAME is required"):
        VLLMDecisionConfig.from_environment({})

    with pytest.raises(VLLMDecisionConfigurationError, match="BASE_URL is required"):
        VLLMDecisionConfig.from_environment(
            {"UAGENT_DECISION_VLLM_DEPNAME": "clef:27b"}
        )


def test_vllm_config_can_reuse_main_vllm_base_url():
    config = VLLMDecisionConfig.from_environment(
        {
            "UAGENT_DECISION_VLLM_DEPNAME": "clef:27b",
            "UAGENT_VLLM_BASE_URL": "http://aispark1.example.test/v1/",
        }
    )

    assert config.model == "clef:27b"
    assert config.base_url == "http://aispark1.example.test/v1"
    assert config.api_key == ""


def test_vllm_decision_provider_uses_decisions_protocol_without_forwarding_other_keys():
    client = FakeClient(_response())
    provider = VLLMDecisionProvider(
        settings=_settings(),
        environ=_environ(UAGENT_OPENAI_API_KEY="unrelated-openai-key"),
        client=client,
    )

    result = provider.decide(_request())

    assert provider.name == "vllm"
    assert provider.model == "clef:27b"
    assert result.provider == "vllm"
    assert result.model == "clef-27b"
    assert result.answers["urgent"].value is True
    assert result.answers["urgent"].confidence == pytest.approx(0.976)
    assert client.calls == [
        {
            "url": "http://aispark1.example.test/v1/decisions",
            "headers": {"Content-Type": "application/json"},
            "json": {
                "model": "clef:27b",
                "input": "Synthetic test ticket: checkout is unavailable for all customers.",
                "questions": [
                    {
                        "name": "urgent",
                        "type": "predicate",
                        "instructions": "Does this report indicate an urgent outage?",
                    }
                ],
            },
        }
    ]


def test_vllm_decision_provider_sends_only_explicit_vllm_key():
    client = FakeClient(_response())
    provider = VLLMDecisionProvider(
        settings=_settings(),
        environ=_environ(
            UAGENT_DECISION_VLLM_API_KEY="explicit-vllm-key",
            UAGENT_OPENAI_API_KEY="unrelated-openai-key",
        ),
        client=client,
    )

    provider.decide(_request())

    assert client.calls[0]["headers"]["Authorization"] == "Bearer explicit-vllm-key"


def test_vllm_decision_provider_is_registered_lazily():
    provider = create_decision_provider(
        _settings(), environ=_environ(), client=FakeClient(_response())
    )

    assert isinstance(provider, VLLMDecisionProvider)
    assert provider.name == "vllm"


def test_vllm_decision_provider_closes_owned_client_only():
    client = FakeClient(_response())
    provider = VLLMDecisionProvider(
        settings=_settings(), environ=_environ(), client=client
    )

    provider.close()
    provider.close()

    assert client.closed is False
