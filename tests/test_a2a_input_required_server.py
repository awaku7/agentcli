"""A2A input-required over HTTP: ask, answer by taskId, cancel, stream.

The model is faked: a turn whose user text is "book" asks the
requester a question the way human_ask does inside an A2A task turn
(it records the question in the turn's slot and the engine returns an
input-required result); any other turn completes.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from uagent.a2a import server as a2a_server
from uagent.a2a.client import A2AClient, input_request
from uagent.a2a.server import build_app
from uagent.auth import Credential, CredentialKind, InMemoryCredentialStore
from uagent.runtime.input_request import InputRequest, current_slot
from uagent.tools import a2a_send_tool, a2a_servers_tool

HEADERS = {"A2A-Version": "1.0", "Authorization": "Bearer stored-token"}


@pytest.fixture()
def state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    monkeypatch.setenv("UAGENT_STATE_DIR", str(state))
    return state


def _store() -> InMemoryCredentialStore:
    store = InMemoryCredentialStore()
    store.set(
        Credential(name="a2a/default", kind=CredentialKind.A2A, secret="stored-token")
    )
    return store


@pytest.fixture()
def harness(state_dir: Path, monkeypatch: pytest.MonkeyPatch):
    calls: list[dict] = []

    def fake_run_once(*, user_text, task_id, history=None, **_kwargs):
        calls.append(
            {
                "user_text": user_text,
                "history": list(history or []),
                "slot": current_slot(),
            }
        )
        if user_text == "slow book":
            import time

            time.sleep(0.8)
            current_slot().offer(InputRequest("From where?"))
            return {
                "role": "assistant",
                "content": "From where?",
                "input_required": True,
            }, None
        if user_text == "book":
            slot = current_slot()
            assert slot is not None
            slot.offer(InputRequest("From where?"))
            return {
                "role": "assistant",
                "content": "From where?",
                "input_required": True,
                "replay": "Searched flights.\nI asked the requester:\nFrom where?",
            }, None
        return {"role": "assistant", "content": f"booked: {user_text}"}, None

    monkeypatch.setattr(a2a_server, "run_once", fake_run_once)
    app = build_app(
        credential_store=_store(), sandbox_required=False, tck_scenarios_enabled=True
    )
    # Entered, so one event loop serves every request: a task sent with
    # returnImmediately keeps running between requests.
    with TestClient(app, headers=HEADERS) as client:
        yield client, calls


def _send(client, text: str, **message_fields):
    message = {"messageId": f"m-{text}", "role": "ROLE_USER", "parts": [{"text": text}]}
    message.update(message_fields)
    return client.post("/message:send", json={"message": message})


def _stream(client, text: str, **message_fields) -> list[dict]:
    message = {"messageId": f"s-{text}", "role": "ROLE_USER", "parts": [{"text": text}]}
    message.update(message_fields)
    with client.stream("POST", "/message:stream", json={"message": message}) as resp:
        assert resp.status_code == 200
        return [
            json.loads(line[len("data: ") :])
            for line in resp.iter_lines()
            if line.startswith("data: ")
        ]


def _error_info(response) -> dict:
    (info,) = response.json()["error"]["details"]
    return info


def test_a_question_puts_the_task_in_input_required(harness) -> None:
    client, calls = harness

    sent = _send(client, "book")

    assert sent.status_code == 200
    task = sent.json()["task"]
    assert task["status"]["state"] == "TASK_STATE_INPUT_REQUIRED"
    assert task["status"]["message"]["parts"] == [{"text": "From where?"}]
    assert task["status"]["message"]["role"] == "ROLE_AGENT"
    assert "artifacts" not in task or task["artifacts"] == []
    assert calls[0]["slot"] is not None

    fetched = client.get(f"/tasks/{task['id']}").json()
    assert fetched["status"]["state"] == "TASK_STATE_INPUT_REQUIRED"
    listed = client.get("/tasks", params={"status": "TASK_STATE_INPUT_REQUIRED"})
    assert [t["id"] for t in listed.json()["tasks"]] == [task["id"]]


def test_the_answer_resumes_the_same_task(harness) -> None:
    client, calls = harness
    task = _send(client, "book").json()["task"]

    # Only taskId: the contextId comes from the task (A2A §3.4).
    answered = _send(client, "Tokyo", taskId=task["id"])

    assert answered.status_code == 200
    done = answered.json()["task"]
    assert done["id"] == task["id"]
    assert done["contextId"] == task["contextId"]
    assert done["status"]["state"] == "TASK_STATE_COMPLETED"
    assert done["artifacts"][0]["parts"] == [{"text": "booked: Tokyo"}]
    texts = [m["parts"][0]["text"] for m in done["history"]]
    assert texts == ["book", "From where?", "Tokyo", "booked: Tokyo"]
    # The resumed turn gets the first input and the work it did before
    # asking, and the answer as the new user message.
    assert calls[1]["user_text"] == "Tokyo"
    assert calls[1]["history"][-2:] == [
        {"role": "user", "content": "book"},
        {
            "role": "assistant",
            "content": "Searched flights.\nI asked the requester:\nFrom where?",
        },
    ]


def test_a_later_task_in_the_context_sees_the_whole_exchange(harness) -> None:
    client, calls = harness
    task = _send(client, "book").json()["task"]
    _send(client, "Tokyo", taskId=task["id"])

    _send(client, "thanks", contextId=task["contextId"])

    assert calls[-1]["history"] == [
        {"role": "user", "content": "book"},
        {
            "role": "assistant",
            "content": "Searched flights.\nI asked the requester:\nFrom where?",
        },
        {"role": "user", "content": "Tokyo"},
        {"role": "assistant", "content": "booked: Tokyo"},
    ]


def test_a_mismatching_context_is_rejected(harness) -> None:
    client, _calls = harness
    task = _send(client, "book").json()["task"]

    rejected = _send(client, "Tokyo", taskId=task["id"], contextId="other")

    assert rejected.status_code == 400
    assert rejected.json()["error"]["status"] == "INVALID_ARGUMENT"
    still = client.get(f"/tasks/{task['id']}").json()
    assert still["status"]["state"] == "TASK_STATE_INPUT_REQUIRED"


def test_a_waiting_task_can_be_cancelled_and_then_takes_no_answer(
    harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.runtime import mxc_backend

    closed: list = []
    monkeypatch.setattr(
        mxc_backend,
        "current_session_manager",
        lambda: SimpleNamespace(close_scope=closed.append),
    )
    client, calls = harness
    task = _send(client, "book").json()["task"]

    cancelled = client.post(f"/tasks/{task['id']}:cancel")

    assert cancelled.status_code == 200
    assert cancelled.json()["status"]["state"] == "TASK_STATE_CANCELED"
    # The workspace parked for the task's next turn is removed.
    assert [scope.scope_id for scope in closed] == [task["id"]]
    late = _send(client, "Tokyo", taskId=task["id"])
    assert late.status_code == 400
    assert _error_info(late)["reason"] == "UNSUPPORTED_OPERATION"
    assert len(calls) == 1


def test_streams_stop_at_the_question_and_resume_on_the_answer(harness) -> None:
    client, _calls = harness

    asked = _stream(client, "book")

    task_id = asked[0]["task"]["id"]
    final = asked[-1]["statusUpdate"]["status"]
    assert final["state"] == "TASK_STATE_INPUT_REQUIRED"
    assert final["message"]["parts"] == [{"text": "From where?"}]
    assert not any("artifactUpdate" in event for event in asked)

    resumed = _stream(client, "Osaka", taskId=task_id)

    assert resumed[0]["task"]["id"] == task_id
    assert resumed[-1]["statusUpdate"]["status"]["state"] == "TASK_STATE_COMPLETED"
    artifacts = [e["artifactUpdate"] for e in resumed if "artifactUpdate" in e]
    assert artifacts[0]["artifact"]["parts"] == [{"text": "booked: Osaka"}]


def test_a_subscription_ends_when_the_task_asks(harness) -> None:
    client, _calls = harness
    started = client.post(
        "/message:send",
        json={
            "message": {
                "messageId": "m-slow",
                "role": "ROLE_USER",
                "parts": [{"text": "slow book"}],
            },
            "configuration": {"returnImmediately": True},
        },
    ).json()["task"]

    with client.stream("POST", f"/tasks/{started['id']}:subscribe") as resp:
        events = [
            json.loads(line[len("data: ") :])
            for line in resp.iter_lines()
            if line.startswith("data: ")
        ]

    assert "task" in events[0]
    last = events[-1]["statusUpdate"]["status"]
    assert last["state"] == "TASK_STATE_INPUT_REQUIRED"
    assert last["message"]["parts"] == [{"text": "From where?"}]


def test_tck_input_required_scenario_and_its_follow_ups(harness) -> None:
    client, calls = harness

    first = client.post(
        "/message:send",
        json={
            "message": {
                "messageId": "tck-input-required-1",
                "role": "ROLE_USER",
                "parts": [{"text": "TCK prerequisite task creation"}],
            }
        },
    ).json()["task"]
    assert first["status"]["state"] == "TASK_STATE_INPUT_REQUIRED"

    for index, text in enumerate(["TCK history message 1", "TCK history message 2"]):
        again = client.post(
            "/message:send",
            json={
                "message": {
                    "messageId": f"tck-input-required-1-{index}",
                    "taskId": first["id"],
                    "role": "ROLE_USER",
                    "parts": [{"text": text}],
                }
            },
        ).json()["task"]
        assert again["status"]["state"] == "TASK_STATE_INPUT_REQUIRED"

    done = client.post(
        "/message:send",
        json={
            "message": {
                "messageId": "tck-complete-task-1",
                "taskId": first["id"],
                "role": "ROLE_USER",
                "parts": [{"text": "TCK complete after history"}],
            }
        },
    ).json()["task"]

    assert done["status"]["state"] == "TASK_STATE_COMPLETED"
    assert done["artifacts"][0]["parts"] == [{"text": "Hello from TCK"}]
    user_texts = [
        m["parts"][0]["text"] for m in done["history"] if m["role"] == "ROLE_USER"
    ]
    assert user_texts == [
        "TCK prerequisite task creation",
        "TCK history message 1",
        "TCK history message 2",
        "TCK complete after history",
    ]
    assert calls == []


# ---------------------------------------------------------------------------
# Client side


def _client(handler) -> A2AClient:
    client = A2AClient(
        base_url="http://peer.invalid", token="tok", credential_store=SimpleNamespace()
    )
    client._client = httpx.Client(
        base_url="http://peer.invalid",
        transport=httpx.MockTransport(handler),
        trust_env=False,
    )
    return client


WAITING = {
    "id": "t-1",
    "contextId": "c-1",
    "status": {
        "state": "TASK_STATE_INPUT_REQUIRED",
        "message": {"role": "ROLE_AGENT", "parts": [{"text": "From where?"}]},
    },
}


def test_client_answers_a_task_by_its_id() -> None:
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return httpx.Response(200, json={"task": WAITING})

    _client(handler).send_message(text="Tokyo", task_id="t-1")

    assert captured["message"]["taskId"] == "t-1"
    assert "contextId" not in captured["message"]


def test_client_poll_stops_when_the_task_asks_for_input() -> None:
    polls: list = []

    def handler(request: httpx.Request) -> httpx.Response:
        polls.append(request.url.path)
        return httpx.Response(200, json=WAITING)

    task = _client(handler).poll_task(task_id="t-1", interval_ms=10)

    assert len(polls) == 1
    assert input_request(task) == {"task_id": "t-1", "question": "From where?"}
    assert (
        input_request({"task": {"status": {"state": "TASK_STATE_COMPLETED"}}}) is None
    )


@pytest.fixture()
def tool_env(tmp_path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(a2a_servers_tool, "get_state_dir", lambda: tmp_path)
    cfg = {
        "version": 1,
        "default": "peer",
        "servers": [{"name": "peer", "base_url": "http://peer.invalid", "token": "t"}],
    }
    path = tmp_path / "a2a" / "a2a_servers.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(cfg), encoding="utf-8")
    return tmp_path


def test_a2a_send_surfaces_the_question_and_sends_the_answer(
    tool_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[dict] = []

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        def send_message(self, **kwargs):
            sent.append(kwargs)
            if kwargs.get("task_id"):
                return {
                    "task": {
                        "id": "t-1",
                        "contextId": "c-1",
                        "status": {"state": "TASK_STATE_COMPLETED"},
                    }
                }
            return {"task": WAITING}

    import uagent.a2a.client as client_mod

    monkeypatch.setattr(client_mod, "A2AClient", FakeClient)

    asked = json.loads(a2a_send_tool.run_tool({"message": "Book a flight"}))

    assert asked["ok"] is True
    assert asked["d"]["input_required"] == {"task_id": "t-1", "question": "From where?"}
    assert "From where?" in asked["msg"]
    assert "task_id=t-1" in asked["msg"]

    answered = json.loads(
        a2a_send_tool.run_tool({"message": "Tokyo", "task_id": "t-1"})
    )

    assert answered["ok"] is True
    assert "input_required" not in answered["d"]
    assert sent[-1]["task_id"] == "t-1"
    assert sent[-1]["context_id"] is None


def test_retention_removes_workspaces_parked_for_deleted_tasks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uagent.a2a.task_store import InMemoryTaskStore, TaskRecord
    from uagent.runtime import mxc_backend

    closed: list = []
    manager = SimpleNamespace(
        parked_a2a_task_ids=lambda: {"kept", "gone"},
        close_scope=closed.append,
    )
    monkeypatch.setattr(mxc_backend, "current_session_manager", lambda: manager)
    store = InMemoryTaskStore()
    store.create(TaskRecord(id="kept", input_message={}))

    assert a2a_server._sweep_parked_workspaces(store) == 1
    assert [scope.scope_id for scope in closed] == ["gone"]
