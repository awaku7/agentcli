"""Vertex AI tools share the chat client's project and credentials settings."""

from __future__ import annotations

import sys
import types

import pytest

from uagent import embeddings, realtime, realtime_bedrock
from uagent.providers import util_providers
from uagent.runtime import runtime_banner
from uagent.tools import img2img_tool, vision_gemini


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in (
        "UAGENT_API_KEY",
        "UAGENT_VERTEXAI_API_KEY",
        "VERTEXAI_API_KEY",
        "UAGENT_VERTEXAI_PROJECT",
        "UAGENT_VERTEXAI_LOCATION",
        "UAGENT_VERTEXAI_EMBEDDING_API_KEY",
        "UAGENT_VERTEXAI_IMG_ANALYSIS_API_KEY",
        "UAGENT_VERTEXAI_IMG_EDIT_API_KEY",
        "UAGENT_GOOGLE_CREDENTIALS",
        "UAGENT_GOOGLE_LOCATION",
        "GOOGLE_CLOUD_PROJECT",
        "GOOGLE_CLOUD_LOCATION",
        "GOOGLE_APPLICATION_CREDENTIALS",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture()
def clients(monkeypatch):
    calls: list[dict] = []

    class Client:
        def __init__(self, **kwargs):
            calls.append(kwargs)

    google = types.ModuleType("google")
    genai = types.ModuleType("google.genai")
    genai.Client = Client
    genai.types = types.ModuleType("google.genai.types")
    google.genai = genai
    monkeypatch.setitem(sys.modules, "google", google)
    monkeypatch.setitem(sys.modules, "google.genai", genai)
    monkeypatch.setitem(sys.modules, "google.genai.types", genai.types)
    monkeypatch.setattr(util_providers, "make_httpx_client", lambda **_k: None)
    return calls


IAM = {"vertexai": True, "project": "p", "location": "us-central1"}
KEY = {"vertexai": True, "api_key": "k"}


@pytest.mark.parametrize("api_key, expected", [(None, IAM), ("k", KEY)])
def test_tools_use_project_only_without_a_key(
    clients, monkeypatch, tmp_path, api_key, expected
) -> None:
    monkeypatch.setenv("UAGENT_VERTEXAI_PROJECT", "p")
    monkeypatch.setenv("UAGENT_VERTEXAI_LOCATION", "us-central1")
    monkeypatch.setenv("UAGENT_VERTEXAI_EMBEDDING_DEPNAME", "embed")
    if api_key:
        monkeypatch.setenv("UAGENT_VERTEXAI_API_KEY", api_key)

    img2img_tool._make_gemini_client("vertexai")
    embeddings._gemini_embedder(embeddings.resolve_embedding_config("vertexai"))
    # The missing file stops the tool right after the client is built.
    with pytest.raises(RuntimeError):
        vision_gemini.analyze_image_gemini("vertexai", str(tmp_path / "none.png"))

    assert clients == [expected] * 3


def test_embeddings_stay_off_without_credentials(monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_VERTEXAI_EMBEDDING_DEPNAME", "embed")
    assert embeddings.resolve_embedding_config("vertexai") == {}


def test_banner_shows_the_target_in_use(monkeypatch) -> None:
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "p")
    assert runtime_banner._vertexai_target(None) == {
        "project": "p",
        "location": "global",
    }
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT")
    monkeypatch.setenv("UAGENT_VERTEXAI_API_KEY", "k")
    monkeypatch.setenv("UAGENT_VERTEXAI_LOCATION", "global")
    assert runtime_banner._vertexai_target(None) == {
        "project": "(not set)",
        "location": "(not used)",
    }


def test_bedrock_realtime_reports_missing_keys(monkeypatch, capsys) -> None:
    monkeypatch.setenv("UAGENT_AUDIO_REALTIME_PROVIDER", "bedrock")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "id")
    monkeypatch.delenv("AWS_SECRET_ACCESS_KEY", raising=False)
    assert realtime.run() == 2
    assert "AWS_SECRET_ACCESS_KEY" in capsys.readouterr().err
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret")
    assert realtime_bedrock.missing_credentials() == []
