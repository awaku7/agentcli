"""uagent.embeddings: many texts per call, order, limits and failures."""

from __future__ import annotations

import sys
import types

import pytest

from uagent import embeddings as emb

KEY = "embeddings-" + "test-key"


@pytest.fixture(autouse=True)
def _config(monkeypatch):
    monkeypatch.setenv("UAGENT_EMBEDDING_PROVIDER", "openai")
    monkeypatch.setenv("UAGENT_OPENAI_EMBEDDING_API_KEY", KEY)
    monkeypatch.setenv("UAGENT_OPENAI_EMBEDDING_DEPNAME", "text-embedding-3-small")
    monkeypatch.setenv("UAGENT_OPENAI_EMBEDDING_BASE_URL", "http://embed.test/v1")


class _Response:
    def __init__(self, body, status_code=200):
        self._body = body
        self.status_code = status_code

    def json(self):
        return self._body


def _serve(monkeypatch, answer):
    calls = []

    def post(url, json, headers, timeout):
        calls.append({"url": url, "json": json, "headers": headers})
        return answer(json["input"])

    monkeypatch.setattr(emb, "requests", types.SimpleNamespace(post=post))
    return calls


def _lengths(value):
    texts = [value] if isinstance(value, str) else value
    rows = [{"index": i, "embedding": [len(t), 1]} for i, t in enumerate(texts)]
    return _Response({"data": rows[::-1], "usage": {"prompt_tokens": len(texts)}})


def test_vectors_follow_the_input_order(monkeypatch):
    calls = _serve(monkeypatch, _lengths)

    result = emb.embed_texts(["a", "bbb", "cc"])

    assert result.vectors == [[1.0, 1.0], [3.0, 1.0], [2.0, 1.0]]
    assert (result.provider, result.model) == ("openai", "text-embedding-3-small")
    assert result.input_tokens == 3
    assert calls[0]["url"] == "http://embed.test/v1/embeddings"
    assert calls[0]["headers"]["Authorization"] == f"Bearer {KEY}"
    assert calls[0]["json"]["model"] == "text-embedding-3-small"


def test_a_single_text_is_sent_as_a_string(monkeypatch):
    calls = _serve(monkeypatch, _lengths)
    emb.embed_texts(["hello"])
    assert calls[0]["json"]["input"] == "hello"


def test_many_texts_are_split_over_requests(monkeypatch):
    calls = _serve(monkeypatch, _lengths)
    texts = ["x" * (i % 7 + 1) for i in range(emb.REQUEST_MAX_TEXTS * 2 + 1)]

    result = emb.embed_texts(texts)

    assert len(calls) == 3
    assert [v[0] for v in result.vectors] == [len(t) for t in texts]
    assert result.input_tokens == len(texts)


def test_long_texts_are_split_by_characters(monkeypatch):
    calls = _serve(monkeypatch, _lengths)
    emb.embed_texts(["x" * (emb.REQUEST_MAX_CHARS // 2 + 1)] * 2)
    assert len(calls) == 2


def test_a_missing_vector_is_an_error(monkeypatch):
    _serve(monkeypatch, lambda _v: _Response({"data": [{"embedding": [1.0]}]}))
    with pytest.raises(emb.EmbeddingError, match="1 vectors for 2 texts"):
        emb.embed_texts(["a", "b"])


def test_provider_status_is_kept_and_the_body_is_not(monkeypatch):
    _serve(monkeypatch, lambda _v: _Response({"error": f"bad {KEY}"}, 429))
    with pytest.raises(emb.EmbeddingError) as info:
        emb.embed_texts(["a"])
    assert info.value.status_code == 429
    assert KEY not in str(info.value)


def test_missing_model_is_not_configured(monkeypatch):
    monkeypatch.delenv("UAGENT_OPENAI_EMBEDDING_DEPNAME")
    with pytest.raises(emb.EmbeddingNotConfiguredError):
        emb.embed_texts(["a"])


@pytest.mark.parametrize(
    ("folds", "expected_calls"), [(False, 1), (True, 3)], ids=["list", "folded"]
)
def test_gemini_never_returns_a_combined_vector(monkeypatch, folds, expected_calls):
    monkeypatch.setenv("UAGENT_EMBEDDING_PROVIDER", "gemini")
    monkeypatch.setenv("UAGENT_GEMINI_EMBEDDING_API_KEY", KEY)
    monkeypatch.setenv("UAGENT_GEMINI_EMBEDDING_DEPNAME", "gemini-embedding-001")
    calls = []

    def embed_content(model, contents):
        calls.append(contents)
        texts = [contents] if isinstance(contents, str) else contents
        rows = [types.SimpleNamespace(values=[float(len(t))]) for t in texts]
        return types.SimpleNamespace(embeddings=rows[:1] if folds else rows)

    genai = types.ModuleType("google.genai")
    genai.Client = lambda **_kw: types.SimpleNamespace(
        models=types.SimpleNamespace(embed_content=embed_content)
    )
    google = types.ModuleType("google")
    google.genai = genai
    monkeypatch.setitem(sys.modules, "google", google)
    monkeypatch.setitem(sys.modules, "google.genai", genai)

    assert emb.embed_texts(["a", "bbb"]).vectors == [[1.0], [3.0]]
    assert len(calls) == expected_calls


def test_the_search_tool_uses_the_shared_implementation(monkeypatch):
    from uagent.tools import semantic_search_files_tool as tool

    monkeypatch.setattr(tool, "EMBEDDING_PROVIDER", "openai")
    _serve(monkeypatch, _lengths)
    assert tool._get_embedding("four") == [4.0, 1.0]
