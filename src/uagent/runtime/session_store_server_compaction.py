"""Provider server-compaction state rows. (``SessionStore`` mixin.)

One row per (session, provider) in ``server_compaction_states``: the
newest provider-side compaction item for the session (stored verbatim;
the providers require it to be sent back exactly as returned), the
SHA-256 fingerprint and length of the message prefix it replaces, and
the last turn time the idle trigger measures from. Providers today are
``claude`` (Anthropic on-demand compaction block) and ``grok`` (xAI
compaction item: ``{"id", "encrypted_content", "model"}``). Storage
only: the triggers and request policy live in ``providers/llm_claude.py``
and ``providers/xai_compaction.py``.

Stores written before the provider column existed kept Claude rows in
``claude_compaction_states``; ``SessionStore`` moves them here on open.
"""

from __future__ import annotations

from typing import Any
import json
import sqlite3

from .session_store_common import _db_locked, _utc_now

SERVER_COMPACTION_DDL = """
CREATE TABLE IF NOT EXISTS server_compaction_states (
    session_id TEXT NOT NULL
        REFERENCES sessions(session_id) ON DELETE CASCADE,
    provider TEXT NOT NULL,
    block_json TEXT,
    prefix_sha256 TEXT NOT NULL DEFAULT '',
    prefix_count INTEGER NOT NULL DEFAULT 0,
    last_turn_at REAL NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (session_id, provider)
)
"""


def _provider_key(provider: str) -> str:
    key = str(provider or "").strip().lower()
    if not key:
        raise ValueError("provider is required")
    return key


class _ServerCompactionMixin:
    """Server-compaction persistence (item + idle bookkeeping) per provider.

    Mixed into ``SessionStore``; relies on its connection, lock and
    ``_execute``/``_require_session`` helpers.
    """

    def _migrate_claude_compaction_states(self) -> None:
        """Move rows of the pre-provider table into ``server_compaction_states``.

        Idempotent: does nothing once the old table is gone. Runs inside
        the store's initialization (connection already open).
        """
        exists = self._connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'claude_compaction_states'"
        ).fetchone()
        if exists is None:
            return
        self._connection.execute(
            "INSERT OR IGNORE INTO server_compaction_states (session_id, provider, "
            "block_json, prefix_sha256, prefix_count, last_turn_at, updated_at) "
            "SELECT session_id, 'claude', block_json, prefix_sha256, prefix_count, "
            "last_turn_at, updated_at FROM claude_compaction_states"
        )
        self._connection.execute("DROP TABLE claude_compaction_states")

    @_db_locked
    def get_server_compaction_state(
        self, session_id: str, provider: str
    ) -> dict[str, Any] | None:
        """Return the stored state row, or None when the session has none.

        The returned dict carries ``block`` (the parsed verbatim
        compaction item, or None), ``prefix_sha256``, ``prefix_count``
        and ``last_turn_at``.
        """
        row = self._execute(
            "SELECT block_json, prefix_sha256, prefix_count, last_turn_at "
            "FROM server_compaction_states WHERE session_id = ? AND provider = ?",
            (str(session_id), _provider_key(provider)),
        ).fetchone()
        if row is None:
            return None
        result = dict(row)
        block = None
        raw = result.pop("block_json", None)
        if raw:
            try:
                parsed = json.loads(raw)
            except (TypeError, ValueError):
                parsed = None
            if isinstance(parsed, dict):
                block = parsed
        result["block"] = block
        return result

    @_db_locked
    def save_server_compaction_state(
        self,
        session_id: str,
        provider: str,
        *,
        block: dict[str, Any] | None,
        prefix_sha256: str,
        prefix_count: int,
        last_turn_at: float,
    ) -> None:
        """Upsert the session's state for ``provider`` (``block`` may be None)."""
        self._require_session(session_id)
        provider_key = _provider_key(provider)
        block_json = (
            json.dumps(block, ensure_ascii=False) if isinstance(block, dict) else None
        )
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            self._execute(
                "INSERT INTO server_compaction_states (session_id, provider, "
                "block_json, prefix_sha256, prefix_count, last_turn_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(session_id, provider) DO UPDATE SET "
                "block_json = excluded.block_json, "
                "prefix_sha256 = excluded.prefix_sha256, "
                "prefix_count = excluded.prefix_count, "
                "last_turn_at = excluded.last_turn_at, "
                "updated_at = excluded.updated_at",
                (
                    str(session_id),
                    provider_key,
                    block_json,
                    str(prefix_sha256 or ""),
                    int(prefix_count or 0),
                    float(last_turn_at or 0.0),
                    _utc_now(),
                ),
            )
            self._connection.execute("COMMIT")
        except Exception:
            try:
                self._connection.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise

    # Claude-specific names kept for the Claude path and its tests.
    def get_claude_compaction_state(self, session_id: str) -> dict[str, Any] | None:
        """Claude row of ``get_server_compaction_state``."""
        return self.get_server_compaction_state(session_id, "claude")

    def save_claude_compaction_state(
        self,
        session_id: str,
        *,
        block: dict[str, Any] | None,
        prefix_sha256: str,
        prefix_count: int,
        last_turn_at: float,
    ) -> None:
        """Claude row of ``save_server_compaction_state``."""
        self.save_server_compaction_state(
            session_id,
            "claude",
            block=block,
            prefix_sha256=prefix_sha256,
            prefix_count=prefix_count,
            last_turn_at=last_turn_at,
        )
