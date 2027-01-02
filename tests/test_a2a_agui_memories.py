"""AG-UI memory endpoints: long-term memory CRUD over A2A.

Phase 3 of the SDK Web-parity work. The endpoints mirror the Web
UI's local-mode ``/api/memories`` over the shared ``tools.long_memory``
store, addressed by ``memory_id``; these tests pin the A2A-side
surface: the list item shape (Web shape plus ``memory_id``), the
add/update/delete round-trips, the validation and not-found errors
in this server's AIP-193 form, the AG-UI gate, and the bearer-token
requirement. Every test runs against a throwaway store under
``tmp_path``; the real user memory is never touched.
"""

from __future__ import annotations

import threading

import pytest
from fastapi.testclient import TestClient

from uagent.a2a import server
from uagent.a2a.task_store import InMemoryTaskStore
from uagent.auth.credential_store import InMemoryCredentialStore
from uagent.runtime.memory_access import MemoryAccessContext, ScopedMemoryStore
from uagent.runtime.memory_store import MemoryStore
from uagent.tools import long_memory

# Assembled dynamically: a credential-shaped literal in this file
# would be redacted on write (same reason as test_a2a_agui_ops.py).
TOKEN = "agui-" + "memories-test-token"
SECRET_NOTE = "api" + "_key: " + "z" * 24


async def _allow_auth():
    return {"subject": "test"}


@pytest.fixture(autouse=True)
def _isolated_memory_store(monkeypatch, tmp_path):
    """Point the shared memory layer at a throwaway SQLite store."""
    monkeypatch.setenv("UAGENT_MEMORY_BACKEND", "sqlite")
    monkeypatch.setenv("UAGENT_MEMORY_DB", str(tmp_path / "memory.sqlite3"))


def _serve(monkeypatch: pytest.MonkeyPatch, *, gate: bool = True) -> TestClient:
    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1" if gate else "0")
    monkeypatch.setattr(server, "require_bearer_auth", _allow_auth)
    monkeypatch.setattr(server, "_build_task_store", InMemoryTaskStore)
    app = server.build_app(credential_store=object(), sandbox_required=False)
    return TestClient(app)


def _add(client: TestClient, note: str) -> str:
    """Append one entry through the API and return its memory_id."""
    response = client.post("/agui/memories", json={"note": note})
    assert response.status_code == 200
    items = client.get("/agui/memories").json()["memories"]
    matches = [item for item in items if item["note"] == note]
    assert len(matches) == 1
    return matches[0]["memory_id"]


# --- listing and adding ------------------------------------------------------


def test_get_memories_empty_listing(monkeypatch) -> None:
    client = _serve(monkeypatch)

    response = client.get("/agui/memories")

    assert response.status_code == 200
    assert response.json() == {"ok": True, "memories": []}


def test_add_then_list_round_trip(monkeypatch) -> None:
    client = _serve(monkeypatch)

    created = client.post("/agui/memories", json={"note": "first note"})
    assert created.status_code == 200
    assert created.json() == {"ok": True}
    assert (
        client.post("/agui/memories", json={"note": "second note"}).status_code == 200
    )

    payload = client.get("/agui/memories").json()
    assert payload["ok"] is True
    assert [item["note"] for item in payload["memories"]] == [
        "first note",
        "second note",
    ]
    first = payload["memories"][0]
    # The Web item shape, plus the memory_id clients address by.
    assert first["idx"] == 0
    assert first["memory_id"]
    assert isinstance(first["ts"], (int, float))
    assert isinstance(first["datetime"], str) and first["datetime"]
    assert payload["memories"][1]["idx"] == 1
    assert payload["memories"][1]["memory_id"] != first["memory_id"]


def test_add_memory_rejects_a_credential_looking_note(monkeypatch) -> None:
    client = _serve(monkeypatch)

    response = client.post("/agui/memories", json={"note": SECRET_NOTE})

    assert response.status_code == 400
    error = response.json()["error"]
    assert error["status"] == "INVALID_ARGUMENT"
    assert "credential" in error["message"]
    assert client.get("/agui/memories").json()["memories"] == []


def test_add_memory_strips_and_requires_a_note(monkeypatch) -> None:
    client = _serve(monkeypatch)

    for body in ({}, {"note": ""}, {"note": "   "}):
        response = client.post("/agui/memories", json=body)
        assert response.status_code == 400
        error = response.json()["error"]
        assert error["status"] == "INVALID_ARGUMENT"
        assert error["message"] == "note is required"
    assert client.get("/agui/memories").json()["memories"] == []

    # Surrounding whitespace is stripped, like the Web endpoint.
    assert client.post("/agui/memories", json={"note": "  kept  "}).status_code == 200
    assert client.get("/agui/memories").json()["memories"][0]["note"] == "kept"


