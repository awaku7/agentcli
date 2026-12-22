from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, fields
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import sqlite3
import time
from typing import Any, Optional
from uuid import uuid4

from ..utils.paths import get_schedules_json_path
from .models import format_iso_datetime, parse_iso_datetime, utc_now

VALID_RUN_STATUSES = {"queued", "running", "success", "failed", "timeout", "cancelled"}
TERMINAL_RUN_STATUSES = VALID_RUN_STATUSES - {"queued", "running"}
_TERMINAL_SQL = "('" + "','".join(sorted(TERMINAL_RUN_STATUSES)) + "')"

_DB_NAME = "scheduler_runs.sqlite3"
_LEGACY_NAME = "scheduler_runs.json"
_SQLITE_MAGIC = b"SQLite format 3\x00"
# A copied record only ever moves forward.
_PROGRESS = {"queued": 0, "running": 1}
_COLUMNS = (
    "run_id",
    "schedule_id",
    "status",
    "attempt",
    "idempotency_key",
    "created_at",
    "started_at",
    "finished_at",
    "error",
    "result",
    "metadata",
)


@dataclass
class SchedulerRun:
    run_id: str
    schedule_id: str
    status: str = "queued"
    attempt: int = 0
    idempotency_key: str = ""
    created_at: str = ""
    started_at: str = ""
    finished_at: str = ""
    error: str = ""
    result: Any = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def normalized(self) -> "SchedulerRun":
        self.run_id = str(self.run_id or "").strip() or str(uuid4())
        self.schedule_id = str(self.schedule_id or "").strip()
        self.status = str(self.status or "queued").strip().lower()
        if self.status not in VALID_RUN_STATUSES:
            raise ValueError(f"invalid scheduler run status: {self.status}")
        self.attempt = max(0, int(self.attempt or 0))
        self.idempotency_key = str(self.idempotency_key or "").strip()
        if not self.created_at:
            self.created_at = format_iso_datetime(utc_now())
        if not isinstance(self.metadata, dict):
            self.metadata = {}
        return self

    def as_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "schedule_id": self.schedule_id,
            "status": self.status,
            "attempt": self.attempt,
            "idempotency_key": self.idempotency_key,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "error": self.error,
            "result": self.result,
            "metadata": self.metadata,
        }


