"""AG-UI session management: list sessions and read a session's history.

A session is an A2A context; these routes only read the task store, so
the tests fill a store directly instead of running turns.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from uagent.a2a import server
from uagent.a2a.task_store import InMemoryTaskStore, TaskRecord, TaskStatus
from uagent.auth.credential_store import InMemoryCredentialStore

SUCCEEDED = TaskStatus.SUCCEEDED.value
FAILED = TaskStatus.FAILED.value
IN_PROGRESS = TaskStatus.IN_PROGRESS.value


async def _allow_auth():
    return {"subject": "test"}


def _serve(
    monkeypatch: pytest.MonkeyPatch,
    store: InMemoryTaskStore,
    *,
    gate: bool = True,
    run_once=None,
) -> TestClient:
    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1" if gate else "0")
    monkeypatch.setattr(server, "require_bearer_auth", _allow_auth)
    monkeypatch.setattr(server, "_build_task_store", lambda: store)
    if run_once is not None:
        monkeypatch.setattr(server, "run_once", run_once)
    app = server.build_app(credential_store=object(), sandbox_required=False)
    # Plain A2A operations (message:send, tasks) negotiate A2A 1.0.
    return TestClient(app, headers={"A2A-Version": "1.0"})


def _ts(second: int) -> str:
    return f"2026-01-01T00:00:{second:02d}.000000Z"


def _task(
    task_id: str,
    thread: str,
    *,
    created: int,
    status: str = SUCCEEDED,
    text: str | None = None,
    reply: str | None = None,
) -> TaskRecord:
    return TaskRecord(
        id=task_id,
        created_at=_ts(created),
        updated_at=_ts(created),
        status=status,
        input_message={
            "role": "ROLE_USER",
            "parts": [{"text": task_id if text is None else text}],
            "contextId": thread,
            "messageId": f"m-{task_id}",
            "taskId": task_id,
        },
        output_message=(
            {
                "role": "ROLE_AGENT",
                "parts": [{"text": f"re:{task_id}" if reply is None else reply}],
            }
            if status == SUCCEEDED
            else None
        ),
    )


def _store(*records: TaskRecord) -> InMemoryTaskStore:
    store = InMemoryTaskStore()
    for rec in records:
        store.create(rec)
    return store


# --- GET /agui/sessions ----------------------------------------------


def test_list_sessions_shape_and_order(monkeypatch) -> None:
    store = _store(
        _task("a1", "A", created=1, status=FAILED, text="hello A"),
        _task("a2", "A", created=2),
        _task("b1", "B", created=3, text="hello B"),
        _task("b2", "B", created=4, status=IN_PROGRESS),
    )
    client = _serve(monkeypatch, store)

    response = client.get("/agui/sessions")

    assert response.status_code == 200
    body = response.json()
    assert body["nextPageToken"] == ""
    assert body["sessions"] == [
        {
            "threadId": "B",
            "createdAt": _ts(3),
            "updatedAt": _ts(4),
            "turns": 1,
            "active": True,
            # The task is IN_PROGRESS in the store, but no AG-UI run
            # is registered for it: no run id to watch.
            "activeRunId": None,
            "title": None,
            "preview": "hello B",
        },
        {
            "threadId": "A",
            "createdAt": _ts(1),
            "updatedAt": _ts(2),
            "turns": 1,
            "active": False,
            "activeRunId": None,
            "title": None,
            # The first task's text even though that turn failed.
            "preview": "hello A",
        },
    ]


def test_list_sessions_caps_the_preview(monkeypatch) -> None:
    client = _serve(monkeypatch, _store(_task("t", "T", created=1, text="x" * 500)))

    (session,) = client.get("/agui/sessions").json()["sessions"]

    assert session["preview"] == "x" * 200


def test_list_sessions_pages_with_tokens(monkeypatch) -> None:
    store = _store(*(_task(f"t{i}", f"S{i}", created=i + 1) for i in range(5)))
    client = _serve(monkeypatch, store)
    seen: list[str] = []
    token = ""
    for _ in range(10):
        params = {"pageSize": 2}
        if token:
            params["pageToken"] = token
        body = client.get("/agui/sessions", params=params).json()
        assert len(body["sessions"]) <= 2
        seen.extend(s["threadId"] for s in body["sessions"])
        token = body["nextPageToken"]
        if not token:
            break

    assert seen == ["S4", "S3", "S2", "S1", "S0"]


@pytest.mark.parametrize("page_size", [0, -5, 100000])
def test_list_sessions_clamps_page_size(monkeypatch, page_size) -> None:
    store = _store(*(_task(f"t{i}", f"S{i}", created=i + 1) for i in range(3)))
    client = _serve(monkeypatch, store)

    response = client.get("/agui/sessions", params={"pageSize": page_size})

    assert response.status_code == 200
    assert len(response.json()["sessions"]) >= 1


def test_list_sessions_rejects_bad_page_token(monkeypatch) -> None:
    client = _serve(monkeypatch, _store(_task("t", "T", created=1)))

    response = client.get("/agui/sessions", params={"pageToken": "garbage"})

    assert response.status_code == 400
    assert response.json()["error"]["status"] == "INVALID_ARGUMENT"


def test_list_sessions_empty_store(monkeypatch) -> None:
    client = _serve(monkeypatch, InMemoryTaskStore())

    assert client.get("/agui/sessions").json() == {
        "sessions": [],
        "nextPageToken": "",
    }


# --- GET /agui/sessions/{threadId}/messages --------------------------


def test_session_messages_returns_completed_turns_oldest_first(monkeypatch) -> None:
    store = _store(
        _task("t2", "S", created=2, text="second", reply="answer 2"),
        _task("t1", "S", created=1, text="first", reply="answer 1"),
        _task("bad", "S", created=3, status=FAILED, text="lost"),
        _task("other", "X", created=4),
    )
    client = _serve(monkeypatch, store)

    response = client.get("/agui/sessions/S/messages")

    assert response.status_code == 200
    assert response.json() == {
        "threadId": "S",
        "turns": [
            {
                "taskId": "t1",
                "createdAt": _ts(1),
                "updatedAt": _ts(1),
                "user": "first",
                "assistant": "answer 1",
            },
            {
                "taskId": "t2",
                "createdAt": _ts(2),
                "updatedAt": _ts(2),
                "user": "second",
                "assistant": "answer 2",
            },
        ],
        "nextPageToken": "",
    }


def test_session_messages_empty_side_is_null(monkeypatch) -> None:
    store = _store(_task("t", "S", created=1, text="ask", reply=""))
    client = _serve(monkeypatch, store)

    (turn,) = client.get("/agui/sessions/S/messages").json()["turns"]

    assert turn["user"] == "ask"
    assert turn["assistant"] is None


def test_session_messages_unknown_thread_is_404(monkeypatch) -> None:
    client = _serve(monkeypatch, _store(_task("t", "S", created=1)))

    response = client.get("/agui/sessions/nope/messages")

    assert response.status_code == 404
    assert response.json()["error"]["status"] == "NOT_FOUND"


def test_session_messages_thread_without_success_is_empty(monkeypatch) -> None:
    client = _serve(monkeypatch, _store(_task("f", "S", created=1, status=FAILED)))

    response = client.get("/agui/sessions/S/messages")

    assert response.status_code == 200
    assert response.json()["turns"] == []


def test_session_messages_pages_with_tokens(monkeypatch) -> None:
    store = _store(*(_task(f"t{i}", "S", created=i + 1) for i in range(5)))
    client = _serve(monkeypatch, store)
    seen: list[str] = []
    token = ""
    for _ in range(10):
        params = {"pageSize": 2}
        if token:
            params["pageToken"] = token
        body = client.get("/agui/sessions/S/messages", params=params).json()
        seen.extend(turn["taskId"] for turn in body["turns"])
        token = body["nextPageToken"]
        if not token:
            break

    assert seen == [f"t{i}" for i in range(5)]


def test_session_messages_rejects_a_session_list_token(monkeypatch) -> None:
    store = _store(*(_task(f"t{i}", f"S{i}", created=i + 1) for i in range(3)))
    client = _serve(monkeypatch, store)
    list_token = client.get("/agui/sessions", params={"pageSize": 1}).json()[
        "nextPageToken"
    ]
    assert list_token

    response = client.get(
        "/agui/sessions/S0/messages", params={"pageToken": list_token}
    )

    assert response.status_code == 400


def test_session_messages_thread_id_may_contain_a_slash(monkeypatch) -> None:
    client = _serve(monkeypatch, _store(_task("t", "team/alpha", created=1)))

    response = client.get("/agui/sessions/team/alpha/messages")

    assert response.status_code == 200
    assert response.json()["threadId"] == "team/alpha"
    assert [t["taskId"] for t in response.json()["turns"]] == ["t"]


# --- POST /agui/sessions/{threadId}/fork -----------------------------


def _history(client: TestClient, thread: str) -> list[tuple]:
    body = client.get(f"/agui/sessions/{thread}/messages").json()
    return [(t["user"], t["assistant"]) for t in body["turns"]]


def test_fork_copies_every_completed_turn(monkeypatch) -> None:
    store = _store(
        _task("t1", "S", created=1, text="q1", reply="a1"),
        _task("t2", "S", created=2, text="q2", reply="a2"),
        _task("bad", "S", created=3, status=FAILED, text="lost"),
        _task("run", "S", created=4, status=IN_PROGRESS, text="running"),
    )
    client = _serve(monkeypatch, store)

    response = client.post("/agui/sessions/S/fork")

    assert response.status_code == 201
    body = response.json()
    fork = body["threadId"]
    assert fork != "S"
    assert body["sourceThreadId"] == "S"
    assert body["turns"] == 2
    # Only completed turns are copied, in order.
    assert _history(client, fork) == [("q1", "a1"), ("q2", "a2")]


def test_fork_leaves_the_source_unchanged(monkeypatch) -> None:
    store = _store(
        _task("t1", "S", created=1, text="q1"),
        _task("t2", "S", created=2, text="q2"),
    )
    client = _serve(monkeypatch, store)
    before = client.get("/agui/sessions/S/messages").json()

    fork = client.post("/agui/sessions/S/fork").json()["threadId"]

    assert client.get("/agui/sessions/S/messages").json() == before
    sessions = {
        s["threadId"]: s for s in client.get("/agui/sessions").json()["sessions"]
    }
    assert sessions["S"]["turns"] == 2
    assert sessions[fork]["turns"] == 2


def test_fork_rewrites_ids_and_drops_job_reports(monkeypatch) -> None:
    source = _task("t1", "S", created=1)
    source.output_message = {
        "role": "ROLE_AGENT",
        "parts": [{"text": "done"}],
        "contextId": "S",
        "taskId": "t1",
        "messageId": "out-1",
        "background_jobs": [{"job_id": "j1"}],
        "background_jobs_truncated": True,
    }
    source.checkpoint = {"step": 3}
    store = _store(source)
    client = _serve(monkeypatch, store)

    fork = client.post("/agui/sessions/S/fork").json()["threadId"]

    (copy_turn,) = client.get(f"/agui/sessions/{fork}/messages").json()["turns"]
    rec = store.get(copy_turn["taskId"])
    assert rec.id != "t1"
    assert rec.input_message["contextId"] == fork
    assert rec.input_message["taskId"] == rec.id
    assert rec.input_message["messageId"] != "m-t1"
    assert rec.output_message["contextId"] == fork
    assert rec.output_message["taskId"] == rec.id
    assert rec.output_message["messageId"] != "out-1"
    assert "background_jobs" not in rec.output_message
    assert "background_jobs_truncated" not in rec.output_message
    assert rec.checkpoint is None
    assert rec.status == SUCCEEDED
    # created_at is the source turn's own; updated_at is the fork time
    # (retention R8), so the fork counts as fresh activity.
    assert rec.created_at == _ts(1)
    assert rec.updated_at > "2026-06"
    # The source record is untouched.
    original = store.get("t1")
    assert original.input_message["contextId"] == "S"
    assert original.output_message["background_jobs"] == [{"job_id": "j1"}]


def test_fork_keeps_the_order_of_turns_with_tied_timestamps(monkeypatch) -> None:
    # Ties break by task id; random fresh ids would reorder tied turns
    # about half the time, so repeat the fork to catch that.
    store = _store(
        _task("bbb", "S", created=1, text="first"),
        _task("aaa", "S", created=1, text="second"),
    )
    client = _serve(monkeypatch, store)
    expected = _history(client, "S")

    for _ in range(20):
        fork = client.post("/agui/sessions/S/fork").json()["threadId"]
        assert _history(client, fork) == expected


def test_fork_through_turn_copies_a_prefix(monkeypatch) -> None:
    store = _store(
        *(_task(f"t{i}", "S", created=i + 1, text=f"q{i}") for i in range(3))
    )
    client = _serve(monkeypatch, store)

    response = client.post("/agui/sessions/S/fork", json={"throughTurn": 2})

    assert response.status_code == 201
    assert response.json()["turns"] == 2
    fork = response.json()["threadId"]
    assert [u for u, _ in _history(client, fork)] == ["q0", "q1"]


@pytest.mark.parametrize("value", [0, -1, "2", True, 1.5, 4])
def test_fork_rejects_a_bad_through_turn(monkeypatch, value) -> None:
    store = _store(*(_task(f"t{i}", "S", created=i + 1) for i in range(3)))
    client = _serve(monkeypatch, store)

    response = client.post("/agui/sessions/S/fork", json={"throughTurn": value})

    assert response.status_code == 400
    assert response.json()["error"]["status"] == "INVALID_ARGUMENT"
    # Nothing was written.
    assert len(client.get("/agui/sessions").json()["sessions"]) == 1


@pytest.mark.parametrize("body", [b"[1]", b'"x"', b"{not json"])
def test_fork_rejects_a_body_that_is_not_an_object(monkeypatch, body) -> None:
    client = _serve(monkeypatch, _store(_task("t", "S", created=1)))

    response = client.post(
        "/agui/sessions/S/fork",
        content=body,
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 400


def test_fork_rejects_a_deeply_nested_body(monkeypatch) -> None:
    # json.loads raises RecursionError (not ValueError) on an extremely
    # deeply nested body; that is a malformed body here, so the answer
    # is the endpoint's usual 400, not a 500.
    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1")
    monkeypatch.setattr(server, "require_bearer_auth", _allow_auth)
    store = _store(_task("t", "S", created=1))
    monkeypatch.setattr(server, "_build_task_store", lambda: store)
    app = server.build_app(credential_store=object(), sandbox_required=False)
    client = TestClient(app, raise_server_exceptions=False)

    body = '{"throughTurn": ' + "[" * 20000 + "]" * 20000 + "}"
    response = client.post(
        "/agui/sessions/S/fork",
        content=body,
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 400
    assert response.json()["error"]["status"] == "INVALID_ARGUMENT"
    # Nothing was written.
    assert len(client.get("/agui/sessions").json()["sessions"]) == 1


def test_fork_unknown_thread_is_404(monkeypatch) -> None:
    client = _serve(monkeypatch, _store(_task("t", "S", created=1)))

    response = client.post("/agui/sessions/nope/fork")

    assert response.status_code == 404


def test_fork_of_a_thread_without_completed_turns_is_400(monkeypatch) -> None:
    client = _serve(monkeypatch, _store(_task("f", "S", created=1, status=FAILED)))

    response = client.post("/agui/sessions/S/fork")

    assert response.status_code == 400
    assert len(client.get("/agui/sessions").json()["sessions"]) == 1


def test_fork_of_a_thread_id_with_a_slash(monkeypatch) -> None:
    client = _serve(monkeypatch, _store(_task("t", "team/alpha", created=1)))

    response = client.post("/agui/sessions/team/alpha/fork")

    assert response.status_code == 201
    assert response.json()["sourceThreadId"] == "team/alpha"


def test_resuming_a_fork_replays_the_copied_turns(monkeypatch) -> None:
    seen: list = []

    def fake_run_once(*, user_text, task_id, history=None):
        seen.append(list(history or []))
        return {"role": "assistant", "content": f"reply: {user_text}"}, None

    store = _store(
        _task("t1", "S", created=1, text="q1", reply="a1"),
        _task("t2", "S", created=2, text="q2", reply="a2"),
    )
    client = _serve(monkeypatch, store, run_once=fake_run_once)
    fork = client.post("/agui/sessions/S/fork", json={"throughTurn": 1}).json()[
        "threadId"
    ]

    response = client.post(
        "/message:send",
        json={
            "message": {
                "role": "ROLE_USER",
                "parts": [{"text": "next"}],
                "contextId": fork,
            }
        },
    )

    assert response.status_code == 200
    assert seen == [
        [{"role": "user", "content": "q1"}, {"role": "assistant", "content": "a1"}]
    ]
    # The new turn landed in the fork, not in the source.
    assert [u for u, _ in _history(client, fork)] == ["q1", "next"]
    assert [u for u, _ in _history(client, "S")] == ["q1", "q2"]


# --- gate and auth ---------------------------------------------------

_SESSION_ROUTES = [
    ("GET", "/agui/sessions"),
    ("GET", "/agui/sessions/S/messages"),
    ("POST", "/agui/sessions/S/fork"),
    ("DELETE", "/agui/sessions/S"),
]


@pytest.mark.parametrize("method,path", _SESSION_ROUTES)
def test_session_routes_do_not_exist_with_the_gate_off(
    monkeypatch, method, path
) -> None:
    client = _serve(monkeypatch, _store(_task("t", "S", created=1)), gate=False)

    assert client.request(method, path).status_code == 404


@pytest.mark.parametrize("method,path", _SESSION_ROUTES)
def test_session_routes_require_the_bearer_token(monkeypatch, method, path) -> None:
    store = _store(_task("t", "S", created=1))
    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1")
    monkeypatch.setenv("UAGENT_A2A_TOKEN", "session-test-token")
    monkeypatch.setattr(server, "_build_task_store", lambda: store)
    client = TestClient(
        server.build_app(
            credential_store=InMemoryCredentialStore(), sandbox_required=False
        )
    )

    assert client.request(method, path).status_code == 401
    authorized = client.request(
        method, path, headers={"Authorization": "Bearer session-test-token"}
    )
    assert authorized.status_code in (200, 201, 204)


# --- retention interplay (R8) and DELETE /agui/sessions/{threadId} -----


def test_a_fresh_fork_of_an_old_conversation_survives_a_sweep(monkeypatch) -> None:
    # The source turns are from 2026-01-01, far older than 30 days.
    store = _store(_task("t1", "S", created=1), _task("t2", "S", created=2))
    client = _serve(monkeypatch, store)
    fork = client.post("/agui/sessions/S/fork").json()["threadId"]

    server._sweep_task_store(store, 30, trigger="test")

    assert client.get("/agui/sessions/S/messages").status_code == 404
    assert len(client.get(f"/agui/sessions/{fork}/messages").json()["turns"]) == 2
    # A fresh fork sorts first: its last activity is the fork time.
    store.create(_task("x", "OLDER", created=3))
    assert client.get("/agui/sessions").json()["sessions"][0]["threadId"] == fork


def test_delete_session_removes_every_turn(monkeypatch) -> None:
    store = _store(
        _task("t1", "S", created=1),
        _task("t2", "S", created=2, status=FAILED),
        _task("o", "OTHER", created=3),
    )
    client = _serve(monkeypatch, store)

    response = client.delete("/agui/sessions/S")

    assert response.status_code == 204
    assert response.content == b""
    assert client.get("/agui/sessions/S/messages").status_code == 404
    assert [s["threadId"] for s in client.get("/agui/sessions").json()["sessions"]] == [
        "OTHER"
    ]


def test_delete_session_unknown_is_404(monkeypatch) -> None:
    client = _serve(monkeypatch, _store(_task("t", "S", created=1)))

    response = client.delete("/agui/sessions/nope")

    assert response.status_code == 404
    assert response.json()["error"]["status"] == "NOT_FOUND"


def test_delete_session_with_a_running_task_is_409(monkeypatch) -> None:
    store = _store(
        _task("t1", "S", created=1),
        _task("t2", "S", created=2, status=IN_PROGRESS),
    )
    client = _serve(monkeypatch, store)

    response = client.delete("/agui/sessions/S")

    assert response.status_code == 409
    assert response.json()["error"]["details"][0]["reason"] == "CONFLICT"
    assert len(client.get("/agui/sessions/S/messages").json()["turns"]) == 1


def test_delete_session_thread_id_with_a_slash(monkeypatch) -> None:
    client = _serve(monkeypatch, _store(_task("t", "team/alpha", created=1)))

    assert client.delete("/agui/sessions/team/alpha").status_code == 204
    assert client.get("/agui/sessions/team/alpha/messages").status_code == 404


def test_delete_route_does_not_shadow_the_session_list(monkeypatch) -> None:
    # DELETE /agui/sessions/{threadId:path} must not catch other methods
    # or the other session routes.
    client = _serve(monkeypatch, _store(_task("t", "S", created=1)))

    assert client.get("/agui/sessions").status_code == 200
    assert client.get("/agui/sessions/S/messages").status_code == 200
    assert client.post("/agui/sessions/S/fork").status_code == 201
