from __future__ import annotations

import asyncio
import base64
import binascii
import json
import sqlite3
import threading
from functools import cmp_to_key
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Optional, Protocol, runtime_checkable

from ..runtime.lifecycle import AgentLifecycle


def _now_iso() -> str:
    # Microseconds are kept, always at the same width: conversation
    # history orders tasks by their creation timestamp, and second
    # precision cannot order two tasks created within the same
    # second (their ids are random), while a fixed-width fraction
    # keeps the string order chronological as well.
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z")
    )


class TaskStatus(str, Enum):
    IN_PROGRESS = "IN_PROGRESS"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCEL_REQUESTED = "CANCEL_REQUESTED"
    CANCELLED = "CANCELLED"


@dataclass
class TaskRecord:
    id: str
    created_at: str = field(default_factory=_now_iso)
    updated_at: str = field(default_factory=_now_iso)
    status: str = TaskStatus.IN_PROGRESS.value
    input_message: Optional[dict[str, Any]] = None
    output_message: Optional[dict[str, Any]] = None
    error: Optional[dict[str, Any]] = None
    checkpoint: Optional[dict[str, Any]] = None


@dataclass
class TaskRuntime:
    asyncio_task: asyncio.Task[None] | None = None
    cancel_event: asyncio.Event | None = None
    locale: str = "en"
    lifecycle: AgentLifecycle = field(default_factory=AgentLifecycle)


def _parse_timestamp(value: str | None) -> datetime | None:
    """Parse an ISO 8601 timestamp; a naive value is read as UTC."""
    text = (value or "").strip()
    if not text:
        return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


@dataclass
class _ListEntry:
    """The lightweight fields a listing query filters and orders by."""

    id: str
    status: str
    updated_at: str
    context_id: Any = None
    # The task's creation timestamp. Together with the task id it
    # is the deterministic tie-breaker for entries sharing a status
    # timestamp, in the ordering and in pagination cursors alike.
    # Both values are fixed when the task is created and never
    # change afterwards, so a task created between page requests
    # cannot move an existing entry's position — unlike the entry's
    # rank in a sorted enumeration, which a new task sorting ahead
    # of it would shift.
    created_at: str = ""


def _entry_context_id(input_message: Any) -> Any:
    if isinstance(input_message, dict):
        return input_message.get("contextId")
    return None


def _listing_position(entry: _ListEntry) -> tuple[datetime, datetime, str]:
    """An entry's position in the total listing order.

    The position is the status timestamp, the creation timestamp
    and the task id. A timestamp that cannot be read counts as the
    oldest possible instant.
    """
    oldest = datetime.min.replace(tzinfo=timezone.utc)
    return (
        _parse_timestamp(entry.updated_at) or oldest,
        _parse_timestamp(entry.created_at) or oldest,
        entry.id,
    )


def _compare_positions(
    first: tuple[datetime, datetime, str],
    second: tuple[datetime, datetime, str],
) -> int:
    """Compare two listing positions in listing order.

    Listing order is status timestamp, newest first; entries
    sharing it keep creation order — creation timestamp, then task
    id, both oldest first. Returns a negative value when ``first``
    sorts before ``second``, a positive one when it sorts after,
    and zero when the positions are the same entry's.
    """
    if first[0] != second[0]:
        return -1 if first[0] > second[0] else 1
    if first[1] != second[1]:
        return -1 if first[1] < second[1] else 1
    if first[2] != second[2]:
        return -1 if first[2] < second[2] else 1
    return 0


