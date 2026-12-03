from __future__ import annotations

import httpx
import pytest

from uagent.decision import (
    DecisionKind,
    DecisionQuestion,
    DecisionRequest,
    DecisionSettings,
    create_decision_provider,
)
from uagent.decision.cloudflare import (
    CloudflareDecisionConfigurationError,
    CloudflareDecisionError,
    CloudflareDecisionProvider,
    CloudflareDecisionConfig,
)


class FakeResponse:
    def __init__(self, payload, *, status_code=200):
        self._payload = payload
        self.status_code = status_code
        self.text = str(payload)

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class FakeClient:
    def __init__(self, response=None, *, error=None):
        self.response = response
        self.error = error
        self.calls = []
        self.closed = False

    def post(self, url, *, headers, json):
        self.calls.append({"url": url, "headers": dict(headers), "json": json})
        if self.error is not None:
            raise self.error
        return self.response

    def close(self):
        self.closed = True


def _settings():
    return DecisionSettings(provider="cloudflare", source="env")


def _environ(**overrides):
    values = {
        "UAGENT_DECISION_CLOUDFLARE_ACCOUNT_ID": "0123456789abcdef0123456789abcdef",
        "UAGENT_DECISION_CLOUDFLARE_API_TOKEN": "secret-token",
    }
    values.update(overrides)
    return values


def _request():
    return DecisionRequest(
        state={"message": "The checkout has failed for an hour."},
        questions=(
            DecisionQuestion(
                id="urgent",
                kind=DecisionKind.BOOLEAN,
                instruction="Is this urgent?",
            ),
            DecisionQuestion(
                id="team",
                kind=DecisionKind.CHOICE,
                instruction="Which team should handle this?",
                choices=("billing", "technical"),
                metadata={
                    "criteria": {
                        "billing": "Payments, invoices, and refunds",
                        "technical": "Outages, errors, and configuration",
                    }
                },
            ),
            DecisionQuestion(
                id="severity",
                kind=DecisionKind.SCORE,
                instruction="Rate the impact.",
                choices=("low", "medium", "high"),
            ),
        ),
    )


def _response():
    return FakeResponse(
        {
            "success": True,
            "result": {
                "model": "@cf/cloudflare/clef",
                "answers": {
                    "urgent": {"type": "noul", "noul": 0.9},
                    "team": {
                        "type": "choice",
                        "choice": "technical",
                        "confidence": 0.8,
                        "probabilities": {"billing": 0.2, "technical": 0.8},
                    },
                    "severity": {
                        "type": "score",
                        "score": 1.5,
                        "confidence": 0.7,
                        "probabilities": {"0": 0.1, "1": 0.3, "2": 0.6},
                    },
                },
                "usage": {"input_tokens": 25},
            },
            "errors": [],
            "messages": [],
        }
    )


def test_cloudflare_config_defaults_and_secret_is_not_repr():
    config = CloudflareDecisionConfig.from_environment(
        _environ(UAGENT_DECISION_CLOUDFLARE_API_TOKEN="top-secret")
    )

    assert config.model == "@cf/cloudflare/clef"
    assert config.request_model == "clef"
    assert config.base_url == "https://api.cloudflare.com/client/v4"
    assert config.endpoint == (
        "https://api.cloudflare.com/client/v4/accounts/"
        "0123456789abcdef0123456789abcdef/ai/run/@cf/cloudflare/clef"
    )
    assert config.api_token == "top-secret"
    assert "top-secret" not in repr(config)


@pytest.mark.parametrize(
    ("key", "value", "message"),
    [
        (
            "UAGENT_DECISION_CLOUDFLARE_ACCOUNT_ID",
            "not-an-account-id",
            "32-character account ID",
        ),
        (
            "UAGENT_DECISION_CLOUDFLARE_API_TOKEN",
            "",
            "API token",
        ),
        (
            "UAGENT_DECISION_CLOUDFLARE_MODEL",
            "@cf/cloudflare/clef?bad=1",
            "model ID",
        ),
        (
            "UAGENT_DECISION_CLOUDFLARE_MODEL",
            "@cf/../clef",
            "model ID",
        ),
        (
            "UAGENT_DECISION_CLOUDFLARE_BASE_URL",
            "https://user:pass@example.test/v1",
            "HTTP",
        ),
    ],
)
def test_cloudflare_config_rejects_invalid_values(key, value, message):
    environ = _environ(**{key: value})
    with pytest.raises(CloudflareDecisionConfigurationError, match=message):
        CloudflareDecisionConfig.from_environment(environ)


def test_cloudflare_config_accepts_canonical_cloudflare_environment_fallbacks():
    config = CloudflareDecisionConfig.from_environment(
        {
            "CLOUDFLARE_ACCOUNT_ID": "0123456789abcdef0123456789abcdef",
            "CLOUDFLARE_API_TOKEN": "fallback-token",
            "UAGENT_DECISION_CLOUDFLARE_MODEL": "@cf/cloudflare/clef-flash",
        }
    )

    assert config.model == "@cf/cloudflare/clef-flash"
    assert config.request_model == "clef-flash"
    assert config.api_token == "fallback-token"


