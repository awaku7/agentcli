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
    # Interrupted, not running: the agent asked the requester a
    # question (A2A TASK_STATE_INPUT_REQUIRED) and waits for a message
    # that names this task. No turn is held open meanwhile, so the
    # state survives a restart unchanged.
    INPUT_REQUIRED = "INPUT_REQUIRED"


# Transitions a task may make. A turn runs only in IN_PROGRESS; an
# input-required task resumes (IN_PROGRESS) when the answer arrives or
# is cancelled directly, since no turn is running to stop.
_ALLOWED_TRANSITIONS = frozenset(
    {
        (TaskStatus.IN_PROGRESS.value, TaskStatus.SUCCEEDED.value),
        (TaskStatus.IN_PROGRESS.value, TaskStatus.FAILED.value),
        (TaskStatus.IN_PROGRESS.value, TaskStatus.CANCEL_REQUESTED.value),
        (TaskStatus.IN_PROGRESS.value, TaskStatus.INPUT_REQUIRED.value),
        (TaskStatus.CANCEL_REQUESTED.value, TaskStatus.CANCELLED.value),
        (TaskStatus.INPUT_REQUIRED.value, TaskStatus.IN_PROGRESS.value),
        (TaskStatus.INPUT_REQUIRED.value, TaskStatus.CANCELLED.value),
    }
)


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
    # Messages exchanged after input_message while the task asked for
    # input: the agent's questions and the requester's answers, in
    # order (stored message dicts). Empty for a single-turn task.
    history: list[dict[str, Any]] = field(default_factory=list)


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


@dataclass
class PruneResult:
    """What a retention sweep deleted (or, in a dry run, would delete).

    ``contexts`` counts whole conversations; ``tasks`` counts every
    deleted task, including tasks that carry no contextId. The two
    activity bounds span the deleted contexts' and context-less tasks'
    last activity (None when nothing qualified). Never message text.
    """

    contexts: int = 0
    tasks: int = 0
    oldest_activity: Optional[str] = None
    newest_activity: Optional[str] = None


def _iso_utc(instant: datetime) -> str:
    """``instant`` in the stores' own timestamp format (see _now_iso)."""
    return (
        instant.astimezone(timezone.utc)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z")
    )


def _prune_result(rows: list[tuple[str, str, str]]) -> PruneResult:
    """Summarize removed rows given as (context_id or "", updated_at, id)."""
    oldest = _oldest_instant()
    last_by_unit: dict[str, tuple[datetime, str]] = {}
    contexts: set[str] = set()
    for context_id, updated_at, task_id in rows:
        unit = f"c:{context_id}" if context_id else f"t:{task_id}"
        if context_id:
            contexts.add(context_id)
        instant = _parse_timestamp(updated_at) or oldest
        current = last_by_unit.get(unit)
        if current is None or instant > current[0]:
            last_by_unit[unit] = (instant, updated_at)
    result = PruneResult(contexts=len(contexts), tasks=len(rows))
    if last_by_unit:
        result.oldest_activity = min(last_by_unit.values(), key=lambda b: b[0])[1]
        result.newest_activity = max(last_by_unit.values(), key=lambda b: b[0])[1]
    return result


def _by_creation(records: list[TaskRecord]) -> list[TaskRecord]:
    """All ``records``, oldest first, in _latest_by_creation's order."""
    return _latest_by_creation(records, len(records)) if records else []


# --- Conversation (context) views -----------------------------------
#
# AG-UI session management lists the A2A contexts in the store and
# pages the completed turns of one context. Contexts are not stored
# anywhere on their own: they are derived from the contextId each
# task's input message carries. Timestamps are compared parsed, not
# as strings, so records stored before timestamps kept microseconds
# order correctly against newer ones (see _latest_by_creation).

_ACTIVE_STATUSES = frozenset(
    {TaskStatus.IN_PROGRESS.value, TaskStatus.CANCEL_REQUESTED.value}
)
_CONTEXT_TOKEN_KIND = "ctx"
_TURN_TOKEN_KIND = "turn"


