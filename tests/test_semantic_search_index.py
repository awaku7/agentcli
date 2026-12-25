"""The semantic-search index: whole sentences, few requests, no silent loss."""

from __future__ import annotations

import json
import os
import sqlite3

import pytest

from uagent.embeddings import EmbeddingError, EmbeddingResult
from uagent.tools import graph_rag_search_tool as graph
from uagent.tools import index_files_tool, read_file_tool
from uagent.tools import semantic_search_files_tool as tool

SENTENCES = [f"これは{i:03d}番目の文で、途中では切れません。" for i in range(60)]


@pytest.fixture
def calls(monkeypatch, tmp_path):
    monkeypatch.setattr(tool, "_ENABLE_SEMANTIC_SEARCH", True)
    monkeypatch.setattr(tool, "_BM25_MODE", False)
    monkeypatch.setattr(graph, "vec_tool", tool)
    dbs = tmp_path / "dbs"
    monkeypatch.setattr("uagent.utils.paths.get_dbs_dir", lambda: dbs)
    calls: list[list[str]] = []

    def embed(texts, *, config=None):
        calls.append(list(texts))
        return EmbeddingResult("test", "m", [[float(len(t)), 1.0] for t in texts])

    monkeypatch.setattr(tool, "embed_texts", embed)
    return calls


@pytest.fixture
def root(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    return root


def _stored(root):
    with sqlite3.connect(tool._get_db_path(str(root))) as conn:
        return conn.execute(
            "SELECT text_content, embedding_json FROM vectors ORDER BY id"
        ).fetchall()


def _write(path, text, *, age=0):
    path.write_text(text, encoding="utf-8")
    os.utime(path, (1_700_000_000 + age, 1_700_000_000 + age))


def test_a_file_is_embedded_in_one_call_with_whole_sentences(calls, root):
    _write(root / "a.md", "".join(SENTENCES))

    tool.sync_file(str(root / "a.md"), str(root))

    assert len(calls) == 1
    rows = _stored(root)
    assert len(rows) > 1
    for text, vector in rows:
        assert text.startswith("これは") and text.endswith("。")
        assert json.loads(vector) == [len(text), 1.0]
    joined = "".join(text for text, _vector in rows)
    assert all(sentence in joined for sentence in SENTENCES)


def test_an_unchanged_file_is_not_embedded_again(calls, root):
    path = root / "a.md"
    _write(path, "一文目です。")
    tool.sync_file(str(path), str(root))
    tool.sync_file(str(path), str(root))
    assert len(calls) == 1

    _write(path, "変わりました。", age=60)
    tool.sync_file(str(path), str(root))
    assert [text for text, _vector in _stored(root)] == ["変わりました。"]


def test_a_failure_is_reported_and_keeps_the_old_index(calls, root, monkeypatch):
    path = root / "a.md"
    _write(path, "古い文です。")
    tool.sync_file(str(path), str(root))
    _write(path, "新しい文です。", age=60)
    working = tool.embed_texts

    def fail(texts, *, config=None):
        raise EmbeddingError("Embedding provider returned HTTP 429")

    monkeypatch.setattr(tool, "embed_texts", fail)
    with pytest.raises(RuntimeError, match="HTTP 429"):
        tool.sync_file(str(path), str(root))
    assert [text for text, _vector in _stored(root)] == ["古い文です。"]

    monkeypatch.setattr(tool, "embed_texts", working)
    tool.sync_file(str(path), str(root))
    assert [text for text, _vector in _stored(root)] == ["新しい文です。"]


def test_index_files_shows_why_a_file_failed(calls, root, monkeypatch):
    _write(root / "a.md", "文です。")
    monkeypatch.setattr(index_files_tool, "sync_file", tool.sync_file)
    monkeypatch.setattr(tool, "embed_texts", lambda *_a, **_k: 1 / 0)

    result = json.loads(
        index_files_tool.run_tool({"pattern": "*.md", "root_path": str(root)})
    )
    assert result["ok"] is False
    assert "division by zero" in result["d"]["text"]


def test_reading_a_file_survives_an_index_failure(monkeypatch):
    def fail(*_args):
        raise RuntimeError("no provider")

    monkeypatch.setattr(read_file_tool, "sync_file", fail)
    read_file_tool._index_quietly("a.md", ".")


def test_bm25_chunks_are_whole_sentences(calls, root, monkeypatch):
    monkeypatch.setattr(tool, "_BM25_MODE", True)
    _write(root / "a.md", "".join(SENTENCES))
    tool.sync_file(str(root / "a.md"), str(root))

    with sqlite3.connect(tool._get_db_path(str(root))) as conn:
        texts = [row[0] for row in conn.execute("SELECT text_content FROM chunks")]
    assert len(texts) > 1
    assert all(text.endswith("。") for text in texts)
    assert calls == []


def _sync_graph(path, root, db_path):
    return graph._sync_file_all_types(
        fpath=str(path),
        root_abs=str(root),
        db_path=db_path,
        chunk_size=800,
        overlap=150,
    )


def test_the_pages_of_a_document_share_one_call(calls, root, monkeypatch):
    path = root / "a.pdf"
    path.write_bytes(b"%PDF")
    pages = [(i, f"{i}ページ目の本文です。") for i in range(5)]
    monkeypatch.setattr(graph, "_extract_pdf_pptx_text", lambda _p: ("", pages, []))
    db_path = tool._get_db_path(str(root))

    _sync_graph(path, root, db_path)

    assert calls == [[text for _index, text in pages]]
    with sqlite3.connect(db_path) as conn:
        found = conn.execute(
            "SELECT m.page_index, v.text_content FROM vectors v "
            "JOIN vector_meta m ON m.vector_id = v.id ORDER BY v.id"
        ).fetchall()
    assert found == pages


def test_a_failed_graph_file_is_tried_again(calls, root, monkeypatch):
    path = root / "a.md"
    _write(path, "文です。")
    db_path = tool._get_db_path(str(root))
    working = tool.embed_texts
    monkeypatch.setattr(tool, "embed_texts", lambda *_a, **_k: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        _sync_graph(path, root, db_path)

    monkeypatch.setattr(tool, "embed_texts", working)
    _sync_graph(path, root, db_path)
    _sync_graph(path, root, db_path)
    assert calls == [["文です。"]]
