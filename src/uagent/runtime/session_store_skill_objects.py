"""Skill object instance rows. (``SessionStore`` mixin, split out of session_store.py).

PR2 of the object-oriented skills design
(docs/unimplemented/UAG_OBJECT_ORIENTED_SKILLS_DESIGN.md sections 6,
6.1, 6.2, 10): one row per SkillInstance in the namespaced
``skill_object_instances`` table. The row carries the pinned
definition snapshot, the instance's private state and its
``state_revision``.

This layer is storage only: it enforces the per-instance state size
cap and the compare-and-swap discipline (the same shape as
``agent_states``: BEGIN IMMEDIATE, revision check, conditional
UPDATE). Lifecycle policy (definition re-verification before writes,
idempotent finish) lives in ``SkillObjectRuntime``
(skill_object_runtime.py); the one lifecycle fact this layer does
enforce is the terminal-status check inside the state-save
transaction, because a check made earlier in the runtime could race
a concurrent ``finish()`` — finishing does not move
``state_revision``, so the revision CAS alone cannot detect it.
"""

from __future__ import annotations

from typing import Any
import json
import sqlite3

from .session_store_common import (
    SessionRevisionConflict,
    SessionSkillObjectNotWritable,
    SessionStoreError,
    _db_locked,
    _safe_json_dumps,
    _sanitize_value,
    _utc_now,
)

# Design section 6: one instance's serialized state is capped at
# 64KiB (initial bound). Enforced on every state write.
SKILL_OBJECT_STATE_MAX_BYTES = 64 * 1024

SKILL_OBJECT_TERMINAL_STATUSES = ("finished", "failed", "cancelled")


def _encode_skill_object_state(state: dict[str, Any]) -> str:
    """Serialize instance state, enforcing the JSON-only + size rules."""
    if not isinstance(state, dict):
        raise SessionStoreError("skill object state must be a JSON object")
    try:
        state_json = _safe_json_dumps(
            _sanitize_value(state), ensure_ascii=False, sort_keys=True
        )
    except (TypeError, ValueError) as exc:
        raise SessionStoreError("skill object state is not JSON serializable") from exc
    if len(state_json.encode("utf-8")) > SKILL_OBJECT_STATE_MAX_BYTES:
        raise SessionStoreError(
            "skill object state exceeds "
            f"{SKILL_OBJECT_STATE_MAX_BYTES} bytes when serialized"
        )
    return state_json