def test_add_memory_rejects_an_unparseable_body(monkeypatch) -> None:
    client = _serve(monkeypatch)

    response = client.post(
        "/agui/memories",
        content="this is not json",
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 400
    assert response.json()["error"]["status"] == "INVALID_ARGUMENT"
    assert client.get("/agui/memories").json()["memories"] == []


def test_memories_use_the_shared_local_store(monkeypatch) -> None:
    client = _serve(monkeypatch)

    # A record written through the shared layer (the agent tools'
    # path) is listed here, and a record added here is readable
    # through that layer: one store, not an A2A-side copy.
    assert long_memory.append_long_memory("written by the tool layer")
    assert (
        client.post("/agui/memories", json={"note": "written via the API"}).status_code
        == 200
    )

    listed = client.get("/agui/memories").json()["memories"]
    assert [item["note"] for item in listed] == [
        "written by the tool layer",
        "written via the API",
    ]
    assert [record["note"] for record in long_memory.load_long_memory_records()] == [
        "written by the tool layer",
        "written via the API",
    ]


def test_agui_memories_do_not_expose_v3_scoped_records(monkeypatch, tmp_path) -> None:
    # The shared SQLite store also holds V3 scoped records, written
    # through ScopedMemoryStore for the principal-scoped surfaces.
    # This surface is the legacy shelf (registered unconditionally,
    # with no configured principal), so it must neither list those
    # records nor mutate them by id.
    store = MemoryStore(tmp_path / "memory.sqlite3")
    try:
        store.append("legacy note")
        scoped = ScopedMemoryStore(
            store,
            MemoryAccessContext(
                principal_id="alice",
                project_id="app",
                authenticated=True,
                private_session=True,
            ),
        )
        personal = scoped.append("alice personal note")
    finally:
        store.close()
    v3_id = str(personal["memory_id"])

    client = _serve(monkeypatch)

    items = client.get("/agui/memories").json()["memories"]
    assert [item["note"] for item in items] == ["legacy note"]

    updated = client.put(f"/agui/memories/{v3_id}", json={"note": "overwritten"})
    assert updated.status_code == 404
    assert client.delete(f"/agui/memories/{v3_id}").status_code == 404

    store = MemoryStore(tmp_path / "memory.sqlite3")
    try:
        record = store.get(v3_id)
        assert record is not None
        assert record["note"] == "alice personal note"
        assert record["status"] == "active"
        assert record["revision"] == 1
    finally:
        store.close()


def test_get_memories_reports_an_unreadable_store(monkeypatch) -> None:
    def _broken():
        raise long_memory.MemoryLoadError("RuntimeError")

    monkeypatch.setattr(long_memory, "load_long_memory_records", _broken)
    client = _serve(monkeypatch)

    response = client.get("/agui/memories")

    assert response.status_code == 503
    error = response.json()["error"]
    assert error["status"] == "UNAVAILABLE"
    assert error["message"] == "memory_unavailable"


# --- updating ------------------------------------------------------------------


def test_update_memory_by_id(monkeypatch) -> None:
    client = _serve(monkeypatch)
    first_id = _add(client, "before")
    second_id = _add(client, "untouched")

    response = client.put(f"/agui/memories/{first_id}", json={"note": "after"})
    assert response.status_code == 200
    assert response.json() == {"ok": True}

    items = client.get("/agui/memories").json()["memories"]
    # Order is preserved and the other entry is untouched.
    assert [(item["memory_id"], item["note"]) for item in items] == [
        (first_id, "after"),
        (second_id, "untouched"),
    ]


def test_update_memory_not_found(monkeypatch) -> None:
    client = _serve(monkeypatch)

    response = client.put("/agui/memories/no-such-id", json={"note": "x"})

    assert response.status_code == 404
    error = response.json()["error"]
    assert error["status"] == "NOT_FOUND"
    assert error["message"] == "no active memory with that memory_id"


def test_update_memory_rejects_an_empty_note(monkeypatch) -> None:
    client = _serve(monkeypatch)
    memory_id = _add(client, "still here")

    response = client.put(f"/agui/memories/{memory_id}", json={"note": "  "})

    assert response.status_code == 400
    assert response.json()["error"]["message"] == "note is required"
    items = client.get("/agui/memories").json()["memories"]
    assert items[0]["note"] == "still here"


def test_update_memory_rejects_a_credential_looking_note(monkeypatch) -> None:
    client = _serve(monkeypatch)
    memory_id = _add(client, "harmless")

    response = client.put(f"/agui/memories/{memory_id}", json={"note": SECRET_NOTE})

    assert response.status_code == 400
    error = response.json()["error"]
    assert error["status"] == "INVALID_ARGUMENT"
    assert "credential" in error["message"]
    items = client.get("/agui/memories").json()["memories"]
    assert items[0]["note"] == "harmless"


def test_update_memory_rejects_an_overlong_note(monkeypatch) -> None:
    client = _serve(monkeypatch)
    memory_id = _add(client, "short")

    response = client.put(
        f"/agui/memories/{memory_id}",
        json={"note": "x" * (long_memory.NOTE_MAX_CHARS + 1)},
    )

    assert response.status_code == 400
    error = response.json()["error"]
    assert error["status"] == "INVALID_ARGUMENT"
    assert "too long" in error["message"]
    items = client.get("/agui/memories").json()["memories"]
    assert items[0]["note"] == "short"


# --- deleting ------------------------------------------------------------------


def test_delete_memory_by_id(monkeypatch) -> None:
    client = _serve(monkeypatch)
    first_id = _add(client, "forget me")
    second_id = _add(client, "keep me")

    response = client.delete(f"/agui/memories/{first_id}")
    assert response.status_code == 200
    assert response.json() == {"ok": True}

    items = client.get("/agui/memories").json()["memories"]
    assert [(item["idx"], item["memory_id"], item["note"]) for item in items] == [
        (0, second_id, "keep me")
    ]

    # The id is gone now: a second delete is a not-found.
    again = client.delete(f"/agui/memories/{first_id}")
    assert again.status_code == 404
    assert again.json()["error"]["status"] == "NOT_FOUND"


def test_delete_memory_not_found(monkeypatch) -> None:
    client = _serve(monkeypatch)

    response = client.delete("/agui/memories/no-such-id")

    assert response.status_code == 404
    error = response.json()["error"]
    assert error["status"] == "NOT_FOUND"
    assert error["message"] == "no active memory with that memory_id"


# --- the JSONL backend ---------------------------------------------------------


def test_memories_round_trip_on_the_jsonl_backend(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("UAGENT_MEMORY_BACKEND", "jsonl")
    monkeypatch.setenv("UAGENT_MEMORY_FILE", str(tmp_path / "memory.jsonl"))
    client = _serve(monkeypatch)

    memory_id = _add(client, "jsonl note")
    updated = client.put(f"/agui/memories/{memory_id}", json={"note": "jsonl edited"})
    assert updated.status_code == 200
    items = client.get("/agui/memories").json()["memories"]
    assert [(item["memory_id"], item["note"]) for item in items] == [
        (memory_id, "jsonl edited")
    ]

    assert client.delete(f"/agui/memories/{memory_id}").status_code == 200
    assert client.get("/agui/memories").json()["memories"] == []


def _seed_legacy_jsonl(monkeypatch, tmp_path, rows) -> None:
    """Point the JSONL backend at a file of pre-migration rows."""
    import json

    monkeypatch.setenv("UAGENT_MEMORY_BACKEND", "jsonl")
    memory_file = tmp_path / "memory.jsonl"
    monkeypatch.setenv("UAGENT_MEMORY_FILE", str(memory_file))
    memory_file.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
        encoding="utf-8",
    )


def test_legacy_jsonl_memories_get_stable_ids_and_stay_editable(
    monkeypatch, tmp_path
) -> None:
    # Pre-migration rows carry only ts and note (no memory_id), and a
    # tombstoned row sits between the two active ones: the assigned
    # ids must follow the full-file position, not the active index.
    _seed_legacy_jsonl(
        monkeypatch,
        tmp_path,
        [
            {"ts": 1700000000.0, "note": "legacy one"},
            {"ts": 1700000050.0, "note": "already forgotten", "status": "deleted"},
            {"ts": 1700000100.0, "note": "legacy two"},
        ],
    )
    client = _serve(monkeypatch)

    items = client.get("/agui/memories").json()["memories"]
    assert [item["note"] for item in items] == ["legacy one", "legacy two"]
    first_id, second_id = items[0]["memory_id"], items[1]["memory_id"]
    assert first_id.startswith("legacy-jsonl-")
    assert second_id.startswith("legacy-jsonl-")
    assert first_id != second_id

    # The ids are stable across listings and persisted in the store,
    # so the by-id routes (and the shared layer) resolve them.
    again = client.get("/agui/memories").json()["memories"]
    assert [item["memory_id"] for item in again] == [first_id, second_id]
    assert [
        record.get("memory_id") for record in long_memory.load_long_memory_records()
    ] == [
        first_id,
        second_id,
    ]

    updated = client.put(f"/agui/memories/{second_id}", json={"note": "legacy edited"})
    assert updated.status_code == 200
    assert client.delete(f"/agui/memories/{first_id}").status_code == 200
    remaining = client.get("/agui/memories").json()["memories"]
    assert [(item["memory_id"], item["note"]) for item in remaining] == [
        (second_id, "legacy edited")
    ]


def test_legacy_jsonl_memory_resolves_by_id_without_a_prior_listing(
    monkeypatch, tmp_path
) -> None:
    row = {"ts": 1700000000.0, "note": "legacy only"}
    _seed_legacy_jsonl(monkeypatch, tmp_path, [row])
    client = _serve(monkeypatch)

    # The deterministic legacy id resolves in the mutation helpers
    # even when no listing assigned (persisted) it first.
    legacy_id = long_memory._legacy_jsonl_memory_id(row, 0)
    updated = client.put(f"/agui/memories/{legacy_id}", json={"note": "edited by id"})
    assert updated.status_code == 200
    assert long_memory.find_long_memory_by_id(legacy_id)["note"] == "edited by id"
    assert client.delete(f"/agui/memories/{legacy_id}").status_code == 200
    assert client.get("/agui/memories").json()["memories"] == []


def test_legacy_jsonl_listing_does_not_discard_a_concurrent_append(
    monkeypatch, tmp_path
) -> None:
    # Regression: resolving a legacy id rewrites the whole JSONL file
    # from a snapshot. An append that lands between the snapshot read
    # and the rewrite must not be erased by that rewrite -- the AG-UI
    # routes run the listing (GET) and the append (POST) in separate
    # worker threads, so this interleaving is a real one.
    _seed_legacy_jsonl(
        monkeypatch, tmp_path, [{"ts": 1700000000.0, "note": "legacy one"}]
    )
    original_rewrite = long_memory._rewrite_jsonl_records
    append_results: list[bool] = []
    append_thread: list[threading.Thread] = []
    interleaved = False

    def interleaving_rewrite(records):
        nonlocal interleaved
        if not interleaved:
            interleaved = True
            thread = threading.Thread(
                target=lambda: append_results.append(
                    long_memory.append_long_memory("concurrent note")
                )
            )
            append_thread.append(thread)
            thread.start()
            # Without synchronization the append completes here and
            # the rewrite below then erases it. With the shared JSONL
            # lock the append blocks until the rewrite is done, so
            # this join simply times out and the append lands after.
            thread.join(timeout=1.0)
        return original_rewrite(records)

    monkeypatch.setattr(long_memory, "_rewrite_jsonl_records", interleaving_rewrite)

    records = long_memory.load_long_memory_records_with_ids()
    assert [record["note"] for record in records] == ["legacy one"]
    assert records[0]["memory_id"].startswith("legacy-jsonl-")

    assert append_thread, "the legacy-id rewrite never ran"
    append_thread[0].join(timeout=5.0)
    assert not append_thread[0].is_alive()
    assert append_results == [True]
    assert [record["note"] for record in long_memory.load_long_memory_records()] == [
        "legacy one",
        "concurrent note",
    ]


# --- gate and auth -------------------------------------------------------------


def test_memory_routes_do_not_exist_with_the_gate_off(monkeypatch) -> None:
    client = _serve(monkeypatch, gate=False)

    assert client.get("/agui/memories").status_code == 404
    assert client.post("/agui/memories", json={"note": "x"}).status_code == 404
    assert client.put("/agui/memories/some-id", json={"note": "x"}).status_code == 404
    assert client.delete("/agui/memories/some-id").status_code == 404


def test_memory_routes_require_the_bearer_token(monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1")
    monkeypatch.setenv("UAGENT_A2A_TOKEN", TOKEN)
    monkeypatch.setattr(server, "_build_task_store", InMemoryTaskStore)
    client = TestClient(
        server.build_app(
            credential_store=InMemoryCredentialStore(), sandbox_required=False
        )
    )

    assert client.get("/agui/memories").status_code == 401
    assert client.post("/agui/memories", json={"note": "x"}).status_code == 401
    assert client.put("/agui/memories/some-id", json={"note": "x"}).status_code == 401
    assert client.delete("/agui/memories/some-id").status_code == 401
    wrong = client.get(
        "/agui/memories", headers={"Authorization": "Bearer wrong-token"}
    )
    assert wrong.status_code == 403
    authorized = client.get(
        "/agui/memories", headers={"Authorization": f"Bearer {TOKEN}"}
    )
    assert authorized.status_code == 200
