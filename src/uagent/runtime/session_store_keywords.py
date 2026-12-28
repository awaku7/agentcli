"""Characteristic words of stored sessions and topic relevance (``SessionStore`` mixin).

A session is labelled with the words that are frequent in it and rare in the
others: BM25's term weight, computed from the stored messages without an LLM.
"""

from __future__ import annotations

from collections import Counter
import json
import math
import threading
import time
from typing import Any

from . import text_terms
from .session_store_common import _db_locked

_K1 = 1.2
_B = 0.75
_KEYWORDS = 4
# Below this many sessions, "rare in the others" says nothing.
_MIN_SESSIONS = 5
# Kept per session: this many of the heaviest words, and as many of the latest,
# so that a new topic can gather weight in a long session.
_KEPT_TERMS = 400
# A user's word tells the topic better than one of a long answer.
_ROLE_WEIGHT = {"user": 2, "assistant": 1}
_MIN_WEIGHT = 2
# One background pass; the next pass continues where it stopped.
_MESSAGES_PER_PASS = 400
_REFRESH_INTERVAL_SECONDS = 60.0
_REFRESH_BUDGET_SECONDS = 60.0


def _saturated(tf: float, length: float, average: float) -> float:
    return tf * (_K1 + 1) / (tf + _K1 * (1 - _B + _B * length / (average or 1.0)))


def _trimmed(bag: Counter[str]) -> dict[str, int]:
    """``bag`` (least recently used word first) without its minor old words."""
    if len(bag) <= 2 * _KEPT_TERMS:
        return dict(bag)
    kept = {term for term, _weight in bag.most_common(_KEPT_TERMS)}
    kept.update(list(bag)[-_KEPT_TERMS:])
    return {term: weight for term, weight in bag.items() if term in kept}


def select_keywords(bags: dict[str, dict[str, int]]) -> dict[str, list[str]]:
    """The most characteristic words of each session, best first."""
    total = len(bags)
    if total < _MIN_SESSIONS:
        return {session_id: [] for session_id in bags}
    df = Counter(term for bag in bags.values() for term in bag)
    average = sum(sum(bag.values()) for bag in bags.values()) / total
    out: dict[str, list[str]] = {}
    for session_id, bag in bags.items():
        length = sum(bag.values())
        scored = []
        for term, weight in bag.items():
            # Negative for a word most sessions use: every language's
            # function words drop out without a stop-word list.
            idf = math.log((total - df[term] + 0.5) / (df[term] + 0.5))
            if weight >= _MIN_WEIGHT and idf > 0:
                scored.append((-idf * _saturated(weight, length, average), term))
        chosen: list[str] = []
        for _score, term in sorted(scored):
            if any(term in other or other in term for other in chosen):
                continue
            chosen.append(term)
            if len(chosen) == _KEYWORDS:
                break
        out[session_id] = chosen
    return out


