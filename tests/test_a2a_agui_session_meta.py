"""AG-UI session information: ``activeRunId`` and the session ``title``.

``activeRunId`` comes from the run registry (no storage of its own);
the title lives in the task store next to the tasks, in both store
implementations, and goes away with the context.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from uagent.a2a import agui, server
from uagent.a2a.agui import AguiRun
from uagent.a2a.task_store import (
    InMemoryTaskStore,
    SQLiteTaskStore,
    TaskRecord,
    TaskStatus,
)

SUCCEEDED = TaskStatus.SUCCEEDED.value


async def _allow_auth():
    return {"subject": "test"}


def _serve(monkeypatch: pytest.MonkeyPatch, store) -> TestClient:
    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1")
    monkeypatch.setattr(server, "require_bearer_auth", _allow_auth)
    monkeypatch.setattr(server, "_build_task_store", lambda: store)
    app = server.build_app(credential_store=object(), sandbox_required=False)
    return TestClient(app)


def _task(task_id: str, thread: str, *, second: int = 1) -> TaskRecord:
    ts = f"2026-01-01T00:00:{second:02d}.000000Z"
    return TaskRecord(
        id=task_id,
        created_at=ts,
        updated_at=ts,
        status=SUCCEEDED,
        input_message={
            "role": "ROLE_USER",
            "parts": [{"text": task_id}],
            "contextId": thread,
            "messageId": f"m-{task_id}",
            "taskId": task_id,
        },
        output_message={"role": "ROLE_AGENT", "parts": [{"text": "ok"}]},
    )


@pytest.fixture
def empty_registry():
    with agui._RUNS_LOCK:
        saved = dict(agui._RUNS)
        agui._RUNS.clear()
    yield
    with agui._RUNS_LOCK:
        agui._RUNS.clear()
        agui._RUNS.update(saved)


def _sessions(client: TestClient) -> dict[str, dict]:
    body = client.get("/agui/sessions").json()
    return {item["threadId"]: item for item in body["sessions"]}


@pytest.fixture(params=["memory", "sqlite"])
def store(request, tmp_path):
    if request.param == "memory":
        return InMemoryTaskStore()
    return SQLiteTaskStore(str(tmp_path / "tasks.sqlite3"))


# --- activeRunId -----------------------------------------------------


def test_active_run_id_is_null_without_a_running_run(monkeypatch, empty_registry):
    store = InMemoryTaskStore()
    store.create(_task("t1", "A"))
    client = _serve(monkeypatch, store)

    assert _sessions(client)["A"]["activeRunId"] is None


def test_active_run_id_names_the_running_run(monkeypatch, empty_registry):
    store = InMemoryTaskStore()
    store.create(_task("t1", "A"))
    store.create(_task("t2", "B", second=2))
    agui.register_run(AguiRun(run_id="run-a", thread_id="A", task_id="t1"))
    client = _serve(monkeypatch, store)

    sessions = _sessions(client)
    assert sessions["A"]["activeRunId"] == "run-a"
    assert sessions["B"]["activeRunId"] is None


def test_active_run_id_clears_when_the_run_finishes(monkeypatch, empty_registry):
    store = InMemoryTaskStore()
    store.create(_task("t1", "A"))
    run = agui.register_run(AguiRun(run_id="run-a", thread_id="A", task_id="t1"))
    client = _serve(monkeypatch, store)
    assert _sessions(client)["A"]["activeRunId"] == "run-a"

    run.emit_run_finished(outcome="success")

    assert _sessions(client)["A"]["activeRunId"] is None


def test_active_runs_by_thread_prefers_the_latest_running_run(empty_registry):
    older = agui.register_run(AguiRun(run_id="r1", thread_id="T", task_id="x1"))
    agui.register_run(AguiRun(run_id="r2", thread_id="T", task_id="x2"))
    agui.register_run(AguiRun(run_id="r3", thread_id="U", task_id="x3"))

    assert agui.active_runs_by_thread() == {"T": "r2", "U": "r3"}
    older.emit_run_finished(outcome="success")
    assert agui.active_runs_by_thread() == {"T": "r2", "U": "r3"}


# --- title: store ----------------------------------------------------


def test_store_title_set_list_and_clear(store):
    store.create(_task("t1", "A"))

    assert store.set_context_title("A", "Trip plan") is True
    summaries, _ = store.list_contexts()
    assert summaries[0].title == "Trip plan"

    assert store.set_context_title("A", "Renamed") is True
    assert store.list_contexts()[0][0].title == "Renamed"

    assert store.set_context_title("A", "") is True
    assert store.list_contexts()[0][0].title is None


def test_store_title_for_an_unknown_context_is_refused(store):
    store.create(_task("t1", "A"))

    assert store.set_context_title("missing", "x") is False
    assert store.set_context_title("", "x") is False


def test_store_title_goes_with_a_deleted_context(store):
    store.create(_task("t1", "A"))
    store.set_context_title("A", "Old")

    assert store.delete_context("A") == "deleted"
    # A new conversation reusing the id starts untitled.
    store.create(_task("t2", "A", second=2))
    assert store.list_contexts()[0][0].title is None


def test_store_title_goes_with_a_pruned_context(store):
    store.create(_task("t1", "A"))
    store.set_context_title("A", "Old")

    store.prune_contexts(datetime(2027, 1, 1, tzinfo=timezone.utc))
    store.create(_task("t2", "A", second=2))

    assert store.list_contexts()[0][0].title is None


def test_sqlite_title_survives_reopening(tmp_path):
    path = str(tmp_path / "tasks.sqlite3")
    first = SQLiteTaskStore(path)
    first.create(_task("t1", "A"))
    first.set_context_title("A", "Kept")

    assert SQLiteTaskStore(path).list_contexts()[0][0].title == "Kept"


# --- title: route ----------------------------------------------------


def test_title_route_sets_and_lists_the_title(monkeypatch, store):
    store.create(_task("t1", "A"))
    client = _serve(monkeypatch, store)

    response = client.post("/agui/sessions/A/title", json={"title": "  Trip plan "})

    assert response.status_code == 200
    assert response.json() == {"threadId": "A", "title": "Trip plan"}
    assert _sessions(client)["A"]["title"] == "Trip plan"


def test_title_route_empty_title_clears_it(monkeypatch):
    store = InMemoryTaskStore()
    store.create(_task("t1", "A"))
    client = _serve(monkeypatch, store)
    client.post("/agui/sessions/A/title", json={"title": "x"})

    response = client.post("/agui/sessions/A/title", json={"title": "   "})

    assert response.json() == {"threadId": "A", "title": None}
    assert _sessions(client)["A"]["title"] is None


def test_title_route_unknown_thread_is_404(monkeypatch):
    client = _serve(monkeypatch, InMemoryTaskStore())

    response = client.post("/agui/sessions/nope/title", json={"title": "x"})

    assert response.status_code == 404
    assert response.json()["error"]["status"] == "NOT_FOUND"


@pytest.mark.parametrize(
    "body",
    [None, [], {"title": 3}, {"name": "x"}, {"title": "x" * 201}],
)
def test_title_route_rejects_a_malformed_body(monkeypatch, body):
    store = InMemoryTaskStore()
    store.create(_task("t1", "A"))
    client = _serve(monkeypatch, store)

    if body is None:
        response = client.post("/agui/sessions/A/title")
    else:
        response = client.post("/agui/sessions/A/title", json=body)

    assert response.status_code == 400
    assert response.json()["error"]["status"] == "INVALID_ARGUMENT"


def test_title_route_rejects_a_deeply_nested_body(monkeypatch):
    # json.loads raises RecursionError (not ValueError) on an extremely
    # deeply nested body; that is a malformed body here, so the answer
    # is the endpoint's usual 400, not a 500.
    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1")
    monkeypatch.setattr(server, "require_bearer_auth", _allow_auth)
    store = InMemoryTaskStore()
    store.create(_task("t1", "A"))
    monkeypatch.setattr(server, "_build_task_store", lambda: store)
    app = server.build_app(credential_store=object(), sandbox_required=False)
    client = TestClient(app, raise_server_exceptions=False)

    body = '{"title": ' + "[" * 20000 + "]" * 20000 + "}"
    response = client.post(
        "/agui/sessions/A/title",
        content=body,
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 400
    assert response.json()["error"]["status"] == "INVALID_ARGUMENT"


def test_title_route_accepts_the_maximum_length(monkeypatch):
    store = InMemoryTaskStore()
    store.create(_task("t1", "A"))
    client = _serve(monkeypatch, store)

    response = client.post("/agui/sessions/A/title", json={"title": "x" * 200})

    assert response.status_code == 200


def test_title_route_thread_id_may_contain_a_slash(monkeypatch):
    store = InMemoryTaskStore()
    store.create(_task("t1", "team/A"))
    client = _serve(monkeypatch, store)

    response = client.post("/agui/sessions/team/A/title", json={"title": "x"})

    assert response.status_code == 200
    assert _sessions(client)["team/A"]["title"] == "x"


def test_title_route_does_not_exist_with_the_gate_off(monkeypatch):
    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "0")
    monkeypatch.setattr(server, "require_bearer_auth", _allow_auth)
    store = InMemoryTaskStore()
    store.create(_task("t1", "A"))
    monkeypatch.setattr(server, "_build_task_store", lambda: store)
    client = TestClient(
        server.build_app(credential_store=object(), sandbox_required=False)
    )

    assert client.post("/agui/sessions/A/title", json={"title": "x"}).status_code == (
        404
    )


def test_a_reused_run_id_counts_as_the_latest_registration(empty_registry):
    first = agui.register_run(AguiRun(run_id="r1", thread_id="T", task_id="x1"))
    first.emit_run_finished(outcome="success")
    agui.register_run(AguiRun(run_id="r2", thread_id="T", task_id="x2"))
    agui.register_run(AguiRun(run_id="r1", thread_id="T", task_id="x3"))

    assert agui.active_runs_by_thread() == {"T": "r1"}
    assert list(agui._RUNS) == ["r2", "r1"]
