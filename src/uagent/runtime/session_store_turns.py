"""When the last turn of each session ended. (``SessionStore`` mixin)."""

from __future__ import annotations

from .session_store_common import _db_locked

TURN_ENDS_DDL = """
                CREATE TABLE IF NOT EXISTS session_turn_ends (
                    session_id TEXT PRIMARY KEY
                        REFERENCES sessions(session_id) ON DELETE CASCADE,
                    ended_at REAL NOT NULL
                );
"""


class _TurnEndsMixin:
    """Kept apart from the messages: rewriting a history stores them anew, and
    ``last_used_at`` already moves when the next message arrives.

    Mixed into ``SessionStore``; relies on its lock and ``_execute`` helper.
    """

    @_db_locked
    def note_turn_ended(self, session_id: str, ended_at: float) -> None:
        self._execute(
            "INSERT OR REPLACE INTO session_turn_ends(session_id, ended_at) "
            "VALUES (?, ?)",
            (session_id, float(ended_at)),
        )

    @_db_locked
    def turn_ended_at(self, session_id: str) -> float | None:
        row = self._execute(
            "SELECT ended_at FROM session_turn_ends WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        return None if row is None else float(row["ended_at"])


__all__ = ["TURN_ENDS_DDL"]