def session_title(row: dict[str, Any], limit: int = 80) -> str:
    """One-line description: the summary, else first message and keywords."""

    def clip(value: Any, size: int) -> str:
        text = " ".join(str(value or "").split())
        return text if len(text) <= size else text[: max(0, size - 1)] + "…"

    if row.get("summary"):
        return clip(row["summary"], limit)
    keywords = clip(row.get("keywords"), limit // 2)
    if not keywords:
        return clip(row.get("first_message"), limit)
    first = clip(row.get("first_message"), limit - len(keywords) - 3)
    return f"{first} | {keywords}" if first else keywords


class _SessionKeywordsMixin:
    """Mixed into ``SessionStore``; relies on its connection and lock."""

    def refresh_session_keywords(
        self, *, max_messages: int = _MESSAGES_PER_PASS
    ) -> int:
        """Bring changed sessions' word counts and all keywords up to date.

        Reads at most ``max_messages`` messages, newest sessions first, and
        returns how many it read. The lock is held only around the SQL, so
        word extraction cannot stall appends.
        """
        if not text_terms.terms_enabled():
            return 0
        with self._db_lock:
            sessions = self._execute("""
                SELECT s.session_id, k.last_message_id, k.message_count, k.bag_json,
                       k.missing_script,
                       (SELECT COUNT(*) FROM messages m
                        WHERE m.session_id = s.session_id
                          AND m.role IN ('user', 'assistant')
                          AND m.message_id <= COALESCE(k.last_message_id, 0)
                       ) AS counted,
                       (SELECT MAX(m.message_id) FROM messages m
                        WHERE m.session_id = s.session_id
                          AND m.role IN ('user', 'assistant')) AS newest
                FROM sessions s
                LEFT JOIN session_keywords k ON k.session_id = s.session_id
                WHERE COALESCE(s.entry_point, '') <> 'sub-agent'
                ORDER BY newest DESC
                """).fetchall()
            corpus = self._execute("SELECT COUNT(*) FROM session_keywords").fetchone()
        read = 0
        # A deleted session changes how rare the words of the others are.
        changed = corpus[0] != self._keywords_corpus
        for row in sessions:
            if read >= max_messages:
                break
            stored = row["last_message_id"] is not None
            missing = str(row["missing_script"] or "")
            # Rewritten history, or an analyzer that has arrived since.
            rebuild = stored and (
                row["counted"] != row["message_count"]
                or (missing and text_terms.analyzer_ready(missing))
            )
            after = 0 if rebuild or not stored else int(row["last_message_id"])
            if not rebuild and int(row["newest"] or 0) <= after:
                continue
            bag: Counter[str] = Counter()
            count = 0
            if after:
                bag.update(json.loads(row["bag_json"]))
                count = int(row["message_count"])
            else:
                missing = ""
            read += self._count_words(
                str(row["session_id"]),
                bag,
                after=after,
                count=count,
                missing=missing,
                limit=max_messages - read,
            )
            changed = True
        if changed:
            self._store_keywords()
        return read

    def _count_words(
        self,
        session_id: str,
        bag: Counter[str],
        *,
        after: int,
        count: int,
        missing: str,
        limit: int,
    ) -> int:
        with self._db_lock:
            messages = self._execute(
                "SELECT m.message_id, m.role, m.content, t.terms FROM messages m "
                "LEFT JOIN message_terms t ON t.message_id = m.message_id "
                "WHERE m.session_id = ? AND m.role IN ('user', 'assistant') "
                "AND m.message_id > ? ORDER BY m.message_id LIMIT ?",
                (session_id, after, limit),
            ).fetchall()
        for message in messages:
            after = int(message["message_id"])
            count += 1
            content = str(message["content"] or "")
            words = set(text_terms.spaced_words(content))
            if message["terms"] is not None:
                extracted: list[str] | None = str(message["terms"]).split()
            else:
                extracted = text_terms.index_terms(content)
                # Pure-Python analyzers hold the GIL: let the UI run.
                time.sleep(0.005)
            if extracted is None:
                missing = text_terms.detect_script(content) or missing
            else:
                words.update(filter(text_terms.is_topic_noun, extracted))
            for word in words:
                # Added again at the end: the order is the order of last use.
                bag[word] = bag.pop(word, 0) + _ROLE_WEIGHT[str(message["role"])]
        with self._db_lock:
            # The session may have been deleted meanwhile.
            self._execute(
                "INSERT INTO session_keywords(session_id, last_message_id, "
                "message_count, bag_json, missing_script) "
                "SELECT session_id, ?, ?, ?, ? FROM sessions WHERE session_id = ? "
                "ON CONFLICT(session_id) DO UPDATE SET "
                "last_message_id=excluded.last_message_id, "
                "message_count=excluded.message_count, bag_json=excluded.bag_json, "
                "missing_script=excluded.missing_script",
                (
                    after,
                    count,
                    json.dumps(_trimmed(bag), ensure_ascii=False),
                    missing,
                    session_id,
                ),
            )
        return len(messages)

    def _store_keywords(self) -> None:
        with self._db_lock:
            rows = self._execute(
                "SELECT session_id, bag_json, keywords FROM session_keywords"
            ).fetchall()
        self._keywords_corpus = len(rows)
        old = {str(row["session_id"]): str(row["keywords"]) for row in rows}
        selected = select_keywords(
            {str(row["session_id"]): json.loads(row["bag_json"]) for row in rows}
        )
        updates = [
            (keywords, session_id)
            for session_id, terms in selected.items()
            if (keywords := ", ".join(terms)) != old[session_id]
        ]
        with self._db_lock:
            self._connection.executemany(
                "UPDATE session_keywords SET keywords = ? WHERE session_id = ?", updates
            )

    def kick_keyword_refresh(self) -> None:
        """Refresh keywords in the background, at most once a minute.

        Hosts call this when a session is attached and after each message, so
        nothing is left to do (or to wait for) when the process exits.
        """
        if not text_terms.terms_enabled():
            return
        with self._keywords_lock:
            self._keywords_pending = True
            if self._keywords_active:
                # Working, or waiting for the interval to pass: the thread
                # sees the request before it ends.
                return
            self._keywords_active = True
        threading.Thread(
            target=self._keyword_worker, daemon=True, name="uag-session-keywords"
        ).start()

    def _keyword_worker(self) -> None:
        while True:
            with self._keywords_lock:
                if not self._keywords_pending:
                    self._keywords_active = False
                    return
                self._keywords_pending = False
            self._run_keyword_refresh()
            time.sleep(_REFRESH_INTERVAL_SECONDS)

    def _run_keyword_refresh(self) -> None:
        deadline = time.monotonic() + _REFRESH_BUDGET_SECONDS

        def catch_up() -> None:
            while self.refresh_session_keywords():
                if time.monotonic() >= deadline:
                    # Continue after the interval, without a new message.
                    self._keywords_pending = True
                    return
                time.sleep(0.05)

        try:
            catch_up()
            with self._db_lock:
                missing = [
                    str(row["missing_script"])
                    for row in self._execute(
                        "SELECT DISTINCT missing_script FROM session_keywords "
                        "WHERE missing_script <> ''"
                    ).fetchall()
                ]
            if not missing:
                # Long messages were stored without their search terms.
                if self.backfill_message_terms(limit=200) >= 200:
                    self._keywords_pending = True
            # Only for languages the conversations really use.
            if any([text_terms.install_analyzer(script) for script in missing]):
                catch_up()
        except Exception:
            # Labels are optional; the store may also be closing.
            pass

    @_db_locked
    def rank_sessions(
        self, topic: str, *, project: str | None = None
    ) -> dict[str, float]:
        """BM25 relevance of each session that contains a word of ``topic``.

        A message counts once per word, literally or by base form.
        """
        words = text_terms.topic_words(topic)
        if not words:
            return {}

        def like(word: str) -> str:
            return word.replace("!", "!!").replace("%", "!%").replace("_", "!_")

        columns = ", ".join(
            "SUM(m.content LIKE ? ESCAPE '!' OR "
            f"(' ' || COALESCE(t.terms, '') || ' ') LIKE ? ESCAPE '!') AS w{index}"
            for index in range(len(words))
        )
        parameters: list[Any] = [
            pattern
            for word in words
            for pattern in (f"%{like(word)}%", f"% {like(word)} %")
        ]
        where = "m.role IN ('user', 'assistant')"
        if project is not None:
            where += " AND s.project = ?"
            parameters.append(project)
        rows = self._execute(
            f"SELECT m.session_id, COUNT(*) AS length, {columns} FROM messages m "
            "JOIN sessions s ON s.session_id = m.session_id "
            "LEFT JOIN message_terms t ON t.message_id = m.message_id "
            f"WHERE {where} GROUP BY m.session_id",
            tuple(parameters),
        ).fetchall()
        if not rows:
            return {}
        average = sum(row["length"] for row in rows) / len(rows)
        scores: dict[str, float] = {}
        for index in range(len(words)):
            hits = [row for row in rows if row[f"w{index}"]]
            idf = math.log(1 + (len(rows) - len(hits) + 0.5) / (len(hits) + 0.5))
            for row in hits:
                session_id = str(row["session_id"])
                scores[session_id] = scores.get(session_id, 0.0) + idf * _saturated(
                    row[f"w{index}"], row["length"], average
                )
        return scores
