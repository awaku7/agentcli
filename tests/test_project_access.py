from __future__ import annotations

import pytest

from uagent.runtime.memory_access import MemoryAccessError
from uagent.runtime.memory_store import MemoryStore
from uagent.runtime.project_access import ProjectAccessPolicy, ProjectMemoryService


def test_project_membership_is_server_side_and_role_bound(tmp_path) -> None:
    store = MemoryStore(tmp_path / "memory.sqlite3")
    policy = ProjectAccessPolicy(store, admin_principals=frozenset({"root"}))

    policy.set_membership("root", "demo", "alice", "editor")
    policy.set_membership("root", "demo", "bob", "viewer")

    assert policy.can_access("alice", "demo", "editor")
    assert policy.can_access("bob", "demo", "viewer")
    assert not policy.can_access("bob", "demo", "editor")
    assert not policy.can_access("alice", "other", "viewer")
    assert policy.bind_room("root", "demo", "room-x") is True
    assert policy.room_project("room-x") == "demo"
    revision_before = store.db.execute(
        "SELECT revision FROM room_projects WHERE room_id = ?", ("room-x",)
    ).fetchone()["revision"]
    assert policy.bind_room("root", "demo", "room-x") is False
    revision_after = store.db.execute(
        "SELECT revision FROM room_projects WHERE room_id = ?", ("room-x",)
    ).fetchone()["revision"]
    assert revision_after == revision_before
    policy.require_room_binding("demo", "room-x")
    with pytest.raises(MemoryAccessError):
        policy.require_access("alice", "other")
    store.close()


def test_project_editor_can_delete_only_own_memory(tmp_path) -> None:
    store = MemoryStore(tmp_path / "memory.sqlite3")
    policy = ProjectAccessPolicy(store, admin_principals=frozenset({"root"}))
    policy.set_membership("root", "demo", "alice", "admin")
    policy.set_membership("root", "demo", "bob", "editor")
    alice = ProjectMemoryService(store, policy, principal_id="alice", project_id="demo")
    bob = ProjectMemoryService(store, policy, principal_id="bob", project_id="demo")
    alice_record = alice.append("admin record")
    bob_record = bob.append("editor record")

    # Updates stay role-only, as on the room shelf: an editor may
    # update another member's record.
    updated = bob.update(alice_record["memory_id"], "editor edit", expected_revision=1)
    assert updated["note"] == "editor edit"

    with pytest.raises(MemoryAccessError, match="project memory delete"):
        bob.forget(alice_record["memory_id"], expected_revision=2)
    # The refused delete leaves the record in place.
    assert {item["memory_id"] for item in bob.records()} == {
        alice_record["memory_id"],
        bob_record["memory_id"],
    }

    bob.forget(bob_record["memory_id"], expected_revision=1)
    # An admin may delete another member's record.
    alice.forget(alice_record["memory_id"], expected_revision=2)
    assert bob.records() == []
    store.close()


def test_project_membership_cannot_remove_last_admin(tmp_path) -> None:
    store = MemoryStore(tmp_path / "memory.sqlite3")
    policy = ProjectAccessPolicy(store, admin_principals=frozenset({"root"}))
    policy.set_membership("root", "demo", "alice", "admin")

    with pytest.raises(MemoryAccessError, match="last project admin"):
        policy.revoke_membership("alice", "demo", "alice")
    store.close()
