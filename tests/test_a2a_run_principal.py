"""A2A run identity under a configured memory principal.

PR #798 exposed the Memory V3 personal shelf over the AG-UI
endpoints under ``UAGENT_A2A_MEMORY_PRINCIPAL``; these tests pin the
run-side counterpart: agent runs started through the A2A server run
as that principal (scoped turn, V3 personal shelf for recall and
marked-note saves), and with the setting unset they keep the exact
local identity and legacy shelf they have always had. Preparation
refusals (no SQLite backend, no project binding, no membership)
fail the run before it starts, mirroring how the Web side refuses a
scoped turn it cannot establish. Every test runs against a
throwaway store under ``tmp_path``; the real user memory is never
touched.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from uagent.a2a import engine
from uagent.a2a.run_identity import (
    RUN_PRINCIPAL_AUTHN_KIND,
    A2ARunIdentityError,
    a2a_run_turn_context,
    call_with_a2a_run_turn,
)
from uagent.runtime.enterprise_identity import (
    GroupPolicyAssignments,
    register_directory_group_policy_adapter,
)
from uagent.runtime.identity_context import (
    IdentityContext,
    TurnContext,
    bind_turn_context,
    get_current_turn_context,
)
from uagent.runtime.memory_access import MemoryAccessContext, ScopedMemoryStore
from uagent.runtime.memory_marker import save_memory_marker
from uagent.runtime.memory_projection import prepare_memory_projection
from uagent.runtime.memory_store import open_memory_store
from uagent.runtime.project_access import ProjectAccessPolicy
from uagent.runtime.room_access import RoomAccessPolicy
from uagent.runtime.turn_context_runtime import resolved_turn_context
from uagent.tools import long_memory

PRINCIPAL = "alice"
PROJECT = "app"


@pytest.fixture(autouse=True)
def _isolated_memory_store(monkeypatch, tmp_path):
    """Point the memory layer at a throwaway SQLite store + binding."""
    monkeypatch.setenv("UAGENT_MEMORY_BACKEND", "sqlite")
    monkeypatch.setenv("UAGENT_MEMORY_DB", str(tmp_path / "memory.sqlite3"))
    monkeypatch.setenv("UAGENT_MEMORY_PROJECT", PROJECT)
    monkeypatch.setenv("UAGENT_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.delenv("UAGENT_A2A_MEMORY_PRINCIPAL", raising=False)


def _grant_membership(tmp_path, principal=PRINCIPAL, *, role="editor"):
    """Seed one project membership directly, as an operator would."""
    store = open_memory_store(str(tmp_path / "memory.sqlite3"))
    try:
        policy = ProjectAccessPolicy(store, admin_principals=frozenset({"root"}))
        policy.set_membership("root", PROJECT, principal, role)
    finally:
        store.close()


def _scoped(tmp_path, principal=PRINCIPAL) -> ScopedMemoryStore:
    store = open_memory_store(str(tmp_path / "memory.sqlite3"))
    context = MemoryAccessContext(
        principal_id=principal,
        project_id=PROJECT,
        authenticated=True,
        private_session=True,
    )
    return ScopedMemoryStore(store, context)


def _scoped_notes(tmp_path, principal=PRINCIPAL) -> list[str]:
    scoped = _scoped(tmp_path, principal)
    try:
        return [str(record.get("note") or "") for record in scoped.records()]
    finally:
        scoped._store.close()


def _configure(monkeypatch, principal=PRINCIPAL):
    monkeypatch.setenv("UAGENT_A2A_MEMORY_PRINCIPAL", principal)


# --- the unconfigured path is today's local identity, unchanged --------------


def test_unconfigured_binding_is_the_local_turn(monkeypatch, tmp_path) -> None:
    with a2a_run_turn_context(session_id="s1") as turn:
        assert get_current_turn_context() is turn
        assert turn.principal_id == "local"
        assert turn.authn_kind == "local"
        assert turn.entry_point == "a2a"
        assert turn.private_session is False
        assert turn.session_id == "s1"


def test_non_a2a_entries_stay_local_with_principal_configured(
    monkeypatch, tmp_path
) -> None:
    _configure(monkeypatch)
    _grant_membership(tmp_path)
    for entry_point in ("cli", "gui"):
        with resolved_turn_context(entry_point=entry_point) as turn:
            assert turn.principal_id == "local"
            assert turn.authn_kind == "local"


# --- the configured path scopes the turn -------------------------------------


def test_configured_binding_scopes_the_turn(monkeypatch, tmp_path) -> None:
    _configure(monkeypatch)
    _grant_membership(tmp_path)

    with a2a_run_turn_context(session_id="s1") as turn:
        assert get_current_turn_context() is turn
        assert turn.principal_id == PRINCIPAL
        assert turn.authn_kind == RUN_PRINCIPAL_AUTHN_KIND
        assert turn.entry_point == "a2a"
        assert turn.project_id == PROJECT
        assert turn.private_session is True
        assert turn.server_bound_project is True
        assert turn.session_id == "s1"
        room_id = turn.room_id

    # The turn's room is the principal's own private room, and a
    # second run reuses the same room instead of creating another.
    store = open_memory_store(str(tmp_path / "memory.sqlite3"))
    try:
        policy = RoomAccessPolicy(store)
        assert policy.private_room_owner(room_id) == PRINCIPAL
        assert policy.is_private_room_for(PRINCIPAL, room_id)
    finally:
        store.close()
    with a2a_run_turn_context() as again:
        assert again.room_id == room_id


def test_call_with_a2a_run_turn_binds_for_the_call(monkeypatch, tmp_path) -> None:
    _configure(monkeypatch)
    _grant_membership(tmp_path)

    seen = call_with_a2a_run_turn(lambda: get_current_turn_context())
    assert seen is not None
    assert seen.principal_id == PRINCIPAL
    assert get_current_turn_context() is None


# --- preparation refusals fail before the run starts -------------------------


def test_configured_binding_requires_membership(monkeypatch, tmp_path) -> None:
    _configure(monkeypatch)
    with pytest.raises(A2ARunIdentityError, match="project access is not permitted"):
        with a2a_run_turn_context():
            pass


def test_configured_binding_requires_sqlite(monkeypatch, tmp_path) -> None:
    _configure(monkeypatch)
    _grant_membership(tmp_path)
    monkeypatch.setenv("UAGENT_MEMORY_BACKEND", "jsonl")
    with pytest.raises(A2ARunIdentityError, match="SQLite"):
        with a2a_run_turn_context():
            pass


def test_configured_binding_requires_project_binding(monkeypatch, tmp_path) -> None:
    _configure(monkeypatch)
    _grant_membership(tmp_path)
    monkeypatch.delenv("UAGENT_MEMORY_PROJECT")
    monkeypatch.setattr(
        "uagent.a2a.agui_me_memories.resolve_server_workspace_project",
        lambda: "",
    )
    with pytest.raises(A2ARunIdentityError, match="server project binding is required"):
        with a2a_run_turn_context():
            pass


def test_run_once_surfaces_preparation_refusal(monkeypatch, tmp_path) -> None:
    _configure(monkeypatch)
    monkeypatch.setenv("UAGENT_A2A_ENGINE", "echo")

    _message, error = engine.run_once(user_text="hello", task_id="t1")
    assert error is not None
    assert error["code"] == "FAILED_PRECONDITION"
    assert "project access is not permitted" in error["message"]

    _grant_membership(tmp_path)
    message, error = engine.run_once(user_text="hello", task_id="t1")
    assert error is None
    assert "ECHO: hello" in str(message.get("content") or "")


# --- the end-to-end memory flow ----------------------------------------------


def test_run_memory_flow_lands_in_the_v3_shelf(monkeypatch, tmp_path) -> None:
    _configure(monkeypatch)
    _grant_membership(tmp_path)

    # One legacy note and one V3 note, both about the same topic.
    assert long_memory.save_long_memory("deployment uses legacy shelf")["saved"]
    scoped = _scoped(tmp_path)
    try:
        scoped.append("deployment uses v3 shelf")
    finally:
        scoped._store.close()

    with a2a_run_turn_context():
        # The run's own checked save path (the remember: marker).
        result = save_memory_marker("remember: deployment marker note")
        assert result is not None and result["saved"]

        snapshot = prepare_memory_projection(
            [{"role": "user", "content": "what do we know about deployment?"}],
            SimpleNamespace(),
        )

    # The marker save landed in the principal's V3 shelf...
    notes = _scoped_notes(tmp_path)
    assert "deployment uses v3 shelf" in notes
    assert "deployment marker note" in notes
    # ...as a personal row owned by the principal, not as a legacy
    # (owner-less) row: the shelves share one table, told apart by
    # exactly these columns.
    store = open_memory_store(str(tmp_path / "memory.sqlite3"))
    try:
        rows = {
            str(row["note"]): (str(row["owner_id"] or ""), str(row["audience_type"]))
            for row in store.db.execute(
                "SELECT note, owner_id, audience_type FROM memories"
            ).fetchall()
        }
    finally:
        store.close()
    assert rows["deployment marker note"] == (PRINCIPAL, "personal")
    assert rows["deployment uses legacy shelf"] == ("", "legacy")

    # And the run's recall projects the V3 shelf, never the legacy one.
    assert snapshot is not None
    evidence = snapshot.evidence_content
    assert "deployment uses v3 shelf" in evidence
    assert "deployment marker note" in evidence
    assert "deployment uses legacy shelf" not in evidence


def test_run_memory_flow_unconfigured_uses_the_legacy_shelf(
    monkeypatch, tmp_path
) -> None:
    _grant_membership(tmp_path)
    scoped = _scoped(tmp_path)
    try:
        scoped.append("deployment uses v3 shelf")
    finally:
        scoped._store.close()

    with a2a_run_turn_context():
        result = save_memory_marker("remember: deployment marker note")
        assert result is not None and result["saved"]
        snapshot = prepare_memory_projection(
            [{"role": "user", "content": "what do we know about deployment?"}],
            SimpleNamespace(),
        )

    legacy_notes = [
        str(record.get("note") or "")
        for record in long_memory.load_long_memory_records()
    ]
    assert "deployment marker note" in legacy_notes
    assert "deployment marker note" not in _scoped_notes(tmp_path)

    assert snapshot is not None
    evidence = snapshot.evidence_content
    assert "deployment marker note" in evidence
    assert "deployment uses v3 shelf" not in evidence


# --- room creation never creates or widens project memberships --------------


def _membership_row(tmp_path, principal):
    """(role, revision, granted_by) of one project membership, or None."""
    store = open_memory_store(str(tmp_path / "memory.sqlite3"))
    try:
        row = store.db.execute(
            "SELECT role, revision, granted_by FROM project_memberships "
            "WHERE project_id = ? AND principal_id = ? AND status = 'active'",
            (PROJECT, principal),
        ).fetchone()
        return tuple(row) if row is not None else None
    finally:
        store.close()


def test_configured_local_principal_keeps_its_project_role(
    monkeypatch, tmp_path
) -> None:
    _configure(monkeypatch, "local")
    _grant_membership(tmp_path, "local", role="viewer")
    before = _membership_row(tmp_path, "local")
    assert before is not None and before[0] == "viewer"

    with a2a_run_turn_context(session_id="s1") as turn:
        assert turn.principal_id == "local"
        assert turn.authn_kind == RUN_PRINCIPAL_AUTHN_KIND
        room_id = turn.room_id

    # create_private_room's single-user path would upsert an editor
    # membership for the literal "local" principal; a configured run
    # must leave the operator's viewer grant exactly as granted, so
    # editor-only writes stay refused for this principal.
    assert _membership_row(tmp_path, "local") == before
    store = open_memory_store(str(tmp_path / "memory.sqlite3"))
    try:
        policy = ProjectAccessPolicy(store)
        assert not policy.can_access("local", PROJECT, "editor")
        assert RoomAccessPolicy(store).private_room_owner(room_id) == "local"
    finally:
        store.close()


def test_configured_principal_keeps_a_viewer_grant(monkeypatch, tmp_path) -> None:
    _configure(monkeypatch)
    _grant_membership(tmp_path, role="viewer")
    before = _membership_row(tmp_path, PRINCIPAL)

    with a2a_run_turn_context():
        pass

    assert _membership_row(tmp_path, PRINCIPAL) == before


def test_configured_admin_without_membership_gets_no_membership_row(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setenv("UAGENT_ADMIN_PRINCIPALS", "local")
    _configure(monkeypatch, "local")
    assert _membership_row(tmp_path, "local") is None

    # A global admin passes the membership check without a row; room
    # creation must not materialize one behind the operator's back.
    with a2a_run_turn_context(session_id="s1") as turn:
        room_id = turn.room_id

    assert _membership_row(tmp_path, "local") is None
    store = open_memory_store(str(tmp_path / "memory.sqlite3"))
    try:
        assert RoomAccessPolicy(store).private_room_owner(room_id) == "local"
    finally:
        store.close()


# --- directory-policy memberships survive a configured run -------------------

OTHER_PROJECT = "other-project"
SHARED_ROOM = "shared-room"


class _DirectoryPolicy:
    """Map the engineering group to both projects and the shared room."""

    def map_groups(self, identity, groups):
        assert groups == ("engineering",)
        return GroupPolicyAssignments(
            project_ids=(PROJECT, OTHER_PROJECT),
            room_roles=((SHARED_ROOM, "editor"),),
        )


def _seed_directory_memberships(tmp_path) -> None:
    """Give the principal directory-policy memberships, as a sync would."""
    store = open_memory_store(str(tmp_path / "memory.sqlite3"))
    try:
        policy = ProjectAccessPolicy(store, admin_principals=frozenset({"root"}))
        policy.set_membership("root", PROJECT, "root", "admin")
        policy.set_membership("root", OTHER_PROJECT, "root", "admin")
        policy.bind_room("root", PROJECT, SHARED_ROOM)
        policy.sync_directory_policy(
            IdentityContext(PRINCIPAL, True, "windows_ad", groups=("engineering",))
        )
        assert policy.membership(PRINCIPAL, PROJECT) is not None
        assert policy.membership(PRINCIPAL, OTHER_PROJECT) is not None
    finally:
        store.close()


def _directory_memberships(tmp_path):
    """(project rows, room rows) still active for the principal."""
    store = open_memory_store(str(tmp_path / "memory.sqlite3"))
    try:
        projects = {
            str(row["project_id"])
            for row in store.db.execute(
                "SELECT project_id FROM project_memberships "
                "WHERE principal_id = ? AND status = 'active' "
                "AND granted_by = 'directory-policy'",
                (PRINCIPAL,),
            ).fetchall()
        }
        rooms = {
            str(row["room_id"])
            for row in store.db.execute(
                "SELECT room_id FROM room_memberships "
                "WHERE principal_id = ? AND status = 'active' "
                "AND granted_by = 'directory-policy'",
                (PRINCIPAL,),
            ).fetchall()
        }
        return projects, rooms
    finally:
        store.close()


def test_configured_run_projection_keeps_directory_memberships(
    monkeypatch, tmp_path
) -> None:
    _configure(monkeypatch)
    register_directory_group_policy_adapter(_DirectoryPolicy())
    try:
        _seed_directory_memberships(tmp_path)
        scoped = _scoped(tmp_path)
        try:
            scoped.append("deployment uses v3 shelf")
        finally:
            scoped._store.close()

        with a2a_run_turn_context():
            snapshot = prepare_memory_projection(
                [{"role": "user", "content": "what do we know about deployment?"}],
                SimpleNamespace(),
            )
    finally:
        register_directory_group_policy_adapter(None)

    # The configured identity carries no verified directory groups, so
    # the run's projection must not reconcile (and thereby revoke) the
    # principal's directory-policy memberships in any project or room.
    projects, rooms = _directory_memberships(tmp_path)
    assert projects == {PROJECT, OTHER_PROJECT}
    assert rooms == {SHARED_ROOM}
    assert snapshot is not None
    assert "deployment uses v3 shelf" in snapshot.evidence_content


def test_verified_identity_projection_still_reconciles_directory_policy(
    monkeypatch, tmp_path
) -> None:
    register_directory_group_policy_adapter(_DirectoryPolicy())
    try:
        _seed_directory_memberships(tmp_path)
        # A directory-verified identity that now reports no groups has
        # genuinely left every group: reconciliation still applies.
        identity = IdentityContext(PRINCIPAL, True, "windows_ad", groups=())
        turn = TurnContext.from_identity(
            identity, project_id=PROJECT, session_id="s1", entry_point="web"
        )
        with bind_turn_context(turn, identity_context=identity):
            prepare_memory_projection(
                [{"role": "user", "content": "deployment?"}], SimpleNamespace()
            )
    finally:
        register_directory_group_policy_adapter(None)

    projects, rooms = _directory_memberships(tmp_path)
    assert projects == set()
    assert rooms == set()
