from __future__ import annotations

from ..runtime.workspace_context import resolve_workspace_path
from .i18n_helper import make_tool_translator
from .response_util import make_std_response


class _SearchError(Exception):
    """Internal: carries a user-facing search failure out of the helpers."""

    def __init__(self, message: str, status: str | None = None) -> None:
        super().__init__(message)
        self.status = status


_ = make_tool_translator(__file__)

import os
from ..embeddings import embed_texts, embedding_provider, resolve_embedding_config
from ..env_utils import env_get
from ..text_chunks import chunk_text
import json
import sqlite3
import math
import threading
import time
import hashlib
from contextlib import closing
from ..lazy_import import lazy_module

requests = lazy_module("requests")
from typing import Any

from .._pip_auto import install_with_status

np = None
HAS_NUMPY = False
_numpy_initialized = False


def _ensure_numpy() -> bool:
    global np, HAS_NUMPY, _numpy_initialized
    if _numpy_initialized:
        return HAS_NUMPY
    _numpy_initialized = True
    if not install_with_status("numpy"):
        return False
    try:
        import numpy as _np

        np = _np
        HAS_NUMPY = True
    except Exception:
        HAS_NUMPY = False
    return HAS_NUMPY


EMBEDDING_PROVIDER = embedding_provider()

_ENABLE_SEMANTIC_SEARCH = str(
    env_get("UAGENT_ENABLE_SEMANTIC_SEARCH") or ""
).strip().lower() in {"1", "true", "yes", "on"}

_BM25_MODE = str(env_get("UAGENT_SEMANTIC_SEARCH_MODE") or "").strip().lower() == "bm25"

LOAD_DISABLED_REASON = ""

_DB_LOCK = threading.RLock()
_SYNC_LOCK = threading.Lock()

# Part of the index file names. Raise it when the chunks change, so that
# old and new chunks are never searched together.
_CHUNKING_VERSION = 2


def _resolve_embedding_config() -> dict[str, Any]:
    return resolve_embedding_config(EMBEDDING_PROVIDER)


def _is_embedding_api_reachable() -> bool:
    cfg = _resolve_embedding_config()
    if not cfg:
        return False

    provider = cfg.get("provider")
    if provider in {"gemini", "vertexai"}:
        # For gemini / vertexai, consider connectivity possible when an API key and model name are available
        return bool(cfg.get("api_key") and cfg.get("depname"))

    base_url = str(cfg.get("base_url") or "").rstrip("/")
    candidates = [base_url, base_url + "/"]
    if provider == "azure":
        api_version = str(cfg.get("api_version") or "")
        depname = str(cfg.get("depname") or "")
        if api_version and depname:
            candidates.append(
                base_url + f"/openai/deployments/{depname}?api-version={api_version}"
            )

    for url in candidates:
        if not url:
            continue
        try:
            r = requests.get(url, timeout=3)
            if 200 <= r.status_code < 500:
                return True
        except Exception:
            continue
    return False


def _embedding_identity() -> str:
    cfg = _resolve_embedding_config()
    if not cfg:
        return "no-embedding"
    identity = {
        "provider": str(cfg.get("provider") or ""),
        "base_url": str(cfg.get("base_url") or ""),
        "api_version": str(cfg.get("api_version") or ""),
        "depname": str(cfg.get("depname") or ""),
    }
    raw = json.dumps(identity, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def _get_db_path(root_dir: str) -> str:
    from uagent.utils.paths import get_dbs_dir

    dbs_dir = str(get_dbs_dir())
    os.makedirs(dbs_dir, exist_ok=True)
    root_abs = os.path.abspath(root_dir)
    root_hash = hashlib.sha256(root_abs.encode("utf-8")).hexdigest()[:12]
    if _BM25_MODE:
        return os.path.join(dbs_dir, f"bm25_{root_hash}_c{_CHUNKING_VERSION}.db")
    embed_hash = _embedding_identity()
    return os.path.join(
        dbs_dir, f"vectors_{root_hash}_{embed_hash}_c{_CHUNKING_VERSION}.db"
    )


def _init_db(db_path: str):
    with _DB_LOCK:
        conn = sqlite3.connect(db_path, timeout=30)
        cur = conn.cursor()
        try:
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA busy_timeout=30000")
        except Exception:
            pass
        cur.execute("""
            CREATE TABLE IF NOT EXISTS files (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                path TEXT UNIQUE,
                mtime REAL,
                file_size INTEGER
            )
        """)
        if _BM25_MODE:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS chunks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    file_id INTEGER,
                    chunk_index INTEGER,
                    text_content TEXT,
                    num_tokens INTEGER DEFAULT 0,
                    FOREIGN KEY(file_id) REFERENCES files(id) ON DELETE CASCADE
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS terms (
                    term TEXT NOT NULL,
                    chunk_id INTEGER NOT NULL,
                    frequency INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY (term, chunk_id),
                    FOREIGN KEY(chunk_id) REFERENCES chunks(id) ON DELETE CASCADE
                )
            """)
            cur.execute("CREATE INDEX IF NOT EXISTS idx_terms_term ON terms(term)")
        else:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS vectors (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    file_id INTEGER,
                    chunk_index INTEGER,
                    text_content TEXT,
                    embedding_json TEXT,
                    FOREIGN KEY(file_id) REFERENCES files(id) ON DELETE CASCADE
                )
            """)
        conn.commit()
        conn.close()


