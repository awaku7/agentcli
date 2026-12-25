"""AG-UI chunks endpoint: options, request checks and errors."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from uagent.a2a import agui_chunks, server
from uagent.a2a.task_store import InMemoryTaskStore
from uagent.auth.credential_store import InMemoryCredentialStore


async def _allow_auth():
    return {"subject": "test"}


def _serve(monkeypatch, *, gate: bool = True) -> TestClient:
    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1" if gate else "0")
    monkeypatch.setattr(server, "require_bearer_auth", _allow_auth)
    monkeypatch.setattr(server, "_build_task_store", InMemoryTaskStore)
    return TestClient(
        server.build_app(credential_store=object(), sandbox_required=False)
    )


def test_short_text_is_one_chunk(monkeypatch):
    response = _serve(monkeypatch).post(
        "/agui/chunks", json={"text": "一文目です。Second one."}
    )
    assert response.status_code == 200
    assert response.json() == {
        "ok": True,
        "chunks": [{"text": "一文目です。Second one.", "cut": False}],
    }


def test_options_reach_the_splitter(monkeypatch):
    client = _serve(monkeypatch)
    sentence = "あ" * 39 + "。"
    text = sentence * 3

    plain = client.post(
        "/agui/chunks", json={"text": text, "size": 80, "overlapSentences": 0}
    ).json()
    overlapped = client.post("/agui/chunks", json={"text": text, "size": 80}).json()

    assert [c["text"] for c in plain["chunks"]] == [sentence * 2, sentence]
    assert [c["text"] for c in overlapped["chunks"]] == [sentence * 2] * 2


def test_an_oversized_passage_is_refused_or_cut(monkeypatch):
    client = _serve(monkeypatch)
    body = {"text": "あ" * 150, "size": 50, "maxSize": 100}

    refused = client.post("/agui/chunks", json=body)
    cut = client.post("/agui/chunks", json={**body, "onOversize": "split"}).json()

    assert refused.status_code == 400
    assert "line 1" in refused.json()["error"]["message"]
    assert [c["cut"] for c in cut["chunks"]] == [True] * 3


@pytest.mark.parametrize(
    "body",
    [
        [],
        {},
        {"text": " "},
        {"text": 1},
        {"text": "a", "language": "ja"},
        {"text": "a", "size": 49},
        {"text": "a", "size": True},
        {"text": "a", "size": 100, "maxSize": 99},
        {"text": "a", "maxSize": 32001},
        {"text": "a", "overlapSentences": 6},
        {"text": "a", "onOversize": "drop"},
        {"text": "a" * (agui_chunks.MAX_TEXT_CHARS + 1)},
    ],
)
def test_invalid_requests(monkeypatch, body):
    response = _serve(monkeypatch).post("/agui/chunks", json=body)
    assert response.status_code == 400
    assert response.json()["error"]["status"] == "INVALID_ARGUMENT"


def test_capabilities_report_the_limit(monkeypatch):
    body = _serve(monkeypatch).get("/agui/capabilities").json()
    assert body["chunking"] == {"maxTextChars": 1000000}


def test_route_is_behind_the_gate(monkeypatch):
    client = _serve(monkeypatch, gate=False)
    assert client.post("/agui/chunks", json={"text": "a"}).status_code == 404


def test_route_requires_the_bearer_token(monkeypatch):
    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1")
    monkeypatch.setenv("UAGENT_A2A_TOKEN", "agui-" + "chunks-token")
    monkeypatch.setattr(server, "_build_task_store", InMemoryTaskStore)
    client = TestClient(
        server.build_app(
            credential_store=InMemoryCredentialStore(), sandbox_required=False
        )
    )
    assert client.post("/agui/chunks", json={"text": "a"}).status_code == 401
