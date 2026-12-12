from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from uagent.a2a import discovery
from uagent.a2a.server import build_app
from uagent.auth import Credential, CredentialKind, InMemoryCredentialStore


@pytest.fixture()
def state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    monkeypatch.setenv("UAGENT_STATE_DIR", str(state))
    return state


def test_identity_created_once_and_persisted(state_dir: Path) -> None:
    first = discovery.load_or_create_identity()
    second = discovery.load_or_create_identity()
    assert first == second
    assert UUID(first.agent_uuid).version == 4
    assert first.boot_id == 0
    assert (state_dir / "a2a" / "agent_identity.json").is_file()


def test_note_agent_start_increments_boot_id_keeps_uuid(
    state_dir: Path,
) -> None:
    created = discovery.load_or_create_identity()
    started = discovery.note_agent_start()
    restarted = discovery.note_agent_start()
    assert started.agent_uuid == created.agent_uuid
    assert started.boot_id == created.boot_id + 1
    assert restarted.boot_id == started.boot_id + 1
    # A plain load after starts sees the bumped boot ID, unchanged UUID.
    loaded = discovery.load_or_create_identity()
    assert loaded == restarted


def test_note_agent_start_records_the_listen_port(state_dir: Path) -> None:
    started = discovery.note_agent_start(port=9999)
    assert started.port == 9999
    # The recorded port survives a plain load (a separate client
    # process reads the same file) and a later start that does not
    # pass a port, and is replaced when a new port is passed.
    assert discovery.load_or_create_identity().port == 9999
    assert discovery.note_agent_start().port == 9999
    assert discovery.note_agent_start(port=8765).port == 8765
    # An OS-assigned ephemeral port (0) cannot be recorded: it
    # clears the stale port instead of pointing clients at it.
    assert discovery.note_agent_start(port=0).port is None


def test_note_agent_start_records_the_listen_host(state_dir: Path) -> None:
    started = discovery.note_agent_start(host="127.0.0.2")
    assert started.host == "127.0.0.2"
    # Like the port, the recorded host survives a plain load and a
    # later start that does not pass a host, and is replaced when a
    # new host is passed.
    assert discovery.load_or_create_identity().host == "127.0.0.2"
    assert discovery.note_agent_start().host == "127.0.0.2"
    assert discovery.note_agent_start(host="0.0.0.0").host == "0.0.0.0"
    # An empty host cannot name the listener: it clears the stale
    # host instead of pointing clients at an empty address.
    assert discovery.note_agent_start(host="").host is None
    # A host that could break out of a URL authority is not kept.
    assert discovery.note_agent_start(host="127.0.0.1/evil").host is None


def test_identity_file_without_a_port_loads_with_none(state_dir: Path) -> None:
    path = discovery.identity_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        '{"agent_uuid": "3f6b2c90-6f5f-4c1e-9d3a-2b7f0a1c8e55", "boot_id": 2}',
        encoding="utf-8",
    )
    identity = discovery.load_or_create_identity()
    assert identity.boot_id == 2
    assert identity.port is None
    assert identity.host is None


def test_identity_corrupt_file_is_replaced(state_dir: Path) -> None:
    path = discovery.identity_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"agent_uuid": "not-a-uuid"}', encoding="utf-8")
    identity = discovery.load_or_create_identity()
    assert UUID(identity.agent_uuid).version == 4
    # The replacement was persisted.
    assert discovery.load_or_create_identity() == identity


def test_advertise_settings_default_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("UAGENT_A2A_DISCOVERY_ADVERTISE", raising=False)
    monkeypatch.delenv("UAGENT_A2A_DISCOVERY_INTERFACES", raising=False)
    monkeypatch.delenv("UAGENT_A2A_DISCOVERY_SUBNETS", raising=False)
    assert discovery.advertise_enabled() is False
    assert discovery.advertise_interfaces() == []
    assert discovery.advertise_subnets() == []


def test_advertise_settings_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UAGENT_A2A_DISCOVERY_ADVERTISE", "1")
    monkeypatch.setenv("UAGENT_A2A_DISCOVERY_INTERFACES", "eth0, wlan0 ,")
    monkeypatch.setenv("UAGENT_A2A_DISCOVERY_SUBNETS", "192.168.1.0/24")
    assert discovery.advertise_enabled() is True
    assert discovery.advertise_interfaces() == ["eth0", "wlan0"]
    assert discovery.advertise_subnets() == ["192.168.1.0/24"]


def _store() -> InMemoryCredentialStore:
    store = InMemoryCredentialStore()
    store.set(
        Credential(
            name="a2a/default",
            kind=CredentialKind.A2A,
            secret="stored-token",
        )
    )
    return store


