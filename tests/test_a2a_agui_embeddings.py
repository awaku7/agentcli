"""AG-UI embeddings endpoint: request checks, response shape and errors."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from uagent.a2a import agui_embeddings, server
from uagent.a2a.task_store import InMemoryTaskStore
from uagent.auth.credential_store import InMemoryCredentialStore
from uagent.embeddings import (
    EmbeddingError,
    EmbeddingNotConfiguredError,
    EmbeddingResult,
)


async def _allow_auth():
    return {"subject": "test"}


def _serve(monkeypatch, *, gate: bool = True) -> TestClient:
    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1" if gate else "0")
    monkeypatch.setattr(server, "require_bearer_auth", _allow_auth)
    monkeypatch.setattr(server, "_build_task_store", InMemoryTaskStore)
    return TestClient(
        server.build_app(credential_store=object(), sandbox_required=False)
    )


def _embedder(monkeypatch, *, error=None, tokens=None):
    calls = []

    def embed(texts):
        calls.append(texts)
        if error is not None:
            raise error
        return EmbeddingResult("openai", "m", [[float(len(t))] for t in texts], tokens)

    monkeypatch.setattr(agui_embeddings, "embed_texts", embed)
    return calls


def test_list_input_returns_one_vector_per_text(monkeypatch):
    _embedder(monkeypatch, tokens=5)
    response = _serve(monkeypatch).post("/agui/embeddings", json={"input": ["a", "bb"]})

    assert response.status_code == 200
    assert response.json() == {
        "ok": True,
        "provider": "openai",
        "model": "m",
        "embeddings": [[1.0], [2.0]],
        "usage": {"inputTokens": 5},
    }


def test_string_input_and_unreported_usage(monkeypatch):
    calls = _embedder(monkeypatch)
    body = _serve(monkeypatch).post("/agui/embeddings", json={"input": "abc"}).json()

    assert calls == [["abc"]]
    assert body["embeddings"] == [[3.0]]
    assert "usage" not in body


@pytest.mark.parametrize(
    "body",
    [
        [],
        {},
        {"input": []},
        {"input": ["a", " "]},
        {"input": ["a", 1]},
        {"input": "a", "model": "other"},
        {"input": ["a"] * (agui_embeddings.MAX_INPUTS + 1)},
        {"input": "a" * (agui_embeddings.MAX_INPUT_CHARS + 1)},
        {"input": ["a" * agui_embeddings.MAX_INPUT_CHARS] * 32},
    ],
)
def test_invalid_input_never_reaches_the_provider(monkeypatch, body):
    calls = _embedder(monkeypatch)
    response = _serve(monkeypatch).post("/agui/embeddings", json=body)

    assert response.status_code == 400
    assert response.json()["error"]["status"] == "INVALID_ARGUMENT"
    assert calls == []


@pytest.mark.parametrize(
    ("error", "status_code", "status"),
    [
        (EmbeddingNotConfiguredError("not set"), 409, "FAILED_PRECONDITION"),
        (EmbeddingError("x", status_code=400), 400, "INVALID_ARGUMENT"),
        (EmbeddingError("x", status_code=429), 429, "RESOURCE_EXHAUSTED"),
        (EmbeddingError("x", status_code=401), 502, "UNAVAILABLE"),
        (EmbeddingError("x"), 502, "UNAVAILABLE"),
    ],
)
def test_provider_failures(monkeypatch, error, status_code, status):
    _embedder(monkeypatch, error=error)
    response = _serve(monkeypatch).post("/agui/embeddings", json={"input": "a"})

    assert response.status_code == status_code
    assert response.json()["error"]["status"] == status


def test_capabilities_report_the_limits(monkeypatch):
    monkeypatch.setenv("UAGENT_EMBEDDING_PROVIDER", "ollama")
    monkeypatch.setenv("UAGENT_OLLAMA_EMBEDDING_DEPNAME", "bge-m3")
    body = _serve(monkeypatch).get("/agui/capabilities").json()

    assert body["embeddings"] == {
        "configured": True,
        "maxInputs": 256,
        "maxInputChars": 32000,
        "maxTotalChars": 1000000,
    }


def test_route_is_behind_the_gate(monkeypatch):
    client = _serve(monkeypatch, gate=False)
    assert client.post("/agui/embeddings", json={"input": "a"}).status_code == 404


def test_route_requires_the_bearer_token(monkeypatch):
    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1")
    monkeypatch.setenv("UAGENT_A2A_TOKEN", "agui-" + "embeddings-token")
    monkeypatch.setattr(server, "_build_task_store", InMemoryTaskStore)
    client = TestClient(
        server.build_app(
            credential_store=InMemoryCredentialStore(), sandbox_required=False
        )
    )
    assert client.post("/agui/embeddings", json={"input": "a"}).status_code == 401
