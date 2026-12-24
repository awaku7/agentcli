"""A2A context continuation: a profile's conversation carries over.

Three layers are covered: the client puts a contextId on the wire when
asked, the server names a new context when the client does not and
replays earlier completed turns of a named context into the next
round, and the a2a_send tool continues the registry profile's
remembered context (or starts fresh with new_context).
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from uagent.a2a import server
from uagent.a2a.client import A2AClient
from uagent.a2a.task_store import InMemoryTaskStore, TaskRecord, TaskStatus
from uagent.i18n import _
from uagent.tools import a2a_send_tool, a2a_servers_tool


async def _allow_auth():
    return {"subject": "test"}


# ---------------------------------------------------------------------------
# Client wire shape


def _client_with_transport(handler) -> A2AClient:
    client = A2AClient(
        base_url="http://peer.invalid",
        token="tok",
        credential_store=SimpleNamespace(),
    )
    client._client = httpx.Client(
        base_url="http://peer.invalid",
        transport=httpx.MockTransport(handler),
        trust_env=False,
    )
    return client


def test_client_send_message_carries_context_id():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return httpx.Response(200, json={"task": {"id": "t1", "contextId": "ctx-9"}})

    client = _client_with_transport(handler)
    client.send_message(text="hello", context_id="ctx-9")
    assert captured["message"]["contextId"] == "ctx-9"


def test_client_send_message_omits_context_id_when_not_continuing():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return httpx.Response(200, json={"task": {"id": "t1"}})

    client = _client_with_transport(handler)
    client.send_message(text="hello")
    assert "contextId" not in captured["message"]


# ---------------------------------------------------------------------------
# Server continuation


def _serve(monkeypatch: pytest.MonkeyPatch, seen: list) -> TestClient:
    monkeypatch.setattr(server, "require_bearer_auth", _allow_auth)
    monkeypatch.setattr(server, "_build_task_store", InMemoryTaskStore)

    def fake_run_once(*, user_text, task_id, history=None):
        seen.append({"user_text": user_text, "history": list(history or [])})
        return {"role": "assistant", "content": f"reply: {user_text}"}, None

    monkeypatch.setattr(server, "run_once", fake_run_once)
    app = server.build_app(credential_store=object(), sandbox_required=False)
    return TestClient(app, headers={"A2A-Version": "1.0"})


def _send(client: TestClient, text: str, context_id: str | None = None) -> dict:
    message: dict = {"role": "ROLE_USER", "parts": [{"text": text}]}
    if context_id:
        message["contextId"] = context_id
    response = client.post("/message:send", json={"message": message})
    assert response.status_code == 200
    return response.json()["task"]


def test_server_assigns_context_and_replays_it_next_time(monkeypatch):
    seen: list = []
    with _serve(monkeypatch, seen) as client:
        first = _send(client, "first question")
        context_id = first["contextId"]
        assert context_id
        assert seen[0]["history"] == []

        second = _send(client, "follow-up", context_id)
        assert second["contextId"] == context_id
        assert seen[1]["history"] == [
            {"role": "user", "content": "first question"},
            {"role": "assistant", "content": "reply: first question"},
        ]

        # A different context starts empty.
        _send(client, "unrelated", "ctx-other")
        assert seen[2]["history"] == []


def test_server_history_survives_many_unrelated_tasks(monkeypatch):
    # More than a thousand stored tasks from other contexts must not
    # push this context's turns out of the history: the store filters
    # by context before any limit applies.
    store = InMemoryTaskStore()
    for i in range(1005):
        store.create(
            TaskRecord(
                id=f"other-{i}",
                created_at="2026-01-01T00:00:00Z",
                updated_at="2026-01-01T00:00:00Z",
                status=TaskStatus.SUCCEEDED.value,
                input_message={
                    "role": "ROLE_USER",
                    "parts": [{"text": f"unrelated {i}"}],
                    "contextId": "ctx-other",
                    "messageId": f"m-other-{i}",
                },
                output_message={"role": "assistant", "content": "unrelated reply"},
            )
        )
    store.create(
        TaskRecord(
            id="target-1",
            created_at="2026-01-02T00:00:00.100000Z",
            updated_at="2026-01-02T00:00:00.100000Z",
            status=TaskStatus.SUCCEEDED.value,
            input_message={
                "role": "ROLE_USER",
                "parts": [{"text": "kept question"}],
                "contextId": "ctx-target",
                "messageId": "m-target-1",
            },
            output_message={"role": "assistant", "content": "kept reply"},
        )
    )

    seen: list = []
    monkeypatch.setattr(server, "require_bearer_auth", _allow_auth)
    monkeypatch.setattr(server, "_build_task_store", lambda: store)

    def fake_run_once(*, user_text, task_id, history=None):
        seen.append({"user_text": user_text, "history": list(history or [])})
        return {"role": "assistant", "content": f"reply: {user_text}"}, None

    monkeypatch.setattr(server, "run_once", fake_run_once)
    app = server.build_app(credential_store=object(), sandbox_required=False)
    with TestClient(app, headers={"A2A-Version": "1.0"}) as client:
        _send(client, "next question", "ctx-target")
    assert seen[0]["history"] == [
        {"role": "user", "content": "kept question"},
        {"role": "assistant", "content": "kept reply"},
    ]


def test_server_history_limits_long_context_to_latest_turns(monkeypatch):
    # A long-lived context contributes only its latest ten completed
    # turns; retrieving them must not walk the whole history.
    store = InMemoryTaskStore()
    for i in range(15):
        stamp = f"2026-01-01T00:00:{i:02d}.000000Z"
        store.create(
            TaskRecord(
                id=f"long-{i:02d}",
                created_at=stamp,
                updated_at=stamp,
                status=TaskStatus.SUCCEEDED.value,
                input_message={
                    "role": "ROLE_USER",
                    "parts": [{"text": f"question {i}"}],
                    "contextId": "ctx-long",
                    "messageId": f"m-long-{i}",
                },
                output_message={"role": "assistant", "content": f"answer {i}"},
            )
        )

    seen: list = []
    monkeypatch.setattr(server, "require_bearer_auth", _allow_auth)
    monkeypatch.setattr(server, "_build_task_store", lambda: store)

    def fake_run_once(*, user_text, task_id, history=None):
        seen.append({"user_text": user_text, "history": list(history or [])})
        return {"role": "assistant", "content": f"reply: {user_text}"}, None

    monkeypatch.setattr(server, "run_once", fake_run_once)
    app = server.build_app(credential_store=object(), sandbox_required=False)
    with TestClient(app, headers={"A2A-Version": "1.0"}) as client:
        _send(client, "next question", "ctx-long")
    expected: list = []
    for i in range(5, 15):
        expected.append({"role": "user", "content": f"question {i}"})
        expected.append({"role": "assistant", "content": f"answer {i}"})
    assert seen[0]["history"] == expected


def test_server_history_keeps_order_for_turns_within_one_second(monkeypatch):
    seen: list = []
    with _serve(monkeypatch, seen) as client:
        first = _send(client, "turn one")
        context_id = first["contextId"]
        _send(client, "turn two", context_id)
        _send(client, "turn three", context_id)
    # The three sends run back to back, well within one second; the
    # replayed history must still follow conversation order.
    assert seen[2]["history"] == [
        {"role": "user", "content": "turn one"},
        {"role": "assistant", "content": "reply: turn one"},
        {"role": "user", "content": "turn two"},
        {"role": "assistant", "content": "reply: turn two"},
    ]


def test_server_skips_failed_turns_in_history(monkeypatch):
    seen: list = []
    monkeypatch.setattr(server, "require_bearer_auth", _allow_auth)
    monkeypatch.setattr(server, "_build_task_store", InMemoryTaskStore)
    calls = {"n": 0}

    def flaky_run_once(*, user_text, task_id, history=None):
        calls["n"] += 1
        seen.append(list(history or []))
        if calls["n"] == 1:
            return {"role": "assistant", "content": ""}, {
                "code": "INTERNAL",
                "message": "boom",
            }
        return {"role": "assistant", "content": "ok"}, None

    monkeypatch.setattr(server, "run_once", flaky_run_once)
    app = server.build_app(credential_store=object(), sandbox_required=False)
    with TestClient(app, headers={"A2A-Version": "1.0"}) as client:
        first = _send(client, "will fail")
        _send(client, "after failure", first["contextId"])
        # The failed turn contributed neither its question nor a reply.
        assert seen[1] == []


def _run_engine_turn(monkeypatch, rounds):
    """One engine turn after an answered one, with ``rounds`` as the round loop."""
    from uagent import core
    import uagent.uagent_llm as uagent_llm
    import uagent.providers.util_providers as util_providers
    import uagent.util_tools as util_tools
    from uagent.a2a.engine import run_once_uag
    from uagent.runtime import session_store
    from uagent.runtime.execution import lifecycle_execution

    monkeypatch.setattr(
        util_providers, "make_client", lambda _core: ("openai", object(), "model")
    )
    monkeypatch.setattr(
        session_store,
        "attach_opt_in_session_store",
        lambda *_args, **_kwargs: (None, "a2a-history-session"),
    )
    monkeypatch.setattr(
        session_store, "detach_opt_in_session_store", lambda *_args: None
    )
    monkeypatch.setattr(util_tools, "build_initial_messages", lambda **_kw: [])
    monkeypatch.setattr(core, "log_message", lambda _message: None)
    monkeypatch.setattr(uagent_llm, "run_llm_rounds", rounds)

    history = [
        {"role": "user", "content": "first question"},
        {"role": "assistant", "content": "stale reply"},
    ]
    with lifecycle_execution():
        return run_once_uag(
            user_text="follow-up", task_id="task-history-failure", history=history
        )


def test_engine_does_not_replay_history_reply_when_turn_produces_none(monkeypatch):
    # A round loop can end without appending a new assistant message;
    # the engine must then report "No assistant message produced"
    # instead of returning the replayed history's last reply as this
    # turn's success.
    message, error = _run_engine_turn(monkeypatch, lambda *_args, **_kwargs: None)

    assert message == {"role": "assistant", "content": ""}
    assert error is not None and error["code"] == "INTERNAL"
    assert error["message"] == _("No assistant message produced.")


def test_engine_reports_why_the_provider_failed(monkeypatch):
    from uagent.runtime.llm_error_log import record_llm_error

    secret = "sk" + "-secret-value"

    def failing_rounds(*_args, **_kwargs):
        for reason in ("retried", "The model `gpt-x` does not exist"):
            record_llm_error(
                core=None,
                provider="openai",
                model="gpt-x",
                error=RuntimeError(reason + "\napi_" + "key=" + secret),
                messages=[],
            )

    message, error = _run_engine_turn(monkeypatch, failing_rounds)

    assert message == {"role": "assistant", "content": ""}
    assert error is not None and error["code"] == "INTERNAL"
    assert error["message"].startswith("The model `gpt-x` does not exist")
    assert secret not in error["message"]


# ---------------------------------------------------------------------------
# Send tool + registry memory


@pytest.fixture()
def tool_env(tmp_path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(a2a_servers_tool, "get_state_dir", lambda: tmp_path)
    cfg = {
        "version": 1,
        "default": "peer",
        "servers": [
            {"name": "peer", "base_url": "http://peer.invalid", "token": "tok"}
        ],
    }
    path = tmp_path / "a2a" / "a2a_servers.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(cfg), encoding="utf-8")
    return tmp_path


class _FakeClient:
    instances: list = []

    def __init__(self, **kwargs):
        self.sent: list = []
        _FakeClient.instances.append(self)

    def send_message(self, *, text, return_immediately=False, context_id=None):
        self.sent.append({"text": text, "context_id": context_id})
        return {"task": {"id": "t1", "contextId": context_id or "ctx-new"}}


def _run_send(monkeypatch: pytest.MonkeyPatch, args: dict) -> dict:
    _FakeClient.instances = []
    import uagent.a2a.client as client_mod

    monkeypatch.setattr(client_mod, "A2AClient", _FakeClient)
    return json.loads(a2a_send_tool.run_tool(args))


def test_send_tool_remembers_and_continues_context(tool_env, monkeypatch):
    first = _run_send(monkeypatch, {"message": "hello"})
    assert first["ok"] is True
    assert _FakeClient.instances[-1].sent[0]["context_id"] is None

    # The server-assigned context was remembered on the profile.
    profile = a2a_servers_tool.resolve_profile("peer")
    assert profile["context_id"] == "ctx-new"

    second = _run_send(monkeypatch, {"message": "again"})
    assert second["ok"] is True
    assert _FakeClient.instances[-1].sent[0]["context_id"] == "ctx-new"


def test_send_tool_remembers_context_on_resolved_profile(tool_env, monkeypatch):
    # The registry default changes while the request is running: the
    # returned context still belongs to the profile the message was
    # actually sent to, not to the newly selected default.
    cfg_path = tool_env / "a2a" / "a2a_servers.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    cfg["servers"].append(
        {"name": "other", "base_url": "http://other.invalid", "token": "tok2"}
    )
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

    class _SwitchingClient(_FakeClient):
        def send_message(self, *, text, return_immediately=False, context_id=None):
            cfg_now = json.loads(cfg_path.read_text(encoding="utf-8"))
            cfg_now["default"] = "other"
            cfg_path.write_text(json.dumps(cfg_now), encoding="utf-8")
            return super().send_message(
                text=text,
                return_immediately=return_immediately,
                context_id=context_id,
            )

    _FakeClient.instances = []
    import uagent.a2a.client as client_mod

    monkeypatch.setattr(client_mod, "A2AClient", _SwitchingClient)
    result = json.loads(a2a_send_tool.run_tool({"message": "hello"}))
    assert result["ok"] is True
    assert a2a_servers_tool.resolve_profile("peer")["context_id"] == "ctx-new"
    assert "context_id" not in a2a_servers_tool.resolve_profile("other")


def test_send_tool_new_context_starts_fresh(tool_env, monkeypatch):
    _run_send(monkeypatch, {"message": "hello"})
    _run_send(monkeypatch, {"message": "fresh", "new_context": True})
    assert _FakeClient.instances[-1].sent[0]["context_id"] is None


def test_remember_profile_context_roundtrip(tool_env):
    assert a2a_servers_tool.remember_profile_context("peer", "ctx-1") is True
    assert a2a_servers_tool.resolve_profile("peer")["context_id"] == "ctx-1"
    assert a2a_servers_tool.remember_profile_context(None, "ctx-2") is True
    assert a2a_servers_tool.resolve_profile("peer")["context_id"] == "ctx-2"
    assert a2a_servers_tool.remember_profile_context("peer", "") is True
    assert "context_id" not in a2a_servers_tool.resolve_profile("peer")
    assert a2a_servers_tool.remember_profile_context("missing", "ctx") is False