def test_cloudflare_provider_maps_typed_questions_and_unwraps_rest_result():
    client = FakeClient(_response())
    provider = CloudflareDecisionProvider(
        settings=_settings(), environ=_environ(), client=client
    )
    request = _request()

    result = provider.decide(request)

    assert provider.name == "cloudflare"
    assert provider.model == "@cf/cloudflare/clef"
    assert result.provider == "cloudflare"
    assert result.model == "@cf/cloudflare/clef"
    assert result.skipped is False
    assert result.latency_ms >= 0.0
    assert result.answers["urgent"].value is True
    assert result.answers["urgent"].metadata["probability_true"] == pytest.approx(0.9)
    assert result.answers["urgent"].calibrated is False
    assert result.answers["team"].value == "technical"
    assert result.answers["team"].confidence == pytest.approx(0.8)
    assert result.answers["severity"].value == pytest.approx(1.5)
    assert result.answers["severity"].metadata["probabilities"]["2"] == 0.6

    assert len(client.calls) == 1
    call = client.calls[0]
    assert call["url"].endswith("/ai/run/@cf/cloudflare/clef")
    assert call["headers"]["Authorization"] == "Bearer secret-token"
    assert call["json"]["model"] == "clef"
    assert call["json"]["state"] == request.state
    assert call["json"]["questions"]["urgent"] == {
        "type": "noul",
        "instructions": "Is this urgent?",
    }
    assert call["json"]["questions"]["team"]["criteria"] == {
        "billing": "Payments, invoices, and refunds",
        "technical": "Outages, errors, and configuration",
    }
    assert call["json"]["questions"]["severity"]["criteria"] == [
        "low",
        "medium",
        "high",
    ]


def test_cloudflare_provider_accepts_direct_worker_binding_response_shape():
    client = FakeClient(
        FakeResponse(
            {
                "model": "clef-flash",
                "answers": {
                    "urgent": {"type": "noul", "noul": 0.3},
                    "team": {
                        "type": "choice",
                        "choice": "billing",
                        "confidence": 0.7,
                        "probabilities": {"billing": 0.7, "technical": 0.3},
                    },
                    "severity": {
                        "type": "score",
                        "score": 0.4,
                        "confidence": 0.8,
                        "probabilities": {"0": 0.6, "1": 0.3, "2": 0.1},
                    },
                },
            }
        )
    )
    provider = CloudflareDecisionProvider(
        settings=_settings(),
        environ=_environ(UAGENT_DECISION_CLOUDFLARE_MODEL="@cf/cloudflare/clef-flash"),
        client=client,
    )

    result = provider.decide(_request())

    assert result.model == "clef-flash"
    assert result.answers["urgent"].value is False
    assert result.answers["team"].value == "billing"


def test_cloudflare_provider_is_registered_lazily():
    client = FakeClient(_response())
    provider = create_decision_provider(_settings(), environ=_environ(), client=client)

    assert isinstance(provider, CloudflareDecisionProvider)
    assert provider.name == "cloudflare"


def test_cloudflare_provider_rejects_http_errors_and_masks_token():
    provider = CloudflareDecisionProvider(
        settings=_settings(),
        environ=_environ(),
        client=FakeClient(
            FakeResponse(
                {"errors": [{"message": "Invalid token secret-token"}]},
                status_code=403,
            )
        ),
    )

    with pytest.raises(CloudflareDecisionError, match="HTTP 403") as exc_info:
        provider.decide(_request())

    assert "secret-token" not in str(exc_info.value)
    assert "********" in str(exc_info.value)


def test_cloudflare_provider_rejects_api_envelope_failure_even_with_http_200():
    provider = CloudflareDecisionProvider(
        settings=_settings(),
        environ=_environ(),
        client=FakeClient(
            FakeResponse(
                {
                    "success": False,
                    "errors": [{"message": "Invalid token"}],
                }
            )
        ),
    )

    with pytest.raises(CloudflareDecisionError, match="request was rejected"):
        provider.decide(_request())


def test_cloudflare_provider_rejects_missing_answers():
    provider = CloudflareDecisionProvider(
        settings=_settings(),
        environ=_environ(),
        client=FakeClient(FakeResponse({"result": {"answers": {}}})),
    )

    with pytest.raises(CloudflareDecisionError, match="missing answer 'urgent'"):
        provider.decide(_request())


def test_cloudflare_provider_validates_request_before_http():
    client = FakeClient(FakeResponse({}))
    provider = CloudflareDecisionProvider(
        settings=_settings(), environ=_environ(), client=client
    )

    invalid = DecisionRequest(
        state="state",
        questions=(
            DecisionQuestion(
                id="invalid id",
                kind=DecisionKind.BOOLEAN,
                instruction="Is this valid?",
            ),
        ),
    )
    with pytest.raises(CloudflareDecisionError, match="question IDs"):
        provider.decide(invalid)

    too_many = DecisionRequest(
        state="state",
        questions=tuple(
            DecisionQuestion(
                id=f"q{i}",
                kind=DecisionKind.BOOLEAN,
                instruction="Is this valid?",
            )
            for i in range(65)
        ),
    )
    with pytest.raises(CloudflareDecisionError, match="at most 64"):
        provider.decide(too_many)

    assert client.calls == []


def test_cloudflare_provider_reports_transport_failures():
    request = httpx.Request(
        "POST",
        "https://api.cloudflare.com/client/v4/accounts/"
        "0123456789abcdef0123456789abcdef/ai/run/@cf/cloudflare/clef",
    )
    provider = CloudflareDecisionProvider(
        settings=_settings(),
        environ=_environ(),
        client=FakeClient(error=httpx.ConnectError("offline", request=request)),
    )

    with pytest.raises(CloudflareDecisionError, match="ConnectError"):
        provider.decide(_request())


def test_injected_client_is_not_closed_by_cloudflare_provider():
    client = FakeClient(_response())
    provider = CloudflareDecisionProvider(
        settings=_settings(), environ=_environ(), client=client
    )

    provider.close()
    provider.close()

    assert client.closed is False