def _get_embedding(text: str) -> list[float]:
    return embed_texts([text], config=_resolve_embedding_config()).vectors[0]


def _cosine_similarity(vec_a: list[float], vec_b: list[float]) -> float:
    if HAS_NUMPY:
        a = np.array(vec_a)
        b = np.array(vec_b)
        norm_a = float(np.linalg.norm(a))
        norm_b = float(np.linalg.norm(b))
        if norm_a == 0 or norm_b == 0:
            return 0.0
        return float(np.dot(a, b) / (norm_a * norm_b))
    else:
        dot = sum(a * b for a, b in zip(vec_a, vec_b, strict=False))
        norm_a = math.sqrt(sum(a * a for a in vec_a))
        norm_b = math.sqrt(sum(b * b for b in vec_b))
        if norm_a == 0 or norm_b == 0:
            return 0.0
        return dot / (norm_a * norm_b)


def _bm25_tokenize(text: str) -> list[str]:
    """Simple multilingual tokenizer for BM25. Handles CJK by unigram."""
    import re

    text = text.lower()
    tokens: list[str] = []
    # Split into alphanumeric words and CJK characters
    for part in re.findall(
        r"[a-z0-9]+|[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af\u0e00-\u0e7f]", text
    ):
        if re.match(r"^[a-z0-9]+$", part):
            tokens.append(part)
        else:
            # CJK/Thai: unigram
            tokens.extend(list(part))
    return tokens


def _bm25_score(
    query_tokens: list[str],
    doc_freqs: dict[str, int],
    doc_len: int,
    avg_doc_len: float,
    total_docs: int,
    doc_count_with_term: dict[str, int],
    k1: float = 1.2,
    b: float = 0.75,
) -> float:
    """Compute BM25 score for a single document."""
    score = 0.0
    for term in query_tokens:
        tf = doc_freqs.get(term, 0)
        if tf == 0:
            continue
        df = doc_count_with_term.get(term, 0)
        idf = math.log((total_docs - df + 0.5) / (df + 0.5) + 1.0)
        score += idf * (tf * (k1 + 1)) / (tf + k1 * (1 - b + b * doc_len / avg_doc_len))
    return score


def _chunk_text(text: str, chunk_size: int = 500, *, overlap: bool = True) -> list[str]:
    """Chunks of about ``chunk_size`` characters that end between sentences.

    A file must not fail to index because of one odd passage, so one
    without any sentence end or line break is cut.
    """
    chunks = chunk_text(
        text,
        size=max(1, chunk_size),
        overlap_sentences=1 if overlap else 0,
        split_oversize=True,
    )
    return [chunk.text for chunk in chunks]


def _embed_chunks(chunks: list[str]) -> list[list[float]]:
    """One vector per chunk, with as few provider requests as possible."""
    if not chunks:
        return []
    return embed_texts(chunks, config=_resolve_embedding_config()).vectors