def _encode_page_cursor(entry: _ListEntry) -> str:
    """Encode an entry's sort position as an opaque page token.

    The token carries the full sort position — the status
    timestamp, the creation timestamp and the task id — not a
    numeric offset or an enumeration rank, so a task updated or
    created between listing requests cannot change the position
    the token points at: a task that moves ahead of the cursor is
    neither returned twice nor able to push a task that has not
    been returned yet out of the remaining pages.
    """
    updated = _parse_timestamp(entry.updated_at)
    created = _parse_timestamp(entry.created_at)
    payload = json.dumps(
        [
            updated.isoformat() if updated is not None else None,
            created.isoformat() if created is not None else None,
            entry.id,
        ],
        separators=(",", ":"),
    ).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def _decode_page_cursor(token: str) -> tuple[datetime, datetime, str]:
    """Decode a page token back to its sort position.

    Raises ValueError for anything that is not a token in the
    current format; a client holding one restarts its listing
    instead of resuming at a position that can no longer be read
    exactly.
    """
    try:
        padded = token + "=" * (-len(token) % 4)
        payload = base64.urlsafe_b64decode(padded.encode("ascii"))
        raw = json.loads(payload.decode("utf-8"))
        if not isinstance(raw, list) or len(raw) != 3:
            raise ValueError("page cursor is not valid")
        raw_updated, raw_created, raw_id = raw
        oldest = datetime.min.replace(tzinfo=timezone.utc)
        timestamps: list[datetime] = []
        for raw_timestamp in (raw_updated, raw_created):
            if raw_timestamp is None:
                timestamps.append(oldest)
            elif isinstance(raw_timestamp, str):
                timestamp = _parse_timestamp(raw_timestamp)
                if timestamp is None:
                    raise ValueError("page cursor timestamp is not valid")
                timestamps.append(timestamp)
            else:
                raise ValueError("page cursor timestamp is not valid")
        if not isinstance(raw_id, str) or not raw_id:
            raise ValueError("page cursor task id is not valid")
    except (ValueError, TypeError, binascii.Error, UnicodeDecodeError) as exc:
        raise ValueError("pageToken is not valid") from exc
    return (timestamps[0], timestamps[1], raw_id)


def _select_page(
    entries: list[_ListEntry],
    *,
    limit: int,
    offset: int,
    context_id: str,
    internal_statuses: tuple[str, ...] | None,
    status_after: datetime | None,
    cursor: str = "",
) -> tuple[list[str], int, str]:
    """Filter, order and page listing entries.

    Returns the page's ids, the filtered collection's total, and
    the cursor token for the next page ("" when this page is the
    last). Filtering compares the same values the standard task
    shape carries: the stored status (the caller passes the
    internal statuses matching the requested standard state), the
    input message's contextId and the status timestamp
    (updated_at). Ordering is by status timestamp, most recently
    updated first, with the creation timestamp and the task id as
    the tie-breaker.

    With a cursor, the page holds the entries strictly after the
    cursor's sort position in the current ordering; the offset is
    only for requests that carry no cursor (the legacy
    limit/offset parameters). A task updated mid-traversal moves
    ahead of the cursor and is picked up by the next fresh
    listing, instead of duplicating or displacing other tasks in
    this one; a task created mid-traversal sorts by its own
    immutable creation timestamp and id, so it likewise cannot
    shift the entries around the cursor.
    """
    selected: list[_ListEntry] = []
    for entry in entries:
        if internal_statuses is not None and entry.status not in internal_statuses:
            continue
        if context_id and entry.context_id != context_id:
            continue
        if status_after is not None:
            parsed = _parse_timestamp(entry.updated_at)
            if parsed is None or parsed < status_after:
                continue
        selected.append(entry)
    selected.sort(
        key=cmp_to_key(
            lambda first, second: _compare_positions(
                _listing_position(first), _listing_position(second)
            )
        )
    )
    total = len(selected)
    if cursor:
        cursor_position = _decode_page_cursor(cursor)
        selected = [
            entry
            for entry in selected
            if _compare_positions(_listing_position(entry), cursor_position) > 0
        ]
        start = 0
    else:
        start = max(0, int(offset))
    page = selected[start : start + max(0, int(limit))]
    next_cursor = ""
    if page and start + len(page) < len(selected):
        next_cursor = _encode_page_cursor(page[-1])
    return [entry.id for entry in page], total, next_cursor


def _latest_by_creation(records: list[TaskRecord], limit: int) -> list[TaskRecord]:
    """The latest ``limit`` records, oldest first.

    Creation order is read from the parsed timestamp, not the raw
    string, so records stored before timestamps kept microseconds
    (no fraction) still order chronologically against newer ones;
    the task id breaks ties between records sharing a timestamp.
    """
    if limit <= 0:
        return []
    oldest = datetime.min.replace(tzinfo=timezone.utc)
    ordered = sorted(
        records,
        key=lambda rec: (_parse_timestamp(rec.created_at) or oldest, rec.id),
    )
    return ordered[-limit:]