class SchedulerRunStore:
    """Durable execution records for scheduled jobs.

    This store deliberately does not execute jobs.  It provides the persistent
    run lifecycle that a future queue/worker integration can use.

    Records live in SQLite, so starting or finishing a run touches only that
    run. The database is shared by every UAG process using the same state
    directory; each change is one write transaction.

    Earlier versions kept all records in ``scheduler_runs.json``. That file is
    read, never changed: an older UAG may still be running on it. Its records
    are copied here when the file is new or has changed, which every call
    checks first. A JSON history given as ``path`` itself is renamed to
    ``<name>.legacy`` and copied the same way.
    """

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path or get_schedules_json_path().with_name(_DB_NAME))
        self._legacy_paths = [self.path.with_name(f"{self.path.name}.legacy")]
        if self.path.name != _LEGACY_NAME:
            self._legacy_paths.append(self.path.with_name(_LEGACY_NAME))
        # What this store last saw of each JSON history: (stamp, copied).
        self._seen: dict[str, tuple[str, bool]] = {}
        self._ready = False

    # -- database -------------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        # Records hold prompts and results: keep them private to the user.
        # SQLite gives its side files the same mode as the database.
        self.path.parent.mkdir(parents=True, exist_ok=True)
        os.close(os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600))
        db = sqlite3.connect(str(self.path), timeout=30.0, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            mode = str(db.execute("PRAGMA journal_mode=WAL").fetchone()[0]).lower()
            if mode == "wal":
                db.execute("PRAGMA synchronous=NORMAL")
        except sqlite3.OperationalError:
            # Unsupported filesystems keep SQLite's default journal.
            pass
        except sqlite3.DatabaseError:
            db.close()
            raise
        return db

    def _create_tables(self) -> None:
        db = self._connect()
        try:
            db.execute(
                "CREATE TABLE IF NOT EXISTS scheduler_runs ("
                "seq INTEGER PRIMARY KEY AUTOINCREMENT, "
                "run_id TEXT NOT NULL UNIQUE, schedule_id TEXT NOT NULL, "
                "status TEXT NOT NULL, attempt INTEGER NOT NULL, "
                "idempotency_key TEXT NOT NULL, created_at TEXT NOT NULL, "
                "started_at TEXT NOT NULL, finished_at TEXT NOT NULL, "
                "error TEXT NOT NULL, result TEXT NOT NULL, metadata TEXT NOT NULL, "
                "ended_epoch REAL)"
            )
            db.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_scheduler_runs_key "
                "ON scheduler_runs(idempotency_key) WHERE idempotency_key != ''"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS scheduler_run_imports ("
                "source TEXT PRIMARY KEY, stamp TEXT NOT NULL)"
            )
        finally:
            db.close()

    def _set_aside_foreign_file(self) -> None:
        """Move a file that is not a database out of the way, keeping it."""
        try:
            data = self.path.read_bytes()
        except FileNotFoundError:
            return
        if not data or data.startswith(_SQLITE_MAGIC):
            return
        try:
            is_history = isinstance(json.loads(data), (dict, list))
        except ValueError:
            is_history = False
        if not is_history:
            self._quarantine()
            return
        legacy = self._legacy_paths[0]
        if legacy.exists():
            os.replace(legacy, f"{legacy}.{int(time.time())}")
        os.replace(self.path, legacy)

    def _quarantine(self) -> None:
        # Preserve the evidence instead of silently overwriting a corrupt
        # history.
        suffix = f".corrupt.{int(time.time())}"
        for side in ("", "-wal", "-shm"):
            source = Path(f"{self.path}{side}")
            if source.exists():
                os.replace(source, f"{self.path}{suffix}{side}")

    def _prepare(self) -> None:
        if not self._ready:
            try:
                self._create_tables()
            except sqlite3.OperationalError:
                # Locked or unwritable, not damaged.
                raise
            except sqlite3.DatabaseError:
                self._set_aside_foreign_file()
                try:
                    self._create_tables()
                except sqlite3.OperationalError:
                    raise
                except sqlite3.DatabaseError:
                    self._quarantine()
                    self._create_tables()
            self._ready = True
        for source in self._legacy_paths:
            self._import_legacy(source)

    @contextmanager
    def _reading(self) -> Iterator[sqlite3.Connection]:
        self._prepare()
        db = self._connect()
        try:
            yield db
        finally:
            db.close()

    @staticmethod
    @contextmanager
    def _transaction(db: sqlite3.Connection) -> Iterator[None]:
        db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            db.execute("ROLLBACK")
            raise
        db.execute("COMMIT")

    @contextmanager
    def _writing(self) -> Iterator[sqlite3.Connection]:
        """One write transaction, exclusive across threads and processes."""
        with self._reading() as db, self._transaction(db):
            yield db

    # -- rows -----------------------------------------------------------

    @staticmethod
    def _ended_epoch(run: SchedulerRun) -> float | None:
        """When a run ended, for pruning. None is kept: never guess a date."""
        try:
            return parse_iso_datetime(run.finished_at or run.created_at).timestamp()
        except Exception:
            return None

    @classmethod
    def _values(cls, run: SchedulerRun) -> tuple[Any, ...]:
        data = run.normalized().as_dict()
        data["result"] = json.dumps(data["result"], ensure_ascii=False)
        data["metadata"] = json.dumps(data["metadata"], ensure_ascii=False)
        for key in ("started_at", "finished_at", "error"):
            data[key] = str(data[key] or "")
        return (*(data[column] for column in _COLUMNS), cls._ended_epoch(run))

    @staticmethod
    def _run(row: sqlite3.Row) -> SchedulerRun:
        data = {column: row[column] for column in _COLUMNS}
        data["result"] = json.loads(data["result"])
        data["metadata"] = json.loads(data["metadata"])
        return SchedulerRun(**data).normalized()

    @classmethod
    def _find(cls, db: sqlite3.Connection, run_id: str) -> SchedulerRun | None:
        row = db.execute(
            "SELECT * FROM scheduler_runs WHERE run_id=?", (str(run_id),)
        ).fetchone()
        return None if row is None else cls._run(row)

    @classmethod
    def _insert(
        cls, db: sqlite3.Connection, run: SchedulerRun, *, ignore: bool = False
    ) -> bool:
        cursor = db.execute(
            f"INSERT {'OR IGNORE ' if ignore else ''}INTO scheduler_runs "
            f"({','.join(_COLUMNS)},ended_epoch) "
            f"VALUES ({','.join('?' * (len(_COLUMNS) + 1))})",
            cls._values(run),
        )
        return cursor.rowcount == 1

    @classmethod
    def _save(cls, db: sqlite3.Connection, run: SchedulerRun) -> None:
        assignments = ",".join(f"{column}=?" for column in _COLUMNS)
        db.execute(
            f"UPDATE scheduler_runs SET {assignments},ended_epoch=? WHERE run_id=?",
            (*cls._values(run), run.run_id),
        )

    # -- records of earlier versions --------------------------------------

    @staticmethod
    def _legacy_stamp(source: Path) -> str:
        try:
            stat = source.stat()
        except OSError:
            return ""
        return f"{stat.st_mtime_ns}:{stat.st_size}"

    def _import_legacy(self, source: Path) -> None:
        """Copy records from a JSON history if it is new or has changed."""
        stamp = self._legacy_stamp(source)
        if not stamp or self._seen.get(source.name, ("", False))[0] == stamp:
            return
        db = self._connect()
        try:
            known = db.execute(
                "SELECT stamp FROM scheduler_run_imports WHERE source=?",
                (source.name,),
            ).fetchone()
            if known is None or known["stamp"] != stamp:
                try:
                    raw = json.loads(source.read_text(encoding="utf-8"))
                except OSError:
                    return
                except ValueError:
                    # Damaged: leave the file to the version that owns it.
                    self._seen[source.name] = (stamp, False)
                    return
                items = raw.get("runs", []) if isinstance(raw, dict) else raw
                with self._transaction(db):
                    for item in items if isinstance(items, list) else []:
                        self._import_record(db, item)
                    db.execute(
                        "INSERT OR REPLACE INTO scheduler_run_imports VALUES (?,?)",
                        (source.name, stamp),
                    )
        finally:
            db.close()
        self._seen[source.name] = (stamp, True)

    @classmethod
    def _import_record(cls, db: sqlite3.Connection, item: Any) -> None:
        try:
            run = SchedulerRun(**item).normalized()
            if cls._insert(db, run, ignore=True):
                return
            # The older version may have continued a run copied earlier.
            current = cls._find(db, run.run_id)
            if current and _PROGRESS.get(run.status, 2) > _PROGRESS.get(
                current.status, 2
            ):
                cls._save(db, run)
        except (TypeError, ValueError):
            return

    # -- lifecycle --------------------------------------------------------

    def create(
        self,
        schedule_id: str,
        *,
        idempotency_key: str = "",
        metadata: Optional[dict[str, Any]] = None,
        run_id: str = "",
    ) -> SchedulerRun:
        run = SchedulerRun(
            run_id=run_id,
            schedule_id=schedule_id,
            idempotency_key=idempotency_key,
            metadata=dict(metadata or {}),
        ).normalized()
        with self._writing() as db:
            if run.idempotency_key:
                row = db.execute(
                    "SELECT * FROM scheduler_runs WHERE idempotency_key=?",
                    (run.idempotency_key,),
                ).fetchone()
                if row is not None:
                    return self._run(row)
            self._insert(db, run)
        return run

    def prune_terminal_runs(
        self, retention_days: int, now: datetime | None = None
    ) -> int:
        """Drop terminal run records older than the retention window.

        Terminal runs are history only: the worker never re-executes
        them, and the reclaim flow for a dead instance's work moves
        schedules and pending outbox events, never run records.
        Queued and running runs are kept however old they are: a queued
        run stays reachable through its pending event, and what happens
        to a half-finished run belongs to the reclaim design. A
        retention of 0 (or less) disables pruning.

        The JSON history of earlier versions is removed once nothing has
        written to it for the whole window.
        """
        days = int(retention_days)
        if days <= 0:
            return 0
        cutoff = ((now or utc_now()) - timedelta(days=days)).timestamp()
        with self._writing() as db:
            cursor = db.execute(
                f"DELETE FROM scheduler_runs WHERE status IN {_TERMINAL_SQL} "
                "AND ended_epoch < ?",
                (cutoff,),
            )
            removed = max(0, cursor.rowcount)
        for source in self._legacy_paths:
            try:
                if (
                    source.stat().st_mtime < cutoff
                    # Only a file whose present contents were copied.
                    and self._seen.get(source.name)
                    == (self._legacy_stamp(source), True)
                ):
                    source.unlink()
            except OSError:
                pass
        return removed

    def get(self, run_id: str) -> Optional[SchedulerRun]:
        with self._reading() as db:
            return self._find(db, run_id)

    def list(self, schedule_id: str = "", limit: int = 100) -> list[SchedulerRun]:
        sid = str(schedule_id or "").strip()
        with self._reading() as db:
            rows = db.execute(
                "SELECT * FROM scheduler_runs WHERE (?='' OR schedule_id=?) "
                "ORDER BY seq DESC LIMIT ?",
                (sid, sid, max(1, int(limit or 100))),
            ).fetchall()
        return [self._run(row) for row in rows]

    def update(self, run_id: str, **changes: Any) -> SchedulerRun:
        known = {item.name for item in fields(SchedulerRun)} - {"run_id"}
        for key in changes:
            if key not in known:
                raise ValueError(f"unknown scheduler run field: {key}")
        with self._writing() as db:
            run = self._find(db, run_id)
            if run is None:
                raise KeyError(f"scheduler run not found: {run_id}")
            for key, value in changes.items():
                setattr(run, key, value)
            self._save(db, run)
            return run

    def claim(self, run_id: str) -> SchedulerRun | None:
        """Atomically claim a queued run.

        Returning ``None`` means another worker already claimed or completed it.
        """
        with self._writing() as db:
            run = self._find(db, run_id)
            if run is None:
                raise KeyError(f"scheduler run not found: {run_id}")
            if run.status != "queued":
                return None
            run.status = "running"
            run.attempt += 1
            run.started_at = format_iso_datetime(utc_now())
            self._save(db, run)
            return run

    def start(self, run_id: str) -> SchedulerRun:
        """Start a run, retaining the legacy API for direct callers."""
        claimed = self.claim(run_id)
        if claimed is None:
            current = self.get(run_id)
            if current is None:
                raise KeyError(f"scheduler run not found: {run_id}")
            return current
        return claimed

    def finish(
        self,
        run_id: str,
        *,
        result: Any = None,
        status: str = "success",
        error: str = "",
    ) -> SchedulerRun:
        if status not in {"success", "failed", "timeout", "cancelled"}:
            raise ValueError(f"invalid terminal status: {status}")
        return self.update(
            run_id,
            status=status,
            result=result,
            error=str(error or ""),
            finished_at=format_iso_datetime(utc_now()),
        )


__all__ = [
    "SchedulerRun",
    "SchedulerRunStore",
    "VALID_RUN_STATUSES",
    "TERMINAL_RUN_STATUSES",
]
