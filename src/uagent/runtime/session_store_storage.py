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

Old rows are converted in the background in small transactions. Each one is
read back and compared before it is changed.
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
from pathlib import Path
from typing import Any, Callable

import psutil

from ..i18n import _
from .session_store_common import SessionStoreError, _db_locked, _safe_json_dumps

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

_BATCH_BYTES = 1_000_000
_BATCH_ROWS = 100
_SCAN_ROWS = 5_000
_START_DELAY = 5.0
_FREE_PAGES_KEPT = 2_000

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


class _CompactStorageMixin:
    """Compact rows, conversion of old rows, and shrinking of the file.

    Relies on the connection, lock and ``_execute`` of ``SessionStore``."""

    path: Path
    _connection: sqlite3.Connection
    _compact_thread_active = False
    # Set for an entry point where a person waits for the exit to finish.
    shrink_on_close = False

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
        state = self._execute(
            "SELECT value FROM storage_state WHERE key = ?", (_CONVERTED_THROUGH,)
        ).fetchone()
        after = int(state["value"]) if state else 0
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

    @_db_locked
    def convert_old_messages(self) -> bool:
        """Convert one small batch. Returns False when nothing is left."""
        self._connection.execute("BEGIN IMMEDIATE")
        try:
            pairs, reached = self._next_old_rows_unlocked()
            for search_id, message_id in pairs:
                self._convert_message_unlocked(message_id)
                if search_id is not None:
                    self._execute(
                        "DELETE FROM message_search WHERE rowid = ?", (search_id,)
                    )
            if reached:
                self._execute(
                    "INSERT INTO storage_state(key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (_CONVERTED_THROUGH, reached),
                )
            elif not pairs:
                self._reset_empty_search_unlocked()
            self._connection.execute("COMMIT")
        except BaseException:
            try:
                self._connection.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        return bool(pairs or reached)

    @_db_locked
    def _return_free_pages(self) -> bool:
        """Give some unused pages back, once the file was shrunk before."""
        if self._pragma("auto_vacuum") != 2:
            return False
        if self._pragma("freelist_count") <= _FREE_PAGES_KEPT:
            return False
        self._connection.execute("PRAGMA incremental_vacuum(500)").fetchall()
        return True

    def _pragma(self, name: str) -> int:
        return int(self._connection.execute(f"PRAGMA {name}").fetchone()[0])

    def kick_storage_compaction(self) -> None:
        """Convert old rows on a background thread, slowly."""
        if self._compact_thread_active:
            return
        self._compact_thread_active = True
        threading.Thread(
            target=self._run_storage_compaction,
            daemon=True,
            name="uag-session-storage",
        ).start()

    def _run_storage_compaction(self) -> None:
        time.sleep(_START_DELAY)
        failures = 0
        step: Callable[[], bool] = self.convert_old_messages
        while failures < 20:
            started = time.monotonic()
            try:
                if not step():
                    if step == self._return_free_pages:
                        break
                    step = self._return_free_pages
                    continue
                failures = 0
            except sqlite3.ProgrammingError:
                break  # the store was closed
            except (sqlite3.Error, SessionStoreError):
                # Usually another process that is writing.
                failures += 1
                time.sleep(2.0)
            except Exception:
                break
            # The conversation needs the connection more than this does.
            time.sleep(max(0.1, 4 * (time.monotonic() - started)))
        self._compact_thread_active = False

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
    def shrink(self) -> bool:
        """Rewrite the file without its unused pages.

        Returns False, with nothing changed, when another connection uses the
        store, the disk is too full, or the user presses Ctrl+C.
        """
        connection = self._connection
        mark = _shrink_mark(self.path)
        previous: Any = None
        on_main = threading.current_thread() is threading.main_thread()
        stop = threading.Event()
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
            if on_main:
                previous = signal.signal(signal.SIGINT, lambda *_args: stop.set())
            connection.set_progress_handler(lambda: int(stop.is_set()), 10_000)
            # From now on, unused pages can be returned in small steps.
            connection.execute("PRAGMA auto_vacuum = INCREMENTAL")
            connection.execute("VACUUM")
            return True
        except (sqlite3.Error, OSError):
            return False
        finally:
            connection.set_progress_handler(None, 0)
            if previous is not None:
                signal.signal(signal.SIGINT, previous)
            try:
                connection.execute("PRAGMA journal_mode = WAL")
            except sqlite3.Error:
                pass
            connection.execute(f"PRAGMA busy_timeout = {busy}")
            try:
                mark.unlink(missing_ok=True)
            except OSError:
                pass

    def shrink_with_messages(self) -> bool:
        """Shrink the file and tell the user, who may have to wait."""
        before = self.storage_sizes()[0]
        print(
            _(
                "[sessions] Making the conversation store smaller. This can take several minutes. Ctrl+C stops it, and no conversation is lost."
            ),
            flush=True,
        )
        done = self.shrink()
        if done:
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
        else:
            print(
                _(
                    "[sessions] The conversation store was not made smaller: it was stopped, another UAG is running, or the disk is too full."
                ),
                flush=True,
            )
        return done

    def shrink_before_close(self) -> None:
        """Shrink once the background conversion left enough unused pages."""
        if not self.shrink_on_close:
            return
        try:
            state = self._execute("SELECT 1 FROM message_search LIMIT 1").fetchone()
            if state is None and self.shrink_is_worthwhile():
                self.shrink_with_messages()
        except Exception:
            pass


__all__ = [
    "compact_message",
    "expand_message",
    "join_media",
    "split_media",
    "wait_for_shrink",
]