@dataclass
class ContextSummary:
    """One context (conversation) in the store, as the session list shows it.

    ``created_at`` / ``updated_at`` span every task of the context,
    whatever its status; ``turns`` counts only SUCCEEDED tasks;
    ``active`` is true while a task is running or being cancelled.
    ``first_input_message`` is the earliest task's input (the
    preview) and ``title`` the session title set through the AG-UI
    title route (None when unset); both are filled in only for the
    summaries of a returned page.
    """

    context_id: str
    created_at: str
    updated_at: str
    turns: int
    active: bool
    first_task_id: str
    first_input_message: Optional[dict[str, Any]] = None
    title: Optional[str] = None


def _oldest_instant() -> datetime:
    return datetime.min.replace(tzinfo=timezone.utc)


def _encode_position_token(kind: str, instant: datetime, key: str) -> str:
    """An opaque page token for a (kind, timestamp, key) position.

    The kind tag keeps context and turn tokens from being accepted
    where the other (or a task listing token) is expected.
    """
    payload = json.dumps(
        [kind, instant.isoformat(), key], separators=(",", ":")
    ).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def _decode_position_token(token: str, kind: str) -> tuple[datetime, str]:
    """Decode a token from _encode_position_token; ValueError if invalid."""
    try:
        padded = token + "=" * (-len(token) % 4)
        raw = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
        if not isinstance(raw, list) or len(raw) != 3 or raw[0] != kind:
            raise ValueError("page token kind is not valid")
        _, raw_instant, key = raw
        if not isinstance(raw_instant, str) or not isinstance(key, str) or not key:
            raise ValueError("page token is not valid")
        instant = _parse_timestamp(raw_instant)
        if instant is None:
            raise ValueError("page token timestamp is not valid")
    except (ValueError, TypeError, binascii.Error, UnicodeDecodeError) as exc:
        raise ValueError("pageToken is not valid") from exc
    return instant, key


def _summarize_contexts(entries: list[_ListEntry]) -> list[ContextSummary]:
    """Group listing entries by contextId, newest activity first.

    Entries without a string contextId belong to no conversation and
    are skipped. Order: last activity (latest ``updated_at``), then
    contextId, both descending.
    """
    oldest = _oldest_instant()
    groups: dict[str, dict[str, Any]] = {}
    for entry in entries:
        context_id = entry.context_id
        if not isinstance(context_id, str) or not context_id:
            continue
        created = _parse_timestamp(entry.created_at) or oldest
        updated = _parse_timestamp(entry.updated_at) or oldest
        group = groups.get(context_id)
        if group is None:
            groups[context_id] = {
                "first": (created, entry.id),
                "created_at": entry.created_at,
                "last": updated,
                "updated_at": entry.updated_at,
                "turns": int(entry.status == TaskStatus.SUCCEEDED.value),
                "active": entry.status in _ACTIVE_STATUSES,
            }
            continue
        if (created, entry.id) < group["first"]:
            group["first"] = (created, entry.id)
            group["created_at"] = entry.created_at
        if updated > group["last"]:
            group["last"] = updated
            group["updated_at"] = entry.updated_at
        group["turns"] += int(entry.status == TaskStatus.SUCCEEDED.value)
        group["active"] = group["active"] or entry.status in _ACTIVE_STATUSES
    ordered = sorted(
        groups.items(), key=lambda item: (item[1]["last"], item[0]), reverse=True
    )
    return [
        ContextSummary(
            context_id=context_id,
            created_at=group["created_at"],
            updated_at=group["updated_at"],
            turns=group["turns"],
            active=group["active"],
            first_task_id=group["first"][1],
        )
        for context_id, group in ordered
    ]


def _select_context_page(
    summaries: list[ContextSummary], *, page_size: int, page_token: str
) -> tuple[list[ContextSummary], str]:
    """One page of ``summaries`` (already newest first) and the next token.

    The token names the last returned context's (last activity,
    contextId). A context that gains activity while a client pages
    moves ahead of the token: it is not returned again on later
    pages, and if it had not been returned yet it is missed until
    a fresh listing — the same trade-off as the task listing.
    """
    oldest = _oldest_instant()

    def position(summary: ContextSummary) -> tuple[datetime, str]:
        return (_parse_timestamp(summary.updated_at) or oldest, summary.context_id)

    if page_token:
        after = _decode_position_token(page_token, _CONTEXT_TOKEN_KIND)
        summaries = [s for s in summaries if position(s) < after]
    size = max(1, int(page_size))
    page = summaries[:size]
    next_token = ""
    if page and len(summaries) > size:
        instant, key = position(page[-1])
        next_token = _encode_position_token(_CONTEXT_TOKEN_KIND, instant, key)
    return page, next_token