def test_agent_card_brackets_an_ipv6_hint_host(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Regression: with an IPv6 wildcard (or literal) bind host and
    # no public base URL, the card declared http://::1:8765 -- an
    # authority httpx rejects -- so clients could not use the
    # declared interface URL. The hint host is the bracketed IPv6
    # loopback for "::" and a bracketed literal otherwise.
    monkeypatch.setenv("UAGENT_A2A_HOST", "::")
    app = build_app(credential_store=_store(), sandbox_required=False)
    card = (
        TestClient(app, headers={"A2A-Version": "1.0"})
        .get("/.well-known/agent-card.json")
        .json()
    )
    urls = [i["url"] for i in card["supportedInterfaces"]]
    assert urls and all(u.startswith("http://[::1]:") for u in urls)

    monkeypatch.setenv("UAGENT_A2A_HOST", "2001:db8::5")
    app = build_app(credential_store=_store(), sandbox_required=False)
    card = (
        TestClient(app, headers={"A2A-Version": "1.0"})
        .get("/.well-known/agent-card.json")
        .json()
    )
    urls = [i["url"] for i in card["supportedInterfaces"]]
    assert urls and all(u.startswith("http://[2001:db8::5]:") for u in urls)


def test_agent_card_is_standard_shape(state_dir: Path) -> None:
    app = build_app(credential_store=_store(), sandbox_required=False)
    client = TestClient(app, headers={"A2A-Version": "1.0"})
    response = client.get("/.well-known/agent-card.json")
    assert response.status_code == 200
    card = response.json()

    # The implementation version is present; the protocol version
    # lives in supportedInterfaces (A2A 1.0 has no top-level
    # protocolVersion, url, or preferredTransport fields).
    assert card["version"]
    assert card["name"] == "uagent"
    assert card["provider"]["organization"] == "UAG Project"
    assert "protocolVersion" not in card
    assert "url" not in card
    assert "preferredTransport" not in card

    # Authentication is declared the standard way: each scheme is a
    # typed wrapper and requirement scopes are StringList objects.
    assert card["securitySchemes"]["bearer"] == {
        "httpAuthSecurityScheme": {"scheme": "bearer"},
    }
    assert card["securityRequirements"] == [{"schemes": {"bearer": {"list": []}}}]

    # The advertised interface names its protocol binding the
    # standard way and carries the protocol version.
    (interface,) = card["supportedInterfaces"]
    assert interface["protocolBinding"] == "HTTP+JSON"
    assert interface["protocolVersion"] == "1.0"
    assert interface["url"].startswith("http")

    # The discovery extension is declared with the persisted UUID.
    extensions = card["capabilities"]["extensions"]
    assert len(extensions) == 1
    extension = extensions[0]
    assert extension["uri"] == discovery.EXTENSION_URI
    assert extension["required"] is False
    identity = discovery.load_or_create_identity()
    assert extension["params"] == {
        "serviceType": discovery.SSDP_SERVICE_TYPE,
        "agentUuid": identity.agent_uuid,
    }

    assert card["skills"]
    # The old UAG-specific card fields are gone.
    assert "endpoints" not in card
    assert "authentication" not in card


def test_agent_card_survives_identity_persistence_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uagent.a2a import server as a2a_server

    def _fail() -> None:
        raise OSError("state directory is read-only")

    monkeypatch.setattr(a2a_server, "load_or_create_identity", _fail)
    app = build_app(credential_store=_store(), sandbox_required=False)
    client = TestClient(app, headers={"A2A-Version": "1.0"})

    first = client.get("/.well-known/agent-card.json")
    assert first.status_code == 200
    second = client.get("/.well-known/agent-card.json")
    assert second.status_code == 200
    # The fallback identity is retained for the process lifetime, so
    # repeated card requests advertise the same agent UUID.
    first_uuid = first.json()["capabilities"]["extensions"][0]["params"]["agentUuid"]
    second_uuid = second.json()["capabilities"]["extensions"][0]["params"]["agentUuid"]
    assert UUID(first_uuid).version == 4
    assert first_uuid == second_uuid


def test_extended_agent_card_matches_public_card(state_dir: Path) -> None:
    app = build_app(credential_store=_store(), sandbox_required=False)
    client = TestClient(app, headers={"A2A-Version": "1.0"})

    unauthenticated = client.get("/extendedAgentCard")
    assert unauthenticated.status_code in (401, 403, 503)

    response = client.get(
        "/extendedAgentCard",
        headers={"Authorization": "Bearer stored-token"},
    )
    assert response.status_code == 200
    public = client.get("/.well-known/agent-card.json").json()
    assert response.json() == public


def test_standard_message_round_trip(state_dir: Path, monkeypatch) -> None:
    from uagent.a2a import server as a2a_server

    monkeypatch.setattr(
        a2a_server,
        "run_once",
        lambda *, user_text, task_id, history=None: (
            {"role": "assistant", "content": f"echo: {user_text}"},
            None,
        ),
    )
    app = build_app(credential_store=_store(), sandbox_required=False)
    client = TestClient(app, headers={"A2A-Version": "1.0"})
    headers = {"Authorization": "Bearer stored-token"}

    response = client.post(
        "/message:send",
        json={
            "message": {
                "messageId": "msg-1",
                "role": "ROLE_USER",
                "parts": [{"text": "hello"}],
            }
        },
        headers=headers,
    )
    assert response.status_code == 200
    task = response.json()["task"]
    assert task["status"]["state"] == "TASK_STATE_COMPLETED"
    history = task["history"]
    assert history[0]["messageId"] == "msg-1"
    assert history[0]["parts"][0]["text"] == "hello"
    assert history[1]["role"] == "ROLE_AGENT"
    assert history[1]["parts"][0]["text"] == "echo: hello"

    # GetTask returns the task itself, not a wrapper.
    fetched = client.get(f"/tasks/{task['id']}", headers=headers)
    assert fetched.status_code == 200
    assert fetched.json()["id"] == task["id"]
    assert fetched.json()["status"]["state"] == "TASK_STATE_COMPLETED"

    # ListTasks carries the standard paging fields.
    listed = client.get("/tasks", headers=headers)
    assert listed.status_code == 200
    body = listed.json()
    assert body["totalSize"] >= 1
    assert body["pageSize"] >= 1
    assert any(t["id"] == task["id"] for t in body["tasks"])


def test_serialized_parts_carry_only_the_active_content_field(
    state_dir: Path, monkeypatch
) -> None:
    from uagent.a2a import server as a2a_server
    from uagent.a2a.models import Part

    # The content fields share a oneof and ``data`` is a
    # google.protobuf.Value, whose JSON null is a present value: a
    # text part serialized with "data": null alongside its text
    # parses back as a data part and loses the text.
    text_dump = Part(text="hello").model_dump()
    assert text_dump["text"] == "hello"
    assert "data" not in text_dump
    assert "raw" not in text_dump
    assert "url" not in text_dump
    data_dump = Part(data={"k": 1}).model_dump()
    assert data_dump["data"] == {"k": 1}
    assert "text" not in data_dump
    # An explicitly supplied JSON null is a real data value, not an
    # absent field, so it survives serialization.
    null_data_dump = Part.model_validate({"data": None}).model_dump()
    assert "data" in null_data_dump and null_data_dump["data"] is None
    assert "text" not in null_data_dump

    monkeypatch.setattr(
        a2a_server,
        "run_once",
        lambda *, user_text, task_id, history=None: (
            {"role": "assistant", "content": f"echo: {user_text}"},
            None,
        ),
    )
    app = build_app(credential_store=_store(), sandbox_required=False)
    client = TestClient(app, headers={"A2A-Version": "1.0"})
    headers = {"Authorization": "Bearer stored-token"}

    response = client.post(
        "/message:send",
        json={
            "message": {
                "messageId": "msg-1",
                "role": "ROLE_USER",
                "parts": [{"text": "hello"}],
            }
        },
        headers=headers,
    )
    assert response.status_code == 200
    task = response.json()["task"]
    content_fields = {"text", "data", "raw", "url"}
    for message in task["history"]:
        for part in message["parts"]:
            assert set(part) & content_fields == {"text"}
    (artifact,) = task["artifacts"]
    assert set(artifact["parts"][0]) & content_fields == {"text"}


def test_output_message_carries_task_and_context_ids(
    state_dir: Path, monkeypatch
) -> None:
    from uagent.a2a import server as a2a_server

    monkeypatch.setattr(
        a2a_server,
        "run_once",
        lambda *, user_text, task_id, history=None: (
            {"role": "assistant", "content": f"echo: {user_text}"},
            None,
        ),
    )
    app = build_app(credential_store=_store(), sandbox_required=False)
    client = TestClient(app, headers={"A2A-Version": "1.0"})
    headers = {"Authorization": "Bearer stored-token"}

    response = client.post(
        "/message:send",
        json={
            "message": {
                "messageId": "msg-1",
                "role": "ROLE_USER",
                "contextId": "ctx-a",
                "parts": [{"text": "hello"}],
            }
        },
        headers=headers,
    )
    assert response.status_code == 200
    task = response.json()["task"]
    assert task["contextId"] == "ctx-a"
    # Engine outputs carry only role/content; the returned agent
    # message must still name its context and its task.
    agent_message = task["history"][1]
    assert agent_message["role"] == "ROLE_AGENT"
    assert agent_message["contextId"] == "ctx-a"
    assert agent_message["taskId"] == task["id"]

    # The identifiers survive later task retrieval too.
    fetched = client.get(f"/tasks/{task['id']}", headers=headers)
    assert fetched.status_code == 200
    fetched_agent_message = fetched.json()["history"][1]
    assert fetched_agent_message["contextId"] == "ctx-a"
    assert fetched_agent_message["taskId"] == task["id"]


def test_completed_task_publishes_output_as_artifact(
    state_dir: Path, monkeypatch
) -> None:
    from uagent.a2a import server as a2a_server

    monkeypatch.setattr(
        a2a_server,
        "run_once",
        lambda *, user_text, task_id, history=None: (
            {"role": "assistant", "content": f"echo: {user_text}"},
            None,
        ),
    )
    app = build_app(credential_store=_store(), sandbox_required=False)
    client = TestClient(app, headers={"A2A-Version": "1.0"})
    headers = {"Authorization": "Bearer stored-token"}

    response = client.post(
        "/message:send",
        json={
            "message": {
                "messageId": "msg-1",
                "role": "ROLE_USER",
                "parts": [{"text": "hello"}],
            }
        },
        headers=headers,
    )
    assert response.status_code == 200
    task = response.json()["task"]
    # Standard clients read results from artifacts, not history.
    (artifact,) = task["artifacts"]
    assert artifact["artifactId"] == f"{task['id']}:artifact"
    assert artifact["parts"][0]["text"] == "echo: hello"

    fetched = client.get(f"/tasks/{task['id']}", headers=headers)
    assert fetched.status_code == 200
    assert fetched.json()["artifacts"] == task["artifacts"]


def test_history_length_limits_send_response_only(state_dir: Path, monkeypatch) -> None:
    from uagent.a2a import server as a2a_server

    monkeypatch.setattr(
        a2a_server,
        "run_once",
        lambda *, user_text, task_id, history=None: (
            {"role": "assistant", "content": f"echo: {user_text}"},
            None,
        ),
    )
    app = build_app(credential_store=_store(), sandbox_required=False)
    client = TestClient(app, headers={"A2A-Version": "1.0"})
    headers = {"Authorization": "Bearer stored-token"}

    def _send(history_length: int) -> dict:
        response = client.post(
            "/message:send",
            json={
                "message": {
                    "messageId": "msg-1",
                    "role": "ROLE_USER",
                    "parts": [{"text": "hello"}],
                },
                "configuration": {"historyLength": history_length},
            },
            headers=headers,
        )
        assert response.status_code == 200
        return response.json()["task"]

    zero = _send(0)
    assert zero["history"] == []
    # The result is still retrievable as an artifact.
    assert zero["artifacts"][0]["parts"][0]["text"] == "echo: hello"

    one = _send(1)
    assert len(one["history"]) == 1
    assert one["history"][0]["role"] == "ROLE_AGENT"

    # The limit applies to the send response only: the stored history
    # is whole, so a later GetTask returns both messages.
    fetched = client.get(f"/tasks/{one['id']}", headers=headers)
    assert fetched.status_code == 200
    assert len(fetched.json()["history"]) == 2


def test_history_length_applies_to_task_retrieval(state_dir: Path, monkeypatch) -> None:
    from uagent.a2a import server as a2a_server

    monkeypatch.setattr(
        a2a_server,
        "run_once",
        lambda *, user_text, task_id, history=None: (
            {"role": "assistant", "content": f"echo: {user_text}"},
            None,
        ),
    )
    app = build_app(credential_store=_store(), sandbox_required=False)
    client = TestClient(app, headers={"A2A-Version": "1.0"})
    headers = {"Authorization": "Bearer stored-token"}

    response = client.post(
        "/message:send",
        json={
            "message": {
                "messageId": "msg-1",
                "role": "ROLE_USER",
                "parts": [{"text": "hello"}],
            }
        },
        headers=headers,
    )
    assert response.status_code == 200
    task_id = response.json()["task"]["id"]

    # GetTask honors historyLength just like the message handlers.
    fetched = client.get(
        f"/tasks/{task_id}", params={"historyLength": 0}, headers=headers
    )
    assert fetched.status_code == 200
    assert fetched.json()["history"] == []
    # Artifacts are never trimmed by the history limit.
    assert fetched.json()["artifacts"][0]["parts"][0]["text"] == "echo: hello"

    fetched = client.get(
        f"/tasks/{task_id}", params={"historyLength": 1}, headers=headers
    )
    assert len(fetched.json()["history"]) == 1
    assert fetched.json()["history"][0]["role"] == "ROLE_AGENT"

    # ListTasks applies the limit to each returned task. Artifacts are
    # requested explicitly here: ListTasks omits them by default (see
    # test_list_tasks_honors_include_artifacts), and the history limit
    # must not trim them when they are requested.
    listed = client.get(
        "/tasks",
        params={"historyLength": 0, "includeArtifacts": True},
        headers=headers,
    )
    assert listed.status_code == 200
    (listed_task,) = listed.json()["tasks"]
    assert listed_task["history"] == []
    assert listed_task["artifacts"][0]["parts"][0]["text"] == "echo: hello"


def test_list_tasks_filters_before_pagination(state_dir: Path, monkeypatch) -> None:
    from uagent.a2a import server as a2a_server

    def _run_once(*, user_text: str, task_id: str, history=None):
        if user_text == "fail":
            return None, {"code": "INTERNAL", "message": "boom"}
        return {"role": "assistant", "content": f"echo: {user_text}"}, None

    monkeypatch.setattr(a2a_server, "run_once", _run_once)
    app = build_app(credential_store=_store(), sandbox_required=False)
    client = TestClient(app, headers={"A2A-Version": "1.0"})
    headers = {"Authorization": "Bearer stored-token"}

    def _send(text: str, context_id: str) -> str:
        response = client.post(
            "/message:send",
            json={
                "message": {
                    "messageId": f"msg-{text}-{context_id}",
                    "contextId": context_id,
                    "role": "ROLE_USER",
                    "parts": [{"text": text}],
                }
            },
            headers=headers,
        )
        assert response.status_code == 200
        return response.json()["task"]["id"]

    completed_a = _send("hello", "ctx-a")
    failed_b = _send("fail", "ctx-b")
    completed_b = _send("world", "ctx-b")

    # contextId narrows the collection, and totalSize follows it.
    listed = client.get("/tasks", params={"contextId": "ctx-a"}, headers=headers)
    body = listed.json()
    assert [t["id"] for t in body["tasks"]] == [completed_a]
    assert body["totalSize"] == 1

    # status matches the standard state clients see in the response.
    listed = client.get(
        "/tasks", params={"status": "TASK_STATE_FAILED"}, headers=headers
    )
    body = listed.json()
    assert [t["id"] for t in body["tasks"]] == [failed_b]
    assert body["totalSize"] == 1

    # Combined filters intersect, and paging walks the filtered set.
    listed = client.get(
        "/tasks",
        params={"contextId": "ctx-b", "status": "TASK_STATE_COMPLETED"},
        headers=headers,
    )
    body = listed.json()
    assert [t["id"] for t in body["tasks"]] == [completed_b]
    assert body["totalSize"] == 1

    listed = client.get(
        "/tasks",
        params={"status": "TASK_STATE_COMPLETED", "pageSize": 1},
        headers=headers,
    )
    body = listed.json()
    assert body["totalSize"] == 2
    assert len(body["tasks"]) == 1
    assert body["nextPageToken"] != ""
    listed = client.get(
        "/tasks",
        params={
            "status": "TASK_STATE_COMPLETED",
            "pageSize": 1,
            "pageToken": body["nextPageToken"],
        },
        headers=headers,
    )
    body = listed.json()
    assert len(body["tasks"]) == 1
    assert body["nextPageToken"] == ""

    # An unknown status is rejected instead of silently ignored.
    listed = client.get("/tasks", params={"status": "DONE"}, headers=headers)
    assert listed.status_code == 400


def test_list_tasks_filters_by_status_timestamp_after(
    state_dir: Path, monkeypatch
) -> None:
    from uagent.a2a import server as a2a_server
    from uagent.a2a.task_store import InMemoryTaskStore

    task_store = InMemoryTaskStore()
    monkeypatch.setattr(a2a_server, "_build_task_store", lambda: task_store)
    monkeypatch.setattr(
        a2a_server,
        "run_once",
        lambda *, user_text, task_id, history=None: (
            {"role": "assistant", "content": f"echo: {user_text}"},
            None,
        ),
    )
    app = build_app(credential_store=_store(), sandbox_required=False)
    client = TestClient(app, headers={"A2A-Version": "1.0"})
    headers = {"Authorization": "Bearer stored-token"}

    def _send(text: str) -> str:
        response = client.post(
            "/message:send",
            json={
                "message": {
                    "messageId": f"msg-{text}",
                    "contextId": "ctx-a",
                    "role": "ROLE_USER",
                    "parts": [{"text": text}],
                }
            },
            headers=headers,
        )
        assert response.status_code == 200
        return response.json()["task"]["id"]

    old_id = _send("old")
    recent_id = _send("recent")
    old_record = task_store.get(old_id)
    assert old_record is not None
    old_record.updated_at = "2020-01-01T00:00:00Z"

    # A task last updated before the cutoff is left out, and
    # totalSize counts only what passes the filter.
    listed = client.get(
        "/tasks",
        params={"statusTimestampAfter": "2026-01-01T00:00:00Z"},
        headers=headers,
    )
    body = listed.json()
    assert [t["id"] for t in body["tasks"]] == [recent_id]
    assert body["totalSize"] == 1

    # A cutoff before both tasks keeps both.
    listed = client.get(
        "/tasks",
        params={"statusTimestampAfter": "2019-01-01T00:00:00Z"},
        headers=headers,
    )
    assert listed.json()["totalSize"] == 2

    # The filter composes with the context and status filters.
    listed = client.get(
        "/tasks",
        params={
            "contextId": "ctx-a",
            "status": "TASK_STATE_COMPLETED",
            "statusTimestampAfter": "2026-01-01T00:00:00Z",
        },
        headers=headers,
    )
    body = listed.json()
    assert [t["id"] for t in body["tasks"]] == [recent_id]
    assert body["totalSize"] == 1

    # The boundary is inclusive: a task updated exactly at the
    # cutoff is in (the standard contract is "at or after").
    recent_record = task_store.get(recent_id)
    assert recent_record is not None
    listed = client.get(
        "/tasks",
        params={"statusTimestampAfter": recent_record.updated_at},
        headers=headers,
    )
    body = listed.json()
    assert [t["id"] for t in body["tasks"]] == [recent_id]
    assert body["totalSize"] == 1

    # An unparseable timestamp is rejected instead of ignored.
    listed = client.get(
        "/tasks",
        params={"statusTimestampAfter": "not-a-timestamp"},
        headers=headers,
    )
    assert listed.status_code == 400


def test_list_tasks_orders_by_status_timestamp_descending(
    state_dir: Path, monkeypatch
) -> None:
    from uagent.a2a import server as a2a_server
    from uagent.a2a.task_store import InMemoryTaskStore

    task_store = InMemoryTaskStore()
    monkeypatch.setattr(a2a_server, "_build_task_store", lambda: task_store)
    monkeypatch.setattr(
        a2a_server,
        "run_once",
        lambda *, user_text, task_id, history=None: (
            {"role": "assistant", "content": f"echo: {user_text}"},
            None,
        ),
    )
    app = build_app(credential_store=_store(), sandbox_required=False)
    client = TestClient(app, headers={"A2A-Version": "1.0"})
    headers = {"Authorization": "Bearer stored-token"}

    def _send(text: str) -> str:
        response = client.post(
            "/message:send",
            json={
                "message": {
                    "messageId": f"msg-{text}",
                    "contextId": "ctx-a",
                    "role": "ROLE_USER",
                    "parts": [{"text": text}],
                }
            },
            headers=headers,
        )
        assert response.status_code == 200
        return response.json()["task"]["id"]

    old_id = _send("old")
    recent_id = _send("recent")
    old_record = task_store.get(old_id)
    assert old_record is not None
    old_record.updated_at = "2020-01-01T00:00:00Z"

    # The standard contract orders by status timestamp, newest
    # first: the first page holds the most recently updated task
    # even though it was created second.
    listed = client.get("/tasks", params={"pageSize": 1}, headers=headers)
    body = listed.json()
    assert [t["id"] for t in body["tasks"]] == [recent_id]
    assert body["totalSize"] == 2
    listed = client.get(
        "/tasks",
        params={"pageSize": 1, "pageToken": body["nextPageToken"]},
        headers=headers,
    )
    assert [t["id"] for t in listed.json()["tasks"]] == [old_id]

    # The filtered path orders the same way.
    listed = client.get(
        "/tasks", params={"status": "TASK_STATE_COMPLETED"}, headers=headers
    )
    assert [t["id"] for t in listed.json()["tasks"]] == [recent_id, old_id]


def test_list_tasks_page_token_is_a_stable_cursor(state_dir: Path, monkeypatch) -> None:
    from uagent.a2a import server as a2a_server
    from uagent.a2a.task_store import InMemoryTaskStore

    task_store = InMemoryTaskStore()
    monkeypatch.setattr(a2a_server, "_build_task_store", lambda: task_store)
    monkeypatch.setattr(
        a2a_server,
        "run_once",
        lambda *, user_text, task_id, history=None: (
            {"role": "assistant", "content": f"echo: {user_text}"},
            None,
        ),
    )
    app = build_app(credential_store=_store(), sandbox_required=False)
    client = TestClient(app, headers={"A2A-Version": "1.0"})
    headers = {"Authorization": "Bearer stored-token"}

    def _send(text: str) -> str:
        response = client.post(
            "/message:send",
            json={
                "message": {
                    "messageId": f"msg-{text}",
                    "contextId": "ctx-a",
                    "role": "ROLE_USER",
                    "parts": [{"text": text}],
                }
            },
            headers=headers,
        )
        assert response.status_code == 200
        return response.json()["task"]["id"]

    first_id = _send("first")
    second_id = _send("second")
    third_id = _send("third")
    stamps = {
        first_id: "2026-03-01T00:00:00Z",
        second_id: "2026-02-01T00:00:00Z",
        third_id: "2026-01-01T00:00:00Z",
    }
    for task_id, stamp in stamps.items():
        record = task_store.get(task_id)
        assert record is not None
        record.updated_at = stamp

    listed = client.get("/tasks", params={"pageSize": 1}, headers=headers)
    body = listed.json()
    assert [t["id"] for t in body["tasks"]] == [first_id]
    assert body["totalSize"] == 3
    token = body["nextPageToken"]
    assert token != ""
    # The token is an opaque cursor, not the numeric offset "1".
    assert not token.isdigit()

    # Updating the third task makes it the newest. Following the
    # token must not repeat the first task (a numeric offset does),
    # and the remaining page still returns the second task; the
    # updated task moved ahead of the cursor and shows up in the
    # next fresh listing instead.
    record = task_store.get(third_id)
    assert record is not None
    record.updated_at = "2026-04-01T00:00:00Z"
    listed = client.get(
        "/tasks",
        params={"pageSize": 1, "pageToken": token},
        headers=headers,
    )
    body = listed.json()
    assert [t["id"] for t in body["tasks"]] == [second_id]
    assert body["totalSize"] == 3
    assert body["nextPageToken"] == ""

    listed = client.get("/tasks", params={"pageSize": 1}, headers=headers)
    assert [t["id"] for t in listed.json()["tasks"]] == [third_id]

    # A token that is neither a cursor nor a legacy numeric offset
    # is rejected instead of being read as a position.
    listed = client.get("/tasks", params={"pageToken": "not-a-cursor"}, headers=headers)
    assert listed.status_code == 400


def test_list_tasks_honors_include_artifacts(state_dir: Path, monkeypatch) -> None:
    from uagent.a2a import server as a2a_server

    monkeypatch.setattr(
        a2a_server,
        "run_once",
        lambda *, user_text, task_id, history=None: (
            {"role": "assistant", "content": f"echo: {user_text}"},
            None,
        ),
    )
    app = build_app(credential_store=_store(), sandbox_required=False)
    client = TestClient(app, headers={"A2A-Version": "1.0"})
    headers = {"Authorization": "Bearer stored-token"}

    response = client.post(
        "/message:send",
        json={
            "message": {
                "messageId": "msg-1",
                "contextId": "ctx-a",
                "role": "ROLE_USER",
                "parts": [{"text": "hello"}],
            }
        },
        headers=headers,
    )
    assert response.status_code == 200
    task_id = response.json()["task"]["id"]

    # The standard default is false: a plain listing, an explicit
    # false, and the Codex example (historyLength=0 plus
    # includeArtifacts=false) all carry no output artifacts, in both
    # the unfiltered and the filtered listing paths.
    for params in (
        {},
        {"includeArtifacts": False},
        {"historyLength": 0, "includeArtifacts": False},
        {"status": "TASK_STATE_COMPLETED"},
        {"status": "TASK_STATE_COMPLETED", "includeArtifacts": False},
        {"contextId": "ctx-a", "includeArtifacts": False},
    ):
        listed = client.get("/tasks", params=params, headers=headers)
        assert listed.status_code == 200
        (listed_task,) = listed.json()["tasks"]
        assert listed_task["artifacts"] == [], params

    # An explicit true includes the artifacts in both paths.
    for params in (
        {"includeArtifacts": True},
        {"status": "TASK_STATE_COMPLETED", "includeArtifacts": True},
        {"contextId": "ctx-a", "includeArtifacts": True},
    ):
        listed = client.get("/tasks", params=params, headers=headers)
        assert listed.status_code == 200
        (listed_task,) = listed.json()["tasks"]
        assert listed_task["artifacts"][0]["parts"][0]["text"] == "echo: hello", params

    # GetTask is not a listing: it still returns the artifacts.
    fetched = client.get(f"/tasks/{task_id}", headers=headers)
    assert fetched.status_code == 200
    assert fetched.json()["artifacts"][0]["parts"][0]["text"] == "echo: hello"


def test_history_length_limits_stream_response(state_dir: Path, monkeypatch) -> None:
    import json

    from uagent.a2a import server as a2a_server

    monkeypatch.setattr(
        a2a_server,
        "run_once",
        lambda *, user_text, task_id, history=None: (
            {"role": "assistant", "content": f"echo: {user_text}"},
            None,
        ),
    )
    app = build_app(credential_store=_store(), sandbox_required=False)
    client = TestClient(app, headers={"A2A-Version": "1.0"})
    headers = {"Authorization": "Bearer stored-token"}

    with client.stream(
        "POST",
        "/message:stream",
        json={
            "message": {
                "messageId": "msg-1",
                "role": "ROLE_USER",
                "parts": [{"text": "hello"}],
            },
            "configuration": {"historyLength": 1},
        },
        headers=headers,
    ) as response:
        assert response.status_code == 200
        body = "".join(response.iter_text())
    events = [
        json.loads(line[len("data: ") :])
        for line in body.splitlines()
        if line.startswith("data: ")
    ]
    tasks = [event["task"] for event in events if "task" in event]
    # The initial Task snapshot honors the limit (input message only).
    assert tasks[0]["history"] and len(tasks[0]["history"]) == 1
    assert tasks[0]["history"][0]["role"] == "ROLE_USER"
    # The result arrives as an artifact update, which the limit never
    # trims, so it stays retrievable even in the streamed response.
    updates = [event["artifactUpdate"] for event in events if "artifactUpdate" in event]
    assert updates[-1]["artifact"]["parts"][0]["text"] == "echo: hello"


def test_stream_emits_artifact_update_before_terminal_status(
    state_dir: Path, monkeypatch
) -> None:
    import json

    from uagent.a2a import server as a2a_server

    monkeypatch.setattr(
        a2a_server,
        "run_once",
        lambda *, user_text, task_id, history=None: (
            {"role": "assistant", "content": f"echo: {user_text}"},
            None,
        ),
    )
    app = build_app(credential_store=_store(), sandbox_required=False)
    client = TestClient(app, headers={"A2A-Version": "1.0"})
    headers = {"Authorization": "Bearer stored-token"}

    with client.stream(
        "POST",
        "/message:stream",
        json={
            "message": {
                "messageId": "msg-1",
                "role": "ROLE_USER",
                "parts": [{"text": "hello"}],
            }
        },
        headers=headers,
    ) as response:
        assert response.status_code == 200
        body = "".join(response.iter_text())
    events = [
        json.loads(line[len("data: ") :])
        for line in body.splitlines()
        if line.startswith("data: ")
    ]
    kinds = [next(iter(event)) for event in events]
    # A standard client may stop at the terminal status update and the
    # stream closes there, so the artifact must arrive before it and
    # no Task snapshot may follow it.
    assert kinds[0] == "task"
    assert kinds[-1] == "statusUpdate"
    assert events[-1]["statusUpdate"]["status"]["state"] == "TASK_STATE_COMPLETED"
    artifact_at = kinds.index("artifactUpdate")
    assert artifact_at < len(kinds) - 1
    update = events[artifact_at]["artifactUpdate"]
    assert update["artifact"]["artifactId"].endswith(":artifact")
    assert update["artifact"]["parts"][0]["text"] == "echo: hello"
    assert update["lastChunk"] is True


def test_get_subscribe_reaches_sse_route_not_generic_task_route(
    state_dir: Path, monkeypatch
) -> None:
    from uagent.a2a import server as a2a_server

    monkeypatch.setattr(
        a2a_server,
        "run_once",
        lambda *, user_text, task_id, history=None: (
            {"role": "assistant", "content": f"echo: {user_text}"},
            None,
        ),
    )
    app = build_app(credential_store=_store(), sandbox_required=False)
    client = TestClient(app, headers={"A2A-Version": "1.0"})
    headers = {"Authorization": "Bearer stored-token"}

    response = client.post(
        "/message:send",
        json={
            "message": {
                "messageId": "msg-1",
                "role": "ROLE_USER",
                "parts": [{"text": "hello"}],
            }
        },
        headers=headers,
    )
    assert response.status_code == 200
    task_id = response.json()["task"]["id"]

    # The GET alias must reach subscribe_task: the generic
    # /tasks/{task_id} route must not swallow the ":subscribe" suffix
    # as part of the task ID. The task has completed, so subscribing is
    # an UnsupportedOperationError (spec §3.1.6) rather than a 404.
    subscribed = client.get(f"/tasks/{task_id}:subscribe", headers=headers)
    assert subscribed.status_code == 400
    assert _error_info(subscribed)["reason"] == "UNSUPPORTED_OPERATION"


_LIVE_SUBSCRIBE_SERVER = """
import sys
import time

import uvicorn

from uagent.a2a import server as a2a_server
from uagent.a2a.server import build_app
from uagent.auth import Credential, CredentialKind, InMemoryCredentialStore


def _run_once(*, user_text, task_id, history=None):
    time.sleep(2.0)
    return ({"role": "assistant", "content": f"echo: {user_text}"}, None)


a2a_server.run_once = _run_once
store = InMemoryCredentialStore()
store.set(
    Credential(name="a2a/default", kind=CredentialKind.A2A, secret=sys.argv[2])
)
app = build_app(credential_store=store, sandbox_required=False)
uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[1]), log_level="error")
"""


def test_subscribe_emits_standard_updates_after_initial_snapshot(
    state_dir: Path, tmp_path: Path
) -> None:
    import json
    import os
    import socket
    import subprocess
    import sys
    import time

    import httpx

    # This needs a live server, not TestClient: TestClient cancels a
    # polling SSE stream after its first chunk (its transport reports
    # a disconnect), so a subscribe-while-running transition can
    # never be observed through it — the old snapshot-only loop and
    # the fixed loop look identical there. Serve the app with uvicorn
    # on an ephemeral loopback port instead.
    #
    # The server runs in a subprocess, not a thread in this process:
    # an in-process uvicorn applies its logging configuration to the
    # whole test process and leaves event-loop state behind, which
    # corrupted pytest's captured stderr for the rest of the suite —
    # CI then failed in capture cleanup ("I/O operation on closed
    # file") even though every test had passed.
    script = tmp_path / "live_subscribe_server.py"
    script.write_text(_LIVE_SUBSCRIBE_SERVER, encoding="utf-8")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    src_dir = str(Path(__file__).resolve().parents[1] / "src")
    env = dict(os.environ)
    env["PYTHONPATH"] = src_dir + os.pathsep + env.get("PYTHONPATH", "")
    headers = {"Authorization": "Bearer stored-token", "A2A-Version": "1.0"}
    log_path = tmp_path / "live_subscribe_server.log"
    with log_path.open("wb") as log:
        proc = subprocess.Popen(
            [sys.executable, str(script), str(port), "stored-token"],
            stdout=log,
            stderr=subprocess.STDOUT,
            env=env,
        )
        try:
            with httpx.Client(
                base_url=f"http://127.0.0.1:{port}", timeout=15, trust_env=False
            ) as client:
                deadline = time.monotonic() + 20
                while True:
                    try:
                        card = client.get("/.well-known/agent-card.json")
                        if card.status_code == 200:
                            break
                    except httpx.TransportError:
                        pass
                    if time.monotonic() > deadline:
                        raise AssertionError(
                            "live subscribe server did not start; log:\n"
                            + log_path.read_text(encoding="utf-8", errors="replace")
                        )
                    time.sleep(0.1)

                response = client.post(
                    "/message:send",
                    json={
                        "message": {
                            "messageId": "msg-1",
                            "role": "ROLE_USER",
                            "parts": [{"text": "hello"}],
                        },
                        "configuration": {"returnImmediately": True},
                    },
                    headers=headers,
                )
                assert response.status_code == 200
                task_id = response.json()["task"]["id"]

                # The task finishes while the subscription is open
                # (the server's run_once takes about two seconds).
                with client.stream(
                    "POST", f"/tasks/{task_id}:subscribe", headers=headers
                ) as subscribed:
                    assert subscribed.status_code == 200
                    body = "".join(subscribed.iter_text())
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)

    events = [
        json.loads(line[len("data: ") :])
        for line in body.splitlines()
        if line.startswith("data: ")
    ]
    kinds = [next(iter(event)) for event in events]
    # The subscription contract: an initial Task snapshot, then
    # status/artifact updates only — never repeated task snapshots.
    # The artifact arrives before the terminal status update, as in
    # /message:stream.
    assert kinds[0] == "task"
    assert kinds.count("task") == 1
    assert kinds[-1] == "statusUpdate"
    assert events[-1]["statusUpdate"]["status"]["state"] == "TASK_STATE_COMPLETED"
    artifact_at = kinds.index("artifactUpdate")
    assert artifact_at < len(kinds) - 1
    update = events[artifact_at]["artifactUpdate"]
    assert update["artifact"]["parts"][0]["text"] == "echo: hello"
    assert update["lastChunk"] is True


