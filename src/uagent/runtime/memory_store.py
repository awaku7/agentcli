"""SQLite persistence for structured personal-memory records."""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Sequence

SCHEMA_VERSION = 6

#: Days without an expiry pass after which the pass restarts the
#: measurement clock instead of expiring (see MemoryStore.expire_unused).
_EXPIRY_GAP_RESET_DAYS = 30.0

#: Metadata key marking a dedup merge transaction in progress. While
#: a row with this key exists, the restriction triggers do not advance
#: ``restriction_generation`` (see MemoryStore.mark_superseded). The
#: row only ever exists uncommitted, inside the merge transaction, so
#: no other connection can see it — and no other connection can write
#: while that transaction holds the write lock, so a real restriction
#: change can never be masked by it.
_DEDUP_MERGE_MARKER_KEY = "dedup_merge_in_progress"


class MemoryStoreConflictError(RuntimeError):
    """Raised when an update does not match the record revision."""


class MemoryStore:
    """Trusted local/migration repository, without per-user authorization.

    Multi-user adapters must use ScopedMemoryStore rather than these legacy
    methods. Opening a V2 database never grants an authenticated user access.
    """

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, timeout=5.0)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA busy_timeout=5000")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        try:
            self.db.execute("BEGIN IMMEDIATE")
            self._migrate_schema()
        except Exception:
            self.db.rollback()
            self.db.close()
            raise

    def _migrate_schema(self) -> None:
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS memory_metadata ("
            "key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS memories ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "memory_id TEXT, created_at REAL NOT NULL, updated_at REAL, "
            "note TEXT NOT NULL, owner TEXT, project TEXT, "
            "kind TEXT NOT NULL DEFAULT 'note', source TEXT, source_id TEXT, "
            "revision INTEGER NOT NULL DEFAULT 1, "
            "status TEXT NOT NULL DEFAULT 'active', supersedes_id TEXT, "
            "aliases TEXT)"
        )
        columns = {
            str(row["name"])
            for row in self.db.execute("PRAGMA table_info(memories)").fetchall()
        }
        additions = {
            "memory_id": "TEXT",
            "updated_at": "REAL",
            "owner": "TEXT",
            "project": "TEXT",
            "kind": "TEXT NOT NULL DEFAULT 'note'",
            "source": "TEXT",
            "source_id": "TEXT",
            "revision": "INTEGER NOT NULL DEFAULT 1",
            "status": "TEXT NOT NULL DEFAULT 'active'",
            "supersedes_id": "TEXT",
            "aliases": "TEXT",
            "owner_id": "TEXT",
            "audience_type": "TEXT NOT NULL DEFAULT 'legacy'",
            "audience_id": "TEXT",
            "last_used_at": "REAL",
            "pinned": "INTEGER NOT NULL DEFAULT 0",
        }
        pinned_column_is_new = "pinned" not in columns
        for name, definition in additions.items():
            if name not in columns:
                self.db.execute(f"ALTER TABLE memories ADD COLUMN {name} {definition}")

        self.db.execute(
            "UPDATE memories SET memory_id = 'legacy-' || id "
            "WHERE memory_id IS NULL OR memory_id = ''"
        )
        self.db.execute(
            "UPDATE memories SET updated_at = created_at " "WHERE updated_at IS NULL"
        )
        self.db.execute(
            "UPDATE memories SET kind = 'note' WHERE kind IS NULL OR kind = ''"
        )
        self.db.execute(
            "UPDATE memories SET revision = 1 WHERE revision IS NULL OR revision < 1"
        )
        self.db.execute(
            "UPDATE memories SET status = 'active' "
            "WHERE status IS NULL OR status = ''"
        )
        # The forgetting design counts 90 unused days from the last use;
        # records that predate the column start from their last update
        # (or creation) so the migration day itself expires nothing.
        self.db.execute(
            "UPDATE memories SET last_used_at = COALESCE(updated_at, created_at) "
            "WHERE last_used_at IS NULL"
        )
        self.db.execute("UPDATE memories SET pinned = 0 WHERE pinned IS NULL")
        if pinned_column_is_new:
            # One-time only, tied to the introduction of the pinned
            # column: records saved explicitly through a marker before
            # pins existed carry the same explicit importance as new
            # marker saves, so they start pinned. Running this on every
            # open would resurrect pins the user later removed. Scoped
            # records store no source, so pre-existing scoped marker
            # saves cannot be told apart here and stay unpinned (they
            # can still be pinned explicitly); see the forgetting
            # design.
            self.db.execute("UPDATE memories SET pinned = 1 WHERE source = 'marker'")
        self.db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_memories_memory_id "
            "ON memories(memory_id)"
        )
        self.db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_memories_source_id "
            "ON memories(source_id) WHERE source_id IS NOT NULL AND source_id <> ''"
        )
        self._migrate_access_schema()
        # The moment expiry measurement starts for this database,
        # recorded once. Records that already existed when the clock
        # starts get their full 90 days from this moment, however old
        # their last recorded use is: before last-used tracking
        # existed there is no evidence a record was unused, and the
        # stage-1 migration initialized last_used_at from the last
        # update, so counting from that value would expire records
        # that were in daily use the day the user upgraded (see the
        # forgetting design). expire_unused() counts from
        # max(last_used_at, this timestamp).
        self.db.execute(
            "INSERT OR IGNORE INTO memory_metadata(key, value) "
            "VALUES ('expiry_clock_started_at', ?)",
            (str(time.time()),),
        )
        self.db.execute(
            "INSERT OR IGNORE INTO memory_metadata(key, value) "
            "VALUES ('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )
        self.db.execute(
            "UPDATE memory_metadata SET value = ? WHERE key = 'schema_version'",
            (str(SCHEMA_VERSION),),
        )
        self.db.commit()

    def _migrate_access_schema(self) -> None:
        """Add V3 grants without interpreting legacy owner labels as identity."""
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS idx_memories_audience "
            "ON memories(project, audience_type, audience_id, status)"
        )
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS memory_grants ("
            "grant_id TEXT PRIMARY KEY, memory_id TEXT NOT NULL "
            "REFERENCES memories(memory_id) ON DELETE CASCADE, "
            "memory_revision INTEGER NOT NULL CHECK(memory_revision > 0), "
            "grantee_principal_id TEXT NOT NULL, "
            "permission TEXT NOT NULL CHECK(permission = 'read'), "
            "granted_by TEXT NOT NULL, status TEXT NOT NULL "
            "CHECK(status IN ('active', 'revoked')), "
            "revision INTEGER NOT NULL DEFAULT 1, "
            "created_at REAL NOT NULL, revoked_at REAL)"
        )
        self.db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_memory_grants_active "
            "ON memory_grants(memory_id, memory_revision, grantee_principal_id) "
            "WHERE status = 'active'"
        )
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS idx_memory_grants_reader "
            "ON memory_grants(grantee_principal_id, memory_id, status)"
        )
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS projects ("
            "project_id TEXT PRIMARY KEY, status TEXT NOT NULL DEFAULT 'active' "
            "CHECK(status IN ('active', 'revoked')), created_at REAL NOT NULL, "
            "updated_at REAL NOT NULL)"
        )
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS project_memberships ("
            "project_id TEXT NOT NULL REFERENCES projects(project_id), "
            "principal_id TEXT NOT NULL, role TEXT NOT NULL "
            "CHECK(role IN ('viewer', 'editor', 'admin')), status TEXT NOT NULL "
            "DEFAULT 'active' CHECK(status IN ('active', 'revoked')), "
            "revision INTEGER NOT NULL DEFAULT 1, granted_by TEXT NOT NULL, "
            "created_at REAL NOT NULL, updated_at REAL NOT NULL, "
            "PRIMARY KEY(project_id, principal_id))"
        )
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS idx_project_memberships_principal "
            "ON project_memberships(principal_id, project_id, status)"
        )
        # Transactional audit for delegated management writes. The write
        # backend rejects mutations unless this table is available.
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS project_membership_mutation_audit ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "actor_principal_id TEXT NOT NULL, "
            "project_id TEXT NOT NULL, target_principal_id TEXT NOT NULL, "
            "previous_role TEXT, previous_status TEXT NOT NULL, "
            "new_role TEXT, new_status TEXT NOT NULL, "
            "previous_revision INTEGER NOT NULL, new_revision INTEGER NOT NULL, "
            "created_at REAL NOT NULL)"
        )
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS idx_project_member_mutation_audit "
            "ON project_membership_mutation_audit(project_id, created_at)"
        )
        audit_columns = {
            str(row["name"])
            for row in self.db.execute(
                "PRAGMA table_info(project_membership_mutation_audit)"
            ).fetchall()
        }
        for name, definition in (
            ("delegation_issuer", "TEXT"),
            ("delegation_actor_user_id", "INTEGER"),
            ("delegation_session_version", "INTEGER"),
            ("delegation_nonce", "TEXT"),
        ):
            if name not in audit_columns:
                self.db.execute(
                    f"ALTER TABLE project_membership_mutation_audit "
                    f"ADD COLUMN {name} {definition}"
                )
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS project_membership_mutation_nonces ("
            "issuer_id TEXT NOT NULL, nonce TEXT NOT NULL, "
            "consumed_at REAL NOT NULL, PRIMARY KEY(issuer_id, nonce))"
        )
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS idx_membership_nonce_consumed "
            "ON project_membership_mutation_nonces(consumed_at)"
        )
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS project_context_sessions ("
            "token_hash TEXT PRIMARY KEY, principal_id TEXT NOT NULL, "
            "project_id TEXT NOT NULL, configuration_fingerprint TEXT NOT NULL, "
            "expires_at REAL NOT NULL, created_at REAL NOT NULL)"
        )
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS idx_project_context_sessions_expiry "
            "ON project_context_sessions(expires_at)"
        )
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS room_projects ("
            "room_id TEXT PRIMARY KEY, project_id TEXT NOT NULL "
            "REFERENCES projects(project_id), revision INTEGER NOT NULL DEFAULT 1, "
            "bound_by TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL)"
        )
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS idx_room_projects_project "
            "ON room_projects(project_id, room_id)"
        )
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS room_memberships ("
            "room_id TEXT NOT NULL, principal_id TEXT NOT NULL, "
            "role TEXT NOT NULL CHECK(role IN ('admin', 'editor', 'member')), "
            "status TEXT NOT NULL DEFAULT 'active' "
            "CHECK(status IN ('active', 'revoked')), "
            "revision INTEGER NOT NULL DEFAULT 1, granted_by TEXT NOT NULL, "
            "created_at REAL NOT NULL, updated_at REAL NOT NULL, "
            "PRIMARY KEY(room_id, principal_id))"
        )
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS idx_room_memberships_principal "
            "ON room_memberships(principal_id, room_id, status)"
        )
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS private_rooms ("
            "room_id TEXT PRIMARY KEY, principal_id TEXT NOT NULL, "
            "session_id TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, "
            "last_activity_at REAL NOT NULL DEFAULT 0)"
        )
        private_room_columns = {
            str(row["name"])
            for row in self.db.execute("PRAGMA table_info(private_rooms)").fetchall()
        }
        if "session_id" not in private_room_columns:
            self.db.execute(
                "ALTER TABLE private_rooms ADD COLUMN session_id TEXT NOT NULL DEFAULT ''"
            )
        if "last_activity_at" not in private_room_columns:
            self.db.execute(
                "ALTER TABLE private_rooms ADD COLUMN last_activity_at "
                "REAL NOT NULL DEFAULT 0"
            )
        self.db.execute(
            "UPDATE private_rooms SET last_activity_at = ? "
            "WHERE last_activity_at = 0",
            (time.time(),),
        )
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS idx_private_rooms_principal "
            "ON private_rooms(principal_id, room_id)"
        )
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS idx_private_rooms_activity "
            "ON private_rooms(last_activity_at)"
        )
        self.db.execute(
            "INSERT OR IGNORE INTO memory_metadata(key, value) "
            "VALUES ('access_generation', '0')"
        )
        # Distinguish additive writes from changes that could invalidate an
        # already-authorized Memory projection. The existing access_generation
        # remains a general change counter for callers that require it.
        self.db.execute(
            "INSERT OR IGNORE INTO memory_metadata(key, value) "
            "VALUES ('restriction_generation', '0')"
        )
        # Include legacy writes: they must not leave a valid grant to new text.
        # The expiry transition is exempt: expiry is background
        # bookkeeping, not a content or rights change, and revoking the
        # grant here would itself fire the grants restriction trigger
        # and advance restriction_generation, aborting unrelated
        # in-flight turns — the very thing the memories restriction
        # trigger's expiry exemption prevents. The grant row stays, but
        # it is bound to the record's revision, which expiry advances,
        # so it no longer matches while the record is expired.
        # Existing databases carry the unrestricted trigger, and
        # CREATE TRIGGER IF NOT EXISTS would keep it, so drop it first.
        self.db.execute("DROP TRIGGER IF EXISTS memory_grants_invalidate")
        self.db.execute(
            "CREATE TRIGGER memory_grants_invalidate "
            "AFTER UPDATE OF note, owner, owner_id, project, audience_type, "
            "audience_id, revision, status ON memories "
            "WHEN NOT (OLD.status = 'active' AND NEW.status = 'expired') BEGIN "
            "UPDATE memory_grants SET status = 'revoked', revision = revision + 1, "
            "revoked_at = CAST(strftime('%s', 'now') AS REAL) "
            "WHERE memory_id = OLD.memory_id AND status = 'active'; END"
        )
        for table in (
            "memories",
            "memory_grants",
            "projects",
            "project_memberships",
            "room_projects",
            "room_memberships",
            "private_rooms",
        ):
            for operation in ("INSERT", "UPDATE", "DELETE"):
                if table == "private_rooms" and operation == "UPDATE":
                    self.db.execute(
                        "DROP TRIGGER IF EXISTS private_rooms_generation_UPDATE"
                    )
                    trigger_operation = "UPDATE OF room_id, principal_id, session_id"
                else:
                    trigger_operation = operation
                self.db.execute(
                    f"CREATE TRIGGER IF NOT EXISTS {table}_generation_{operation} "
                    f"AFTER {trigger_operation} ON {table} BEGIN "
                    "UPDATE memory_metadata SET value = "
                    "CAST(CAST(value AS INTEGER) + 1 AS TEXT) "
                    "WHERE key = 'access_generation'; END"
                )

        # Adding a memory or granting new access cannot invalidate an earlier
        # projection, whereas modifying/removing accessible records or rights
        # can. Keep this counter conservative for updates and deletions.
        for table in (
            "memories",
            "memory_grants",
            "projects",
            "project_memberships",
            "room_projects",
            "room_memberships",
            "private_rooms",
        ):
            for operation in ("UPDATE", "DELETE"):
                trigger_when = ""
                # Existing databases carry the previous trigger body,
                # which lacks the dedup-merge exemption below, and
                # CREATE TRIGGER IF NOT EXISTS would keep it, so drop
                # every restriction trigger first (the private_rooms
                # pattern above).
                self.db.execute(
                    f"DROP TRIGGER IF EXISTS {table}_restriction_{operation}"
                )
                if table == "private_rooms" and operation == "UPDATE":
                    trigger_operation = "UPDATE OF room_id, principal_id, session_id"
                elif table == "memories" and operation == "UPDATE":
                    # Bookkeeping-only updates (last_used_at, pinned) must
                    # not look like a restriction change: they would
                    # invalidate other principals' in-flight projections
                    # and could mask a real revocation that lands while a
                    # projection is being prepared.
                    trigger_operation = (
                        "UPDATE OF note, aliases, owner, owner_id, project, "
                        "audience_type, audience_id, revision, status"
                    )
                    # Expiry is not a restriction change either: the
                    # record was already only projected when its
                    # evidence matched, and retiring it must not abort
                    # an unrelated in-flight turn that happens to be
                    # projecting other records (the consolidation pass
                    # that expires it runs in the background, alongside
                    # live turns). Explicit deletion still fires.
                    trigger_when = "WHEN NEW.status <> 'expired' "
                else:
                    trigger_operation = operation
                # A dedup merge is not a restriction change either (see
                # mark_superseded): while its transaction marker row
                # exists, this connection's own merge writes — the
                # loser's retirement, the survivor's alias move and any
                # grant revocation they cascade into — must not advance
                # the generation and abort unrelated in-flight turns.
                # The marker only exists uncommitted inside that one
                # transaction, and SQLite serializes writers, so a
                # change from any other connection still fires: it
                # either committed before the merge started or lands
                # after the marker is gone.
                self.db.execute(
                    f"CREATE TRIGGER IF NOT EXISTS {table}_restriction_{operation} "
                    f"AFTER {trigger_operation} ON {table} {trigger_when}BEGIN "
                    "UPDATE memory_metadata SET value = "
                    "CAST(CAST(value AS INTEGER) + 1 AS TEXT) "
                    "WHERE key = 'restriction_generation' AND NOT EXISTS ("
                    "SELECT 1 FROM memory_metadata "
                    f"WHERE key = '{_DEDUP_MERGE_MARKER_KEY}'); END"
                )

    def close(self) -> None:
        self.db.close()

    @staticmethod
    def _parse_aliases(value: Any) -> list[str]:
        """Decode the stored aliases column (a JSON list) tolerantly."""
        parsed: Any = value
        if isinstance(value, str) and value.strip():
            try:
                parsed = json.loads(value)
            except ValueError:
                return []
        if not isinstance(parsed, (list, tuple)):
            return []
        return [str(item) for item in parsed if str(item or "").strip()]

    @staticmethod
    def _record_from_row(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        record = dict(row)
        record["ts"] = record.get("created_at")
        record["aliases"] = MemoryStore._parse_aliases(record.get("aliases"))
        return record

    def _get_by_id(self, memory_id: str) -> dict[str, Any] | None:
        row = self.db.execute(
            "SELECT id, memory_id, created_at, updated_at, note, owner, project, "
            "kind, source, source_id, revision, status, supersedes_id, aliases, "
            "last_used_at, pinned, owner_id, audience_type, audience_id "
            "FROM memories WHERE memory_id = ?",
            (memory_id,),
        ).fetchone()
        return self._record_from_row(row)

    def append(
        self,
        note: str,
        *,
        owner: str = "",
        project: str = "",
        kind: str = "note",
        source: str = "",
        source_id: str = "",
        supersedes_id: str = "",
        aliases: Sequence[str] = (),
        pinned: bool = False,
    ) -> dict[str, Any]:
        """Append one record, or return the existing record for a source ID."""
        text = str(note or "")
        if not text:
            raise ValueError("note must not be empty")
        if source_id:
            existing = self.db.execute(
                "SELECT memory_id FROM memories WHERE source_id = ?",
                (source_id,),
            ).fetchone()
            if existing is not None:
                record = self._get_by_id(str(existing["memory_id"]))
                if record is not None:
                    return record

        memory_id = uuid.uuid4().hex
        now = time.time()
        try:
            self.db.execute(
                "INSERT INTO memories("
                "memory_id, created_at, updated_at, note, owner, project, kind, "
                "source, source_id, revision, status, supersedes_id, aliases, "
                "last_used_at, pinned) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 'active', ?, ?, ?, ?)",
                (
                    memory_id,
                    now,
                    now,
                    text,
                    str(owner or ""),
                    str(project or ""),
                    str(kind or "note"),
                    str(source or ""),
                    str(source_id or "") or None,
                    str(supersedes_id or "") or None,
                    (
                        json.dumps(
                            [str(item) for item in aliases if str(item or "").strip()],
                            ensure_ascii=False,
                        )
                        if aliases
                        else None
                    ),
                    now,
                    1 if pinned else 0,
                ),
            )
            self.db.commit()
        except sqlite3.IntegrityError:
            self.db.rollback()
            if source_id:
                existing = self.db.execute(
                    "SELECT memory_id FROM memories WHERE source_id = ?",
                    (source_id,),
                ).fetchone()
                if existing is not None:
                    record = self._get_by_id(str(existing["memory_id"]))
                    if record is not None:
                        return record
            raise
        except Exception:
            self.db.rollback()
            raise
        record = self._get_by_id(memory_id)
        if record is None:
            raise RuntimeError("memory insert did not produce a record")
        return record

    def records(self, *, include_inactive: bool = False) -> list[dict[str, Any]]:
        where = "" if include_inactive else " WHERE status = 'active'"
        rows = self.db.execute(
            "SELECT id, memory_id, created_at, updated_at, note, owner, project, "
            "kind, source, source_id, revision, status, supersedes_id, aliases, "
            "last_used_at, pinned, owner_id, audience_type, audience_id "
            "FROM memories" + where + " ORDER BY id"
        ).fetchall()
        return [self._record_from_row(row) for row in rows if row is not None]

    def get(self, memory_id: str) -> dict[str, Any] | None:
        return self._get_by_id(str(memory_id))

    def update_by_id(
        self,
        memory_id: str,
        note: str,
        *,
        expected_revision: int | None = None,
        owner: str | None = None,
        project: str | None = None,
        kind: str | None = None,
        source: str | None = None,
    ) -> dict[str, Any] | None:
        """Update one record atomically and increment its revision.

        An update also advances ``last_used_at`` to the update time:
        the forgetting design counts a never-projected record's 90
        days from its last update, and the user (or agent) touching
        the record is fresh evidence it still matters.
        """
        current = self._get_by_id(str(memory_id))
        if current is None or current.get("status") != "active":
            return None
        if expected_revision is not None and int(current.get("revision") or 0) != int(
            expected_revision
        ):
            raise MemoryStoreConflictError(f"memory revision conflict: {memory_id}")
        now = time.time()
        fields = {
            "note": str(note),
            "owner": current.get("owner", "") if owner is None else str(owner),
            "project": current.get("project", "") if project is None else str(project),
            "kind": current.get("kind", "note") if kind is None else str(kind),
            "source": current.get("source", "") if source is None else str(source),
        }
        next_revision = int(current.get("revision") or 0) + 1
        try:
            cursor = self.db.execute(
                "UPDATE memories SET note = ?, owner = ?, project = ?, kind = ?, "
                "source = ?, updated_at = ?, last_used_at = ?, revision = ? "
                "WHERE memory_id = ? AND status = 'active' AND revision = ?",
                (
                    fields["note"],
                    fields["owner"],
                    fields["project"],
                    fields["kind"],
                    fields["source"],
                    now,
                    now,
                    next_revision,
                    str(memory_id),
                    int(current.get("revision") or 0),
                ),
            )
            if cursor.rowcount != 1:
                self.db.rollback()
                raise MemoryStoreConflictError(f"memory revision conflict: {memory_id}")
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        return self._get_by_id(str(memory_id))

    def forget_by_id(
        self, memory_id: str, *, expected_revision: int | None = None
    ) -> bool:
        """Forget one record without reindexing any other record."""
        current = self._get_by_id(str(memory_id))
        if current is None:
            return False
        if expected_revision is not None and int(current.get("revision") or 0) != int(
            expected_revision
        ):
            raise MemoryStoreConflictError(f"memory revision conflict: {memory_id}")
        try:
            if expected_revision is None:
                cursor = self.db.execute(
                    "DELETE FROM memories WHERE memory_id = ?", (str(memory_id),)
                )
            else:
                cursor = self.db.execute(
                    "DELETE FROM memories WHERE memory_id = ? "
                    "AND status = 'active' AND revision = ?",
                    (str(memory_id), int(expected_revision)),
                )
            if cursor.rowcount != 1:
                self.db.rollback()
                raise MemoryStoreConflictError(f"memory revision conflict: {memory_id}")
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        return True

    def tombstone_by_id(
        self, memory_id: str, *, expected_revision: int | None = None
    ) -> bool:
        """Mark one active or expired record deleted, keeping its row.

        Tombstoned records disappear from ``records()`` and projection, but
        the row (including its note) survives so the deletion can be undone
        with :meth:`restore_by_id` and so re-learning paths can still see
        that the content was deliberately forgotten. An expired record
        can be tombstoned directly: the user who wants a stale record
        forgotten for good must not have to restore it first.
        """
        current = self._get_by_id(str(memory_id))
        if current is None or current.get("status") not in ("active", "expired"):
            return False
        if expected_revision is not None and int(current.get("revision") or 0) != int(
            expected_revision
        ):
            raise MemoryStoreConflictError(f"memory revision conflict: {memory_id}")
        now = time.time()
        try:
            cursor = self.db.execute(
                "UPDATE memories SET status = 'deleted', updated_at = ?, "
                "revision = ? WHERE memory_id = ? "
                "AND status IN ('active', 'expired') "
                "AND revision = ?",
                (
                    now,
                    int(current.get("revision") or 0) + 1,
                    str(memory_id),
                    int(current.get("revision") or 0),
                ),
            )
            if cursor.rowcount != 1:
                self.db.rollback()
                raise MemoryStoreConflictError(f"memory revision conflict: {memory_id}")
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        return True

    def supersede_by_id(self, memory_id: str) -> bool:
        """Mark one active record superseded by a newer record.

        Superseded records disappear from ``records()`` and projection
        like tombstones, but the status stays distinct: the note was
        retired because a newer fact replaced it, not because the user
        asked to forget it. The row survives so the change stays
        auditable, :meth:`restore_by_id` can undo it, and re-learning
        paths can see the content was deliberately retired (the forget
        boundary treats every non-active status alike). The link to
        the replacement lives on the new record's ``supersedes_id``.
        """
        current = self._get_by_id(str(memory_id))
        if current is None or current.get("status") != "active":
            return False
        now = time.time()
        try:
            cursor = self.db.execute(
                "UPDATE memories SET status = 'superseded', updated_at = ?, "
                "revision = ? WHERE memory_id = ? AND status = 'active' "
                "AND revision = ?",
                (
                    now,
                    int(current.get("revision") or 0) + 1,
                    str(memory_id),
                    int(current.get("revision") or 0),
                ),
            )
            if cursor.rowcount != 1:
                self.db.rollback()
                raise MemoryStoreConflictError(f"memory revision conflict: {memory_id}")
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        return True

    def mark_superseded(
        self,
        loser_id: str,
        survivor_id: str,
        *,
        expected_loser_revision: int | None = None,
        expected_survivor_revision: int | None = None,
        expected_loser_pinned: bool | None = None,
        expected_survivor_pinned: bool | None = None,
        metadata_entry: tuple[str, str, Any] | None = None,
        metadata_entries: Sequence[tuple[str, str, Any]] = (),
    ) -> bool:
        """Retire one record into another, atomically (a dedup merge).

        The loser becomes ``superseded`` (as in :meth:`supersede_by_id`)
        and its aliases move to the survivor, together with its note
        text as an extra alias, so the phrasings that used to find
        the retired fact keep finding it on the record that stays:
        retrieval only matches active records' notes and aliases, so
        a wording carried only by the loser's note would otherwise
        stop finding the fact the moment it is retired. The note
        text is skipped when it is the survivor's own note — a
        record never carries its own note as an alias (the same
        rule as :meth:`add_aliases`).

        The survivor's ``supersedes_id`` is set to the loser's id
        only when it is still empty: the survivor may already point
        at an earlier retirement, and that link is the older history.
        The survivor's revision is left alone — an alias move is
        retrieval metadata, not a content change, so
        it must not revoke read grants bound to the revision (the
        same reasoning as :meth:`add_aliases`). The survivor does
        inherit the loser's last use, taking the later of the two:
        the fact stays the same fact however it was phrased, so a
        heavily used wording merged into a stale survivor must not
        leave the survivor itself one day from expiring as unused.
        The loser's timestamp is read by a subquery inside the
        survivor UPDATE itself, under a SQL ``MAX``: a projection
        touch landing between the read above and the update —
        which changes neither revisions nor aliases, so no fence
        can see it — is still inherited, never overwritten by the
        stale value the caller read earlier.

        Both updates run in one transaction, fenced on the records'
        revisions: when expected revisions are supplied they must
        still match, and each UPDATE re-checks status and revision
        in its WHERE clause. Expected pin states are fenced the
        same way: :meth:`set_pinned` deliberately leaves revisions
        unchanged, so a revision fence alone cannot see a pin that
        landed while the caller was deciding — when expected pin
        states are supplied they must still match, and each UPDATE
        re-checks the pin in its WHERE clause. Any mismatch — a
        record edited, pinned or unpinned, retired or deleted by
        another connection since the caller read it — rolls
        everything back and returns False, so the caller can skip
        the pair quietly instead of merging over a change it never
        saw. Returns True when the merge landed.

        Pin policy is the caller's business, not this method's: the
        dedup pass never names a pinned record as the loser unless
        the survivor is pinned too, so a merge here never drops the
        only pin on a fact. This method only enforces that the pin
        states the caller's decision was based on have not changed.

        The aliases are fenced the same way, on their raw stored
        values: :meth:`add_aliases` deliberately leaves revisions
        unchanged, so a revision fence cannot see a foreground save
        adding aliases to either record while the caller decides.
        Both rows are read in one statement (one snapshot), and
        each UPDATE re-checks the aliases it read in its WHERE
        clause — a concurrent addition mismatches, rolls the merge
        back and returns False, leaving the added aliases intact
        for the caller's next attempt instead of overwriting them
        with the stale list read here.

        ``metadata_entry`` is an optional (metadata key, entry key,
        entry value) triple naming one entry of a JSON-object
        metadata value to set inside this same transaction. The
        stored object is read inside the transaction, the one entry
        is added or replaced, and the object is written back before
        the commit — so the entry lands exactly when the merge
        lands, never without it and never before it, and entries a
        concurrent writer added in the meantime survive. The dedup
        pass uses this for its merge record, which protects a
        restored record from being re-merged: a crash between the
        merge and a later metadata write would otherwise lose the
        protection while keeping the merge.
        ``metadata_entries`` carries further triples under the same
        terms, for bookkeeping that must land with the merge just
        as atomically (the dedup pass's record of the verdict that
        merged the pair, which the forget-boundary readers consult).

        A landed merge does not advance ``restriction_generation``:
        it is background duplicate cleanup, the loser's text stays
        retrievable on the survivor, and no access narrows, so an
        in-flight projection built from other records — or even from
        these two — stays current, exactly as with expiry. That
        exemption is only safe on the legacy shelf, so scoped
        records are refused above. The
        transaction carries the dedup-merge marker row while it runs
        so the restriction triggers can tell this retirement apart
        from a foreground :meth:`supersede_by_id`, which still
        advances the generation.
        """
        loser_key = str(loser_id or "")
        survivor_key = str(survivor_id or "")
        if not loser_key or not survivor_key or loser_key == survivor_key:
            return False
        rows = self.db.execute(
            "SELECT id, memory_id, created_at, updated_at, note, owner, project, "
            "kind, source, source_id, revision, status, supersedes_id, aliases, "
            "last_used_at, pinned, owner_id, audience_type, audience_id "
            "FROM memories WHERE memory_id IN (?, ?)",
            (loser_key, survivor_key),
        ).fetchall()
        by_id: dict[str, dict[str, Any]] = {}
        raw_aliases: dict[str, Any] = {}
        for row in rows:
            record = self._record_from_row(row)
            if record is None:
                continue
            by_id[str(record.get("memory_id") or "")] = record
            raw_aliases[str(record.get("memory_id") or "")] = row["aliases"]
        loser = by_id.get(loser_key)
        survivor = by_id.get(survivor_key)
        if loser is None or survivor is None:
            return False
        if loser.get("status") != "active" or survivor.get("status") != "active":
            return False
        # The merge exemption from restriction_generation is only
        # safe on the legacy shelf: a scoped record can carry grants
        # and an author who is never told about a background merge,
        # so this method refuses scoped records outright instead of
        # letting a future caller merge one under the exemption. The
        # dedup pass already filters to legacy records; this check
        # keeps the invariant on the store side as well.
        for record in (loser, survivor):
            if str(record.get("audience_type") or "legacy") != "legacy" or str(
                record.get("owner_id") or ""
            ):
                return False
        loser_revision = int(loser.get("revision") or 0)
        survivor_revision = int(survivor.get("revision") or 0)
        if expected_loser_revision is not None and loser_revision != int(
            expected_loser_revision
        ):
            return False
        if expected_survivor_revision is not None and survivor_revision != int(
            expected_survivor_revision
        ):
            return False
        if expected_loser_pinned is not None and bool(loser.get("pinned")) != bool(
            expected_loser_pinned
        ):
            return False
        if expected_survivor_pinned is not None and bool(
            survivor.get("pinned")
        ) != bool(expected_survivor_pinned):
            return False
        merged_aliases = [str(item) for item in (survivor.get("aliases") or [])]
        for item in loser.get("aliases") or []:
            text = str(item)
            if text and text not in merged_aliases:
                merged_aliases.append(text)
        loser_note = str(loser.get("note") or "")
        if (
            loser_note
            and loser_note != str(survivor.get("note") or "")
            and loser_note not in merged_aliases
        ):
            merged_aliases.append(loser_note)
        now = time.time()
        try:
            # A merge is background bookkeeping, not a restriction
            # change: no fact is withdrawn (the loser's text survives
            # on the survivor) and no right narrows, so it must not
            # advance restriction_generation and abort an unrelated
            # in-flight turn — the same reasoning that exempts expiry.
            # The marker row tells the restriction triggers apart
            # from a foreground supersede (supersede_by_id carries no
            # marker and still advances the generation): it is written
            # here, inside the merge transaction, and deleted again
            # before the commit, so it never becomes visible to other
            # connections, and a rollback removes it too.
            self.db.execute(
                "INSERT INTO memory_metadata(key, value) VALUES (?, '1') "
                "ON CONFLICT(key) DO UPDATE SET value = '1'",
                (_DEDUP_MERGE_MARKER_KEY,),
            )
            loser_sql = (
                "UPDATE memories SET status = 'superseded', updated_at = ?, "
                "revision = ? WHERE memory_id = ? AND status = 'active' "
                "AND revision = ? AND aliases IS ?"
            )
            loser_params: list[Any] = [
                now,
                loser_revision + 1,
                loser_key,
                loser_revision,
                raw_aliases.get(loser_key),
            ]
            if expected_loser_pinned is not None:
                loser_sql += " AND COALESCE(pinned, 0) = ?"
                loser_params.append(1 if expected_loser_pinned else 0)
            cursor = self.db.execute(loser_sql, tuple(loser_params))
            if cursor.rowcount != 1:
                self.db.rollback()
                return False
            survivor_sql = (
                "UPDATE memories SET aliases = ?, "
                "last_used_at = MAX(COALESCE(last_used_at, 0), "
                "COALESCE((SELECT last_used_at FROM memories "
                "WHERE memory_id = ?), 0)), "
                "supersedes_id = CASE WHEN supersedes_id IS NULL "
                "OR supersedes_id = '' THEN ? ELSE supersedes_id END "
                "WHERE memory_id = ? AND status = 'active' AND revision = ? "
                "AND aliases IS ?"
            )
            survivor_params: list[Any] = [
                (
                    json.dumps(merged_aliases, ensure_ascii=False)
                    if merged_aliases
                    else None
                ),
                loser_key,
                loser_key,
                survivor_key,
                survivor_revision,
                raw_aliases.get(survivor_key),
            ]
            if expected_survivor_pinned is not None:
                survivor_sql += " AND COALESCE(pinned, 0) = ?"
                survivor_params.append(1 if expected_survivor_pinned else 0)
            cursor = self.db.execute(survivor_sql, tuple(survivor_params))
            if cursor.rowcount != 1:
                self.db.rollback()
                return False
            entries = [
                entry
                for entry in (metadata_entry, *metadata_entries)
                if entry is not None
            ]
            for meta_key, entry_key, entry_value in entries:
                row = self.db.execute(
                    "SELECT value FROM memory_metadata WHERE key = ?",
                    (str(meta_key),),
                ).fetchone()
                payload: dict[str, Any] = {}
                if row is not None:
                    try:
                        parsed = json.loads(str(row["value"]))
                    except Exception:
                        parsed = None
                    if isinstance(parsed, dict):
                        payload = parsed
                payload[str(entry_key)] = entry_value
                self.db.execute(
                    "INSERT INTO memory_metadata(key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (
                        str(meta_key),
                        json.dumps(payload, ensure_ascii=False, sort_keys=True),
                    ),
                )
            self.db.execute(
                "DELETE FROM memory_metadata WHERE key = ?",
                (_DEDUP_MERGE_MARKER_KEY,),
            )
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        return True

    def _metadata_float(self, key: str) -> float:
        try:
            row = self.db.execute(
                "SELECT value FROM memory_metadata WHERE key = ?", (key,)
            ).fetchone()
            return float(row["value"]) if row is not None else 0.0
        except Exception:
            return 0.0

    def _set_metadata_float(self, key: str, value: float) -> None:
        self.db.execute(
            "INSERT INTO memory_metadata(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(float(value))),
        )

    def metadata_text(self, key: str) -> str:
        """Read one free-text value from ``memory_metadata`` ("" if unset)."""
        try:
            row = self.db.execute(
                "SELECT value FROM memory_metadata WHERE key = ?", (key,)
            ).fetchone()
            return str(row["value"]) if row is not None else ""
        except Exception:
            return ""

    def set_metadata_text(self, key: str, value: str) -> None:
        """Store one free-text value in ``memory_metadata``.

        Unlike the float helpers above — which ride inside larger
        transactions whose owners commit — this commits on its own:
        its callers keep standalone bookkeeping (the dedup pass's
        judged-pair marks) that must survive even when the pass
        writes nothing else.
        """
        self.db.execute(
            "INSERT INTO memory_metadata(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(value)),
        )
        self.db.commit()

    def expiry_clock_started_at(self) -> float:
        """When expiry measurement started for this database (0 if unset)."""
        return self._metadata_float("expiry_clock_started_at")

    def reset_expiry_clock(self, *, at: float | None = None) -> None:
        """Restart the expiry measurement clock at ``at`` (default: now).

        Used when use stopped being recorded for a while (projection
        disabled): without a restart, the first pass after recording
        resumes would count the unrecorded period as unused time and
        expire records in a batch.
        """
        started = time.time() if at is None else float(at)
        self._set_metadata_float("expiry_clock_started_at", started)
        self.db.commit()

    def expire_unused(
        self, *, now: float | None = None, max_age_days: float = 90.0
    ) -> list[dict[str, Any]]:
        """Mark stale, unpinned active records as ``expired``.

        A record expires when its ``last_used_at`` — the last time its
        evidence was actually projected, or its last update or restore
        — is at least ``max_age_days`` in the past. Pinned records are
        the user's explicit "do not forget this" mark and never
        expire. Expiry is not a tombstone: the row stays with status
        ``expired`` so :meth:`restore_by_id` can bring it back, and a
        later save of the same fact is not blocked the way a deleted
        or superseded note blocks background re-learning.

        Only legacy (unscoped, owner-less) rows are in scope for now.
        Scoped (V3 personal / project / room) rows stay out until
        their authors get an expiry notice and a restore surface of
        their own: expiring them today would retire a record its
        author never hears about and cannot bring back (see the
        forgetting design, decision of 2027-01-02). Returns the
        records that were expired, in row order.

        Three guards keep the pass honest. The eligibility predicates
        live in the UPDATE itself, so a record another connection
        pins, edits or projects while the pass runs is rechecked at
        write time, not at an earlier SELECT. The age counts from
        ``max(last_used_at, expiry_clock_started_at)``: records that
        predate last-used tracking get their 90 days from when the
        measurement clock started for this database, not from a
        last-update timestamp that says nothing about use — and if no
        clock start is recorded at all, this pass records one (now)
        instead of counting from the migrated timestamps. And if the
        previous pass ran long ago — the app unused for months, or
        projection and consolidation both stopped, or a stretch on
        the JSONL backend, none of which recorded any use — the clock
        restarts at this pass and nothing expires: time with no
        opportunity to be used is not unused time. The restart
        threshold is 30 days, not the full window: with a 90-day
        threshold, an 89-day absence would retire almost everything
        while a 90-day absence retired nothing. When no pass has
        ever run, the clock start stands in for the last pass (the
        app may have been updated and then left unused before any
        pass ran).
        """
        current = time.time() if now is None else float(now)
        window = float(max_age_days) * 86400.0
        cutoff = current - window
        clock_start = self.expiry_clock_started_at()
        clock_missing = clock_start <= 0
        try:
            if clock_missing:
                # No measurement start on record (for example the
                # metadata row was lost after migration): start the
                # clock at this pass. Counting from the migrated
                # last_used_at values alone would expire records that
                # may have been in daily use before tracking existed.
                clock_start = current
            last_pass = self._metadata_float("expiry_last_pass_at")
            last_activity = last_pass if last_pass > 0 else clock_start
            gap_threshold = min(window, _EXPIRY_GAP_RESET_DAYS * 86400.0)
            if last_activity > 0 and current - last_activity >= gap_threshold:
                self._set_metadata_float("expiry_clock_started_at", current)
                self._set_metadata_float("expiry_last_pass_at", current)
                self.db.commit()
                return []
            # One UPDATE with every predicate in its WHERE clause and
            # RETURNING for the retired rows: no id list is built, so
            # the pass neither races a separate SELECT nor hits the
            # SQLite variable limit on a large store. The bookkeeping
            # writes below ride in the same transaction, after the
            # UPDATE: writing them first would hold this connection's
            # write lock across the eligibility recheck and block the
            # very pin/use writes the recheck exists to observe.
            rows = self.db.execute(
                "UPDATE memories SET status = 'expired', updated_at = ?, "
                "revision = revision + 1 WHERE status = 'active' "
                "AND COALESCE(pinned, 0) = 0 "
                "AND audience_type = 'legacy' "
                "AND (owner_id IS NULL OR owner_id = '') "
                "AND MAX(COALESCE(last_used_at, updated_at, created_at), ?) <= ? "
                "RETURNING *",
                (current, clock_start, cutoff),
            ).fetchall()
            if clock_missing:
                self._set_metadata_float("expiry_clock_started_at", current)
            self._set_metadata_float("expiry_last_pass_at", current)
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        expired = [self._record_from_row(row) for row in rows]
        expired = [record for record in expired if record is not None]
        expired.sort(key=lambda record: int(record.get("id") or 0))
        return expired

    def restore_expired_by_id(self, memory_id: str, *, expected_revision: int) -> bool:
        """Return one expired record to active, atomically.

        Unlike :meth:`restore_by_id` — the user's own undo, which
        deliberately accepts tombstones — this is for the background
        revival path in the save flow: the caller read the record as
        expired, and only that exact state may come back. If a
        foreground deletion (or any other write) landed in between,
        the status/revision fence fails and the record is left as it
        is, so an explicitly forgotten fact is never resurrected by a
        save that started before the deletion. Restoring advances
        ``last_used_at`` like :meth:`restore_by_id` does.
        """
        now = time.time()
        try:
            cursor = self.db.execute(
                "UPDATE memories SET status = 'active', updated_at = ?, "
                "last_used_at = ?, revision = ? WHERE memory_id = ? "
                "AND status = 'expired' AND revision = ?",
                (
                    now,
                    now,
                    int(expected_revision) + 1,
                    str(memory_id),
                    int(expected_revision),
                ),
            )
            if cursor.rowcount != 1:
                self.db.rollback()
                return False
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        return True

    def restore_by_id(self, memory_id: str) -> bool:
        """Undo a tombstone, a supersede or an expiry, back to active.

        Restoring also advances ``last_used_at`` to the restore time:
        the user deliberately brought the record back, so its 90
        unused days count from the restore, not from before the
        deletion.
        """
        current = self._get_by_id(str(memory_id))
        if current is None or current.get("status") not in (
            "deleted",
            "superseded",
            "expired",
        ):
            return False
        now = time.time()
        try:
            cursor = self.db.execute(
                "UPDATE memories SET status = 'active', updated_at = ?, "
                "last_used_at = ?, revision = ? WHERE memory_id = ? AND status IN "
                "('deleted', 'superseded', 'expired') AND revision = ?",
                (
                    now,
                    now,
                    int(current.get("revision") or 0) + 1,
                    str(memory_id),
                    int(current.get("revision") or 0),
                ),
            )
            if cursor.rowcount != 1:
                self.db.rollback()
                raise MemoryStoreConflictError(f"memory revision conflict: {memory_id}")
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        return True

    def touch_last_used(
        self, memory_ids: Sequence[str], *, at: float | None = None
    ) -> int:
        """Record that records were actually used, in one write.

        Called by projection for exactly the records whose evidence was
        handed to the model; retrieval candidates that were not projected
        must not be passed here. This is bookkeeping only: it changes no
        status, revision or content, so it never revokes read grants.
        Returns the number of rows updated.
        """
        ids = [str(memory_id) for memory_id in dict.fromkeys(memory_ids) if memory_id]
        if not ids:
            return 0
        used_at = time.time() if at is None else float(at)
        placeholders = ", ".join("?" for _ in ids)
        try:
            cursor = self.db.execute(
                f"UPDATE memories SET last_used_at = ? "
                f"WHERE memory_id IN ({placeholders})",
                (used_at, *ids),
            )
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        return cursor.rowcount

    def set_pinned(self, memory_id: str, pinned: bool) -> bool:
        """Set or clear the pin that exempts a record from expiry.

        The pin is user-owned metadata, not content: the revision and
        updated_at are left alone so pinning never revokes read grants
        or looks like an edit. Only active records can be (un)pinned.
        Returns True when the record exists and is active.
        """
        try:
            cursor = self.db.execute(
                "UPDATE memories SET pinned = ? "
                "WHERE memory_id = ? AND status = 'active'",
                (1 if pinned else 0, str(memory_id)),
            )
            if cursor.rowcount != 1:
                self.db.rollback()
                return False
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        return True

    def add_aliases(self, memory_id: str, aliases: Sequence[str]) -> bool:
        """Merge additional aliases into an existing record.

        Used when a save resolves to a record that already exists
        (a revival or a duplicate): the caller's alternative phrasings
        belong to the fact, so dropping them would lose retrieval
        coverage the writer supplied. Existing aliases are kept, and
        the note itself is never added as its own alias. Returns True
        when the record was updated.
        """
        target = str(memory_id or "").strip()
        if not target or not aliases:
            return False
        current = self._get_by_id(target)
        if current is None:
            return False
        existing = [str(item) for item in (current.get("aliases") or [])]
        merged = list(existing)
        for item in aliases:
            text = str(item or "").strip()
            if text and text not in merged and text != str(current.get("note") or ""):
                merged.append(text)
        if merged == existing:
            return False
        try:
            self.db.execute(
                "UPDATE memories SET aliases = ? WHERE memory_id = ?",
                (json.dumps(merged, ensure_ascii=False), target),
            )
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        return True

    def bind_source_id(
        self, memory_id: str, *, source: str = "", source_id: str = ""
    ) -> bool:
        """Fill in empty provenance fields on an existing record.

        Used when a checked save is rejected as a duplicate but carries
        provenance the store has not recorded yet (for example a memory
        marker): without the association, deleting the record later would
        leave a tombstone that replays of that source cannot be matched
        against, and forgotten content could silently come back. Existing
        provenance is never overwritten, and a source_id already carried
        by another record is left alone (the column is uniquely indexed).
        Returns True when the record was updated.
        """
        target = str(memory_id or "").strip()
        if not target:
            return False
        current = self._get_by_id(target)
        if current is None:
            return False
        new_source = str(current.get("source") or "") or str(source or "")
        new_source_id = str(current.get("source_id") or "") or str(source_id or "")
        if new_source == str(current.get("source") or "") and new_source_id == str(
            current.get("source_id") or ""
        ):
            return False
        if new_source_id and new_source_id != str(current.get("source_id") or ""):
            row = self.db.execute(
                "SELECT memory_id FROM memories WHERE source_id = ? "
                "AND memory_id <> ?",
                (new_source_id, target),
            ).fetchone()
            if row is not None:
                return False
        try:
            self.db.execute(
                "UPDATE memories SET source = ?, source_id = ? " "WHERE memory_id = ?",
                (new_source or None, new_source_id or None, target),
            )
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        return True

    def replace(self, records: list[dict[str, object]]) -> None:
        """Compatibility rewrite preserving supplied stable IDs when possible."""
        incoming_ids: set[str] = set()
        for row in records:
            memory_id = str(row.get("memory_id") or "")
            note = str(row.get("note") or "")
            if not note:
                continue
            if memory_id:
                current = self._get_by_id(memory_id)
                if current is not None:
                    incoming_ids.add(memory_id)
                    self.update_by_id(
                        memory_id,
                        note,
                        expected_revision=int(current.get("revision") or 1),
                    )
                    continue
            created = self.append(note)
            incoming_ids.add(str(created["memory_id"]))

        existing_ids = {
            str(row["memory_id"])
            for row in self.db.execute(
                "SELECT memory_id FROM memories WHERE status = 'active'"
            ).fetchall()
        }
        for memory_id in existing_ids - incoming_ids:
            self.forget_by_id(memory_id)

    def delete(self, index: int) -> bool:
        rows = self.records()
        if index < 0 or index >= len(rows):
            return False
        return self.forget_by_id(
            str(rows[index]["memory_id"]),
            expected_revision=int(rows[index].get("revision") or 1),
        )

    def vacuum(self) -> None:
        """Reclaim unused SQLite pages after memory deletions."""
        self.db.execute("VACUUM")


def open_memory_store(path: str | Path) -> MemoryStore:
    return MemoryStore(path)


__all__ = [
    "MemoryStore",
    "MemoryStoreConflictError",
    "SCHEMA_VERSION",
    "open_memory_store",
]