def _select_turn_page(
    entries: list[_ListEntry], *, page_size: int, page_token: str
) -> tuple[list[str], str]:
    """The ids of one page of SUCCEEDED turns, oldest first, and the next token.

    Turns are ordered by creation timestamp, then task id — the same
    order conversation continuation replays them in.
    """
    oldest = _oldest_instant()

    def position(entry: _ListEntry) -> tuple[datetime, str]:
        return (_parse_timestamp(entry.created_at) or oldest, entry.id)

    turns = sorted(
        (e for e in entries if e.status == TaskStatus.SUCCEEDED.value), key=position
    )
    if page_token:
        after = _decode_position_token(page_token, _TURN_TOKEN_KIND)
        turns = [e for e in turns if position(e) > after]
    size = max(1, int(page_size))
    page = turns[:size]
    next_token = ""
    if page and len(turns) > size:
        instant, key = position(page[-1])
        next_token = _encode_position_token(_TURN_TOKEN_KIND, instant, key)
    return [e.id for e in page], next_token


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

    def list_contexts(
        self, *, page_size: int = 50, page_token: str = ""
    ) -> tuple[list[ContextSummary], str]:
        """One page of contexts, newest activity first, and the next token.

        Reads every task's light fields (like ``list_page``) and loads
        only the page's preview messages. Raises ValueError for a
        page token that is not a context token.
        """
        ...

    def context_turns_page(
        self, context_id: str, *, page_size: int = 50, page_token: str = ""
    ) -> Optional[tuple[list[TaskRecord], str]]:
        """One page of a context's SUCCEEDED turns, oldest first.

        Returns None when the store holds no task at all for the
        context (an unknown thread), and an empty page for a context
        whose tasks never succeeded. Raises ValueError for a page
        token that is not a turn token.
        """
        ...

    def context_succeeded_snapshot(self, context_id: str) -> Optional[list[TaskRecord]]:
        """Every SUCCEEDED task of a context, oldest first, from ONE read.

        A single statement (SQLite) or one lock hold (memory), so turns
        that complete while the caller works cannot change which
        records it got: concurrent runs on one thread can finish out
        of creation order, and re-reading would select a different
        prefix. Order is creation timestamp, then task id. None when
        the store holds no task at all for the context.
        """
        ...

    def create_many(self, records: list[TaskRecord]) -> None:
        """Create all records or none of them.

        Raises ValueError, writing nothing, when a record's id already
        exists or repeats within ``records``.
        """
        ...

    def prune_contexts(self, cutoff: datetime, *, dry_run: bool = False) -> PruneResult:
        """Delete whole contexts whose last activity is before ``cutoff``.

        A context qualifies only when its newest ``updated_at`` is
        older than ``cutoff`` and none of its tasks is IN_PROGRESS or
        CANCEL_REQUESTED; then every one of its tasks goes, so a
        conversation is either complete or gone. A task without a
        contextId is judged on its own. The check and the deletion are
        one atomic step, so a turn that starts or finishes meanwhile
        keeps its context. ``dry_run`` reports without deleting.
        """
        ...

    def set_context_title(self, context_id: str, title: str) -> bool:
        """Set (or, with an empty ``title``, clear) a context's title.

        Returns False, storing nothing, when the store holds no task
        for the context.  The title goes away with the context
        (``delete_context`` / ``prune_contexts``).
        """
        ...

    def delete_context(self, context_id: str) -> str:
        """Delete every task of one context, atomically.

        Returns "deleted", "missing" (no task for it) or "active" (a
        task is running or being cancelled; nothing is deleted).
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
        self._titles: dict[str, str] = {}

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

    def _light_entries(self, context_id: str = "") -> list[_ListEntry]:
        # Caller holds the lock.
        return [
            _ListEntry(
                id=rec.id,
                status=rec.status,
                updated_at=rec.updated_at,
                context_id=_entry_context_id(rec.input_message),
                created_at=rec.created_at,
            )
            for task_id in self._order
            if (rec := self._tasks.get(task_id)) is not None
            and (not context_id or _entry_context_id(rec.input_message) == context_id)
        ]

    def list_contexts(
        self, *, page_size: int = 50, page_token: str = ""
    ) -> tuple[list[ContextSummary], str]:
        with self._lock:
            summaries = _summarize_contexts(self._light_entries())
            page, next_token = _select_context_page(
                summaries, page_size=page_size, page_token=page_token
            )
            for summary in page:
                first = self._tasks.get(summary.first_task_id)
                summary.first_input_message = first.input_message if first else None
                summary.title = self._titles.get(summary.context_id)
            return page, next_token

    def context_turns_page(
        self, context_id: str, *, page_size: int = 50, page_token: str = ""
    ) -> Optional[tuple[list[TaskRecord], str]]:
        if page_token:
            _decode_position_token(page_token, _TURN_TOKEN_KIND)
        if not context_id:
            return None
        with self._lock:
            entries = self._light_entries(context_id)
            if not entries:
                return None
            ids, next_token = _select_turn_page(
                entries, page_size=page_size, page_token=page_token
            )
            return [self._tasks[i] for i in ids if i in self._tasks], next_token

    def context_succeeded_snapshot(self, context_id: str) -> Optional[list[TaskRecord]]:
        if not context_id:
            return None
        with self._lock:
            records = [
                rec
                for task_id in self._order
                if (rec := self._tasks.get(task_id)) is not None
                and _entry_context_id(rec.input_message) == context_id
            ]
            if not records:
                return None
            return _by_creation(
                [rec for rec in records if rec.status == TaskStatus.SUCCEEDED.value]
            )

    def create_many(self, records: list[TaskRecord]) -> None:
        ids = [rec.id for rec in records]
        with self._lock:
            if len(set(ids)) != len(ids) or any(i in self._tasks for i in ids):
                raise ValueError("task id already exists")
            for rec in records:
                self._tasks[rec.id] = rec
                self._order.append(rec.id)

    def _remove(self, ids: set[str]) -> None:
        # Caller holds the lock.
        for task_id in ids:
            self._tasks.pop(task_id, None)
            self._runtimes.pop(task_id, None)
        self._order = [task_id for task_id in self._order if task_id not in ids]
        if self._titles:
            remaining = {
                _entry_context_id(rec.input_message) for rec in self._tasks.values()
            }
            for context_id in [c for c in self._titles if c not in remaining]:
                self._titles.pop(context_id, None)

    def set_context_title(self, context_id: str, title: str) -> bool:
        if not context_id:
            return False
        with self._lock:
            if not any(
                _entry_context_id(rec.input_message) == context_id
                for rec in self._tasks.values()
            ):
                return False
            if title:
                self._titles[context_id] = title
            else:
                self._titles.pop(context_id, None)
            return True

    def prune_contexts(self, cutoff: datetime, *, dry_run: bool = False) -> PruneResult:
        oldest = _oldest_instant()
        with self._lock:
            # Units of deletion: each context whole, and each task
            # without a contextId on its own (no conversation to keep).
            units: dict[str, list[TaskRecord]] = {}
            for task_id in self._order:
                rec = self._tasks.get(task_id)
                if rec is None:
                    continue
                context_id = _entry_context_id(rec.input_message)
                if isinstance(context_id, str) and context_id:
                    units.setdefault(f"c:{context_id}", []).append(rec)
                else:
                    units[f"t:{rec.id}"] = [rec]
            removed: list[tuple[str, str, str]] = []
            for unit, records in units.items():
                if any(rec.status in _ACTIVE_STATUSES for rec in records):
                    continue
                last = max(_parse_timestamp(r.updated_at) or oldest for r in records)
                if last >= cutoff:
                    continue
                context_id = unit[2:] if unit.startswith("c:") else ""
                removed.extend((context_id, r.updated_at, r.id) for r in records)
            if removed and not dry_run:
                self._remove({task_id for _c, _u, task_id in removed})
            return _prune_result(removed)

    def delete_context(self, context_id: str) -> str:
        if not context_id:
            return "missing"
        with self._lock:
            records = [
                rec
                for rec in self._tasks.values()
                if _entry_context_id(rec.input_message) == context_id
            ]
            if not records:
                return "missing"
            if any(rec.status in _ACTIVE_STATUSES for rec in records):
                return "active"
            self._remove({rec.id for rec in records})
            return "deleted"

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
        allowed = _ALLOWED_TRANSITIONS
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


# The contextId lives inside the input message JSON. Queries must use
# exactly this expression for SQLite to use idx_tasks_context_created.
_SQL_CONTEXT_ID = "json_extract(input_message, '$.contextId')"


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
                    checkpoint TEXT,
                    history TEXT
                )
                """)
            columns = {row[1] for row in conn.execute("PRAGMA table_info(tasks)")}
            if "checkpoint" not in columns:
                conn.execute("ALTER TABLE tasks ADD COLUMN checkpoint TEXT")
            if "history" not in columns:
                conn.execute("ALTER TABLE tasks ADD COLUMN history TEXT")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_tasks_created_id "
                "ON tasks(created_at, id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_tasks_status_updated "
                "ON tasks(status, updated_at)"
            )
            # Per-context lookups (conversation continuation, session
            # history) read only one context's rows through this index
            # instead of scanning the table. IF NOT EXISTS adds it to
            # existing databases on their next start.
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_tasks_context_created "
                f"ON tasks({_SQL_CONTEXT_ID}, created_at, id)"
            )
            # Session titles (AG-UI): one row per titled context; the
            # row goes with the context's last task.
            conn.execute("""
                CREATE TABLE IF NOT EXISTS context_titles (
                    context_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL
                )
                """)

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
            history=cls._history(row["history"] if "history" in row.keys() else None),
        )

    @staticmethod
    def _history(value: str | None) -> list[dict[str, Any]]:
        loaded = json.loads(value) if value else []
        return (
            [m for m in loaded if isinstance(m, dict)]
            if isinstance(loaded, list)
            else []
        )

    def create(self, rec: TaskRecord) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO tasks
                (id, created_at, updated_at, status, input_message, output_message, error, checkpoint, history)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    self._json(rec.history or None),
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

    def _records_by_id(
        self, conn: sqlite3.Connection, ids: list[str]
    ) -> dict[str, TaskRecord]:
        if not ids:
            return {}
        placeholders = ", ".join("?" for _ in ids)
        rows = conn.execute(
            f"SELECT * FROM tasks WHERE id IN ({placeholders})", ids
        ).fetchall()
        return {str(row["id"]): self._record(row) for row in rows}

    def list_contexts(
        self, *, page_size: int = 50, page_token: str = ""
    ) -> tuple[list[ContextSummary], str]:
        with self._lock, self._connect() as conn:
            # Light fields of every task (the contextId pulled out of
            # the input message inside SQLite), grouped in Python so
            # timestamps compare parsed; only the page's first input
            # messages are loaded for the previews.
            rows = conn.execute(
                "SELECT id, created_at, status, updated_at, "
                f"{_SQL_CONTEXT_ID} AS context_id FROM tasks"
            ).fetchall()
            summaries = _summarize_contexts(
                [
                    _ListEntry(
                        id=str(row["id"]),
                        status=str(row["status"]),
                        updated_at=str(row["updated_at"]),
                        context_id=row["context_id"],
                        created_at=str(row["created_at"]),
                    )
                    for row in rows
                ]
            )
            page, next_token = _select_context_page(
                summaries, page_size=page_size, page_token=page_token
            )
            firsts = self._records_by_id(conn, [s.first_task_id for s in page])
            titles = self._titles_by_context(conn, [s.context_id for s in page])
            for summary in page:
                first = firsts.get(summary.first_task_id)
                summary.first_input_message = first.input_message if first else None
                summary.title = titles.get(summary.context_id)
            return page, next_token

    @staticmethod
    def _titles_by_context(
        conn: sqlite3.Connection, context_ids: list[str]
    ) -> dict[str, str]:
        if not context_ids:
            return {}
        marks = ",".join("?" for _ in context_ids)
        rows = conn.execute(
            "SELECT context_id, title FROM context_titles "
            f"WHERE context_id IN ({marks})",
            context_ids,
        ).fetchall()
        return {str(row["context_id"]): str(row["title"]) for row in rows}

    def set_context_title(self, context_id: str, title: str) -> bool:
        if not context_id:
            return False
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                exists = conn.execute(
                    f"SELECT 1 FROM tasks WHERE {_SQL_CONTEXT_ID} = ? LIMIT 1",
                    (context_id,),
                ).fetchone()
                if exists is not None:
                    if title:
                        conn.execute(
                            "INSERT INTO context_titles(context_id, title) "
                            "VALUES (?, ?) ON CONFLICT(context_id) "
                            "DO UPDATE SET title = excluded.title",
                            (context_id, title),
                        )
                    else:
                        conn.execute(
                            "DELETE FROM context_titles WHERE context_id = ?",
                            (context_id,),
                        )
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT" if exists is not None else "ROLLBACK")
            return exists is not None

    def context_turns_page(
        self, context_id: str, *, page_size: int = 50, page_token: str = ""
    ) -> Optional[tuple[list[TaskRecord], str]]:
        if page_token:
            _decode_position_token(page_token, _TURN_TOKEN_KIND)
        if not context_id:
            return None
        with self._lock, self._connect() as conn:
            # Served by idx_tasks_context_created: only this context's
            # rows are read, then just the page's records are loaded.
            rows = conn.execute(
                "SELECT id, created_at, status, updated_at FROM tasks "
                f"WHERE {_SQL_CONTEXT_ID} = ?",
                (context_id,),
            ).fetchall()
            if not rows:
                return None
            ids, next_token = _select_turn_page(
                [
                    _ListEntry(
                        id=str(row["id"]),
                        status=str(row["status"]),
                        updated_at=str(row["updated_at"]),
                        context_id=context_id,
                        created_at=str(row["created_at"]),
                    )
                    for row in rows
                ],
                page_size=page_size,
                page_token=page_token,
            )
            by_id = self._records_by_id(conn, ids)
            return [by_id[i] for i in ids if i in by_id], next_token

    def context_succeeded_snapshot(self, context_id: str) -> Optional[list[TaskRecord]]:
        if not context_id:
            return None
        with self._lock, self._connect() as conn:
            # One SELECT is one consistent read in SQLite: a turn that
            # completes meanwhile is either wholly in it or not at all.
            rows = conn.execute(
                f"SELECT * FROM tasks WHERE {_SQL_CONTEXT_ID} = ?", (context_id,)
            ).fetchall()
        if not rows:
            return None
        return _by_creation(
            [
                self._record(row)
                for row in rows
                if str(row["status"]) == TaskStatus.SUCCEEDED.value
            ]
        )

    def create_many(self, records: list[TaskRecord]) -> None:
        if not records:
            return
        ids = [rec.id for rec in records]
        if len(set(ids)) != len(ids):
            raise ValueError("task id already exists")
        with self._lock, self._connect() as conn:
            # Plain INSERT (not OR REPLACE) inside one transaction: an
            # existing id aborts the whole batch and nothing is written.
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.executemany(
                    """
                    INSERT INTO tasks
                    (id, created_at, updated_at, status, input_message,
                     output_message, error, checkpoint, history)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            rec.id,
                            rec.created_at,
                            rec.updated_at,
                            rec.status,
                            self._json(rec.input_message),
                            self._json(rec.output_message),
                            self._json(rec.error),
                            self._json(rec.checkpoint),
                            self._json(rec.history or None),
                        )
                        for rec in records
                    ],
                )
            except sqlite3.IntegrityError as exc:
                conn.execute("ROLLBACK")
                raise ValueError("task id already exists") from exc
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")

    # Rows a retention sweep removes: every task of a context whose
    # newest updated_at is before :cutoff and that has no running or
    # cancelling task, plus context-less tasks judged on their own.
    # Timestamps compare as strings here; _now_iso writes a fixed
    # format, so only second-precision legacy rows within the cutoff's
    # own second could be misjudged, which is irrelevant at day scale.
    _PRUNE_CONDITION = (
        f"(({_SQL_CONTEXT_ID}) IN ("
        f"SELECT {_SQL_CONTEXT_ID} FROM tasks "
        f"WHERE typeof({_SQL_CONTEXT_ID}) = 'text' AND {_SQL_CONTEXT_ID} != '' "
        f"GROUP BY {_SQL_CONTEXT_ID} "
        "HAVING MAX(updated_at) < :cutoff "
        "AND SUM(status IN (:running, :cancelling)) = 0)) "
        f"OR ((typeof({_SQL_CONTEXT_ID}) != 'text' OR {_SQL_CONTEXT_ID} = '') "
        "AND updated_at < :cutoff AND status NOT IN (:running, :cancelling))"
    )

    def prune_contexts(self, cutoff: datetime, *, dry_run: bool = False) -> PruneResult:
        params = {
            "cutoff": _iso_utc(cutoff),
            "running": TaskStatus.IN_PROGRESS.value,
            "cancelling": TaskStatus.CANCEL_REQUESTED.value,
        }
        with self._lock, self._connect() as conn:
            # IMMEDIATE takes the write lock first, so the rows counted
            # below are exactly the rows deleted, even when another
            # process writes to the same file meanwhile.
            conn.execute("BEGIN IMMEDIATE")
            try:
                rows = conn.execute(
                    "SELECT id, updated_at, "
                    f"CASE WHEN typeof({_SQL_CONTEXT_ID}) = 'text' "
                    f"THEN {_SQL_CONTEXT_ID} END AS context_id "
                    f"FROM tasks WHERE {self._PRUNE_CONDITION}",
                    params,
                ).fetchall()
                if rows and not dry_run:
                    conn.execute(
                        f"DELETE FROM tasks WHERE {self._PRUNE_CONDITION}", params
                    )
                    self._drop_orphan_titles(
                        conn, {str(row["context_id"] or "") for row in rows}
                    )
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("ROLLBACK" if dry_run or not rows else "COMMIT")
            if not dry_run:
                for row in rows:
                    self._runtimes.pop(str(row["id"]), None)
        return _prune_result(
            [
                (str(row["context_id"] or ""), str(row["updated_at"]), str(row["id"]))
                for row in rows
            ]
        )

    def delete_context(self, context_id: str) -> str:
        if not context_id:
            return "missing"
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                rows = conn.execute(
                    f"SELECT id, status FROM tasks WHERE {_SQL_CONTEXT_ID} = ?",
                    (context_id,),
                ).fetchall()
                if not rows:
                    outcome = "missing"
                elif any(str(row["status"]) in _ACTIVE_STATUSES for row in rows):
                    outcome = "active"
                else:
                    conn.execute(
                        f"DELETE FROM tasks WHERE {_SQL_CONTEXT_ID} = ?", (context_id,)
                    )
                    conn.execute(
                        "DELETE FROM context_titles WHERE context_id = ?",
                        (context_id,),
                    )
                    outcome = "deleted"
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT" if outcome == "deleted" else "ROLLBACK")
            if outcome == "deleted":
                for row in rows:
                    self._runtimes.pop(str(row["id"]), None)
            return outcome

    @staticmethod
    def _drop_orphan_titles(conn: sqlite3.Connection, context_ids: set[str]) -> None:
        """Delete the titles of contexts that no longer have a task."""
        for context_id in context_ids:
            if not context_id:
                continue
            conn.execute(
                "DELETE FROM context_titles WHERE context_id = ? AND NOT EXISTS "
                f"(SELECT 1 FROM tasks WHERE {_SQL_CONTEXT_ID} = ?)",
                (context_id, context_id),
            )

    def vacuum(self) -> None:
        """Rewrite the file to return the space of deleted rows.

        Not part of the TaskStore protocol (memory has nothing to
        reclaim). Blocks writers while it runs; only on request.
        """
        with self._lock, self._connect() as conn:
            conn.execute("VACUUM")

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
            "history",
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
                    if key
                    in {
                        "input_message",
                        "output_message",
                        "error",
                        "checkpoint",
                        "history",
                    }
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
        allowed = _ALLOWED_TRANSITIONS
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
                    "history",
                }:
                    raise ValueError("unsupported task transition field")
                assignments.append(f"{key} = ?")
                values.append(
                    self._json(value)
                    if key in {"output_message", "error", "checkpoint", "history"}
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