def test_client_subscribe_uses_post_per_standard_binding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx

    from uagent.a2a.client import A2AClient

    # httpx.Client reads proxy settings from the environment; keep the
    # recorded request independent of the machine running the test.
    for name in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "http_proxy",
        "https_proxy",
        "NO_PROXY",
        "no_proxy",
    ):
        monkeypatch.delenv(name, raising=False)

    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text='data: {"task": {"id": "t-1"}}\n\n',
        )

    client = A2AClient(base_url="http://a2a.example", token="<redacted>")
    client._client = httpx.Client(
        base_url="http://a2a.example", transport=httpx.MockTransport(handler)
    )
    try:
        events = list(client.subscribe_task("t-1"))
    finally:
        client.close()

    # The A2A 1.0 HTTP binding defines SubscribeToTask as
    # POST /tasks/{id}:subscribe; a GET would 405 on standard servers
    # and on pre-upgrade UAG servers, which only accept POST.
    assert seen == [("POST", "/tasks/t-1:subscribe")]
    assert events == [{"task": {"id": "t-1"}}]


def test_client_poll_unwraps_legacy_task_envelope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx

    from uagent.a2a.client import A2AClient

    # httpx.Client reads proxy settings from the environment; keep the
    # recorded request independent of the machine running the test.
    for name in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "http_proxy",
        "https_proxy",
        "NO_PROXY",
        "no_proxy",
    ):
        monkeypatch.delenv(name, raising=False)

    def handler(request: httpx.Request) -> httpx.Response:
        # Pre-upgrade servers answer GET /tasks/{id} with the task
        # wrapped in an envelope and a plain legacy status string.
        return httpx.Response(200, json={"task": {"id": "t-1", "status": "SUCCEEDED"}})

    client = A2AClient(base_url="http://a2a.example", token="<redacted>")
    client._client = httpx.Client(
        base_url="http://a2a.example", transport=httpx.MockTransport(handler)
    )
    try:
        # The already-completed legacy task must be recognised on the
        # first poll instead of polling until TimeoutError.
        task = client.poll_task(task_id="t-1", interval_ms=50)
    finally:
        client.close()

    assert task == {"task": {"id": "t-1", "status": "SUCCEEDED"}}