class _SkillObjectInstancesMixin:
    """Skill object instance persistence (definition snapshot + state).

    Mixed into ``SessionStore``; relies on its connection, lock and
    ``_execute``/``_require_session`` helpers."""

    def _fetch_skill_object_instance(self, instance_id: str) -> dict[str, Any] | None:
        row = self._execute(
            "SELECT instance_id, session_id, skill_name, skill_dir, "
            "definition_hash, definition_version, snapshot_json, state_json, "
            "state_revision, status, principal_id, room_id, created_at, "
            "updated_at, closed_at FROM skill_object_instances "
            "WHERE instance_id = ?",
            (instance_id,),
        ).fetchone()
        if row is None:
            return None
        result = dict(row)
        try:
            result["snapshot"] = json.loads(result.pop("snapshot_json"))
            result["state"] = json.loads(result.pop("state_json"))
        except (TypeError, ValueError) as exc:
            raise SessionStoreError(
                "stored skill object instance is invalid JSON"
            ) from exc
        if not isinstance(result["snapshot"], dict) or not isinstance(
            result["state"], dict
        ):
            raise SessionStoreError("stored skill object instance is malformed")
        result["state_revision"] = int(result["state_revision"])
        return result

    @_db_locked
    def insert_skill_object_instance(
        self,
        *,
        instance_id: str,
        session_id: str,
        skill_name: str,
        skill_dir: str,
        definition_hash: str,
        definition_version: str | None,
        snapshot: dict[str, Any],
        state: dict[str, Any],
        principal_id: str | None = None,
        room_id: str | None = None,
    ) -> dict[str, Any]:
        """Insert one instance row with its pinned snapshot and the
        (already validated) initial state at ``state_revision`` 1."""
        self._require_session(session_id)
        state_json = _encode_skill_object_state(state)
        try:
            snapshot_json = _safe_json_dumps(
                _sanitize_value(snapshot), ensure_ascii=False, sort_keys=True
            )
        except (TypeError, ValueError) as exc:
            raise SessionStoreError(
                "skill object snapshot is not JSON serializable"
            ) from exc
        now = _utc_now()
        self._execute(
            "INSERT INTO skill_object_instances(instance_id, session_id, "
            "skill_name, skill_dir, definition_hash, definition_version, "
            "snapshot_json, state_json, state_revision, status, principal_id, "
            "room_id, created_at, updated_at, closed_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, 'created', ?, ?, ?, ?, NULL)",
            (
                instance_id,
                session_id,
                skill_name,
                skill_dir,
                definition_hash,
                definition_version,
                snapshot_json,
                state_json,
                principal_id,
                room_id,
                now,
                now,
            ),
        )
        result = self._fetch_skill_object_instance(instance_id)
        assert result is not None  # just inserted
        return result

    @_db_locked
    def get_skill_object_instance(self, instance_id: str) -> dict[str, Any] | None:
        """Return one instance row (state/snapshot parsed), or None."""
        return self._fetch_skill_object_instance(instance_id)

    @_db_locked
    def list_skill_object_instances(self, session_id: str) -> list[dict[str, Any]]:
        """Return every instance row belonging to a session."""
        self._require_session(session_id)
        rows = self._execute(
            "SELECT instance_id FROM skill_object_instances "
            "WHERE session_id = ? ORDER BY created_at, instance_id",
            (session_id,),
        ).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            item = self._fetch_skill_object_instance(row["instance_id"])
            if item is not None:
                result.append(item)
        return result

    @_db_locked
    def save_skill_object_instance_state(
        self,
        instance_id: str,
        state: dict[str, Any],
        *,
        expected_revision: int,
    ) -> int:
        """Replace an instance's state under optimistic locking.

        Mirrors the ``agent_states`` CAS shape: BEGIN IMMEDIATE, check
        the observed revision, then a conditional UPDATE. A mismatch
        raises :class:`SessionRevisionConflict`; the stored state is
        never silently overwritten. The terminal-status check happens
        in the same transaction (and again as a predicate on the
        UPDATE): a concurrent ``finish()`` must not let a state write
        land on a finished instance, and finishing does not move
        ``state_revision``, so the revision check alone would miss
        it. A terminal instance raises
        :class:`SessionSkillObjectNotWritable`. Returns the new
        revision.
        """
        if (
            isinstance(expected_revision, bool)
            or not isinstance(expected_revision, int)
            or expected_revision < 1
        ):
            raise ValueError("expected_revision must be a positive integer")
        state_json = _encode_skill_object_state(state)
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            current = self._execute(
                "SELECT state_revision, status FROM skill_object_instances "
                "WHERE instance_id = ?",
                (instance_id,),
            ).fetchone()
            if current is None:
                raise SessionStoreError(f"unknown skill object instance: {instance_id}")
            if current["status"] in SKILL_OBJECT_TERMINAL_STATUSES:
                raise SessionSkillObjectNotWritable(
                    f"skill object instance is {current['status']} and "
                    f"read-only: {instance_id}"
                )
            current_revision = int(current["state_revision"])
            if expected_revision != current_revision:
                raise SessionRevisionConflict(
                    f"expected skill object state revision {expected_revision}, "
                    f"found {current_revision}"
                )
            next_revision = current_revision + 1
            terminal_marks = ", ".join("?" for _ in SKILL_OBJECT_TERMINAL_STATUSES)
            cursor = self._execute(
                "UPDATE skill_object_instances SET state_json = ?, "
                "state_revision = ?, updated_at = ? "
                "WHERE instance_id = ? AND state_revision = ? "
                f"AND status NOT IN ({terminal_marks})",
                (
                    state_json,
                    next_revision,
                    _utc_now(),
                    instance_id,
                    current_revision,
                    *SKILL_OBJECT_TERMINAL_STATUSES,
                ),
            )
            if cursor.rowcount != 1:
                raise SessionRevisionConflict("skill object state changed while saving")
            self._connection.execute("COMMIT")
        except Exception:
            try:
                self._connection.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        return next_revision

    @_db_locked
    def set_skill_object_instance_status(
        self, instance_id: str, status: str
    ) -> dict[str, Any]:
        """Set an instance's lifecycle status (policy lives in the
        runtime layer; this only records the transition). Entering a
        terminal status stamps ``closed_at``."""
        now = _utc_now()
        closed_at = now if status in SKILL_OBJECT_TERMINAL_STATUSES else None
        cursor = self._execute(
            "UPDATE skill_object_instances SET status = ?, updated_at = ?, "
            "closed_at = COALESCE(?, closed_at) WHERE instance_id = ?",
            (status, now, closed_at, instance_id),
        )
        if cursor.rowcount != 1:
            raise SessionStoreError(f"unknown skill object instance: {instance_id}")
        result = self._fetch_skill_object_instance(instance_id)
        assert result is not None  # just updated
        return result

    @_db_locked
    def activate_skill_object_instance(self, instance_id: str) -> dict[str, Any]:
        """Atomically transition an instance from ``created`` to
        ``active`` and return the current row.

        The transition is conditional on the stored status still
        being ``created``: a concurrent terminal transition (a
        ``finish()`` that landed while a first method call was
        executing) is never overwritten back to ``active``. When the
        condition does not hold, the row is returned unchanged so the
        caller can report the status that actually stands."""
        self._execute(
            "UPDATE skill_object_instances SET status = 'active', "
            "updated_at = ? WHERE instance_id = ? AND status = 'created'",
            (_utc_now(), instance_id),
        )
        result = self._fetch_skill_object_instance(instance_id)
        if result is None:
            raise SessionStoreError(f"unknown skill object instance: {instance_id}")
        return result