def _sync_file_bm25(fpath_abs: str, root_abs: str, db_path: str):
    """Index a file using BM25 tokenization (no embedding API call)."""
    _init_db(db_path)
    max_attempts = 5
    backoff_s = 0.2

    for attempt in range(1, max_attempts + 1):
        with _DB_LOCK:
            conn = sqlite3.connect(db_path, timeout=30)
            cur = conn.cursor()
            try:
                cur.execute("PRAGMA journal_mode=WAL")
                cur.execute("PRAGMA busy_timeout=30000")
            except Exception:
                pass
            try:
                mtime = os.path.getmtime(fpath_abs)
                size = os.path.getsize(fpath_abs)

                cur.execute("SELECT id, mtime FROM files WHERE path=?", (fpath_abs,))
                row = cur.fetchone()

                needs_update = False
                file_id = None
                if row:
                    if abs(mtime - row[1]) > 1.0:
                        needs_update = True
                        file_id = row[0]
                else:
                    needs_update = True

                if needs_update:
                    with open(fpath_abs, "r", encoding="utf-8", errors="ignore") as f:
                        content = f.read()

                    if file_id:
                        # Remove old chunks and terms
                        cur.execute("DELETE FROM chunks WHERE file_id=?", (file_id,))
                        cur.execute(
                            "UPDATE files SET mtime=?, file_size=? WHERE id=?",
                            (mtime, size, file_id),
                        )
                    else:
                        cur.execute(
                            "INSERT INTO files (path, mtime, file_size) VALUES (?, ?, ?)",
                            (fpath_abs, mtime, size),
                        )
                        file_id = cur.lastrowid

                    chunks = _chunk_text(content)
                    for i, chunk in enumerate(chunks):
                        tokens = _bm25_tokenize(chunk)
                        if not tokens:
                            continue
                        from collections import Counter

                        term_counts = Counter(tokens)
                        cur.execute(
                            "INSERT INTO chunks (file_id, chunk_index, text_content, num_tokens) VALUES (?, ?, ?, ?)",
                            (file_id, i, chunk, len(tokens)),
                        )
                        chunk_id = cur.lastrowid
                        for term, freq in term_counts.items():
                            cur.execute(
                                "INSERT OR REPLACE INTO terms (term, chunk_id, frequency) VALUES (?, ?, ?)",
                                (term, chunk_id, freq),
                            )
                    conn.commit()
                return
            except sqlite3.OperationalError as e:
                msg = str(e).lower()
                if "database is locked" in msg or "database table is locked" in msg:
                    if attempt < max_attempts:
                        time.sleep(backoff_s * attempt)
                        continue
                raise RuntimeError(f"Failed to index {fpath_abs}: {e}") from e
            except Exception as e:
                raise RuntimeError(f"Failed to index {fpath_abs}: {e}") from e
            finally:
                conn.close()


def sync_file(fpath: str, root_dir: str = "."):
    if not _ENABLE_SEMANTIC_SEARCH:
        return None

    fpath_abs = os.path.abspath(fpath)
    if not os.path.isfile(fpath_abs):
        return

    root_abs = os.path.abspath(root_dir)
    db_path = _get_db_path(root_abs)

    if _BM25_MODE:
        return _sync_file_bm25(fpath_abs, root_abs, db_path)

    _init_db(db_path)
    # One file at a time, so that two reads of a file do not embed it twice.
    with _SYNC_LOCK:
        try:
            mtime = os.path.getmtime(fpath_abs)
            size = os.path.getsize(fpath_abs)
            if not _needs_update(db_path, fpath_abs, mtime):
                return
            with open(fpath_abs, "r", encoding="utf-8", errors="ignore") as f:
                chunks = _chunk_text(f.read())
            # The provider is called before the database is touched: the
            # call can be slow, and when it fails the old vectors stay and
            # the file is tried again next time.
            vectors = _embed_chunks(chunks)
            _store_vectors(db_path, fpath_abs, mtime, size, chunks, vectors)
        except Exception as e:
            raise RuntimeError(f"Failed to index {fpath_abs}: {e}") from e


def _needs_update(db_path: str, fpath_abs: str, mtime: float) -> bool:
    with _DB_LOCK, closing(sqlite3.connect(db_path, timeout=30)) as conn:
        row = conn.execute(
            "SELECT mtime FROM files WHERE path=?", (fpath_abs,)
        ).fetchone()
    return row is None or abs(mtime - row[0]) > 1.0