def test_client_send_message_falls_back_to_legacy_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx

    from uagent.a2a.client import A2AClient

    _clear_proxy_env(monkeypatch)

    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json as _json

        payload = _json.loads(request.content)
        seen.append(payload)
        message = payload.get("message") or {}
        if "content" not in message:
            # Pre-upgrade server: its A2AMessage requires the flat
            # content field, so FastAPI rejects the standard parts
            # payload with this 422 before any task is created.
            return httpx.Response(
                422,
                json={
                    "detail": [
                        {
                            "type": "missing",
                            "loc": ["body", "message", "content"],
                            "msg": "Field required",
                        }
                    ]
                },
            )
        return httpx.Response(200, json={"task": {"id": "t-1", "status": "SUCCEEDED"}})

    client = A2AClient(base_url="http://a2a.example", token="<redacted>")
    client._client = httpx.Client(
        base_url="http://a2a.example", transport=httpx.MockTransport(handler)
    )
    try:
        body = client.send_message(text="hello", return_immediately=True)
    finally:
        client.close()

    assert body == {"task": {"id": "t-1", "status": "SUCCEEDED"}}
    # First the standard payload, then exactly one legacy resend
    # carrying the flat content and the top-level flag the old
    # request model understands.
    assert len(seen) == 2
    assert seen[0]["message"]["parts"] == [{"text": "hello"}]
    assert seen[1] == {
        "message": {"role": "user", "content": "hello"},
        "returnImmediately": True,
    }


