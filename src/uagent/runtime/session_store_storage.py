"""Keep the session database small (``SessionStore`` mixin).

A message used to be stored several times: as text, inside its JSON payload,
in the search table, and for a tool also in ``tool_calls``. Media was stored in
all of these as base64. The compact form has each text once and media once, as
bytes in ``message_media``:

* ``messages.compact`` is 0 for a row in the old form, 1 for a compact row, and
  2 for a compact row that was stored without a payload.
* The payload of a compact row has no ``content`` when it equals the column,
  and is NULL when nothing else is left.
* ``message_index`` is an external-content index over ``messages.content``.
  ``message_search`` only holds the rows in the old form. It is never dropped,
  so an older UAG can still write to it.
* ``tool_calls.result_message_id`` names the message that has the result.

* A long ``tool_results.persistent_json`` is compressed.

``context_decisions`` got a row for every message of every request, and nothing
reads it any more. It is deleted.

Old stores are converted in small transactions when the CLI starts, or with
``:sessions compact``. Each row is read back and compared before it is changed.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import shutil
import signal
import sqlite3
import tempfile
import threading
import time
import zlib
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator

import psutil

from ..i18n import _
from .session_store_common import _db_locked, _safe_json_dumps

STORAGE_DDL = """
    CREATE TABLE IF NOT EXISTS message_media (
        message_id INTEGER NOT NULL
            REFERENCES messages(message_id) ON DELETE CASCADE,
        sha256 TEXT NOT NULL,
        data BLOB NOT NULL,
        PRIMARY KEY(message_id, sha256)
    );
    CREATE TABLE IF NOT EXISTS storage_state (
        key TEXT PRIMARY KEY,
        value INTEGER NOT NULL
    );
    CREATE VIRTUAL TABLE IF NOT EXISTS message_index USING fts5(
        content, content='messages', content_rowid='message_id'
    );
    CREATE TRIGGER IF NOT EXISTS message_index_delete
    AFTER DELETE ON messages WHEN old.compact > 0
    BEGIN
        INSERT INTO message_index(message_index, rowid, content)
        VALUES ('delete', old.message_id, old.content);
    END;
    CREATE TRIGGER IF NOT EXISTS tool_call_keep_result
    BEFORE DELETE ON messages WHEN old.role = 'tool'
    BEGIN
        UPDATE tool_calls SET result = old.content, result_message_id = NULL
        WHERE session_id = old.session_id AND result_message_id = old.message_id;
    END;
"""
_LEGACY_SEARCH_DDL = """
    CREATE VIRTUAL TABLE IF NOT EXISTS message_search USING fts5(
        content, session_id UNINDEXED, message_id UNINDEXED
    )