def _store_vectors(
    db_path: str,
    fpath_abs: str,
    mtime: float,
    size: int,
    chunks: list[str],
    vectors: list[list[float]],
) -> None:
    """Replace the vectors of one file in a single transaction."""
    rows = [
        (index, chunk, json.dumps(vector))
        for index, (chunk, vector) in enumerate(zip(chunks, vectors, strict=True))
    ]
    max_attempts = 5
    for attempt in range(1, max_attempts + 1):
        try:
            with _DB_LOCK, closing(sqlite3.connect(db_path, timeout=30)) as conn:
                with conn:
                    conn.execute(
                        "INSERT INTO files (path, mtime, file_size) VALUES (?, ?, ?) "
                        "ON CONFLICT(path) DO UPDATE SET "
                        "mtime=excluded.mtime, file_size=excluded.file_size",
                        (fpath_abs, mtime, size),
                    )
                    file_id = conn.execute(
                        "SELECT id FROM files WHERE path=?", (fpath_abs,)
                    ).fetchone()[0]
                    conn.execute("DELETE FROM vectors WHERE file_id=?", (file_id,))
                    conn.executemany(
                        "INSERT INTO vectors (file_id, chunk_index, text_content, "
                        "embedding_json) VALUES (?, ?, ?, ?)",
                        [(file_id, *row) for row in rows],
                    )
            return
        except sqlite3.OperationalError as e:
            if "locked" not in str(e).lower() or attempt == max_attempts:
                raise
            time.sleep(0.2 * attempt)


def _semantic_search_bm25(
    query: str,
    root_abs: str,
    db_path: str,
    patterns: list[str],
    top_k: int,
) -> str:
    """BM25 search (no embedding API call)."""
    import glob

    _init_db(db_path)

    with _DB_LOCK:
        conn = sqlite3.connect(db_path, timeout=30)
        cur = conn.cursor()
        try:
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA busy_timeout=30000")
        except Exception:
            pass

        target_files = []
        for p in patterns:
            search_path = os.path.join(root_abs, "**", p)
            try:
                target_files.extend(glob.glob(search_path, recursive=True))
            except Exception:
                target_files.extend(glob.glob(os.path.join(root_abs, p)))

        from uagent.utils.scan_filters import is_ignored_path

        target_files = [
            f
            for f in sorted(set(target_files))
            if (not is_ignored_path(f)) and os.path.isfile(f)
        ]

        cur.execute("SELECT id, path FROM files")
        db_files = {row[1]: row[0] for row in cur.fetchall()}
        removed = set(db_files.keys()) - set(os.path.abspath(f) for f in target_files)
        for p in removed:
            fid = db_files[p]
            cur.execute("DELETE FROM chunks WHERE file_id=?", (fid,))
            cur.execute("DELETE FROM files WHERE id=?", (fid,))

        cur.execute("SELECT COUNT(*) FROM chunks")
        chunk_count = int(cur.fetchone()[0] or 0)
        conn.commit()

    if chunk_count == 0:
        raise _SearchError(
            _(
                "err.no_index",
                default="Error: No indexed vectors found. Run index_files first.",
            )
        )

    # Tokenize query
    query_tokens = _bm25_tokenize(query)
    if not query_tokens:
        raise _SearchError(
            _("err.vec_fail", default="Error: Failed to vectorize the query.")
        )

    with _DB_LOCK:
        conn = sqlite3.connect(db_path, timeout=30)
        cur = conn.cursor()
        try:
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA busy_timeout=30000")
        except Exception:
            pass

        # Get total document count and average length
        cur.execute("SELECT COUNT(*), COALESCE(AVG(num_tokens), 0) FROM chunks")
        total_docs, avg_doc_len = cur.fetchone()
        total_docs = int(total_docs)
        avg_doc_len = float(avg_doc_len)

        # Get document frequency for each query term
        doc_count_with_term: dict[str, int] = {}
        placeholders = ",".join("?" for _ in query_tokens)
        cur.execute(
            f"SELECT term, COUNT(DISTINCT chunk_id) FROM terms WHERE term IN ({placeholders}) GROUP BY term",
            query_tokens,
        )
        for term, df in cur.fetchall():
            doc_count_with_term[term] = df

        # Get all chunks with their term frequencies for scoring
        cur.execute("""
            SELECT c.id, c.file_id, c.text_content, c.num_tokens,
                   t.term, t.frequency
            FROM chunks c
            LEFT JOIN terms t ON t.chunk_id = c.id
            ORDER BY c.id
        """)
        rows = cur.fetchall()

    # Aggregate by chunk and compute BM25 scores
    chunk_data: dict[int, dict] = {}
    for row in rows:
        cid, fid, text, nt, term, freq = row
        if cid not in chunk_data:
            chunk_data[cid] = {
                "file_id": fid,
                "text": text,
                "num_tokens": nt,
                "term_freqs": {},
            }
        if term:
            chunk_data[cid]["term_freqs"][term] = freq

    results = []
    for cid, data in chunk_data.items():
        score = _bm25_score(
            query_tokens,
            data["term_freqs"],
            data["num_tokens"] or 1,
            avg_doc_len,
            total_docs,
            doc_count_with_term,
        )
        if score > 0:
            results.append(
                {"score": score, "file_id": data["file_id"], "text": data["text"]}
            )

    results.sort(key=lambda x: x["score"], reverse=True)
    top_results = results[:top_k]

    cur.execute("SELECT id, path FROM files")
    id_to_path = {row[0]: row[1] for row in cur.fetchall()}
    conn.close()

    if not top_results:
        return _("out.not_found", default="No relevant documents were found.")

    output = [
        _("out.query", default="Search Query: {query}").format(query=query),
        _("out.target_dir", default="Target Directory: {root_path}").format(
            root_path=root_abs
        ),
        _("out.hits", default="Hits: {count}\n").format(count=len(top_results)),
    ]
    for rank, res in enumerate(top_results, 1):
        fpath = id_to_path.get(res["file_id"], "unknown")
        rel_path = os.path.relpath(fpath, root_abs)
        snippet = res["text"].replace("\n", " ")[:200] + "..."
        output.append(
            _(
                "out.result_item",
                default="[{rank}] Score: {score:.4f} | File: {rel_path}",
            ).format(rank=rank, score=res["score"], rel_path=rel_path)
        )
        output.append(
            _("out.result_content", default="Content: {snippet}\n").format(
                snippet=snippet
            )
        )

    return "\n".join(output)


