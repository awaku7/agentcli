"""V3 store boundary for personal memory and explicit, revision-bound sharing.

This is a server-internal API. Context and authorized audiences come from trusted
identity/session/policy adapters, never from a browser or model payload. Legacy
MemoryStore methods remain available for local compatibility and migration only.
Web, projection and profile integration are separate rollout steps.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import time
from typing import Any, Iterator
import uuid

from ..utils.secret_mask import contains_secret
from .identity_context import TurnContext
from .memory_store import MemoryStore, MemoryStoreConflictError


class MemoryAccessError(PermissionError):
    """The requested operation is not available to this principal."""


def _identifier(value: str, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} is required")
    return value.strip()


@dataclass(frozen=True)
class MemoryAccessContext:
    """Resolved identity and output audience for one server-authorized operation.

    private_session must be explicitly enabled after verifying that the output
    and history are private to this principal. Otherwise personal records,
    including the principal's own records, are excluded from reads.
    """

    principal_id: str
    project_id: str
    authenticated: bool
    room_id: str = ""
    private_session: bool = False
    readable_audiences: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        if self.authenticated is not True:
            raise MemoryAccessError("authenticated identity is required")
        for name in ("principal_id", "project_id"):
            object.__setattr__(self, name, _identifier(getattr(self, name), name))
        if not isinstance(self.room_id, str):
            raise ValueError("room_id must be a string")
        if type(self.private_session) is not bool:
            raise ValueError("private_session must be a boolean")
        object.__setattr__(self, "room_id", self.room_id.strip())
        audiences = []
        for kind, audience_id in self.readable_audiences:
            if kind == "room" and self.room_id and audience_id == self.room_id:
                audiences.append((kind, audience_id))
            elif kind == "project" and audience_id == self.project_id:
                audiences.append((kind, audience_id))
            elif kind == "global" and audience_id == "":
                audiences.append((kind, audience_id))
            else:
                raise MemoryAccessError("invalid authorized audience")
        object.__setattr__(self, "readable_audiences", tuple(sorted(set(audiences))))

    @classmethod
    def from_turn(
        cls,
        turn: TurnContext,
        *,
        private_session: bool = False,
        readable_audiences: tuple[tuple[str, str], ...] = (),
    ) -> MemoryAccessContext:
        return cls(
            principal_id=turn.principal_id,
            project_id=turn.project_id,
            room_id=turn.room_id,
            authenticated=turn.authenticated,
            private_session=private_session,
            readable_audiences=readable_audiences,
        )


@contextmanager
def _write(store: MemoryStore) -> Iterator[None]:
    if store.db.in_transaction:
        raise RuntimeError("memory access operation requires its own transaction")
    store.db.execute("BEGIN IMMEDIATE")
    try:
        yield
        store.db.commit()
    except Exception:
        store.db.rollback()
        raise


class ScopedMemoryStore:
    """Access-controlled operations on the existing SQLite memory database."""

    def __init__(self, store: MemoryStore, context: MemoryAccessContext):
        if not isinstance(context, MemoryAccessContext):
            raise TypeError("resolved MemoryAccessContext is required")
        self._store = store
        self.context = context

    @property
    def access_generation(self) -> int:
        """Generation for future snapshot/continuation invalidation adapters."""
        row = self._store.db.execute(
            "SELECT value FROM memory_metadata WHERE key = 'access_generation'"
        ).fetchone()
        return int(row["value"])

    def _read_filter(self) -> tuple[str, list[Any]]:
        context = self.context
        clauses = []
        params: list[Any] = [context.project_id]
        if context.private_session:
            clauses.append(
                "(m.audience_type = 'personal' AND m.owner_id <> '' "
                "AND m.audience_id = m.owner_id AND (m.owner_id = ? OR EXISTS ("
                "SELECT 1 FROM memory_grants g WHERE g.memory_id = m.memory_id "
                "AND g.memory_revision = m.revision "
                "AND g.grantee_principal_id = ? AND g.granted_by = m.owner_id "
                "AND g.permission = 'read' AND g.status = 'active')))"
            )
            params.extend([context.principal_id, context.principal_id])
        for kind, audience_id in context.readable_audiences:
            clauses.append("(m.audience_type = ? AND m.audience_id = ?)")
            params.extend([kind, audience_id])
        return (
            "m.status = 'active' AND m.project = ? AND ("
            + (" OR ".join(clauses) or "0")
            + ")",
            params,
        )

    def _query(
        self, *, memory_id: str | None = None, query: str = "", count: bool = False
    ) -> Any:
        where, params = self._read_filter()
        if memory_id is not None:
            where += " AND m.memory_id = ?"
            params.append(memory_id)
        if query:
            where += " AND instr(lower(m.note), lower(?)) > 0"
            params.append(query)
        columns = "COUNT(*)"
        if not count:
            columns = (
                "m.*, (SELECT g.grant_id FROM memory_grants g "
                "WHERE g.memory_id = m.memory_id AND g.memory_revision = m.revision "
                "AND g.grantee_principal_id = ? AND g.granted_by = m.owner_id "
                "AND g.permission = 'read' AND g.status = 'active') AS read_grant_id"
            )
            params.insert(0, self.context.principal_id)
        rows = self._store.db.execute(
            f"SELECT {columns} FROM memories m WHERE {where} ORDER BY m.id", params
        ).fetchall()
        if count:
            return int(rows[0][0])
        result = []
        for row in rows:
            record = dict(row)
            record["ts"] = record["created_at"]
            record["shared_reference"] = (
                record["audience_type"] == "personal"
                and record["owner_id"] != self.context.principal_id
            )
            # A receiver never gets private source paths, actor claims, or the
            # owner's unrelated supersedes/source record identifiers.
            # The owner's own bookkeeping (when they last used the record,
            # whether they pinned it) is private to the owner too.
            if record["shared_reference"]:
                for field in (
                    "id",
                    "owner",
                    "source",
                    "source_id",
                    "supersedes_id",
                    "last_used_at",
                    "pinned",
                ):
                    record.pop(field, None)
            result.append(record)
        return result

    def records(self, *, query: str = "") -> list[dict[str, Any]]:
        """Filter permission and project in SQL, before returning candidates."""
        return self._query(query=query)

    def get(self, memory_id: str) -> dict[str, Any] | None:
        rows = self._query(memory_id=memory_id)
        return rows[0] if rows else None

    def count(self, *, query: str = "") -> int:
        return self._query(query=query, count=True)

    def export(self) -> list[dict[str, Any]]:
        """Export exactly the currently readable records, retaining provenance."""
        return self.records()

    def _require_private(self) -> None:
        if not self.context.private_session:
            raise MemoryAccessError("personal operations require a private session")

    @staticmethod
    def _refuse_secret(note: str) -> None:
        """The one secret screen every write path on this store shares.

        Personal and audience (project / room) writes alike: a
        credential must not reach a shared shelf by choosing the
        audience entry point instead of the personal one.
        """
        if contains_secret(note):
            raise ValueError("note looks like a secret and cannot be stored")

    def append(self, note: str, *, pinned: bool = False) -> dict[str, Any]:
        self._require_private()
        if not isinstance(note, str) or not note.strip():
            raise ValueError("note must not be empty")
        self._refuse_secret(note)
        memory_id = uuid.uuid4().hex
        now = time.time()
        with _write(self._store):
            self._store.db.execute(
                "INSERT INTO memories(memory_id, created_at, updated_at, note, "
                "owner, owner_id, project, audience_type, audience_id, "
                "last_used_at, pinned) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 'personal', ?, ?, ?)",
                (
                    memory_id,
                    now,
                    now,
                    note,
                    self.context.principal_id,
                    self.context.principal_id,
                    self.context.project_id,
                    self.context.principal_id,
                    now,
                    1 if pinned else 0,
                ),
            )
            return self.get(memory_id)

    def append_audience(
        self, audience_type: str, audience_id: str, note: str
    ) -> dict[str, Any]:
        """Append to an audience already authorized in this trusted context."""
        audience = (str(audience_type), str(audience_id))
        if audience not in self.context.readable_audiences:
            raise MemoryAccessError("memory audience is not authorized")
        if not isinstance(note, str) or not note.strip():
            raise ValueError("note must not be empty")
        self._refuse_secret(note)
        memory_id = uuid.uuid4().hex
        now = time.time()
        with _write(self._store):
            self._store.db.execute(
                "INSERT INTO memories(memory_id, created_at, updated_at, note, "
                "owner, owner_id, project, audience_type, audience_id, "
                "last_used_at, pinned) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)",
                (
                    memory_id,
                    now,
                    now,
                    note,
                    self.context.principal_id,
                    self.context.principal_id,
                    self.context.project_id,
                    audience[0],
                    audience[1],
                    now,
                ),
            )
            return self.get(memory_id)

    def _audience_record(self, memory_id: str) -> dict[str, Any]:
        record = self.get(memory_id)
        if (
            record is None
            or (str(record.get("audience_type")), str(record.get("audience_id")))
            not in self.context.readable_audiences
        ):
            raise MemoryAccessError("memory audience operation is not permitted")
        return record

    def update_audience(
        self, memory_id: str, note: str, *, expected_revision: int
    ) -> dict[str, Any]:
        if not isinstance(note, str) or not note.strip():
            raise ValueError("note must not be empty")
        self._refuse_secret(note)
        with _write(self._store):
            self._check_revision(self._audience_record(memory_id), expected_revision)
            now = time.time()
            self._store.db.execute(
                "UPDATE memories SET note=?, revision=revision + 1, updated_at=?, "
                "last_used_at=? "
                "WHERE memory_id=?",
                (note, now, now, memory_id),
            )
            return self.get(memory_id)

    def forget_audience(self, memory_id: str, *, expected_revision: int) -> None:
        with _write(self._store):
            self._check_revision(self._audience_record(memory_id), expected_revision)
            self._store.db.execute(
                "DELETE FROM memories WHERE memory_id=?", (memory_id,)
            )

    def _owned(self, memory_id: str) -> dict[str, Any]:
        self._require_private()
        row = self._store.db.execute(
            "SELECT * FROM memories WHERE memory_id = ? AND owner_id = ? "
            "AND project = ? AND audience_type = 'personal' "
            "AND audience_id = owner_id AND status = 'active'",
            (memory_id, self.context.principal_id, self.context.project_id),
        ).fetchone()
        if row is None:
            raise MemoryAccessError("memory operation is not permitted")
        return dict(row)

    @staticmethod
    def _check_revision(record: dict[str, Any], expected_revision: int) -> None:
        if type(expected_revision) is not int or expected_revision < 1:
            raise ValueError("expected_revision must be a positive integer")
        if record["revision"] != expected_revision:
            raise MemoryStoreConflictError("memory revision conflict")

    def update(
        self, memory_id: str, note: str, *, expected_revision: int
    ) -> dict[str, Any]:
        # Like the local store's update_by_id, an update advances
        # last_used_at: the forgetting design counts a record's 90
        # unused days from its last update when it was never projected.
        if not isinstance(note, str) or not note.strip():
            raise ValueError("note must not be empty")
        self._refuse_secret(note)
        with _write(self._store):
            current = self._owned(memory_id)
            self._check_revision(current, expected_revision)
            now = time.time()
            self._store.db.execute(
                "UPDATE memories SET note = ?, revision = revision + 1, "
                "updated_at = ?, last_used_at = ? WHERE memory_id = ?",
                (note, now, now, memory_id),
            )
            return self.get(memory_id)

    def forget(self, memory_id: str, *, expected_revision: int) -> None:
        with _write(self._store):
            self._check_revision(self._owned(memory_id), expected_revision)
            self._store.db.execute(
                "DELETE FROM memories WHERE memory_id = ?", (memory_id,)
            )

    def set_pinned(
        self, memory_id: str, pinned: bool, *, expected_revision: int
    ) -> dict[str, Any]:
        """Pin or unpin one record; only its author may do this.

        The pin exempts a record from expiry (see the forgetting
        design). It is metadata, not an edit: the revision is checked
        but not incremented, so pinning never revokes read grants.
        Personal records go through the same private-session fence as
        the other personal operations; audience records must sit in an
        audience this context is authorized for.
        """
        with _write(self._store):
            row = self._store.db.execute(
                "SELECT * FROM memories WHERE memory_id = ? " "AND status = 'active'",
                (memory_id,),
            ).fetchone()
            if row is None:
                raise MemoryAccessError("memory operation is not permitted")
            record = dict(row)
            if str(record.get("owner_id") or "") != self.context.principal_id:
                raise MemoryAccessError("only the author may pin a memory")
            # The project boundary applies to every record, audience
            # records included: a context for another project cannot
            # even read the record through get(), so it must not be
            # able to pin it (and get its contents back) either. The
            # personal branch below re-checks this together with the
            # audience id.
            if str(record.get("project") or "") != self.context.project_id:
                raise MemoryAccessError("memory operation is not permitted")
            audience_type = str(record.get("audience_type") or "")
            if audience_type == "personal":
                self._require_private()
                if not (
                    str(record.get("audience_id") or "") == self.context.principal_id
                    and str(record.get("project") or "") == self.context.project_id
                ):
                    raise MemoryAccessError("memory operation is not permitted")
            elif (
                audience_type,
                str(record.get("audience_id") or ""),
            ) not in self.context.readable_audiences:
                raise MemoryAccessError("memory audience operation is not permitted")
            self._check_revision(record, expected_revision)
            self._store.db.execute(
                "UPDATE memories SET pinned = ? WHERE memory_id = ?",
                (1 if pinned else 0, memory_id),
            )
            record["pinned"] = 1 if pinned else 0
            record["ts"] = record["created_at"]
            return record

    def restore(self, memory_id: str, *, expected_revision: int) -> dict[str, Any]:
        """Return an expired record to active; only its author may do this.

        Scoped forgetting is a hard delete, so expiry is the only
        non-active state a scoped record can be restored from (see
        the forgetting design). Restoring advances ``last_used_at``
        to the restore time, like the local store's restore: the
        author deliberately brought the record back, so its 90
        unused days count from the restore. The authorization mirrors
        :meth:`set_pinned` — author only, inside the context's
        project, with the audience fences of the record's shelf.
        """
        with _write(self._store):
            row = self._store.db.execute(
                "SELECT * FROM memories WHERE memory_id = ?", (memory_id,)
            ).fetchone()
            if row is None:
                raise MemoryAccessError("memory operation is not permitted")
            record = dict(row)
            if str(record.get("owner_id") or "") != self.context.principal_id:
                raise MemoryAccessError("only the author may restore a memory")
            if str(record.get("project") or "") != self.context.project_id:
                raise MemoryAccessError("memory operation is not permitted")
            audience_type = str(record.get("audience_type") or "")
            if audience_type == "personal":
                self._require_private()
                if str(record.get("audience_id") or "") != self.context.principal_id:
                    raise MemoryAccessError("memory operation is not permitted")
            elif (
                audience_type,
                str(record.get("audience_id") or ""),
            ) not in self.context.readable_audiences:
                raise MemoryAccessError("memory audience operation is not permitted")
            if str(record.get("status") or "") != "expired":
                raise MemoryAccessError("memory is not expired")
            self._check_revision(record, expected_revision)
            now = time.time()
            self._store.db.execute(
                "UPDATE memories SET status = 'active', updated_at = ?, "
                "last_used_at = ?, revision = revision + 1 WHERE memory_id = ?",
                (now, now, memory_id),
            )
            record["status"] = "active"
            record["updated_at"] = now
            record["last_used_at"] = now
            record["revision"] = int(record.get("revision") or 0) + 1
            record["ts"] = record["created_at"]
            return record

    def list_grants(self, memory_id: str) -> list[dict[str, Any]]:
        """Return active read grants for a memory owned by this principal."""
        self._owned(memory_id)
        rows = self._store.db.execute(
            "SELECT grant_id, memory_id, memory_revision, "
            "grantee_principal_id, permission, status, revision, created_at "
            "FROM memory_grants WHERE memory_id = ? AND granted_by = ? "
            "AND status = 'active' ORDER BY created_at, grant_id",
            (memory_id, self.context.principal_id),
        ).fetchall()
        return [dict(row) for row in rows]

    def share(
        self, memory_id: str, grantee_principal_id: str, *, expected_revision: int
    ) -> str:
        """Grant read-only access to precisely the owner's confirmed revision."""
        grantee = _identifier(grantee_principal_id, "grantee_principal_id")
        if grantee == self.context.principal_id:
            raise ValueError("self-sharing is not required")
        with _write(self._store):
            self._check_revision(self._owned(memory_id), expected_revision)
            existing = self._store.db.execute(
                "SELECT grant_id FROM memory_grants WHERE memory_id = ? "
                "AND memory_revision = ? AND grantee_principal_id = ? "
                "AND status = 'active'",
                (memory_id, expected_revision, grantee),
            ).fetchone()
            if existing is not None:
                return str(existing["grant_id"])
            grant_id = uuid.uuid4().hex
            self._store.db.execute(
                "INSERT INTO memory_grants(grant_id, memory_id, memory_revision, "
                "grantee_principal_id, permission, granted_by, status, created_at) "
                "VALUES (?, ?, ?, ?, 'read', ?, 'active', ?)",
                (
                    grant_id,
                    memory_id,
                    expected_revision,
                    grantee,
                    self.context.principal_id,
                    time.time(),
                ),
            )
        return grant_id

    def revoke(self, memory_id: str, grant_id: str) -> None:
        with _write(self._store):
            self._owned(memory_id)
            row = self._store.db.execute(
                "SELECT status FROM memory_grants WHERE grant_id = ? "
                "AND memory_id = ? AND granted_by = ?",
                (grant_id, memory_id, self.context.principal_id),
            ).fetchone()
            if row is None:
                raise MemoryAccessError("grant operation is not permitted")
            self._store.db.execute(
                "UPDATE memory_grants SET status = 'revoked', "
                "revision = revision + 1, revoked_at = ? "
                "WHERE grant_id = ? AND status = 'active'",
                (time.time(), grant_id),
            )


def map_legacy_owner(
    store: MemoryStore, *, legacy_owner: str, principal_id: str, project_id: str
) -> int:
    """Explicit trusted migration, after an administrator verifies the mapping.

    Never expose this function as a normal user/tool operation. It does not
    infer identity from an OS login, copy records, or create sharing grants.
    Empty/unknown legacy owners remain quarantined from scoped reads.
    """
    legacy_owner = _identifier(legacy_owner, "legacy_owner")
    principal_id = _identifier(principal_id, "principal_id")
    project_id = _identifier(project_id, "project_id")
    with _write(store):
        cursor = store.db.execute(
            "UPDATE memories SET owner_id = ?, audience_type = 'personal', "
            "audience_id = ?, revision = revision + 1, updated_at = ? "
            "WHERE owner = ? AND project = ? AND audience_type = 'legacy' "
            "AND (owner_id IS NULL OR owner_id = '')",
            (principal_id, principal_id, time.time(), legacy_owner, project_id),
        )
        return cursor.rowcount
