"""Settings and conditions that only the older round path used to handle."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from uagent.providers.grok_runtime import apply_grok_options
from uagent.providers.openai_compatible_runtime import OpenAICompatibleRuntime
from uagent.providers.openai_projection_policy import build_openai_projection
from uagent.runtime import round_identity
from uagent.runtime.round_contracts import ProviderProjection, RoundIdentifiers
from uagent.runtime.round_identity import CredentialStoreWorkspaceKeyProvider

_GROK_SETTINGS = (
    "UAGENT_REASONING",
    "UAGENT_REASONING_EFFORT",
    "UAGENT_STOP",
    "UAGENT_SEED",
    "UAGENT_FREQUENCY_PENALTY",
    "UAGENT_PRESENCE_PENALTY",
)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.setattr(round_identity, "_PROCESS_KEYS", {})
    for name in (*_GROK_SETTINGS, "UAGENT_OPENROUTER_FALLBACK_MODELS"):
        monkeypatch.delenv(name, raising=False)


class _Store:
    def __init__(self, *, get=None, set=None):
        self._get, self._set = get, set

    def get(self, _name):
        if isinstance(self._get, Exception):
            raise self._get
        return self._get

    def set(self, _credential):
        if self._set is not None:
            raise self._set


@pytest.mark.parametrize(
    "store",
    [
        _Store(get=OSError("the keyring is locked")),
        _Store(set=OSError("read-only")),
        _Store(get=SimpleNamespace(secret="AAAA")),
    ],
)
def test_the_model_can_be_asked_without_a_credential_store(store):
    key = CredentialStoreWorkspaceKeyProvider(store).get_key("workspace")
    assert len(key) == 32
    # Every round of the conversation gets the same one.
    assert CredentialStoreWorkspaceKeyProvider(store).get_key("workspace") == key
    assert CredentialStoreWorkspaceKeyProvider(store).get_key("other") != key


def test_a_store_that_cannot_be_opened(monkeypatch):
    def fail():
        raise RuntimeError("no backend")

    monkeypatch.setattr(round_identity, "get_default_credential_store", fail)
    assert len(CredentialStoreWorkspaceKeyProvider().get_key("workspace")) == 32


@pytest.mark.parametrize(
    ("sent", "expected"),
    [
        ("minimal", "low"),
        ("auto", "medium"),
        ("high", "high"),
        ("xhigh", "xhigh"),
        ("max", "xhigh"),
        ("something", None),
    ],
)
def test_grok_gets_an_effort_that_its_sdk_knows(sent, expected):
    options = {"reasoning_effort": sent}
    apply_grok_options(options)
    assert options.get("reasoning_effort") == expected


def test_grok_gets_its_own_settings(monkeypatch):
    monkeypatch.setenv("UAGENT_REASONING_EFFORT", "low")
    monkeypatch.setenv("UAGENT_STOP", "END, STOP,")
    monkeypatch.setenv("UAGENT_SEED", "7")
    monkeypatch.setenv("UAGENT_FREQUENCY_PENALTY", "0.5")
    monkeypatch.setenv("UAGENT_PRESENCE_PENALTY", "not a number")
    options = {"temperature": 0.3}
    apply_grok_options(options)
    assert options == {
        "temperature": 0.3,
        "reasoning_effort": "low",
        "stop": ["END", "STOP"],
        "seed": 7,
        "frequency_penalty": 0.5,
    }
    # The shared setting comes first, also when it turns reasoning off.
    monkeypatch.setenv("UAGENT_REASONING", "off")
    options = {}
    apply_grok_options(options)
    assert "reasoning_effort" not in options


def test_grok_sdk_accepts_the_options():
    chat = pytest.importorskip("xai_sdk").Client(api_key="x").chat
    schema = {"type": "object", "properties": {"answer": {"type": "string"}}}
    options = {
        "reasoning_effort": "minimal",
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "answer", "strict": True, "schema": schema},
        },
    }
    apply_grok_options(options)
    request = chat.create(model="grok-4", **options).proto
    assert json.loads(request.response_format.schema) == schema

    options = {"response_format": {"type": "json_object"}}
    apply_grok_options(options)
    chat.create(model="grok-4", **options)


@pytest.mark.parametrize(
    ("model", "expected"),
    [("openrouter/auto", ["first", "second"]), ("some/model", None)],
)
def test_openrouter_gets_its_fallback_models(monkeypatch, model, expected):
    monkeypatch.setenv("UAGENT_OPENROUTER_FALLBACK_MODELS", "first, second")
    runtime = OpenAICompatibleRuntime(
        client=None,
        provider="openrouter",
        model=model,
        identifiers=RoundIdentifiers("t", "r", "a", "q", "s", 1),
        transport="chat_completions",
    )
    request = runtime.serialize(
        ProviderProjection(
            plan_id="plan",
            projection_id="projection",
            provider="openrouter",
            model=model,
            transport="chat_completions",
            messages=({"role": "user", "content": "hello"},),
            tool_specs=(),
            options={},
        )
    )
    # The OpenAI client refuses arguments that it does not know.
    assert "models" not in request.payload
    assert (request.payload.get("extra_body") or {}).get("models") == expected


@pytest.mark.parametrize(
    ("setting", "expected"),
    [("minimal", "low"), ("medium", "medium"), ("xhigh", "high")],
)
def test_inception_gets_an_effort_that_it_knows(monkeypatch, setting, expected):
    monkeypatch.setenv("UAGENT_REASONING", setting)
    projection = build_openai_projection(
        provider="inception",
        model="mercury-2.5",
        transport="chat_completions",
        messages=[{"role": "user", "content": "hello"}],
        send_tools=False,
        compaction_threshold=1000,
    )
    assert projection.options["reasoning_effort"] == expected