def semantic_search_files(
    query: str,
    root_path: str = ".",
    file_pattern: str = "*.md,*.txt,*.py",
    top_k: int = 5,
) -> str:
    if not _ENABLE_SEMANTIC_SEARCH:
        return ""
    import glob

    root_abs = os.path.abspath(resolve_workspace_path(root_path))
    if not os.path.isdir(root_abs):
        raise _SearchError(
            _(
                "err.dir_not_found",
                default="Error: Directory not found: {root_path}",
            ).format(root_path=root_path),
            status="invalid_args",
        )

    db_path = _get_db_path(root_abs)

    patterns = [p.strip() for p in file_pattern.split(",")]

    if _BM25_MODE:
        return _semantic_search_bm25(query, root_abs, db_path, patterns, top_k)

    _init_db(db_path)

    with _DB_LOCK:
        conn = sqlite3.connect(db_path, timeout=30)
        cur = conn.cursor()
        try:
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA busy_timeout=30000")
        except Exception:
            pass
        target_files = []
        for p in patterns:
            search_path = os.path.join(root_abs, "**", p)
            try:
                target_files.extend(glob.glob(search_path, recursive=True))
            except Exception:
                target_files.extend(glob.glob(os.path.join(root_abs, p)))

        from uagent.utils.scan_filters import is_ignored_path

        target_files = [
            f
            for f in sorted(set(target_files))
            if (not is_ignored_path(f)) and os.path.isfile(f)
        ]

        cur.execute("SELECT id, path FROM files")
        db_files = {row[1]: row[0] for row in cur.fetchall()}
        removed = set(db_files.keys()) - set(os.path.abspath(f) for f in target_files)
        for p in removed:
            fid = db_files[p]
            cur.execute("DELETE FROM vectors WHERE file_id=?", (fid,))
            cur.execute("DELETE FROM files WHERE id=?", (fid,))
        cur.execute("SELECT COUNT(*) FROM vectors")
        vector_count = int(cur.fetchone()[0] or 0)
        conn.commit()
        conn.close()

    if vector_count == 0:
        raise _SearchError(
            _(
                "err.no_index",
                default="Error: No indexed vectors found. Run index_files first.",
            )
        )

    query_vec = _get_embedding(query)
    if not query_vec:
        raise _SearchError(
            _("err.vec_fail", default="Error: Failed to vectorize the query.")
        )

    with _DB_LOCK:
        conn = sqlite3.connect(db_path, timeout=30)
        cur = conn.cursor()
        try:
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA busy_timeout=30000")
        except Exception:
            pass
        cur.execute("SELECT file_id, text_content, embedding_json FROM vectors")
        rows = cur.fetchall()

    results = []
    for row in rows:
        fid, text, vec_json = row
        if not vec_json:
            continue
        try:
            vec = json.loads(vec_json)
        except Exception:
            continue
        score = _cosine_similarity(query_vec, vec)
        results.append({"score": score, "file_id": fid, "text": text})

    results.sort(key=lambda x: x["score"], reverse=True)
    top_results = results[:top_k]

    cur.execute("SELECT id, path FROM files")
    id_to_path = {row[0]: row[1] for row in cur.fetchall()}
    conn.close()

    if not top_results:
        return _("out.not_found", default="No relevant documents were found.")

    output = [
        _("out.query", default="Search Query: {query}").format(query=query),
        _("out.target_dir", default="Target Directory: {root_path}").format(
            root_path=root_path
        ),
        _("out.hits", default="Hits: {count}\n").format(count=len(top_results)),
    ]
    for rank, res in enumerate(top_results, 1):
        fpath = id_to_path.get(res["file_id"], "unknown")
        rel_path = os.path.relpath(fpath, root_abs)
        snippet = res["text"].replace("\n", " ")[:200] + "..."
        output.append(
            _(
                "out.result_item",
                default="[{rank}] Score: {score:.4f} | File: {rel_path}",
            ).format(rank=rank, score=res["score"], rel_path=rel_path)
        )
        output.append(
            _("out.result_content", default="Content: {snippet}\n").format(
                snippet=snippet
            )
        )

    return "\n".join(output)