def test_client_send_message_does_not_retry_other_422(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx

    from uagent.a2a.client import A2AClient

    _clear_proxy_env(monkeypatch)

    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json as _json

        seen.append(_json.loads(request.content))
        return httpx.Response(
            422,
            json={
                "detail": [
                    {
                        "type": "missing",
                        "loc": ["body", "message", "role"],
                        "msg": "Field required",
                    }
                ]
            },
        )

    client = A2AClient(base_url="http://a2a.example", token="<redacted>")
    client._client = httpx.Client(
        base_url="http://a2a.example", transport=httpx.MockTransport(handler)
    )
    try:
        with pytest.raises(httpx.HTTPStatusError):
            client.send_message(text="hello")
    finally:
        client.close()

    # A 422 that does not name message.content is a real request
    # error, not the legacy-server signal: no legacy resend.
    assert len(seen) == 1


def test_client_sends_a2a_version_on_standard_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx

    from uagent.a2a.client import A2AClient

    _clear_proxy_env(monkeypatch)

    seen: list[tuple[str, str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json as _json

        seen.append(
            (request.method, request.url.path, request.headers.get("a2a-version"))
        )
        if request.url.path == "/message:send":
            payload = _json.loads(request.content)
            if "content" not in (payload.get("message") or {}):
                # Pre-upgrade server rejecting the standard payload,
                # so the legacy resend runs as well.
                return httpx.Response(
                    422,
                    json={
                        "detail": [
                            {
                                "type": "missing",
                                "loc": ["body", "message", "content"],
                                "msg": "Field required",
                            }
                        ]
                    },
                )
            return httpx.Response(
                200, json={"task": {"id": "t-1", "status": "SUCCEEDED"}}
            )
        if request.url.path == "/tasks":
            return httpx.Response(
                200,
                json={
                    "tasks": [],
                    "nextPageToken": "",
                    "pageSize": 50,
                    "totalSize": 0,
                },
            )
        return httpx.Response(200, json={"id": "t-1"})

    client = A2AClient(base_url="http://a2a.example", token="test-token")
    client._client = httpx.Client(
        base_url="http://a2a.example", transport=httpx.MockTransport(handler)
    )
    try:
        client.send_message(text="hello")
        client.get_task("t-1")
        client.list_tasks(limit=5)
        client.cancel_task("t-1")
    finally:
        client.close()

    # Every standard operation names the protocol version; without
    # the header a version-aware server must read the request as
    # 0.3 and can reject or misread the 1.0 payload. Only the
    # legacy resend omits it, so the fallback stays identical to
    # the old client's request.
    assert seen == [
        ("POST", "/message:send", "1.0"),
        ("POST", "/message:send", None),
        ("GET", "/tasks/t-1", "1.0"),
        ("GET", "/tasks", "1.0"),
        ("POST", "/tasks/t-1:cancel", "1.0"),
    ]


def _clear_proxy_env(monkeypatch: pytest.MonkeyPatch) -> None:
    # httpx.Client reads proxy settings from the environment; keep
    # recorded requests independent of the machine running the test.
    for name in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "http_proxy",
        "https_proxy",
        "NO_PROXY",
        "no_proxy",
    ):
        monkeypatch.delenv(name, raising=False)


def test_client_list_tasks_follows_server_page_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx

    from uagent.a2a.client import A2AClient

    _clear_proxy_env(monkeypatch)

    all_tasks = [{"id": f"t-{i}"} for i in range(5)]
    issued = {"cursor-2", "cursor-4"}
    seen_tokens: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        # A strict standard server: pageToken is an opaque token it
        # issued itself, never a numeric offset a client made up.
        token = request.url.params.get("pageToken", "")
        seen_tokens.append(token)
        if token and token not in issued:
            return httpx.Response(400, json={"error": "invalid pageToken"})
        start = int(token.split("-")[1]) if token else 0
        page = all_tasks[start : start + 2]
        next_token = f"cursor-{start + 2}" if start + 2 < len(all_tasks) else ""
        return httpx.Response(
            200,
            json={
                "tasks": page,
                "nextPageToken": next_token,
                "pageSize": len(page),
                "totalSize": len(all_tasks),
            },
        )

    client = A2AClient(base_url="http://a2a.example", token="<redacted>")
    client._client = httpx.Client(
        base_url="http://a2a.example", transport=httpx.MockTransport(handler)
    )
    try:
        body = client.list_tasks(limit=2, offset=1)
    finally:
        client.close()

    # The offset/limit window is assembled by walking the server's
    # own tokens: no token on the first request, issued tokens after.
    assert [t["id"] for t in body["tasks"]] == ["t-1", "t-2"]
    assert seen_tokens == ["", "cursor-2"]
    assert body["totalSize"] == 5


def test_client_list_tasks_applies_offset_once_against_upgraded_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx

    from uagent.a2a.client import A2AClient

    _clear_proxy_env(monkeypatch)

    all_tasks = [{"id": f"t-{i}"} for i in range(5)]

    def handler(request: httpx.Request) -> httpx.Response:
        # The upgraded UAG server in this PR: standard paging fields
        # are always reported, pageToken wins when present, and the
        # legacy offset is honored whenever no pageToken is sent.
        params = request.url.params
        page_size = int(params.get("pageSize", "0") or 0)
        legacy_limit = int(params.get("limit", "0") or 0)
        legacy_offset = int(params.get("offset", "0") or 0)
        token = params.get("pageToken", "")
        effective_limit = page_size or legacy_limit or 50
        effective_offset = int(token) if token else legacy_offset
        page = all_tasks[effective_offset : effective_offset + effective_limit]
        next_offset = effective_offset + len(page)
        return httpx.Response(
            200,
            json={
                "tasks": page,
                "nextPageToken": (
                    str(next_offset) if next_offset < len(all_tasks) else ""
                ),
                "pageSize": effective_limit,
                "totalSize": len(all_tasks),
            },
        )

    client = A2AClient(base_url="http://a2a.example", token="<redacted>")
    client._client = httpx.Client(
        base_url="http://a2a.example", transport=httpx.MockTransport(handler)
    )
    try:
        body = client.list_tasks(limit=2, offset=1)
    finally:
        client.close()

    # The offset is applied once, not once on the server and again
    # in the client's skip logic.
    assert [t["id"] for t in body["tasks"]] == ["t-1", "t-2"]
    assert body["totalSize"] == 5


def test_client_list_tasks_caps_page_size_at_standard_maximum(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx

    from uagent.a2a.client import A2AClient

    _clear_proxy_env(monkeypatch)

    all_tasks = [{"id": f"t-{i}"} for i in range(105)]
    seen_page_sizes: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        # A remote server that validates the standard page-size
        # limit: pageSize above 100 is a 400, per the A2A ListTasks
        # contract. pageToken is the numeric continuation this
        # server issues, as in the upgraded-server test above.
        params = request.url.params
        page_size = int(params.get("pageSize", "0") or 0)
        seen_page_sizes.append(page_size)
        if page_size > 100:
            return httpx.Response(400, json={"error": "pageSize too large"})
        token = params.get("pageToken", "")
        start = int(token) if token else 0
        page = all_tasks[start : start + page_size]
        next_offset = start + len(page)
        return httpx.Response(
            200,
            json={
                "tasks": page,
                "nextPageToken": (
                    str(next_offset) if next_offset < len(all_tasks) else ""
                ),
                "pageSize": page_size,
                "totalSize": len(all_tasks),
            },
        )

    client = A2AClient(base_url="http://a2a.example", token="<redacted>")
    client._client = httpx.Client(
        base_url="http://a2a.example", transport=httpx.MockTransport(handler)
    )
    try:
        body = client.list_tasks(limit=100, offset=1)
    finally:
        client.close()

    # No request may exceed the standard maximum, and the capped
    # first page is followed via the server token to complete the
    # offset+limit window.
    assert seen_page_sizes
    assert max(seen_page_sizes) <= 100
    assert [t["id"] for t in body["tasks"]] == [f"t-{i}" for i in range(1, 101)]
    assert body["totalSize"] == 105


def test_client_list_tasks_against_legacy_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx

    from uagent.a2a.client import A2AClient

    _clear_proxy_env(monkeypatch)

    all_tasks = [{"id": f"t-{i}"} for i in range(5)]

    def handler(request: httpx.Request) -> httpx.Response:
        # Pre-upgrade servers ignore the standard paging fields,
        # apply limit/offset themselves and report no paging fields.
        limit = int(request.url.params.get("limit", "100"))
        offset = int(request.url.params.get("offset", "0"))
        return httpx.Response(
            200,
            json={
                "tasks": all_tasks[offset : offset + limit],
                "nextPageToken": "",
                "pageSize": 0,
                "totalSize": 0,
            },
        )

    client = A2AClient(base_url="http://a2a.example", token="<redacted>")
    client._client = httpx.Client(
        base_url="http://a2a.example", transport=httpx.MockTransport(handler)
    )
    try:
        body = client.list_tasks(limit=2, offset=1)
    finally:
        client.close()

    assert [t["id"] for t in body["tasks"]] == ["t-1", "t-2"]


def test_message_mixed_parts_all_reach_engine(state_dir: Path, monkeypatch) -> None:
    from uagent.a2a import server as a2a_server

    seen: list[str] = []

    def _run_once(*, user_text, task_id, history=None):
        seen.append(user_text)
        return ({"role": "assistant", "content": f"echo: {user_text}"}, None)

    monkeypatch.setattr(a2a_server, "run_once", _run_once)
    app = build_app(credential_store=_store(), sandbox_required=False)
    client = TestClient(app, headers={"A2A-Version": "1.0"})
    headers = {"Authorization": "Bearer stored-token"}

    # Text plus a data part: the data is the actual input and must
    # not be discarded just because a text part is present.
    response = client.post(
        "/message:send",
        json={
            "message": {
                "messageId": "msg-mixed",
                "role": "ROLE_USER",
                "parts": [
                    {"text": "average these"},
                    {"data": [10, 20, 30]},
                ],
            }
        },
        headers=headers,
    )
    assert response.status_code == 200
    assert seen[-1] == "average these\n[10, 20, 30]"

    # A url-only message reaches the engine as the URL instead of
    # executing with empty input.
    response = client.post(
        "/message:send",
        json={
            "message": {
                "messageId": "msg-url-only",
                "role": "ROLE_USER",
                "parts": [{"url": "https://example.com/data.csv"}],
            }
        },
        headers=headers,
    )
    assert response.status_code == 200
    assert seen[-1] == "https://example.com/data.csv"


def test_legacy_content_message_is_converted_not_dropped(
    state_dir: Path, monkeypatch
) -> None:
    from uagent.a2a import server as a2a_server

    seen: list[str] = []

    def _run_once(*, user_text, task_id, history=None):
        seen.append(user_text)
        return ({"role": "assistant", "content": f"echo: {user_text}"}, None)

    monkeypatch.setattr(a2a_server, "run_once", _run_once)
    app = build_app(credential_store=_store(), sandbox_required=False)
    client = TestClient(app, headers={"A2A-Version": "1.0"})
    headers = {"Authorization": "Bearer stored-token"}

    # Pre-standard UAG clients send {role, content} with no parts.
    response = client.post(
        "/message:send",
        json={"message": {"role": "user", "content": "legacy hello"}},
        headers=headers,
    )
    assert response.status_code == 200
    # The legacy body reaches the engine instead of an empty string.
    assert seen == ["legacy hello"]
    task = response.json()["task"]
    assert task["history"][0]["parts"][0]["text"] == "legacy hello"


def test_message_with_unknown_task_id_is_rejected(state_dir: Path, monkeypatch) -> None:
    from uagent.a2a import server as a2a_server

    seen: list[str] = []

    def _run_once(*, user_text, task_id, history=None):
        seen.append(user_text)
        return ({"role": "assistant", "content": "should not run"}, None)

    monkeypatch.setattr(a2a_server, "run_once", _run_once)
    app = build_app(credential_store=_store(), sandbox_required=False)
    client = TestClient(app, headers={"A2A-Version": "1.0"})
    headers = {"Authorization": "Bearer stored-token"}

    response = client.post(
        "/message:send",
        json={
            "message": {
                "messageId": "msg-1",
                "role": "ROLE_USER",
                "taskId": "no-such-task",
                "parts": [{"text": "hello"}],
            }
        },
        headers=headers,
    )
    assert response.status_code == 404
    assert seen == []


def test_message_with_existing_task_id_is_rejected_not_overwritten(
    state_dir: Path, monkeypatch
) -> None:
    from uagent.a2a import server as a2a_server

    monkeypatch.setattr(
        a2a_server,
        "run_once",
        lambda *, user_text, task_id, history=None: (
            {"role": "assistant", "content": f"echo: {user_text}"},
            None,
        ),
    )
    app = build_app(credential_store=_store(), sandbox_required=False)
    client = TestClient(app, headers={"A2A-Version": "1.0"})
    headers = {"Authorization": "Bearer stored-token"}

    first = client.post(
        "/message:send",
        json={
            "message": {
                "messageId": "msg-1",
                "role": "ROLE_USER",
                "parts": [{"text": "hello"}],
            }
        },
        headers=headers,
    )
    assert first.status_code == 200
    existing_id = first.json()["task"]["id"]

    # Addressing the existing task is rejected explicitly instead of
    # silently creating an unrelated new task under a fresh ID.
    second = client.post(
        "/message:send",
        json={
            "message": {
                "messageId": "msg-2",
                "role": "ROLE_USER",
                "taskId": existing_id,
                "parts": [{"text": "follow up"}],
            }
        },
        headers=headers,
    )
    assert second.status_code == 400
    listed = client.get("/tasks", headers=headers)
    assert listed.json()["totalSize"] == 1


def test_task_model_converts_pre_standard_records() -> None:
    from types import SimpleNamespace

    from uagent.a2a.models import task_to_model

    rec = SimpleNamespace(
        id="t-1",
        status="SUCCEEDED",
        created_at="2026-01-01T00:00:00Z",
        updated_at="2026-01-01T00:01:00Z",
        input_message={"role": "user", "content": "old input"},
        output_message={
            "role": "assistant",
            "content": "old output",
            "background_jobs": [{"job_id": "j-1"}],
        },
        error=None,
    )
    task = task_to_model(rec)
    assert task.status.state == "TASK_STATE_COMPLETED"
    assert task.history[0].role == "ROLE_USER"
    assert task.history[0].parts[0].text == "old input"
    assert task.history[1].role == "ROLE_AGENT"
    assert task.history[1].parts[0].text == "old output"
    # Non-standard stored keys move to metadata.
    assert task.history[1].metadata == {"background_jobs": [{"job_id": "j-1"}]}
    # The stored output is also published as an artifact.
    (artifact,) = task.artifacts
    assert artifact.artifactId == "t-1:artifact"
    assert artifact.parts[0].text == "old output"
    # A history limit trims the response view, never the artifacts.
    limited = task_to_model(rec, history_length=0)
    assert limited.history == []
    assert limited.artifacts[0].parts[0].text == "old output"


# --- A2A 1.0 conformance: version negotiation, errors, capabilities ----


def _error_info(response) -> dict:
    body = response.json()["error"]
    assert body["code"] == response.status_code
    (info,) = body["details"]
    assert info["@type"] == "type.googleapis.com/google.rpc.ErrorInfo"
    return info


@pytest.mark.parametrize("version", [None, "", "0.3", "1.1", "2.0"])
def test_operations_reject_unsupported_a2a_versions(
    state_dir: Path, version: str | None
) -> None:
    app = build_app(credential_store=_store(), sandbox_required=False)
    client = TestClient(app)
    headers = {"Authorization": "Bearer stored-token"}
    if version is not None:
        headers["A2A-Version"] = version

    for method, path in (
        ("POST", "/message:send"),
        ("GET", "/tasks"),
        ("GET", "/tasks/missing"),
        ("POST", "/tasks/missing:cancel"),
        ("GET", "/extendedAgentCard"),
    ):
        response = client.request(method, path, headers=headers, json={})
        assert response.status_code == 400, (method, path)
        assert response.json()["error"]["status"] == "FAILED_PRECONDITION"
        info = _error_info(response)
        assert info["reason"] == "VERSION_NOT_SUPPORTED"
        assert info["domain"] == "a2a-protocol.org"
        assert info["metadata"]["supportedVersions"] == "1.0"


def test_version_may_come_as_a_request_parameter_and_ignores_patch(
    state_dir: Path,
) -> None:
    app = build_app(credential_store=_store(), sandbox_required=False)
    client = TestClient(app)
    auth = {"Authorization": "Bearer stored-token"}

    # Spec §3.6.1: A2A-Version may be a request parameter instead of a header.
    assert client.get("/tasks?A2A-Version=1.0", headers=auth).status_code == 200
    # Spec §3.6: patch versions are not considered when negotiating.
    assert (
        client.get("/tasks", headers={**auth, "A2A-Version": "1.0.1"}).status_code
        == 200
    )


def test_agent_card_is_served_without_a_version_header(state_dir: Path) -> None:
    app = build_app(credential_store=_store(), sandbox_required=False)
    card = TestClient(app).get("/.well-known/agent-card.json")

    assert card.status_code == 200
    capabilities = card.json()["capabilities"]
    assert capabilities["extendedAgentCard"] is True
    assert capabilities["pushNotifications"] is False


def test_task_errors_carry_a2a_error_info(state_dir: Path, monkeypatch) -> None:
    from uagent.a2a import server as a2a_server

    monkeypatch.setattr(
        a2a_server,
        "run_once",
        lambda *, user_text, task_id, history=None: (
            {"role": "assistant", "content": "done"},
            None,
        ),
    )
    app = build_app(credential_store=_store(), sandbox_required=False)
    client = TestClient(app, headers={"A2A-Version": "1.0"})
    headers = {"Authorization": "Bearer stored-token"}

    missing = client.get("/tasks/does-not-exist", headers=headers)
    assert missing.status_code == 404
    assert missing.json()["error"]["status"] == "NOT_FOUND"
    assert _error_info(missing)["reason"] == "TASK_NOT_FOUND"

    sent = client.post(
        "/message:send",
        json={
            "message": {
                "messageId": "m",
                "role": "ROLE_USER",
                "parts": [{"text": "hi"}],
            }
        },
        headers=headers,
    )
    task_id = sent.json()["task"]["id"]
    assert sent.json()["task"]["status"]["state"] == "TASK_STATE_COMPLETED"

    # A terminal task cannot be canceled (TaskNotCancelableError, §5.4: 400).
    cancel = client.post(f"/tasks/{task_id}:cancel", headers=headers)
    assert cancel.status_code == 400
    assert cancel.json()["error"]["status"] == "FAILED_PRECONDITION"
    info = _error_info(cancel)
    assert info["reason"] == "TASK_NOT_CANCELABLE"
    assert info["domain"] == "a2a-protocol.org"
    assert info["metadata"]["state"] == "TASK_STATE_COMPLETED"

    # Continuing an existing task is an unsupported operation.
    again = client.post(
        "/message:send",
        json={
            "message": {
                "messageId": "m2",
                "taskId": task_id,
                "role": "ROLE_USER",
                "parts": [{"text": "more"}],
            }
        },
        headers=headers,
    )
    assert again.status_code == 400
    assert _error_info(again)["reason"] == "UNSUPPORTED_OPERATION"


@pytest.mark.parametrize(
    "method,path",
    [
        ("POST", "/tasks/t-1/pushNotificationConfigs"),
        ("GET", "/tasks/t-1/pushNotificationConfigs"),
        ("GET", "/tasks/t-1/pushNotificationConfigs/c-1"),
        ("DELETE", "/tasks/t-1/pushNotificationConfigs/c-1"),
    ],
)
def test_push_notification_config_operations_are_not_supported(
    state_dir: Path, method: str, path: str
) -> None:
    app = build_app(credential_store=_store(), sandbox_required=False)
    client = TestClient(app, headers={"A2A-Version": "1.0"})

    assert client.request(method, path).status_code == 401
    response = client.request(
        method, path, headers={"Authorization": "Bearer stored-token"}, json={}
    )
    assert response.status_code == 400
    assert _error_info(response)["reason"] == "PUSH_NOTIFICATION_NOT_SUPPORTED"


# --- A2A TCK findings: null fields, media types, content type, caching ---


def _no_nulls(value, path="$"):
    if isinstance(value, dict):
        for key, item in value.items():
            assert item is not None, f"{path}.{key} is null"
            _no_nulls(item, f"{path}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _no_nulls(item, f"{path}[{index}]")


def _echo_app(monkeypatch):
    from uagent.a2a import server as a2a_server

    monkeypatch.setattr(
        a2a_server,
        "run_once",
        lambda *, user_text, task_id, history=None: (
            {"role": "assistant", "content": f"echo: {user_text}"},
            None,
        ),
    )
    return build_app(credential_store=_store(), sandbox_required=False)


def test_responses_omit_unset_fields(state_dir: Path, monkeypatch) -> None:
    client = TestClient(_echo_app(monkeypatch), headers={"A2A-Version": "1.0"})
    headers = {"Authorization": "Bearer stored-token"}

    sent = client.post(
        "/message:send",
        json={
            "message": {
                "messageId": "m",
                "role": "ROLE_USER",
                "parts": [{"text": "hi"}],
            }
        },
        headers=headers,
    )
    assert sent.status_code == 200
    assert sent.headers["content-type"].startswith("application/a2a+json")
    _no_nulls(sent.json())
    task_id = sent.json()["task"]["id"]

    fetched = client.get(f"/tasks/{task_id}", headers=headers)
    assert fetched.headers["content-type"].startswith("application/a2a+json")
    _no_nulls(fetched.json())
    listed = client.get("/tasks", headers=headers)
    assert listed.headers["content-type"].startswith("application/a2a+json")
    _no_nulls(listed.json())

    with client.stream(
        "POST",
        "/message:stream",
        json={
            "message": {
                "messageId": "m2",
                "role": "ROLE_USER",
                "parts": [{"text": "hi"}],
            }
        },
        headers=headers,
    ) as streamed:
        events = [
            json.loads(line[len("data: ") :])
            for line in streamed.iter_lines()
            if line.startswith("data: ")
        ]
    assert events
    for event in events:
        _no_nulls(event)


def test_errors_on_a2a_routes_use_the_a2a_media_type(state_dir: Path) -> None:
    app = build_app(credential_store=_store(), sandbox_required=False)
    client = TestClient(app, headers={"A2A-Version": "1.0"})

    missing = client.get(
        "/tasks/missing", headers={"Authorization": "Bearer stored-token"}
    )
    assert missing.status_code == 404
    assert missing.headers["content-type"].startswith("application/a2a+json")


@pytest.mark.parametrize(
    "media_type,accepted",
    [
        ("text/plain", True),
        ("text/markdown", True),
        ("application/json", True),
        ("application/ld+json", True),
        ("Text/Plain; charset=utf-8", True),
        ("image/png", False),
        ("application/x-unsupported", False),
    ],
)
def test_unsupported_part_media_types_are_rejected(
    state_dir: Path, monkeypatch, media_type: str, accepted: bool
) -> None:
    client = TestClient(_echo_app(monkeypatch), headers={"A2A-Version": "1.0"})
    response = client.post(
        "/message:send",
        json={
            "message": {
                "messageId": "m",
                "role": "ROLE_USER",
                "parts": [{"text": "hi", "mediaType": media_type}],
            }
        },
        headers={"Authorization": "Bearer stored-token"},
    )
    if accepted:
        assert response.status_code == 200
        return
    assert response.status_code == 400
    assert response.json()["error"]["status"] == "INVALID_ARGUMENT"
    info = _error_info(response)
    assert info["reason"] == "CONTENT_TYPE_NOT_SUPPORTED"
    assert info["domain"] == "a2a-protocol.org"


def test_agent_card_supports_http_caching(state_dir: Path) -> None:
    app = build_app(credential_store=_store(), sandbox_required=False)
    client = TestClient(app)

    first = client.get("/.well-known/agent-card.json")
    assert first.status_code == 200
    assert first.headers["content-type"].startswith("application/json")
    assert "max-age=" in first.headers["cache-control"]
    etag = first.headers["etag"]
    assert etag.startswith('"') and etag.endswith('"')
    assert "application/json" in first.json()["defaultInputModes"]

    cached = client.get("/.well-known/agent-card.json", headers={"If-None-Match": etag})
    assert cached.status_code == 304
    assert cached.headers["etag"] == etag
    stale = client.get(
        "/.well-known/agent-card.json", headers={"If-None-Match": '"other"'}
    )
    assert stale.status_code == 200


# --- A2A TCK scenario mode (--tck-scenarios) -----------------------------


def _tck_client(monkeypatch, *, enabled: bool):
    from uagent.a2a import server as a2a_server

    calls: list[str] = []

    def fake_run_once(*, user_text, task_id, history=None):
        calls.append(user_text)
        return {"role": "assistant", "content": f"model: {user_text}"}, None

    monkeypatch.setattr(a2a_server, "run_once", fake_run_once)
    app = build_app(
        credential_store=_store(), sandbox_required=False, tck_scenarios_enabled=enabled
    )
    client = TestClient(
        app,
        headers={"A2A-Version": "1.0", "Authorization": "Bearer stored-token"},
    )
    return client, calls


def _send(client, message_id: str):
    return client.post(
        "/message:send",
        json={
            "message": {
                "messageId": message_id,
                "role": "ROLE_USER",
                "parts": [{"text": "hi"}],
            }
        },
    )


def test_tck_prefixes_reach_the_model_when_the_mode_is_off(
    state_dir: Path, monkeypatch
) -> None:
    client, calls = _tck_client(monkeypatch, enabled=False)

    response = _send(client, "tck-artifact-text-1")

    assert response.status_code == 200
    assert calls == ["hi"]
    parts = response.json()["task"]["artifacts"][0]["parts"]
    assert parts == [{"text": "model: hi"}]


@pytest.mark.parametrize(
    "message_id,expected",
    [
        ("tck-artifact-text-1", [{"text": "Generated text content"}]),
        (
            "tck-artifact-file-1",
            [{"raw": "dGNr", "mediaType": "text/plain", "filename": "output.txt"}],
        ),
        (
            "tck-artifact-file-url-1",
            [
                {
                    "url": "https://example.com/output.txt",
                    "mediaType": "text/plain",
                    "filename": "output.txt",
                }
            ],
        ),
        ("tck-artifact-data-1", [{"data": {"key": "value", "count": 42}}]),
        ("tck-complete-task-1", [{"text": "Hello from TCK"}]),
    ],
)
def test_tck_mode_completes_with_the_scripted_artifact(
    state_dir: Path, monkeypatch, message_id: str, expected: list
) -> None:
    client, calls = _tck_client(monkeypatch, enabled=True)

    response = _send(client, message_id)

    assert response.status_code == 200
    assert calls == []
    task = response.json()["task"]
    assert task["status"]["state"] == "TASK_STATE_COMPLETED"
    assert task["artifacts"][0]["parts"] == expected
    fetched = client.get(f"/tasks/{task['id']}").json()
    assert fetched["artifacts"][0]["parts"] == expected


def test_tck_mode_answers_a_direct_message_without_a_task(
    state_dir: Path, monkeypatch
) -> None:
    client, calls = _tck_client(monkeypatch, enabled=True)

    response = _send(client, "tck-message-response-1")

    assert response.status_code == 200
    body = response.json()
    assert "task" not in body
    assert body["message"]["role"] == "ROLE_AGENT"
    assert body["message"]["parts"] == [{"text": "Direct message response"}]
    assert calls == []
    assert client.get("/tasks").json()["tasks"] == []

    with client.stream(
        "POST",
        "/message:stream",
        json={
            "message": {
                "messageId": "tck-message-response-2",
                "role": "ROLE_USER",
                "parts": [{"text": "hi"}],
            }
        },
    ) as streamed:
        events = [
            json.loads(line[len("data: ") :])
            for line in streamed.iter_lines()
            if line.startswith("data: ")
        ]
    assert [list(event) for event in events] == [["message"]]


def test_tck_mode_streams_a_chunked_artifact(state_dir: Path, monkeypatch) -> None:
    client, _calls = _tck_client(monkeypatch, enabled=True)

    with client.stream(
        "POST",
        "/message:stream",
        json={
            "message": {
                "messageId": "tck-stream-artifact-chunked-1",
                "role": "ROLE_USER",
                "parts": [{"text": "hi"}],
            }
        },
    ) as streamed:
        events = [
            json.loads(line[len("data: ") :])
            for line in streamed.iter_lines()
            if line.startswith("data: ")
        ]

    chunks = [event["artifactUpdate"] for event in events if "artifactUpdate" in event]
    assert [c["artifact"]["parts"] for c in chunks] == [
        [{"text": "chunk-1 "}],
        [{"text": "chunk-2"}],
    ]
    assert [c["append"] for c in chunks] == [False, True]
    assert [c["lastChunk"] for c in chunks] == [False, True]
    assert chunks[0]["artifact"]["artifactId"] == chunks[1]["artifact"]["artifactId"]
    assert events[-1]["statusUpdate"]["status"]["state"] == "TASK_STATE_COMPLETED"


def test_tck_mode_message_only_stream_completes_without_artifacts(
    state_dir: Path, monkeypatch
) -> None:
    client, _calls = _tck_client(monkeypatch, enabled=True)

    with client.stream(
        "POST",
        "/message:stream",
        json={
            "message": {
                "messageId": "tck-stream-002-1",
                "role": "ROLE_USER",
                "parts": [{"text": "hi"}],
            }
        },
    ) as streamed:
        events = [
            json.loads(line[len("data: ") :])
            for line in streamed.iter_lines()
            if line.startswith("data: ")
        ]

    assert not any("artifactUpdate" in event for event in events)
    assert events[-1]["statusUpdate"]["status"]["state"] == "TASK_STATE_COMPLETED"
