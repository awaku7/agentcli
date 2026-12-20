"""AG-UI personal-memory endpoints: Memory V3 over A2A.

The Web server's principal/project-scoped memory surface
(``/api/me/memories`` and its neighbours) under a configured
principal (``UAGENT_A2A_MEMORY_PRINCIPAL``). These tests pin the
A2A-side surface: the routes exist only when a principal is
configured, identity and the project binding come from the server
configuration (never the request), the CRUD/revision/grant
semantics are the scoped store's own, membership refusals surface
unchanged, and the Web shapes are carried in this server's AIP-193
error body. Every test runs against a throwaway store under
``tmp_path``; the real user memory is never touched.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from uagent.a2a import server
from uagent.a2a.task_store import InMemoryTaskStore
from uagent.auth.credential_store import InMemoryCredentialStore
from uagent.runtime import runtime_workdir
from uagent.runtime.memory_access import MemoryAccessContext, ScopedMemoryStore
from uagent.runtime.memory_store import open_memory_store
from uagent.runtime.project_access import ProjectAccessPolicy

# Assembled dynamically: a credential-shaped literal in this file
# would be redacted on write (same reason as test_a2a_agui_ops.py).
TOKEN = "agui-" + "v3-memories-test-token"

PRINCIPAL = "alice"
OTHER = "bob"
PROJECT = "app"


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


def _scoped(tmp_path, principal, project=PROJECT) -> ScopedMemoryStore:
    store = open_memory_store(str(tmp_path / "memory.sqlite3"))
    context = MemoryAccessContext(
        principal_id=principal,
        project_id=project,
        authenticated=True,
        private_session=True,
    )
    return ScopedMemoryStore(store, context)


def _add(client: TestClient, note: str) -> dict:
    response = client.post("/agui/me/memories", json={"note": note})
    assert response.status_code == 200
    return response.json()["memory"]


# --- registration is fail-closed ----------------------------------------------


def test_me_routes_do_not_exist_without_a_configured_principal(
    monkeypatch, tmp_path
) -> None:
    _grant_membership(tmp_path)
    client = _serve(monkeypatch, principal=None)

    assert client.get("/agui/me/memories").status_code == 404
    assert client.post("/agui/me/memories", json={"note": "x"}).status_code == 404
    assert (
        client.put("/agui/me/memories/some-id", json={"note": "x"}).status_code == 404
    )
    assert (
        client.request(
            "DELETE", "/agui/me/memories/some-id", json={"expected_revision": 1}
        ).status_code
        == 404
    )
    assert client.get("/agui/me/memories/some-id/grants").status_code == 404
    assert client.get("/agui/me/shared-memories").status_code == 404
    assert client.get("/agui/me/projects").status_code == 404
    # The local-shelf surface is unaffected by the missing principal.
    assert client.get("/agui/memories").status_code == 200


def test_me_routes_do_not_exist_with_the_gate_off(monkeypatch, tmp_path) -> None:
    _grant_membership(tmp_path)
    client = _serve(monkeypatch, gate=False)

    assert client.get("/agui/me/memories").status_code == 404
    assert client.post("/agui/me/memories", json={"note": "x"}).status_code == 404
    assert client.get("/agui/me/projects").status_code == 404


# --- membership is the store's own check ---------------------------------------


def test_membership_missing_surfaces_the_store_refusal(monkeypatch, tmp_path) -> None:
    # No membership seeded: the configured principal cannot even
    # read, and the refusal is the policy's own error, unhidden.
    client = _serve(monkeypatch)

    response = client.get("/agui/me/memories")
    assert response.status_code == 403
    error = response.json()["error"]
    assert error["status"] == "PERMISSION_DENIED"
    assert error["message"] == "project access is not permitted"

    created = client.post("/agui/me/memories", json={"note": "x"})
    assert created.status_code == 403


def test_viewer_membership_reads_but_cannot_write(monkeypatch, tmp_path) -> None:
    _grant_membership(tmp_path, role="viewer")
    client = _serve(monkeypatch)

    assert client.get("/agui/me/memories").json() == {"ok": True, "memories": []}
    response = client.post("/agui/me/memories", json={"note": "x"})
    assert response.status_code == 403
    assert response.json()["error"]["message"] == "project access is not permitted"


# --- CRUD with revision checks ---------------------------------------------------


def test_personal_memory_crud_round_trip(monkeypatch, tmp_path) -> None:
    _grant_membership(tmp_path)
    client = _serve(monkeypatch)

    created = _add(client, "first version")
    memory_id = created["memory_id"]
    assert created["revision"] == 1
    assert created["owner_id"] == PRINCIPAL
    assert created["project"] == PROJECT
    assert created["shared_reference"] is False

    listed = client.get("/agui/me/memories").json()
    assert listed["ok"] is True
    assert [item["memory_id"] for item in listed["memories"]] == [memory_id]

    updated = client.put(
        f"/agui/me/memories/{memory_id}",
        json={"note": "second version", "expected_revision": 1},
    )
    assert updated.status_code == 200
    assert updated.json()["memory"]["note"] == "second version"
    assert updated.json()["memory"]["revision"] == 2

    deleted = client.request(
        "DELETE", f"/agui/me/memories/{memory_id}", json={"expected_revision": 2}
    )
    assert deleted.status_code == 200
    assert deleted.json() == {"ok": True}
    assert client.get("/agui/me/memories").json()["memories"] == []

    # The record is gone: a further delete is the store's refusal
    # for a memory the principal does not own, as on the Web side.
    again = client.request(
        "DELETE", f"/agui/me/memories/{memory_id}", json={"expected_revision": 2}
    )
    assert again.status_code == 403
    assert again.json()["error"]["status"] == "PERMISSION_DENIED"


def test_stale_revision_is_a_conflict(monkeypatch, tmp_path) -> None:
    _grant_membership(tmp_path)
    client = _serve(monkeypatch)
    memory_id = _add(client, "version one")["memory_id"]
    assert (
        client.put(
            f"/agui/me/memories/{memory_id}",
            json={"note": "version two", "expected_revision": 1},
        ).status_code
        == 200
    )

    stale = client.put(
        f"/agui/me/memories/{memory_id}",
        json={"note": "version three", "expected_revision": 1},
    )
    assert stale.status_code == 409
    assert stale.json()["error"]["status"] == "ABORTED"
    assert stale.json()["error"]["message"] == "memory revision conflict"

    stale_delete = client.request(
        "DELETE", f"/agui/me/memories/{memory_id}", json={"expected_revision": 1}
    )
    assert stale_delete.status_code == 409
    items = client.get("/agui/me/memories").json()["memories"]
    assert items[0]["note"] == "version two"


def test_missing_revision_and_empty_note_are_invalid(monkeypatch, tmp_path) -> None:
    _grant_membership(tmp_path)
    client = _serve(monkeypatch)
    memory_id = _add(client, "kept")["memory_id"]

    # No expected_revision at all: the store requires a positive one.
    response = client.put(f"/agui/me/memories/{memory_id}", json={"note": "new"})
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["status"] == "INVALID_ARGUMENT"
    assert error["message"] == "expected_revision must be a positive integer"

    empty = client.post("/agui/me/memories", json={"note": "   "})
    assert empty.status_code == 400
    assert empty.json()["error"]["message"] == "note must not be empty"

    bad_body = client.post(
        "/agui/me/memories",
        content="this is not json",
        headers={"Content-Type": "application/json"},
    )
    assert bad_body.status_code == 400
    assert bad_body.json()["error"]["message"] == "Invalid JSON body."


def test_identity_comes_from_configuration_not_the_request(
    monkeypatch, tmp_path
) -> None:
    _grant_membership(tmp_path)
    client = _serve(monkeypatch)

    # A body naming another principal/project changes nothing: the
    # record still lands on the configured principal's shelf in the
    # bound project.
    created = client.post(
        "/agui/me/memories",
        json={"note": "mine", "project_id": "elsewhere", "principal_id": OTHER},
    )
    assert created.status_code == 200
    memory = created.json()["memory"]
    assert memory["owner_id"] == PRINCIPAL
    assert memory["project"] == PROJECT


# --- grants and the shared view ---------------------------------------------------


def test_grants_round_trip_and_the_recipients_view(monkeypatch, tmp_path) -> None:
    _grant_membership(tmp_path)
    client = _serve(monkeypatch)
    memory_id = _add(client, "share with bob")["memory_id"]

    shared = client.post(
        f"/agui/me/memories/{memory_id}/grants",
        json={"grantee_principal_id": OTHER, "expected_revision": 1},
    )
    assert shared.status_code == 200
    grant_id = shared.json()["grant_id"]
    assert grant_id

    grants = client.get(f"/agui/me/memories/{memory_id}/grants")
    assert grants.status_code == 200
    assert [
        (grant["grant_id"], grant["grantee_principal_id"])
        for grant in grants.json()["grants"]
    ] == [(grant_id, OTHER)]

    # From the recipient's side of the store, the record is now a
    # shared reference (state seeded directly; only one principal
    # is configurable per server).
    recipient = _scoped(tmp_path, OTHER)
    seen = recipient.get(memory_id)
    assert seen is not None
    assert seen["shared_reference"] is True
    assert seen["note"] == "share with bob"

    # A stale revision cannot create a further grant.
    stale = client.post(
        f"/agui/me/memories/{memory_id}/grants",
        json={"grantee_principal_id": "carol", "expected_revision": 99},
    )
    assert stale.status_code == 409

    revoked = client.request(
        "DELETE", f"/agui/me/memories/{memory_id}/grants/{grant_id}", json={}
    )
    assert revoked.status_code == 200
    assert revoked.json() == {"ok": True}
    assert client.get(f"/agui/me/memories/{memory_id}/grants").json()["grants"] == []
    assert recipient.get(memory_id) is None


def test_shared_memories_listing_and_single_get(monkeypatch, tmp_path) -> None:
    _grant_membership(tmp_path)
    client = _serve(monkeypatch)
    own_id = _add(client, "alice's own")["memory_id"]

    # Seed the other principal's shelf directly: bob shares one of
    # his memories with the configured principal.
    other = _scoped(tmp_path, OTHER)
    shared_record = other.append("bob's note")
    other.share(
        shared_record["memory_id"],
        PRINCIPAL,
        expected_revision=shared_record["revision"],
    )
    shared_id = shared_record["memory_id"]

    # The shared record is not part of the own listing...
    own = client.get("/agui/me/memories").json()["memories"]
    assert [item["memory_id"] for item in own] == [own_id]

    # ...it is the shared listing, with provenance fields stripped.
    shared = client.get("/agui/me/shared-memories").json()["memories"]
    assert [item["memory_id"] for item in shared] == [shared_id]
    assert shared[0]["shared_reference"] is True
    assert shared[0]["note"] == "bob's note"
    assert "owner" not in shared[0]
    assert "source_id" not in shared[0]

    single = client.get(f"/agui/me/shared-memories/{shared_id}")
    assert single.status_code == 200
    assert single.json()["memory"]["memory_id"] == shared_id

    # One's own memory is not a shared memory.
    not_shared = client.get(f"/agui/me/shared-memories/{own_id}")
    assert not_shared.status_code == 404
    assert not_shared.json()["error"]["message"] == "memory not found"


# --- projects ---------------------------------------------------------------------


def test_projects_with_a_configured_binding(monkeypatch, tmp_path) -> None:
    _grant_membership(tmp_path)
    _grant_membership(tmp_path, project="other-proj", role="viewer")
    client = _serve(monkeypatch)

    response = client.get("/agui/me/projects")
    assert response.status_code == 200
    # The configured binding narrows the listing to the bound
    # project, as on the Web side.
    assert response.json() == {
        "ok": True,
        "projects": [PROJECT],
        "bound_project": PROJECT,
    }


def test_workspace_project_fallback_uses_the_captured_startup_workdir(
    monkeypatch, tmp_path
) -> None:
    # No UAGENT_MEMORY_PROJECT: the bound project is the server
    # workspace project, i.e. the project named by the workdir
    # captured when the app was built (here a directory named like
    # PROJECT). The membership is seeded for that project, exactly
    # as in the configured-binding tests.
    workspace = tmp_path / PROJECT
    workspace.mkdir()
    _grant_membership(tmp_path)
    monkeypatch.delenv("UAGENT_MEMORY_PROJECT", raising=False)
    monkeypatch.setattr(runtime_workdir, "_STARTUP_WORKDIR", None)
    monkeypatch.chdir(workspace)
    client = _serve(monkeypatch)

    # Moving the process CWD after startup changes nothing: the
    # fallback reads the captured workdir, not the request-time CWD.
    monkeypatch.chdir(tmp_path)
    assert client.get("/agui/me/memories").status_code == 200
    created = _add(client, "workspace-bound note")
    assert created["project"] == PROJECT
    projects = client.get("/agui/me/projects")
    assert projects.status_code == 200
    assert projects.json()["bound_project"] == PROJECT


def test_projects_reflect_a_missing_membership(monkeypatch, tmp_path) -> None:
    client = _serve(monkeypatch)

    response = client.get("/agui/me/projects")
    assert response.status_code == 403
    assert response.json()["error"]["message"] == "project access is not permitted"


# --- backend requirement ------------------------------------------------------------


def test_jsonl_backend_surfaces_the_web_stores_failure(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("UAGENT_MEMORY_BACKEND", "jsonl")
    monkeypatch.setenv("UAGENT_MEMORY_FILE", str(tmp_path / "memory.jsonl"))
    _grant_membership(tmp_path)
    client = _serve(monkeypatch)

    response = client.get("/agui/me/memories")
    assert response.status_code == 500
    error = response.json()["error"]
    assert error["status"] == "INTERNAL"
    assert error["message"] == "Memory V3 Web API requires SQLite memory"


# --- auth ---------------------------------------------------------------------------


def test_me_routes_require_the_bearer_token(monkeypatch, tmp_path) -> None:
    _grant_membership(tmp_path)
    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1")
    monkeypatch.setenv("UAGENT_A2A_MEMORY_PRINCIPAL", PRINCIPAL)
    monkeypatch.setenv("UAGENT_A2A_TOKEN", TOKEN)
    monkeypatch.setattr(server, "_build_task_store", InMemoryTaskStore)
    client = TestClient(
        server.build_app(
            credential_store=InMemoryCredentialStore(), sandbox_required=False
        )
    )

    assert client.get("/agui/me/memories").status_code == 401
    assert client.post("/agui/me/memories", json={"note": "x"}).status_code == 401
    assert client.get("/agui/me/projects").status_code == 401
    wrong = client.get(
        "/agui/me/memories", headers={"Authorization": "Bearer wrong-token"}
    )
    assert wrong.status_code == 403
    authorized = client.get(
        "/agui/me/memories", headers={"Authorization": f"Bearer {TOKEN}"}
    )
    assert authorized.status_code == 200