def run_tool(args: dict[str, Any]) -> str:
    _ensure_numpy()
    query = args.get("query")
    if not query:
        return make_std_response(
            False,
            _("err.query_required", default="Error: query is required."),
            status="invalid_args",
        )
    try:
        _text = semantic_search_files(
            query,
            args.get("root_path", "."),
            args.get("file_pattern", "*.md,*.txt,*.py"),
            args.get("top_k", 5),
        )
    except _SearchError as e:
        return make_std_response(False, str(e), status=e.status)
    return make_std_response(
        True, _text.splitlines()[0] if _text else "", {"text": _text}
    )


if not _ENABLE_SEMANTIC_SEARCH:
    TOOL_SPEC = None  # type: ignore[assignment]
else:
    TOOL_SPEC = {
        "type": "function",
        "tool_level": 1,
        # "std": every run_tool return is a standard-envelope JSON object
        # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
        "std": 1,
        "function": {
            "name": "semantic_search_files",
            "description": _(
                "tool.description",
                default="Performs a semantic search (vector search) against local files. Uses the Embedding API to vectorize file contents and extracts relevant document passages.",
            ),
            "x_search_terms": _(
                "x_search_terms",
                default=[
                    "semantic_search_files",
                    "semantic search files",
                    "semantic search",
                    "vector search",
                    "embedding search",
                    "local file search",
                    "search files",
                    "document search",
                    "file retrieval",
                    "semantic retrieval",
                ],
            ),
            "x_search_terms_en": [
                "semantic_search_files",
                "semantic search files",
                "semantic search",
                "vector search",
                "embedding search",
                "local file search",
                "search files",
                "document search",
                "file retrieval",
                "semantic retrieval",
            ],
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": _(
                            "param.query.description", default="Search query keyword."
                        ),
                    },
                    "root_path": {
                        "type": "string",
                        "description": _(
                            "param.root_path.description",
                            default="Search target directory.",
                        ),
                    },
                    "file_pattern": {
                        "type": "string",
                        "description": _(
                            "param.file_pattern.description",
                            default="Target extensions (comma-separated).",
                        ),
                    },
                    "top_k": {
                        "type": "integer",
                        "description": _(
                            "param.top_k.description", default="Number of results."
                        ),
                    },
                },
                "required": ["query"],
            },
        },
    }
