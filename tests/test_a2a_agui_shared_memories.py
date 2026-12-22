"""AG-UI project-shared and room memory endpoints: Memory V3 over A2A.

The Web server's project-shared surface
(``/api/projects/{project_id}/memories``) and room surface
(``/api/rooms/{room_id}/memories``) under the same configured
principal as the personal shelf (``UAGENT_A2A_MEMORY_PRINCIPAL``).
These tests pin the A2A-side surface: the routes exist only when
a principal is configured, the project is the server binding (a
path project that is not the binding is refused), access checks
are the policy layer's own (project membership roles, room
binding, room membership roles, private-room ownership), revision
conflicts are 409, and the Web shapes are carried in this server's
AIP-193 error body. Every test runs against a throwaway store
under ``tmp_path``; the real user memory is never touched.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from uagent.a2a import server
from uagent.a2a.task_store import InMemoryTaskStore
from uagent.auth.credential_store import InMemoryCredentialStore
from uagent.runtime.memory_store import open_memory_store
from uagent.runtime.project_access import ProjectAccessPolicy, ProjectMemoryService
from uagent.runtime.room_access import RoomAccessPolicy, RoomMemoryService

# Assembled dynamically: a credential-shaped literal in this file
# would be redacted on write (same reason as test_a2a_agui_ops.py).
TOKEN = "agui-" + "shared-memories-test-token"

PRINCIPAL = "alice"
OTHER = "bob"
PROJECT = "app"
ROOM = "room-1"
PRIVATE_ROOM = "private-alice"
OTHERS_PRIVATE_ROOM = "private-bob"


async def _allow_auth():
    return {"subject": "test"}


@pytest.fixture(autouse=True)
def _isolated_memory_store(monkeypatch, tmp_path):
    """Point the memory layer at a throwaway SQLite store + binding."""
    monkeypatch.setenv("UAGENT_MEMORY_BACKEND", "sqlite")
    monkeypatch.setenv("UAGENT_MEMORY_DB", str(tmp_path / "memory.sqlite3"))
    monkeypatch.setenv("UAGENT_MEMORY_PROJECT", PROJECT)


def _serve(
    monkeypatch: pytest.MonkeyPatch, *, gate: bool = True, principal=PRINCIPAL
) -> TestClient:
    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1" if gate else "0")
    if principal is None:
        monkeypatch.delenv("UAGENT_A2A_MEMORY_PRINCIPAL", raising=False)
    else:
        monkeypatch.setenv("UAGENT_A2A_MEMORY_PRINCIPAL", principal)
    monkeypatch.setattr(server, "require_bearer_auth", _allow_auth)
    monkeypatch.setattr(server, "_build_task_store", InMemoryTaskStore)
    app = server.build_app(credential_store=object(), sandbox_required=False)
    return TestClient(app)


def _grant_membership(tmp_path, principal=PRINCIPAL, *, role="editor", project=PROJECT):
    """Seed one project membership directly, as an operator would."""
    store = open_memory_store(str(tmp_path / "memory.sqlite3"))
    try:
        policy = ProjectAccessPolicy(store, admin_principals=frozenset({"root"}))
        policy.set_membership("root", project, principal, role)
    finally:
        store.close()


def _bind_room(tmp_path, *, project=PROJECT, room=ROOM):
    """Bind a room to the bound project directly, as an operator would."""
    store = open_memory_store(str(tmp_path / "memory.sqlite3"))
    try:
        policy = ProjectAccessPolicy(store, admin_principals=frozenset({"root"}))
        policy.bind_room("root", project, room)
    finally:
        store.close()


def _grant_room_membership(tmp_path, principal=PRINCIPAL, *, role="editor", room=ROOM):
    """Seed one room membership directly, as an operator would."""
    store = open_memory_store(str(tmp_path / "memory.sqlite3"))
    try:
        policy = RoomAccessPolicy(store, admin_principals=frozenset({"root"}))
        policy.set_membership("root", room, principal, role)
    finally:
        store.close()


def _seed_room(tmp_path, principal=PRINCIPAL, *, role="editor", room=ROOM):
    _grant_membership(tmp_path, principal)
    _bind_room(tmp_path, room=room)
    _grant_room_membership(tmp_path, principal, role=role, room=room)


def _create_private_room(tmp_path, owner, room, *, project_role="editor"):
    """Seed a private room owned by ``owner``, bound to the project."""
    _grant_membership(tmp_path, owner, role=project_role)
    store = open_memory_store(str(tmp_path / "memory.sqlite3"))
    try:
        RoomAccessPolicy(store).create_private_room(
            owner, room, project_id=PROJECT, session_id=f"session-{room}"
        )
    finally:
        store.close()


def _add_project(client: TestClient, note: str) -> dict:
    response = client.post(f"/agui/projects/{PROJECT}/memories", json={"note": note})
    assert response.status_code == 200
    return response.json()["memory"]


def _add_room(client: TestClient, note: str, room: str = ROOM) -> dict:
    response = client.post(f"/agui/rooms/{room}/memories", json={"note": note})
    assert response.status_code == 200
    return response.json()["memory"]


# --- registration is fail-closed ----------------------------------------------


def test_shared_routes_do_not_exist_without_a_configured_principal(
    monkeypatch, tmp_path
) -> None:
    _seed_room(tmp_path)
    client = _serve(monkeypatch, principal=None)

    base = f"/agui/projects/{PROJECT}/memories"
    assert client.get(base).status_code == 404
    assert client.post(base, json={"note": "x"}).status_code == 404
    assert client.put(f"{base}/some-id", json={"note": "x"}).status_code == 404
    assert (
        client.request(
            "DELETE", f"{base}/some-id", json={"expected_revision": 1}
        ).status_code
        == 404
    )
    room_base = f"/agui/rooms/{ROOM}/memories"
    assert client.get(room_base).status_code == 404
    assert client.post(room_base, json={"note": "x"}).status_code == 404
    assert client.put(f"{room_base}/some-id", json={"note": "x"}).status_code == 404
    # The local-shelf surface is unaffected by the missing principal.
    assert client.get("/agui/memories").status_code == 200


def test_shared_routes_do_not_exist_with_the_gate_off(monkeypatch, tmp_path) -> None:
    _seed_room(tmp_path)
    client = _serve(monkeypatch, gate=False)

    assert client.get(f"/agui/projects/{PROJECT}/memories").status_code == 404
    assert client.get(f"/agui/rooms/{ROOM}/memories").status_code == 404


# --- project memories ------------------------------------------------------------


def test_project_memory_crud_round_trip(monkeypatch, tmp_path) -> None:
    _grant_membership(tmp_path)
    client = _serve(monkeypatch)

    created = _add_project(client, "project note v1")
    memory_id = created["memory_id"]
    assert created["revision"] == 1

    listed = client.get(f"/agui/projects/{PROJECT}/memories").json()
    assert listed["ok"] is True
    assert [item["memory_id"] for item in listed["memories"]] == [memory_id]

    # The project shelf is not the personal shelf.
    personal = client.get("/agui/me/memories").json()["memories"]
    assert [item["memory_id"] for item in personal] == []

    updated = client.put(
        f"/agui/projects/{PROJECT}/memories/{memory_id}",
        json={"note": "project note v2", "expected_revision": 1},
    )
    assert updated.status_code == 200
    assert updated.json()["memory"]["note"] == "project note v2"
    assert updated.json()["memory"]["revision"] == 2

    deleted = client.request(
        "DELETE",
        f"/agui/projects/{PROJECT}/memories/{memory_id}",
        json={"expected_revision": 2},
    )
    assert deleted.status_code == 200
    assert deleted.json() == {"ok": True}
    assert client.get(f"/agui/projects/{PROJECT}/memories").json()["memories"] == []


def test_project_membership_missing_surfaces_the_store_refusal(
    monkeypatch, tmp_path
) -> None:
    client = _serve(monkeypatch)

    response = client.get(f"/agui/projects/{PROJECT}/memories")
    assert response.status_code == 403
    error = response.json()["error"]
    assert error["status"] == "PERMISSION_DENIED"
    assert error["message"] == "project access is not permitted"

    created = client.post(f"/agui/projects/{PROJECT}/memories", json={"note": "x"})
    assert created.status_code == 403


def test_project_viewer_reads_but_cannot_write(monkeypatch, tmp_path) -> None:
    _grant_membership(tmp_path, role="viewer")
    client = _serve(monkeypatch)

    assert client.get(f"/agui/projects/{PROJECT}/memories").json() == {
        "ok": True,
        "memories": [],
    }
    response = client.post(f"/agui/projects/{PROJECT}/memories", json={"note": "x"})
    assert response.status_code == 403
    assert response.json()["error"]["message"] == "project access is not permitted"


def test_project_path_must_match_the_server_binding(monkeypatch, tmp_path) -> None:
    _grant_membership(tmp_path)
    _grant_membership(tmp_path, project="elsewhere")
    client = _serve(monkeypatch)

    # Even with a membership in the other project, the path project
    # is refused: the server binding decides, not the request.
    response = client.get("/agui/projects/elsewhere/memories")
    assert response.status_code == 403
    assert response.json()["error"]["message"] == (
        "project is not bound to this server context"
    )


def test_project_identity_comes_from_configuration_not_the_request(
    monkeypatch, tmp_path
) -> None:
    _grant_membership(tmp_path)
    client = _serve(monkeypatch)

    created = client.post(
        f"/agui/projects/{PROJECT}/memories",
        json={"note": "ours", "project_id": "elsewhere", "principal_id": OTHER},
    )
    assert created.status_code == 200
    memory_id = created.json()["memory"]["memory_id"]
    listed = client.get(f"/agui/projects/{PROJECT}/memories").json()["memories"]
    assert [item["memory_id"] for item in listed] == [memory_id]


def test_project_stale_revision_is_a_conflict(monkeypatch, tmp_path) -> None:
    _grant_membership(tmp_path)
    client = _serve(monkeypatch)
    memory_id = _add_project(client, "version one")["memory_id"]
    assert (
        client.put(
            f"/agui/projects/{PROJECT}/memories/{memory_id}",
            json={"note": "version two", "expected_revision": 1},
        ).status_code
        == 200
    )

    stale = client.put(
        f"/agui/projects/{PROJECT}/memories/{memory_id}",
        json={"note": "version three", "expected_revision": 1},
    )
    assert stale.status_code == 409
    assert stale.json()["error"]["status"] == "ABORTED"

    stale_delete = client.request(
        "DELETE",
        f"/agui/projects/{PROJECT}/memories/{memory_id}",
        json={"expected_revision": 1},
    )
    assert stale_delete.status_code == 409
    items = client.get(f"/agui/projects/{PROJECT}/memories").json()["memories"]
    assert items[0]["note"] == "version two"


def test_project_editor_cannot_delete_another_principals_record(
    monkeypatch, tmp_path
) -> None:
    _grant_membership(tmp_path)
    _grant_membership(tmp_path, OTHER, role="editor")
    # Seed the other principal's project record directly, through
    # the same service the Web routes use.
    store = open_memory_store(str(tmp_path / "memory.sqlite3"))
    try:
        service = ProjectMemoryService(
            store,
            ProjectAccessPolicy(store, admin_principals=frozenset({"root"})),
            principal_id=OTHER,
            project_id=PROJECT,
        )
        others = service.append("bob's project note")
    finally:
        store.close()
    client = _serve(monkeypatch)

    refused = client.request(
        "DELETE",
        f"/agui/projects/{PROJECT}/memories/{others['memory_id']}",
        json={"expected_revision": others["revision"]},
    )
    assert refused.status_code == 403
    assert (
        refused.json()["error"]["message"] == "project memory delete is not permitted"
    )
    # The refused delete leaves the record in place.
    listed = client.get(f"/agui/projects/{PROJECT}/memories").json()["memories"]
    assert [item["memory_id"] for item in listed] == [others["memory_id"]]

    # An editor may delete its own record.
    own = _add_project(client, "alice's project note")
    deleted = client.request(
        "DELETE",
        f"/agui/projects/{PROJECT}/memories/{own['memory_id']}",
        json={"expected_revision": own["revision"]},
    )
    assert deleted.status_code == 200
    assert deleted.json() == {"ok": True}

    # A project admin may delete another principal's record.
    _grant_membership(tmp_path, role="admin")
    deleted = client.request(
        "DELETE",
        f"/agui/projects/{PROJECT}/memories/{others['memory_id']}",
        json={"expected_revision": others["revision"]},
    )
    assert deleted.status_code == 200
    assert client.get(f"/agui/projects/{PROJECT}/memories").json()["memories"] == []


# --- room memories -----------------------------------------------------------------


def test_room_memory_crud_round_trip(monkeypatch, tmp_path) -> None:
    _seed_room(tmp_path)
    client = _serve(monkeypatch)

    created = _add_room(client, "room note v1")
    memory_id = created["memory_id"]
    assert created["revision"] == 1

    listed = client.get(f"/agui/rooms/{ROOM}/memories").json()
    assert listed["ok"] is True
    assert [item["memory_id"] for item in listed["memories"]] == [memory_id]

    updated = client.put(
        f"/agui/rooms/{ROOM}/memories/{memory_id}",
        json={"note": "room note v2", "expected_revision": 1},
    )
    assert updated.status_code == 200
    assert updated.json()["memory"]["note"] == "room note v2"
    assert updated.json()["memory"]["revision"] == 2

    # An editor may delete its own record.
    deleted = client.request(
        "DELETE",
        f"/agui/rooms/{ROOM}/memories/{memory_id}",
        json={"expected_revision": 2},
    )
    assert deleted.status_code == 200
    assert deleted.json() == {"ok": True}
    assert client.get(f"/agui/rooms/{ROOM}/memories").json()["memories"] == []


def test_room_non_participant_is_refused(monkeypatch, tmp_path) -> None:
    # Project membership and the room binding exist, but the
    # configured principal has no room membership.
    _grant_membership(tmp_path)
    _bind_room(tmp_path)
    client = _serve(monkeypatch)

    response = client.get(f"/agui/rooms/{ROOM}/memories")
    assert response.status_code == 403
    assert response.json()["error"]["message"] == "room memory read is not permitted"

    created = client.post(f"/agui/rooms/{ROOM}/memories", json={"note": "x"})
    assert created.status_code == 403
    assert created.json()["error"]["message"] == "room memory write is not permitted"


def test_room_member_reads_but_cannot_write(monkeypatch, tmp_path) -> None:
    _seed_room(tmp_path, role="member")
    client = _serve(monkeypatch)

    assert client.get(f"/agui/rooms/{ROOM}/memories").json() == {
        "ok": True,
        "memories": [],
    }
    response = client.post(f"/agui/rooms/{ROOM}/memories", json={"note": "x"})
    assert response.status_code == 403
    assert response.json()["error"]["message"] == "room memory write is not permitted"


def test_room_editor_cannot_delete_another_principals_record(
    monkeypatch, tmp_path
) -> None:
    _seed_room(tmp_path)
    _grant_room_membership(tmp_path, OTHER, role="editor")
    # Seed the other principal's room record directly, through the
    # same service the Web routes use.
    store = open_memory_store(str(tmp_path / "memory.sqlite3"))
    try:
        service = RoomMemoryService(
            store,
            RoomAccessPolicy(store, admin_principals=frozenset({"root"})),
            principal_id=OTHER,
            project_id=PROJECT,
            room_id=ROOM,
        )
        others = service.append("bob's room note")
    finally:
        store.close()
    client = _serve(monkeypatch)

    refused = client.request(
        "DELETE",
        f"/agui/rooms/{ROOM}/memories/{others['memory_id']}",
        json={"expected_revision": others["revision"]},
    )
    assert refused.status_code == 403
    assert refused.json()["error"]["message"] == "room memory delete is not permitted"

    # A room admin may delete another principal's record.
    _grant_room_membership(tmp_path, role="admin")
    deleted = client.request(
        "DELETE",
        f"/agui/rooms/{ROOM}/memories/{others['memory_id']}",
        json={"expected_revision": others["revision"]},
    )
    assert deleted.status_code == 200
    assert client.get(f"/agui/rooms/{ROOM}/memories").json()["memories"] == []


def test_room_must_be_bound_to_the_bound_project(monkeypatch, tmp_path) -> None:
    # Memberships exist at both levels, but the room is not bound
    # to the server's project.
    _grant_membership(tmp_path)
    _grant_room_membership(tmp_path)
    client = _serve(monkeypatch)

    response = client.get(f"/agui/rooms/{ROOM}/memories")
    assert response.status_code == 403
    assert response.json()["error"]["message"] == "room is not bound to this project"


def test_private_room_is_owner_only(monkeypatch, tmp_path) -> None:
    _create_private_room(tmp_path, PRINCIPAL, PRIVATE_ROOM)
    _create_private_room(tmp_path, OTHER, OTHERS_PRIVATE_ROOM, project_role="viewer")
    client = _serve(monkeypatch)

    # The owner uses its own private room normally.
    created = _add_room(client, "private note", room=PRIVATE_ROOM)
    listed = client.get(f"/agui/rooms/{PRIVATE_ROOM}/memories").json()["memories"]
    assert [item["memory_id"] for item in listed] == [created["memory_id"]]

    # Another principal's private room is refused even though the
    # configured principal is a project editor.
    response = client.get(f"/agui/rooms/{OTHERS_PRIVATE_ROOM}/memories")
    assert response.status_code == 403
    assert response.json()["error"]["message"] == "private room access is not permitted"


def test_room_stale_revision_is_a_conflict(monkeypatch, tmp_path) -> None:
    _seed_room(tmp_path)
    client = _serve(monkeypatch)
    memory_id = _add_room(client, "version one")["memory_id"]
    assert (
        client.put(
            f"/agui/rooms/{ROOM}/memories/{memory_id}",
            json={"note": "version two", "expected_revision": 1},
        ).status_code
        == 200
    )

    stale = client.put(
        f"/agui/rooms/{ROOM}/memories/{memory_id}",
        json={"note": "version three", "expected_revision": 1},
    )
    assert stale.status_code == 409
    assert stale.json()["error"]["status"] == "ABORTED"
    items = client.get(f"/agui/rooms/{ROOM}/memories").json()["memories"]
    assert items[0]["note"] == "version two"


# --- backend requirement and auth ---------------------------------------------------


def test_jsonl_backend_surfaces_the_web_stores_failure(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("UAGENT_MEMORY_BACKEND", "jsonl")
    monkeypatch.setenv("UAGENT_MEMORY_FILE", str(tmp_path / "memory.jsonl"))
    _seed_room(tmp_path)
    client = _serve(monkeypatch)

    for url in (f"/agui/projects/{PROJECT}/memories", f"/agui/rooms/{ROOM}/memories"):
        response = client.get(url)
        assert response.status_code == 500
        error = response.json()["error"]
        assert error["status"] == "INTERNAL"
        assert error["message"] == "Memory V3 Web API requires SQLite memory"


def test_shared_routes_require_the_bearer_token(monkeypatch, tmp_path) -> None:
    _seed_room(tmp_path)
    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1")
    monkeypatch.setenv("UAGENT_A2A_MEMORY_PRINCIPAL", PRINCIPAL)
    monkeypatch.setenv("UAGENT_A2A_TOKEN", TOKEN)
    monkeypatch.setattr(server, "_build_task_store", InMemoryTaskStore)
    client = TestClient(
        server.build_app(
            credential_store=InMemoryCredentialStore(), sandbox_required=False
        )
    )

    assert client.get(f"/agui/projects/{PROJECT}/memories").status_code == 401
    assert client.get(f"/agui/rooms/{ROOM}/memories").status_code == 401
    assert (
        client.post(f"/agui/rooms/{ROOM}/memories", json={"note": "x"}).status_code
        == 401
    )
    authorized = client.get(
        f"/agui/projects/{PROJECT}/memories",
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert authorized.status_code == 200