@runtime_checkable
class TaskStore(Protocol):
    def create(self, rec: TaskRecord) -> None: ...

    def get(self, task_id: str) -> Optional[TaskRecord]: ...

    def list(self, *, limit: int = 100, offset: int = 0) -> list[TaskRecord]: ...

    def list_page(
        self,
        *,
        limit: int = 100,
        offset: int = 0,
        context_id: str = "",
        internal_statuses: tuple[str, ...] | None = None,
        status_after: datetime | None = None,
        cursor: str = "",
    ) -> tuple[list[TaskRecord], int, str]: ...

    def recent_context_tasks(
        self,
        context_id: str,
        *,
        internal_statuses: tuple[str, ...] | None = None,
        limit: int = 10,
    ) -> list[TaskRecord]:
        """The latest ``limit`` tasks of one context, oldest first.

        A single bounded query: implementations must not page
        through the whole listing to build the result.
        """
        ...

    def count(self) -> int: ...

    def update(self, task_id: str, **kwargs: Any) -> Optional[TaskRecord]: ...

    def transition(
        self,
        task_id: str,
        expected: str | tuple[str, ...],
        new_status: str,
        **kwargs: Any,
    ) -> Optional[TaskRecord]: ...

    def recover_incomplete(self) -> list[TaskRecord]:
        """Mark tasks interrupted by process restart as failed."""
        ...

    def save_checkpoint(
        self, task_id: str, checkpoint: dict[str, Any]
    ) -> Optional[TaskRecord]: ...

    def load_checkpoint(self, task_id: str) -> Optional[dict[str, Any]]: ...


class InMemoryTaskStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tasks: dict[str, TaskRecord] = {}
        self._runtimes: dict[str, TaskRuntime] = {}
        self._order: list[str] = []

    def create(self, rec: TaskRecord) -> None:
        with self._lock:
            self._tasks[rec.id] = rec
            self._order.append(rec.id)

    def get(self, task_id: str) -> Optional[TaskRecord]:
        with self._lock:
            return self._tasks.get(task_id)

    def list(self, *, limit: int = 100, offset: int = 0) -> list[TaskRecord]:
        with self._lock:
            ids = self._order[offset : offset + limit]
            return [self._tasks[i] for i in ids if i in self._tasks]

    def list_page(
        self,
        *,
        limit: int = 100,
        offset: int = 0,
        context_id: str = "",
        internal_statuses: tuple[str, ...] | None = None,
        status_after: datetime | None = None,
        cursor: str = "",
    ) -> tuple[list[TaskRecord], int, str]:
        with self._lock:
            entries = [
                _ListEntry(
                    id=rec.id,
                    status=rec.status,
                    updated_at=rec.updated_at,
                    context_id=_entry_context_id(rec.input_message),
                    created_at=rec.created_at,
                )
                for task_id in self._order
                if (rec := self._tasks.get(task_id)) is not None
            ]
            ids, total, next_cursor = _select_page(
                entries,
                limit=limit,
                offset=offset,
                context_id=context_id,
                internal_statuses=internal_statuses,
                status_after=status_after,
                cursor=cursor,
            )
            return (
                [self._tasks[i] for i in ids if i in self._tasks],
                total,
                next_cursor,
            )

    def recent_context_tasks(
        self,
        context_id: str,
        *,
        internal_statuses: tuple[str, ...] | None = None,
        limit: int = 10,
    ) -> list[TaskRecord]:
        if not context_id or limit <= 0:
            return []
        with self._lock:
            # One pass over the stored tasks; only the matching
            # context's records are sorted, so the cost stays linear
            # in the store size instead of growing with every page.
            records = [
                rec
                for task_id in self._order
                if (rec := self._tasks.get(task_id)) is not None
                and (internal_statuses is None or rec.status in internal_statuses)
                and _entry_context_id(rec.input_message) == context_id
            ]
            return _latest_by_creation(records, limit)

    def count(self) -> int:
        with self._lock:
            return len(self._tasks)

    def update(self, task_id: str, **kwargs: Any) -> Optional[TaskRecord]:
        with self._lock:
            rec = self._tasks.get(task_id)
            if not rec:
                return None
            if "status" in kwargs and kwargs["status"] != rec.status:
                return None
            for k, v in kwargs.items():
                setattr(rec, k, v)
            rec.updated_at = _now_iso()
            return rec

    def register_runtime(self, task_id: str, runtime: TaskRuntime) -> bool:
        with self._lock:
            if task_id not in self._tasks:
                return False
            self._runtimes[task_id] = runtime
            return True

    def runtime(self, task_id: str) -> TaskRuntime | None:
        with self._lock:
            return self._runtimes.get(task_id)

    def transition(
        self,
        task_id: str,
        expected: str | tuple[str, ...],
        new_status: str,
        **kwargs: Any,
    ) -> Optional[TaskRecord]:
        """Atomically apply a permitted transition."""
        expected_values = {expected} if isinstance(expected, str) else set(expected)
        allowed = {
            (TaskStatus.IN_PROGRESS.value, TaskStatus.SUCCEEDED.value),
            (TaskStatus.IN_PROGRESS.value, TaskStatus.FAILED.value),
            (TaskStatus.IN_PROGRESS.value, TaskStatus.CANCEL_REQUESTED.value),
            (TaskStatus.CANCEL_REQUESTED.value, TaskStatus.CANCELLED.value),
        }
        with self._lock:
            rec = self._tasks.get(task_id)
            if rec is None or rec.status not in expected_values:
                return None
            if (rec.status, new_status) not in allowed:
                return None
            rec.status = new_status
            for k, v in kwargs.items():
                setattr(rec, k, v)
            rec.updated_at = _now_iso()
            return rec

    def recover_incomplete(self) -> list[TaskRecord]:
        recovered: list[TaskRecord] = []
        # Update the records directly, like the SQLite store does.
        # Calling list()/transition() here would re-acquire the
        # non-reentrant lock while it is held and deadlock, and
        # transition() has no CANCEL_REQUESTED -> FAILED pair, so a
        # cancel-pending task would silently stay unrecovered.
        with self._lock:
            for task_id in self._order:
                rec = self._tasks.get(task_id)
                if rec is None or rec.status not in {
                    TaskStatus.IN_PROGRESS.value,
                    TaskStatus.CANCEL_REQUESTED.value,
                }:
                    continue
                rec.status = TaskStatus.FAILED.value
                rec.error = {"code": "TASK_INTERRUPTED_BY_RESTART"}
                rec.updated_at = _now_iso()
                recovered.append(rec)
        return recovered

    def save_checkpoint(
        self, task_id: str, checkpoint: dict[str, Any]
    ) -> Optional[TaskRecord]:
        return self.update(task_id, checkpoint=dict(checkpoint))

    def load_checkpoint(self, task_id: str) -> Optional[dict[str, Any]]:
        record = self.get(task_id)
        return (
            dict(record.checkpoint)
            if record and record.checkpoint is not None
            else None
        )


