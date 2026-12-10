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
    monkeypatch: pytest.MonkeyPatch, store: InMemoryTaskStore, *, gate: bool = True
) -> TestClient:
    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1" if gate else "0")
    monkeypatch.setattr(server, "require_bearer_auth", _allow_auth)
    monkeypatch.setattr(server, "_build_task_store", lambda: store)
    app = server.build_app(credential_store=object(), sandbox_required=False)
    return TestClient(app)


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
            "preview": "hello B",
        },
        {
            "threadId": "A",
            "createdAt": _ts(1),
            "updatedAt": _ts(2),
            "turns": 1,
            "active": False,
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
    assert response.json()["error"]["code"] == "INVALID_ARGUMENT"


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
    assert response.json()["error"]["code"] == "NOT_FOUND"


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


# --- gate and auth ---------------------------------------------------


@pytest.mark.parametrize("path", ["/agui/sessions", "/agui/sessions/S/messages"])
def test_session_routes_do_not_exist_with_the_gate_off(monkeypatch, path) -> None:
    client = _serve(monkeypatch, _store(_task("t", "S", created=1)), gate=False)

    assert client.get(path).status_code == 404


@pytest.mark.parametrize("path", ["/agui/sessions", "/agui/sessions/S/messages"])
def test_session_routes_require_the_bearer_token(monkeypatch, path) -> None:
    store = _store(_task("t", "S", created=1))
    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1")
    monkeypatch.setenv("UAGENT_A2A_TOKEN", "session-test-token")
    monkeypatch.setattr(server, "_build_task_store", lambda: store)
    client = TestClient(
        server.build_app(
            credential_store=InMemoryCredentialStore(), sandbox_required=False
        )
    )

    assert client.get(path).status_code == 401
    authorized = client.get(
        path, headers={"Authorization": "Bearer session-test-token"}
    )
    assert authorized.status_code == 200
