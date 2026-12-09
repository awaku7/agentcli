"""Claude server-compaction state rows. (``SessionStore`` mixin.)

One row per session in ``claude_compaction_states``: the newest
Anthropic on-demand compaction block for the session (stored verbatim;
the API requires it to be sent back exactly as returned), the SHA-256
fingerprint and length of the converted-message prefix the block
replaces, and the last Claude turn time the idle trigger measures
from. Storage only: the trigger and request policy live in
``providers/llm_claude.py``.
"""

from __future__ import annotations

from typing import Any
import json
import sqlite3

from .session_store_common import _db_locked, _utc_now


class _ClaudeCompactionMixin:
    """Claude server-compaction persistence (block + idle bookkeeping).

    Mixed into ``SessionStore``; relies on its connection, lock and
    ``_execute``/``_require_session`` helpers.
    """

    @_db_locked
    def get_claude_compaction_state(self, session_id: str) -> dict[str, Any] | None:
        """Return the stored state row, or None when the session has none.

        The returned dict carries ``block`` (the parsed verbatim
        compaction block, or None), ``prefix_sha256``, ``prefix_count``
        and ``last_turn_at``.
        """
        row = self._execute(
            "SELECT block_json, prefix_sha256, prefix_count, last_turn_at "
            "FROM claude_compaction_states WHERE session_id = ?",
            (str(session_id),),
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
    def save_claude_compaction_state(
        self,
        session_id: str,
        *,
        block: dict[str, Any] | None,
        prefix_sha256: str,
        prefix_count: int,
        last_turn_at: float,
    ) -> None:
        """Upsert the session's compaction state (``block`` may be None)."""
        self._require_session(session_id)
        block_json = (
            json.dumps(block, ensure_ascii=False) if isinstance(block, dict) else None
        )
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            self._execute(
                "INSERT INTO claude_compaction_states (session_id, block_json, "
                "prefix_sha256, prefix_count, last_turn_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(session_id) DO UPDATE SET "
                "block_json = excluded.block_json, "
                "prefix_sha256 = excluded.prefix_sha256, "
                "prefix_count = excluded.prefix_count, "
                "last_turn_at = excluded.last_turn_at, "
                "updated_at = excluded.updated_at",
                (
                    str(session_id),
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