class SQLiteTaskStore:
    """SQLite-backed TaskStore; runtime handles remain process-local."""

    def __init__(self, path: str) -> None:
        self.path = str(path)
        self._lock = threading.RLock()
        self._runtimes: dict[str, TaskRuntime] = {}
        if self.path != ":memory:":
            # The default location (<state dir>/a2a/) does not exist on
            # a fresh install, and sqlite3 does not create directories.
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    status TEXT NOT NULL,
                    input_message TEXT,
                    output_message TEXT,
                    error TEXT,
                    checkpoint TEXT
                )
                """)
            columns = {row[1] for row in conn.execute("PRAGMA table_info(tasks)")}
            if "checkpoint" not in columns:
                conn.execute("ALTER TABLE tasks ADD COLUMN checkpoint TEXT")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_tasks_created_id "
                "ON tasks(created_at, id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_tasks_status_updated "
                "ON tasks(status, updated_at)"
            )

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            self.path, timeout=10.0, isolation_level=None, check_same_thread=False
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 10000")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        return conn

    @staticmethod
    def _json(value: Any) -> str | None:
        return json.dumps(value, ensure_ascii=False) if value is not None else None

    @staticmethod
    def _loads(value: str | None) -> dict[str, Any] | None:
        return json.loads(value) if value else None

    @classmethod
    def _record(cls, row: sqlite3.Row) -> TaskRecord:
        return TaskRecord(
            id=str(row["id"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
            status=str(row["status"]),
            input_message=cls._loads(row["input_message"]),
            output_message=cls._loads(row["output_message"]),
            error=cls._loads(row["error"]),
            checkpoint=(
                cls._loads(row["checkpoint"]) if "checkpoint" in row.keys() else None
            ),
        )

    def create(self, rec: TaskRecord) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO tasks
                (id, created_at, updated_at, status, input_message, output_message, error, checkpoint)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec.id,
                    rec.created_at,
                    rec.updated_at,
                    rec.status,
                    self._json(rec.input_message),
                    self._json(rec.output_message),
                    self._json(rec.error),
                    self._json(rec.checkpoint),
                ),
            )

    def get(self, task_id: str) -> Optional[TaskRecord]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM tasks WHERE id = ?", (task_id,)
            ).fetchone()
            return self._record(row) if row is not None else None

    def list(self, *, limit: int = 100, offset: int = 0) -> list[TaskRecord]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM tasks ORDER BY created_at, id LIMIT ? OFFSET ?",
                (max(0, int(limit)), max(0, int(offset))),
            ).fetchall()
            return [self._record(row) for row in rows]

    def list_page(
        self,
        *,
        limit: int = 100,
        offset: int = 0,
        context_id: str = "",
        internal_statuses: tuple[str, ...] | None = None,
        status_after: datetime | None = None,
        cursor: str = "",
    ) -> tuple[list[TaskRecord], int, str]:
        with self._lock, self._connect() as conn:
            # Only the fields the listing filters and orders by are
            # read for the whole collection (the contextId is pulled
            # out of the input message inside SQLite); the stored
            # payloads are loaded solely for the requested page. The
            # ordering and the cursor tie-breaker are built from
            # each task's own created_at and id, which never change
            # after creation, so no enumeration rank is involved.
            rows = conn.execute(
                "SELECT id, created_at, status, updated_at, "
                "json_extract(input_message, '$.contextId') AS context_id "
                "FROM tasks"
            ).fetchall()
            entries = [
                _ListEntry(
                    id=str(row["id"]),
                    status=str(row["status"]),
                    updated_at=str(row["updated_at"]),
                    context_id=row["context_id"],
                    created_at=str(row["created_at"]),
                )
                for row in rows
            ]
            ids, total, next_cursor = _select_page(
                entries,
                limit=limit,
                offset=offset,
                context_id=context_id,
                internal_statuses=internal_statuses,
                status_after=status_after,
                cursor=cursor,
            )
            if not ids:
                return [], total, next_cursor
            placeholders = ", ".join("?" for _ in ids)
            page_rows = conn.execute(
                f"SELECT * FROM tasks WHERE id IN ({placeholders})", ids
            ).fetchall()
            by_id = {str(row["id"]): self._record(row) for row in page_rows}
            return (
                [by_id[task_id] for task_id in ids if task_id in by_id],
                total,
                next_cursor,
            )

    def recent_context_tasks(
        self,
        context_id: str,
        *,
        internal_statuses: tuple[str, ...] | None = None,
        limit: int = 10,
    ) -> list[TaskRecord]:
        if not context_id or limit <= 0 or internal_statuses == ():
            return []
        clauses: list[str] = []
        values: list[Any] = []
        if internal_statuses is not None:
            placeholders = ", ".join("?" for _ in internal_statuses)
            clauses.append(f"status IN ({placeholders})")
            values.extend(internal_statuses)
        if context_id:
            clauses.append("json_extract(input_message, '$.contextId') = ?")
            values.append(context_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        values.append(int(limit))
        with self._lock, self._connect() as conn:
            # The creation index walks newest first and the query
            # stops once ``limit`` matching tasks are found, so a
            # long-lived context never makes this scan its history.
            rows = conn.execute(
                f"SELECT * FROM tasks {where} "
                "ORDER BY created_at DESC, id DESC LIMIT ?",
                values,
            ).fetchall()
            return _latest_by_creation([self._record(row) for row in rows], limit)

    def count(self) -> int:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS n FROM tasks").fetchone()
            return int(row["n"]) if row is not None else 0

    def update(self, task_id: str, **kwargs: Any) -> Optional[TaskRecord]:
        if "status" in kwargs:
            return None
        allowed = {
            "created_at",
            "updated_at",
            "input_message",
            "output_message",
            "error",
            "checkpoint",
        }
        if not set(kwargs).issubset(allowed):
            raise ValueError("unsupported task update field")
        if not kwargs:
            return self.get(task_id)
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM tasks WHERE id = ?", (task_id,)
            ).fetchone()
            if row is None:
                return None
            assignments: list[str] = []
            values: list[Any] = []
            for key, value in kwargs.items():
                assignments.append(f"{key} = ?")
                values.append(
                    self._json(value)
                    if key in {"input_message", "output_message", "error", "checkpoint"}
                    else value
                )
            assignments.append("updated_at = ?")
            values.append(_now_iso())
            values.append(task_id)
            conn.execute(
                f"UPDATE tasks SET {', '.join(assignments)} WHERE id = ?", values
            )
            # Read from the same transaction connection. Calling self.get()
            # here would open another connection before this context commits,
            # so it could observe the old row under SQLite's snapshot rules.
            updated = conn.execute(
                "SELECT * FROM tasks WHERE id = ?", (task_id,)
            ).fetchone()
            return self._record(updated) if updated is not None else None

    def register_runtime(self, task_id: str, runtime: TaskRuntime) -> bool:
        with self._lock:
            if self.get(task_id) is None:
                return False
            self._runtimes[task_id] = runtime
            return True

    def runtime(self, task_id: str) -> TaskRuntime | None:
        with self._lock:
            return self._runtimes.get(task_id)

    def transition(
        self,
        task_id: str,
        expected: str | tuple[str, ...],
        new_status: str,
        **kwargs: Any,
    ) -> Optional[TaskRecord]:
        expected_values = {expected} if isinstance(expected, str) else set(expected)
        allowed = {
            (TaskStatus.IN_PROGRESS.value, TaskStatus.SUCCEEDED.value),
            (TaskStatus.IN_PROGRESS.value, TaskStatus.FAILED.value),
            (TaskStatus.IN_PROGRESS.value, TaskStatus.CANCEL_REQUESTED.value),
            (TaskStatus.CANCEL_REQUESTED.value, TaskStatus.CANCELLED.value),
        }
        if not any(
            (expected_status, new_status) in allowed
            for expected_status in expected_values
        ):
            return None
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM tasks WHERE id = ?", (task_id,)
            ).fetchone()
            if row is None or row["status"] not in expected_values:
                return None
            if (row["status"], new_status) not in allowed:
                return None
            updates = {"status": new_status, **kwargs, "updated_at": _now_iso()}
            assignments: list[str] = []
            values: list[Any] = []
            for key, value in updates.items():
                if key not in {
                    "status",
                    "updated_at",
                    "output_message",
                    "error",
                    "checkpoint",
                }:
                    raise ValueError("unsupported task transition field")
                assignments.append(f"{key} = ?")
                values.append(
                    self._json(value)
                    if key in {"output_message", "error", "checkpoint"}
                    else value
                )
            values.extend([task_id, row["status"]])
            conn.execute(
                f"UPDATE tasks SET {', '.join(assignments)} WHERE id = ? AND status = ?",
                values,
            )
            return self._record(
                conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            )

    def recover_incomplete(self) -> list[TaskRecord]:
        recovered: list[TaskRecord] = []
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                "SELECT id, status FROM tasks WHERE status IN (?, ?)",
                (TaskStatus.IN_PROGRESS.value, TaskStatus.CANCEL_REQUESTED.value),
            ).fetchall()
            for row in rows:
                now = _now_iso()
                error = self._json({"code": "TASK_INTERRUPTED_BY_RESTART"})
                conn.execute(
                    "UPDATE tasks SET status = ?, error = ?, updated_at = ? WHERE id = ? AND status = ?",
                    (TaskStatus.FAILED.value, error, now, row["id"], row["status"]),
                )
                # Reuse the transaction connection. Calling self.get() here
                # opens a second SQLite connection while BEGIN IMMEDIATE is
                # active, which self-deadlocks even in a single process.
                record_row = conn.execute(
                    "SELECT * FROM tasks WHERE id = ?",
                    (str(row["id"]),),
                ).fetchone()
                if record_row is not None:
                    recovered.append(self._record(record_row))
        return recovered

    def save_checkpoint(
        self, task_id: str, checkpoint: dict[str, Any]
    ) -> Optional[TaskRecord]:
        return self.update(task_id, checkpoint=dict(checkpoint))

    def load_checkpoint(self, task_id: str) -> Optional[dict[str, Any]]:
        record = self.get(task_id)
        return (
            dict(record.checkpoint)
            if record and record.checkpoint is not None
            else None
        )
