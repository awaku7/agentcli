"""Direct tool calls: ``toolCall`` on ``POST /agui/run`` and ``GET /agui/tools``.

The tools really run through the shared dispatcher; only the model is
absent, and a call that reached it would fail the test.
"""

from __future__ import annotations

import json

import jsonschema
import pytest
from fastapi.testclient import TestClient

from uagent import core
from uagent.a2a import server
from uagent.a2a.task_store import InMemoryTaskStore
from uagent.tools import configure_default_confirmation, set_confirmation_callback

SCHEMA = json.load(open("src/uagent/a2a/agui-events.schema.json", encoding="utf-8"))


async def _allow_auth():
    return {"subject": "test"}


@pytest.fixture
def store():
    return InMemoryTaskStore()


@pytest.fixture
def client(monkeypatch, tmp_path, store):
    def no_model(**_kwargs):
        raise AssertionError("a direct tool call must not start an agent turn")

    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1")
    monkeypatch.setenv("UAGENT_HUMAN_ASK_TIMEOUT_SEC", "10")
    monkeypatch.delenv("UAGENT_CONFIRM_TOOLS", raising=False)
    monkeypatch.setattr(server, "require_bearer_auth", _allow_auth)
    monkeypatch.setattr(server, "_build_task_store", lambda: store)
    monkeypatch.setattr(server, "run_once", no_model)
    monkeypatch.setattr(core, "tools_enabled", True)
    monkeypatch.chdir(tmp_path)
    configure_default_confirmation()
    yield TestClient(
        server.build_app(credential_store=object(), sandbox_required=False)
    )
    set_confirmation_callback(None)


def _call(client, name, args, *, answer=None, **extra):
    """Run one call; ``answer`` maps a CUSTOM event to an answer body."""
    payload = {"runId": "direct-1", "toolCall": {"name": name, "args": args}, **extra}
    events = []
    with client.stream("POST", "/agui/run", json=payload) as response:
        assert response.status_code == 200, response.read()
        for line in response.iter_lines():
            if not line.startswith("data: "):
                continue
            event = json.loads(line[len("data: ") :])
            events.append(event)
            body = (
                answer(event)
                if answer is not None and event["type"] == "CUSTOM"
                else None
            )
            if body is not None:
                posted = client.post("/agui/runs/direct-1/answer", json=body)
                assert posted.status_code == 200, posted.text
            if event["type"] in ("RUN_FINISHED", "RUN_ERROR"):
                break
    validator = jsonschema.Draft202012Validator(SCHEMA)
    for event in events:
        assert not [e.message for e in validator.iter_errors(event)], event
    return events


def _approve(reply):
    def answer(event):
        if event.get("name") == "human_ask":
            assert event["value"]["kind"] == "approval"
            return {"askId": event["value"]["askId"], "answer": reply}
        return None

    return answer


def test_a_tool_runs_and_returns_its_whole_result(client, tmp_path):
    (tmp_path / "a.txt").write_text("CONTENT-AAA " + "x" * 2000, encoding="utf-8")

    events = _call(client, "read_file", {"filename": "a.txt"})

    types = [e["type"] for e in events if e["type"] != "CUSTOM"]
    assert types == [
        "RUN_STARTED",
        "TOOL_CALL_START",
        "TOOL_CALL_ARGS",
        "TOOL_CALL_END",
        "TOOL_CALL_RESULT",
        "RUN_FINISHED",
    ]
    finished = events[-1]
    assert finished["outcome"] == {"type": "success"}
    assert finished["toolResult"]["status"] == "success"
    assert "CONTENT-AAA " + "x" * 2000 in finished["toolResult"]["content"]
    assert "result" not in finished


def test_an_approved_call_runs(client, tmp_path):
    target = tmp_path / "gone.txt"
    target.write_text("x", encoding="utf-8")
    events = _call(
        client,
        "delete_files",
        {"filenames": ["gone.txt"], "dry_run": False},
        answer=_approve("yes"),
    )
    assert any(e.get("name") == "human_ask" for e in events)
    assert events[-1]["toolResult"]["status"] == "success", events[-1]
    assert not target.exists()


def test_a_declined_call_does_not_run(client, tmp_path):
    target = tmp_path / "kept.txt"
    target.write_text("x", encoding="utf-8")
    events = _call(
        client,
        "delete_files",
        {"filenames": ["kept.txt"], "dry_run": False},
        answer=_approve("no"),
    )
    assert events[-1]["toolResult"]["status"] == "policy"
    assert target.exists()


def test_plan_mode_refuses_a_change(client, tmp_path):
    target = tmp_path / "kept.txt"
    target.write_text("x", encoding="utf-8")
    events = _call(
        client,
        "delete_files",
        {"filenames": ["kept.txt"], "dry_run": False},
        permissionMode="plan",
    )
    assert events[-1]["toolResult"]["status"] == "policy"
    assert target.exists()


def test_a_pre_tool_hook_can_deny(client, tmp_path):
    (tmp_path / "a.txt").write_text("SECRET", encoding="utf-8")
    events = _call(
        client,
        "read_file",
        {"filename": "a.txt"},
        hooks=[{"point": "PreToolUse"}],
        answer=lambda e: (
            {
                "hookId": e["value"]["hookId"],
                "decision": {"behavior": "deny", "message": "no"},
            }
            if e["name"] == "hook"
            else None
        ),
    )
    assert events[-1]["toolResult"]["status"] == "policy"
    assert "SECRET" not in json.dumps(events)


def test_an_unknown_tool_is_refused(client):
    events = _call(client, "no_such_tool", {})
    assert events[-1]["toolResult"]["status"] == "policy"
    assert "unknown" in events[-1]["toolResult"]["content"]


def test_nothing_is_kept_and_no_session_appears(client, tmp_path, store):
    (tmp_path / "secret-name.txt").write_text("SECRET-BODY", encoding="utf-8")
    _call(client, "read_file", {"filename": "secret-name.txt"})

    assert client.get("/agui/sessions").json()["sessions"] == []
    stored = repr(store.list())
    assert "Tool call: read_file" in stored
    assert "secret-name" not in stored and "SECRET-BODY" not in stored


@pytest.mark.parametrize(
    "payload",
    [
        {"toolCall": "read_file"},
        {"toolCall": {"args": {}}},
        {"toolCall": {"name": "read_file", "args": []}},
        {"toolCall": {"name": "read_file", "arguments": {}}},
        {"toolCall": {"name": "human_ask", "args": {}}},
        {"toolCall": {"name": "read_file"}, "messages": []},
        {"toolCall": {"name": "read_file"}, "threadId": "t"},
        {"toolCall": {"name": "read_file"}, "permissionMode": "all"},
        {"toolCall": {"name": "read_file"}, "hooks": [{"point": "Stop"}]},
    ],
)
def test_invalid_calls_are_rejected(client, payload):
    response = client.post("/agui/run", json=payload)
    assert response.status_code == 400
    assert response.json()["error"]["status"] == "INVALID_ARGUMENT"


def test_calls_are_refused_while_tools_are_disabled(client, monkeypatch):
    monkeypatch.setattr(core, "tools_enabled", False)
    response = client.post("/agui/run", json={"toolCall": {"name": "read_file"}})
    assert response.status_code == 409


def test_the_listing_has_schemas_and_no_conversation_tools(client):
    tools = {tool["name"]: tool for tool in client.get("/agui/tools").json()["tools"]}
    assert "filename" in tools["read_file"]["inputSchema"]["properties"]
    assert tools["read_file"]["description"]
    assert "delete_files" in tools
    assert not {"human_ask", "tool_load", "session_resume", "computer"} & set(tools)
