"""Which conversation each running CLI/GUI process has open.
(``SessionStore`` mixin)."""

from __future__ import annotations

import os
import sqlite3

import psutil

from .process_identity import process_liveness, process_start_key
from .session_store_common import SessionStoreError, _db_locked

OPEN_SESSIONS_DDL = """
                CREATE TABLE IF NOT EXISTS open_sessions (
                    pid INTEGER PRIMARY KEY,
                    create_time REAL NOT NULL,
                    start_key TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    kind TEXT NOT NULL
                );
"""

KIND_INTERACTIVE = "interactive"
KIND_TIMER = "timer"


class _SessionPresenceMixin:
    """One row per process, replaced when it opens another conversation.

    A row outlives a process that crashed, so readers check that its process
    still runs. Mixed into ``SessionStore``; relies on its connection, lock
    and ``_execute`` helper.
    """

    _presence_kind: str | None = None

    def publish_open_session(self, session_id: str) -> None:
        """Start recording the open conversation of this process. Best-effort."""
        self._presence_kind = self._presence_kind or KIND_INTERACTIVE
        self.note_open_session(session_id)

    @_db_locked
    def note_open_session(self, session_id: str) -> None:
        """Record a switch, if this process records its open conversation."""
        if self._presence_kind is None:
            return
        try:
            self._write_open_session(session_id, self._presence_kind)
        except (SessionStoreError, sqlite3.Error, psutil.Error):
            pass

    def _write_open_session(self, session_id: str, kind: str) -> None:
        pid = os.getpid()
        self._execute(
            "INSERT OR REPLACE INTO open_sessions"
            "(pid, create_time, start_key, session_id, kind) VALUES (?, ?, ?, ?, ?)",
            (
                pid,
                psutil.Process(pid).create_time(),
                process_start_key(pid),
                str(session_id),
                kind,
            ),
        )

    @_db_locked
    def open_session_holders(self, session_id: str) -> list[tuple[int, str]]:
        """The other processes that have a conversation open: (pid, kind).

        A process that cannot be examined counts as running.
        """
        rows = self._execute(
            "SELECT pid, create_time, start_key, kind FROM open_sessions "
            "WHERE session_id = ? AND pid <> ?",
            (str(session_id), os.getpid()),
        ).fetchall()
        return [
            (int(row["pid"]), str(row["kind"]))
            for row in rows
            if process_liveness(row["pid"], row["create_time"], row["start_key"])
            is not False
        ]

    def open_session_kinds(self, session_id: str) -> set[str]:
        """How other processes hold a conversation open; empty when none does."""
        return {kind for _pid, kind in self.open_session_holders(session_id)}

    def _claim(self, session_id: str, kind: str | None, blocked_by: set[str]) -> bool:
        """Check the holders and record this process in one transaction."""
        self._connection.execute("BEGIN IMMEDIATE")
        try:
            free = not self.open_session_kinds(session_id) & blocked_by
            if free and kind is not None:
                self._write_open_session(session_id, kind)
            self._connection.execute("COMMIT")
        except BaseException:
            self._connection.execute("ROLLBACK")
            raise
        return free

    @_db_locked
    def claim_session_for_timer(self, session_id: str) -> bool:
        """Take a conversation for a timer run unless a process has it open."""
        free = self._claim(session_id, KIND_TIMER, {KIND_INTERACTIVE, KIND_TIMER})
        if free:
            self._presence_kind = KIND_TIMER
        return free

    @_db_locked
    def claim_session_for_user(self, session_id: str) -> bool:
        """Take a conversation the user opens unless a timer runs in it.

        Two people-driven processes may open the same one, as before. A host
        that does not record its conversation (Web) only gets the check.
        """
        return self._claim(session_id, self._presence_kind, {KIND_TIMER})

    @_db_locked
    def release_open_session(self) -> None:
        if self._presence_kind is None:
            return
        self._presence_kind = None
        try:
            self._execute("DELETE FROM open_sessions WHERE pid = ?", (os.getpid(),))
        except (SessionStoreError, sqlite3.Error):
            pass


__all__ = [
    "KIND_INTERACTIVE",
    "KIND_TIMER",
    "OPEN_SESSIONS_DDL",
]