"""

# Shorter data is cheaper to leave in the text than to look up.
_MEDIA_RE = re.compile(r"(?<=;base64,)[A-Za-z0-9+/]{1024,}={0,2}")
_MARKER = "uag-media:"
_CONVERTED_THROUGH = "converted_through"
_RESULTS_THROUGH = "results_through"

_BATCH_BYTES = 1_000_000
_BATCH_ROWS = 100
_DELETE_ROWS = 5_000
_SCAN_ROWS = 5_000
# Compressing less than this saves nothing worth the time.
_COMPRESS_MIN_CHARS = 1_000
# A shorter wait needs no explanation.
_QUIET_SECONDS = 1.0

# Shrinking rewrites the file, so it has to be worth it.
_SHRINK_MIN_BYTES = 100_000_000
_SHRINK_MIN_SHARE = 0.25
_SHRINK_MARK_MAX_AGE = 3_600.0


def split_media(text: str) -> tuple[str, dict[str, bytes]]:
    """Take base64 data out of ``text``. ``join_media`` puts it back."""
    media: dict[str, bytes] = {}

    def take(match: re.Match[str]) -> str:
        encoded = match[0]
        try:
            data = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            return encoded
        if base64.b64encode(data).decode("ascii") != encoded:
            return encoded
        digest = hashlib.sha256(data).hexdigest()
        media[digest] = data
        return _MARKER + digest

    if ";base64," not in text:
        return text, media
    return _MEDIA_RE.sub(take, text), media


def join_media(text: str, media: dict[str, bytes]) -> str:
    for digest, data in media.items():
        text = text.replace(_MARKER + digest, base64.b64encode(data).decode("ascii"))
    return text


def pack_text(text: str) -> str | bytes:
    """Compress a long text. ``unpack_text`` restores it."""
    if len(text) < _COMPRESS_MIN_CHARS:
        return text
    raw = text.encode("utf-8")
    packed = zlib.compress(raw)
    return packed if len(packed) < len(raw) else text


def unpack_text(value: Any) -> Any:
    if isinstance(value, bytes):
        return zlib.decompress(value).decode("utf-8")
    return value


def _load_object(text: str | None) -> dict[str, Any] | None:
    try:
        value = json.loads(text) if text else None
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def compact_message(
    role: str, content: str, payload_json: str | None
) -> tuple[str, str | None, int, dict[str, bytes]]:
    """Return content, payload, ``compact`` and media of the compact form."""
    payload = _load_object(payload_json)
    # A payload that cannot be read is kept as it is.
    small_payload = payload_json
    if payload is not None and payload.get("content") == content:
        rest = {key: value for key, value in payload.items() if key != "content"}
        small_payload = (
            None
            if rest == {"role": role}
            else _safe_json_dumps(rest, ensure_ascii=False, sort_keys=True)
        )
    form = 1 if payload_json else 2
    small_content, media = split_media(content)
    if small_payload:
        small_payload, more = split_media(small_payload)
        media.update(more)
    restored = expand_message(role, small_content, small_payload, form, media)
    if restored == (content, payload):
        return small_content, small_payload, form, media
    return content, payload_json, form, {}


def expand_message(
    role: str,
    content: str,
    payload_json: str | None,
    form: int,
    media: dict[str, bytes],
) -> tuple[str, dict[str, Any] | None]:
    """Return the full content and payload of a stored row."""
    if media:
        content = join_media(content, media)
        payload_json = join_media(payload_json, media) if payload_json else None
    if form == 1 and not payload_json:
        return content, {"role": role, "content": content}
    payload = _load_object(payload_json)
    if form == 1 and payload is not None and "content" not in payload:
        payload["content"] = content
        payload = dict(sorted(payload.items()))
    return content, payload


def _shrink_mark(path: Path) -> Path:
    return path.with_name(path.name + ".shrinking")


def wait_for_shrink(path: Path) -> None:
    """Wait while another process shrinks the store, which locks it."""
    mark = _shrink_mark(path)
    told = False
    while True:
        try:
            pid = int(mark.read_text(encoding="ascii"))
            age = time.time() - mark.stat().st_mtime
        except (OSError, ValueError):
            return
        if pid == os.getpid() or age > _SHRINK_MARK_MAX_AGE:
            return
        if not psutil.pid_exists(pid):
            return
        if not told:
            print(
                _(
                    "[sessions] Waiting while another UAG makes the conversation store smaller."
                ),
                flush=True,
            )
            told = True
        time.sleep(0.5)


@contextmanager
def _stop_on_ctrl_c() -> Iterator[threading.Event]:
    """Turn Ctrl+C into an event. SQLite would delay the exception."""
    stop = threading.Event()
    if threading.current_thread() is not threading.main_thread():
        yield stop
        return
    previous = signal.signal(signal.SIGINT, lambda *_args: stop.set())
    try:
        yield stop
    finally:
        signal.signal(signal.SIGINT, previous)


class _CompactStorageMixin:
    """Compact rows, conversion of old rows, and shrinking of the file.

    Relies on the connection, lock and ``_execute`` of ``SessionStore``."""

    path: Path
    _connection: sqlite3.Connection

    def _initialize_storage(self) -> None:
        for table, column, kind in (
            ("messages", "compact", "INTEGER NOT NULL DEFAULT 0"),
            ("tool_calls", "result_message_id", "INTEGER"),
        ):
            columns = {
                row["name"]
                for row in self._connection.execute(f"PRAGMA table_info({table})")
            }
            if column in columns:
                continue
            try:
                self._connection.execute(
                    f"ALTER TABLE {table} ADD COLUMN {column} {kind}"
                )
            except sqlite3.OperationalError as exc:
                # Another process opened the store at the same time.
                if "duplicate column" not in str(exc).lower():
                    raise
        self._connection.executescript(STORAGE_DDL)

    # ── Rows ───────────────────────────────────────────────────────────

    def _write_message_unlocked(
        self, session_id: str, role: str, content: str, payload_json: str | None
    ) -> int:
        text, payload, form, media = compact_message(role, content, payload_json)
        cursor = self._execute(
            "INSERT INTO messages(session_id, role, content, payload_json, compact) "
            "VALUES (?, ?, ?, ?, ?)",
            (session_id, role, text, payload, form),
        )
        message_id = int(cursor.lastrowid)
        self._index_message_unlocked(message_id, text, media)
        return message_id

    def _index_message_unlocked(
        self, message_id: int, content: str, media: dict[str, bytes]
    ) -> None:
        self._execute(
            "INSERT INTO message_index(rowid, content) VALUES (?, ?)",
            (message_id, content),
        )
        for digest, data in media.items():
            self._execute(
                "INSERT INTO message_media(message_id, sha256, data) VALUES (?, ?, ?)",
                (message_id, digest, data),
            )

    def _expand_row(self, row: sqlite3.Row) -> tuple[str, dict[str, Any] | None]:
        """Full content and payload of a row with id, role, content, payload, form."""
        content, payload_json = row["content"], row["payload_json"]
        media: dict[str, bytes] = {}
        if row["compact"] and (
            _MARKER in (content or "") or _MARKER in (payload_json or "")
        ):
            media = {
                item["sha256"]: item["data"]
                for item in self._execute(
                    "SELECT sha256, data FROM message_media WHERE message_id = ?",
                    (row["message_id"],),
                )
            }
        return expand_message(
            row["role"], content, payload_json, int(row["compact"] or 0), media
        )

    def _link_tool_result_unlocked(
        self, session_id: str, call_id: str, message_id: int
    ) -> None:
        """Let a tool call read its result from the message that has it."""
        self._execute(
            "UPDATE tool_calls SET result = '', result_message_id = ? "
            "WHERE session_id = ? AND call_id = ? AND result_message_id IS NULL "
            "AND result = (SELECT content FROM messages WHERE message_id = ? "
            "AND session_id = tool_calls.session_id AND compact > 0) "
            "AND NOT EXISTS (SELECT 1 FROM message_media WHERE message_id = ?)",
            (message_id, session_id, call_id, message_id, message_id),
        )

    # ── Conversion of old rows ─────────────────────────────────────────

    def _convert_message_unlocked(self, message_id: int) -> int:
        """Convert one row. Returns the size of its text, 0 when not needed."""
        row = self._execute(
            "SELECT message_id, session_id, role, content, payload_json, compact "
            "FROM messages WHERE message_id = ?",
            (message_id,),
        ).fetchone()
        if row is None or row["compact"]:
            return 0
        role, content = str(row["role"]), str(row["content"])
        text, payload, form, media = compact_message(role, content, row["payload_json"])
        self._execute(
            "UPDATE messages SET content = ?, payload_json = ?, compact = ? "
            "WHERE message_id = ?",
            (text, payload, form, message_id),
        )
        self._index_message_unlocked(message_id, text, media)
        if role == "tool":
            call_id = (_load_object(payload) or {}).get("tool_call_id")
            if call_id:
                self._link_tool_result_unlocked(
                    str(row["session_id"]), str(call_id), message_id
                )
        return len(content) + 1

    def _next_old_rows_unlocked(self) -> tuple[list[tuple[int | None, int]], int]:
        """(row in ``message_search``, message) pairs, and how far they reach."""
        pairs: list[tuple[int | None, int]] = []
        size = 0
        cursor = self._execute(
            "SELECT s.rowid AS search_id, s.message_id AS message_id, "
            "LENGTH(s.content) AS size FROM message_search s ORDER BY s.rowid"
        )
        for row in cursor:
            pairs.append((int(row["search_id"]), int(row["message_id"] or 0)))
            size += int(row["size"] or 0)
            if len(pairs) >= _BATCH_ROWS or size >= _BATCH_BYTES:
                break
        cursor.close()
        if pairs:
            return pairs, 0
        # Rows that were never in the search table.
        after = self._state(_CONVERTED_THROUGH)
        end = self._execute(
            "SELECT MAX(message_id) AS last FROM (SELECT message_id FROM messages "
            "WHERE message_id > ? ORDER BY message_id LIMIT ?)",
            (after, _SCAN_ROWS),
        ).fetchone()["last"]
        if end is None:
            return [], 0
        for row in self._execute(
            "SELECT message_id, LENGTH(content) AS size FROM messages "
            "WHERE message_id > ? AND message_id <= ? AND compact = 0 "
            "ORDER BY message_id",
            (after, end),
        ):
            pairs.append((None, int(row["message_id"])))
            size += int(row["size"] or 0)
            if len(pairs) >= _BATCH_ROWS or size >= _BATCH_BYTES:
                return pairs, int(row["message_id"])
        return pairs, int(end)

    def _reset_empty_search_unlocked(self) -> None:
        """Free what an emptied search table still occupies."""
        blocks = self._execute("SELECT COUNT(*) AS n FROM message_search_data")
        if int(blocks.fetchone()["n"]) > 2:
            self._connection.execute("DROP TABLE message_search")
            self._connection.execute(_LEGACY_SEARCH_DDL)

    def _has_unused_records(self) -> bool:
        # An older UAG creates the table again when it opens the store.
        row = self._execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'context_decisions'"
        ).fetchone()
        return row is not None

    @_db_locked
    def delete_unused_records(self) -> int:
        """Delete one batch of ``context_decisions``. 0 when it is gone."""
        if not self._has_unused_records():
            return 0
        deleted = self._execute(
            "DELETE FROM context_decisions WHERE decision_id < "
            "(SELECT MIN(decision_id) FROM context_decisions) + ?",
            (_DELETE_ROWS,),
        ).rowcount
        if not deleted:
            # Only the newest response state of a session is ever read.
            self._execute(
                "DELETE FROM response_states WHERE state_id NOT IN "
                "(SELECT MAX(state_id) FROM response_states GROUP BY session_id)"
            )
            self._execute("DROP TABLE IF EXISTS context_decisions")
        return max(1, deleted)

    def _state(self, key: str) -> int:
        row = self._execute(
            "SELECT value FROM storage_state WHERE key = ?", (key,)
        ).fetchone()
        return int(row["value"]) if row else 0

    def _set_state(self, key: str, value: int) -> None:
        self._execute(
            "INSERT INTO storage_state(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    @_db_locked
    def compress_old_results(self) -> int:
        """Compress one batch of ``tool_results``. 0 when nothing is left."""
        with self._transaction():
            rows = self._execute(
                "SELECT rowid AS id, persistent_json AS text FROM tool_results "
                "WHERE rowid > ? ORDER BY rowid",
                (self._state(_RESULTS_THROUGH),),
            )
            done = size = last = 0
            changed: list[tuple[bytes, int]] = []
            for row in rows:
                done, last, text = done + 1, int(row["id"]), row["text"]
                if isinstance(text, str):
                    size += len(text)
                    packed = pack_text(text)
                    if isinstance(packed, bytes) and unpack_text(packed) == text:
                        changed.append((packed, last))
                if size >= _BATCH_BYTES or done >= _SCAN_ROWS:
                    break
            rows.close()
            for item in changed:
                self._execute(
                    "UPDATE tool_results SET persistent_json = ? WHERE rowid = ?", item
                )
            if done:
                self._set_state(_RESULTS_THROUGH, last)
        return done

    def compact_step(self) -> int:
        """One small step towards a compact store. 0 when it is compact."""
        return (
            self.delete_unused_records()
            or self.convert_old_messages()
            or self.compress_old_results()
        )

    @_db_locked
    def _work_left(self) -> int:
        """About how much ``compact_step`` still has to do, in its own units."""
        left = 0
        if self._has_unused_records():
            left += self._execute(
                "SELECT IFNULL(MAX(decision_id) - MIN(decision_id), 0) + 1 AS n "
                "FROM context_decisions"
            ).fetchone()["n"]
        for query in (
            "SELECT COUNT(*) AS n FROM messages WHERE compact = 0",
            "SELECT COUNT(*) AS n FROM tool_results WHERE rowid > "
            f"{self._state(_RESULTS_THROUGH)}",
        ):
            left += self._execute(query).fetchone()["n"]
        return int(left)

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        self._connection.execute("BEGIN IMMEDIATE")
        try:
            yield
            self._connection.execute("COMMIT")
        except BaseException:
            try:
                self._connection.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise

    @_db_locked
    def convert_old_messages(self) -> int:
        """Convert one small batch. Returns 0 when nothing is left."""
        with self._transaction():
            pairs, reached = self._next_old_rows_unlocked()
            for search_id, message_id in pairs:
                self._convert_message_unlocked(message_id)
                if search_id is not None:
                    self._execute(
                        "DELETE FROM message_search WHERE rowid = ?", (search_id,)
                    )
            if reached:
                self._set_state(_CONVERTED_THROUGH, reached)
            elif not pairs:
                self._reset_empty_search_unlocked()
        return len(pairs) or int(bool(reached))

    def _pragma(self, name: str) -> int:
        return int(self._connection.execute(f"PRAGMA {name}").fetchone()[0])

    # ── Size of the file ───────────────────────────────────────────────

    @_db_locked
    def old_message_count(self) -> int:
        return int(
            self._execute(
                "SELECT COUNT(*) AS n FROM messages WHERE compact = 0"
            ).fetchone()["n"]
        )

    def storage_sizes(self) -> tuple[int, int]:
        """Size of the file and of its unused part, in bytes."""
        with self._db_lock:
            page = self._pragma("page_size")
            return (
                self._pragma("page_count") * page,
                self._pragma("freelist_count") * page,
            )

    def storage_report(self) -> list[tuple[int, int, str]]:
        """(bytes, rows, name) of the larger tables and kinds of message.

        Reads every row, so it uses a connection of its own.
        """
        uri = self.path.resolve().as_uri() + "?mode=ro"
        connection = sqlite3.connect(uri, uri=True)
        try:
            found: list[tuple[int, int, str]] = []
            tables = connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
            for (table,) in tables:
                # The virtual tables only repeat their *_content and *_data.
                if table in {"message_search", "message_index"}:
                    continue
                columns = connection.execute(f'PRAGMA table_info("{table}")')
                size = " + ".join(
                    f'IFNULL(LENGTH(CAST("{column[1]}" AS BLOB)), 0)'
                    for column in columns.fetchall()
                )
                group = "role" if table == "messages" else "''"
                for kind, rows, used in connection.execute(
                    f'SELECT {group}, COUNT(*), SUM({size}) FROM "{table}" GROUP BY 1'
                ):
                    name = f"{table} ({kind})" if kind else table
                    found.append((int(used or 0), int(rows), name))
            return sorted(found, reverse=True)
        finally:
            connection.close()

    def shrink_is_worthwhile(self) -> bool:
        size, free = self.storage_sizes()
        return free >= _SHRINK_MIN_BYTES and free >= size * _SHRINK_MIN_SHARE

    def _has_room_to_shrink(self) -> bool:
        size, free = self.storage_sizes()
        needed = int((size - free) * 2.5) + 50_000_000
        return all(
            shutil.disk_usage(folder).free >= needed
            for folder in (self.path.resolve().parent, tempfile.gettempdir())
        )

    @_db_locked
    def shrink(
        self,
        stop: threading.Event | None = None,
        on_start: Callable[[], None] = lambda: None,
    ) -> bool:
        """Rewrite the file without its unused pages.

        Returns False, with nothing changed, when another connection uses the
        store, the disk is too full, or ``stop`` is set.
        """
        connection = self._connection
        mark = _shrink_mark(self.path)
        busy = self._pragma("busy_timeout")
        try:
            if not self._has_room_to_shrink():
                return False
            connection.execute("PRAGMA busy_timeout = 0")
            # Leaving WAL needs the file for itself, so this also finds out
            # whether another process has the store open.
            mode = connection.execute("PRAGMA journal_mode = DELETE").fetchone()[0]
            if str(mode).lower() != "delete":
                return False
            mark.write_text(str(os.getpid()), encoding="ascii")
            on_start()
            if stop is not None:
                connection.set_progress_handler(lambda: int(stop.is_set()), 10_000)
            connection.execute("VACUUM")
            return True
        except (sqlite3.Error, OSError):
            return False
        finally:
            connection.set_progress_handler(None, 0)
            try:
                connection.execute("PRAGMA journal_mode = WAL")
            except sqlite3.Error:
                pass
            connection.execute(f"PRAGMA busy_timeout = {busy}")
            try:
                mark.unlink(missing_ok=True)
            except OSError:
                pass

    def compact_now(self, *, asked: bool = False) -> None:
        """Convert an old store and shrink the file, while the user waits.

        ``asked`` means that the user gave the command: then the file is shrunk
        for any gain, and the user hears why it was not.
        """
        before = self.storage_sizes()[0]
        started = time.monotonic()
        told = shown = False

        def tell() -> None:
            nonlocal told
            if not told:
                print(
                    _(
                        "[sessions] Making the conversation store smaller. This can take several minutes. Ctrl+C stops it, and no conversation is lost."
                    ),
                    flush=True,
                )
            told = True

        if asked:
            tell()
        with _stop_on_ctrl_c() as stop:
            total = self._work_left()
            done = percent = 0
            while not stop.is_set():
                step = self.compact_step()
                if not step:
                    break
                done += step
                if not told and time.monotonic() - started < _QUIET_SECONDS:
                    continue
                tell()
                now = min(99, done * 100 // max(1, total))
                if now > percent:
                    percent, shown = now, True
                    print(f"\r[sessions] {percent}%", end="", flush=True)
            if shown:
                print("\r[sessions] 100%" if not stop.is_set() else "", flush=True)
            shrunk = (
                not stop.is_set()
                and (asked or self.shrink_is_worthwhile())
                and self.shrink(stop, tell)
            )
        if shrunk:
            print(
                _(
                    "[sessions] The conversation store went from %(before)d MB to %(after)d MB."
                )
                % {
                    "before": before // 1_000_000,
                    "after": self.storage_sizes()[0] // 1_000_000,
                },
                flush=True,
            )
        elif asked:
            print(
                _(
                    "[sessions] The conversation store was not made smaller: it was stopped, another UAG is running, or the disk is too full."
                ),
                flush=True,
            )


__all__ = [
    "compact_message",
    "expand_message",
    "join_media",
    "pack_text",
    "split_media",
    "unpack_text",
    "wait_for_shrink",
]
