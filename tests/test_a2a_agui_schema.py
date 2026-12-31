"""Conformance of the AG-UI event stream against its schema.

``src/uagent/a2a/agui-events.schema.json`` is the schema's home of
record (design memo section 13); the uag-sdk repository pins a copy
for its type generation.  These tests make a server-side event
shape change fail here first: the recorded fixture stream and a
live endpoint run are validated event by event, and the event
kinds no fixture covers (RUN_ERROR, a cancelled finish, an
approval interrupt) are driven through the run's emitters directly.
"""

from __future__ import annotations

import json
import queue
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SCHEMA_PATH = _REPO_ROOT / "src" / "uagent" / "a2a" / "agui-events.schema.json"
_FIXTURE_PATH = _REPO_ROOT / "tests" / "fixtures" / "agui" / "run-events.jsonl"


def _validator():
    import jsonschema

    schema = json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)
    return jsonschema.Draft202012Validator(schema)


def _assert_conforms(validator, events) -> None:
    for event in events:
        errors = list(validator.iter_errors(event))
        assert not errors, (event.get("type"), [e.message for e in errors])


def test_schema_file_is_valid_json_schema():
    _validator()


def test_recorded_fixture_events_conform():
    events = [
        json.loads(line)
        for line in _FIXTURE_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert events
    _assert_conforms(_validator(), events)


def test_emitted_terminal_and_interrupt_events_conform():
    from uagent.a2a.agui import AguiRun
    from uagent.runtime.identity_context import RunScope

    validator = _validator()

    error_scope = RunScope(effective_provider="openai", effective_model="gpt-6-luna")
    error_scope.usage_totals = {"input_tokens": 7, "output_tokens": 1}
    error_run = AguiRun(
        run_id="r-err", thread_id="t", task_id="task", run_scope=error_scope
    )
    error_run.emit_run_started()
    error_run.emit_run_error(code="run_failed", message="boom")
    _assert_conforms(validator, error_run.buffer.wait_events(0, timeout=0.1))

    cancelled_run = AguiRun(run_id="r-cx", thread_id="t", task_id="task")
    cancelled_run.emit_run_started()
    cancelled_run.emit_run_finished(outcome="cancelled")
    _assert_conforms(validator, cancelled_run.buffer.wait_events(0, timeout=0.1))

    approval_run = AguiRun(run_id="r-ap", thread_id="t", task_id="task")
    approval_run.emit_run_started()
    approval_run.emit_human_ask(
        ask_id="a1",
        message="Allow the side-effecting tool 'delete_file' to run?",
        choices=["yes", "no"],
        secret=False,
        queue=queue.Queue(),
        approval={"tool": "delete_file", "args": {"path": "old.txt"}},
    )
    approval_run.emit_run_finished(outcome="success", result="done")
    _assert_conforms(validator, approval_run.buffer.wait_events(0, timeout=0.1))


async def _allow_auth():
    return {"subject": "test"}


def test_emitted_hook_event_conforms():
    import re
    import threading

    from uagent.a2a import agui as agui_mod

    run = agui_mod.AguiRun(
        run_id="run-schema",
        thread_id="thread-schema",
        task_id="task-schema",
        hook_matchers=[re.compile("read_file")],
    )
    outcome: dict = {}

    def call_hook() -> None:
        outcome["decision"] = run.run_pre_tool_hook(
            "read_file", {"path": "/tmp/notes.txt"}
        )

    thread = threading.Thread(target=call_hook)
    thread.start()
    try:
        events = run.buffer.wait_events(0, timeout=10.0)
        custom = [e for e in events if e.get("type") == "CUSTOM"]
        assert custom, events
        assert custom[0]["name"] == "hook"
        _assert_conforms(_validator(), custom)
        hook_id = custom[0]["value"]["hookId"]
        assert run.deliver_hook_answer(hook_id, {"behavior": "allow"}) is True
    finally:
        thread.join(timeout=10.0)
    assert outcome["decision"] == {"behavior": "allow"}
    # A tool no matcher covers is not judged and emits nothing.
    assert run.run_pre_tool_hook("write_file", {}) is None


def test_emitted_bridged_hook_event_conforms():
    from uagent.a2a import agui as agui_mod

    run = agui_mod.AguiRun(
        run_id="run-schema", thread_id="thread-schema", task_id="task-schema"
    )
    run.on_hook_event("SubagentStart")
    run.on_hook_event("PreToolUse", "read_file")
    run.on_hook_event("Notification", None, {"message": "Proceed?", "kind": "approval"})
    run.on_hook_event("PreCompact")
    run.on_hook_event("PostToolBatch")
    run.on_hook_event("Setup")
    events = run.buffer.wait_events(0, timeout=5.0)
    custom = [e for e in events if e.get("type") == "CUSTOM"]
    assert len(custom) == 6
    assert all(e["name"] == "hook_event" for e in custom)
    _assert_conforms(_validator(), custom)


def test_emitted_subagent_events_conform():
    from uagent.a2a import agui as agui_mod

    run = agui_mod.AguiRun(
        run_id="run-schema", thread_id="thread-schema", task_id="task-schema"
    )
    run.on_hook_event(
        "SubagentStart",
        None,
        {"subagentRunId": "sub-1", "agentName": "general"},
    )
    run.on_hook_event(
        "SubagentStop",
        None,
        {
            "subagentRunId": "sub-1",
            "agentName": "general",
            "status": "completed",
            "message": "ok",
            "result": {"status": "completed", "summary": "ok"},
        },
    )
    run.on_hook_event(
        "SubagentStop",
        None,
        {
            "subagentRunId": "sub-2",
            "agentName": "general",
            "status": "error",
            "message": "boom",
        },
    )
    events = run.buffer.wait_events(0, timeout=5.0)
    dedicated = [e for e in events if e["type"].startswith("SUBAGENT_")]
    assert [e["type"] for e in dedicated] == [
        "SUBAGENT_STARTED",
        "SUBAGENT_FINISHED",
        "SUBAGENT_ERROR",
    ]
    _assert_conforms(_validator(), events)


def test_live_endpoint_events_conform(monkeypatch: pytest.MonkeyPatch):
    from uagent import core as core_mod
    from uagent.a2a import server
    from uagent.a2a.task_store import InMemoryTaskStore
    from uagent.llm_flow_helpers import tool_event_sink
    from uagent.runtime import display_channel
    from uagent.runtime.identity_context import external_interrupt_owner

    def fake_run_once(*, user_text, task_id, history=None):
        channel = display_channel.stream_relay()
        assert channel is not None
        channel.post_stream(
            display_channel.StreamDelta(text="thinking", kind="reasoning")
        )
        channel.post_stream(display_channel.StreamDelta(text="Hello ", kind="answer"))
        assert channel.wait_for_stream_drain(timeout=5.0)
        sink = tool_event_sink()
        assert sink is not None
        sink(
            {
                "phase": "start",
                "name": "read_file",
                "call_id": "call-1",
                "args": {"path": "notes.txt"},
            }
        )
        sink(
            {
                "phase": "result",
                "name": "read_file",
                "call_id": "call-1",
                "status": "success",
                "summary": "read 3 lines",
            }
        )
        ask_queue: queue.Queue = queue.Queue()
        core_mod.human_ask_queue = ask_queue
        core_mod.human_ask_message = "Proceed with the plan?"
        core_mod.human_ask_choices = ["yes", "no"]
        core_mod.human_ask_is_password = False
        core_mod.human_ask_owner = external_interrupt_owner()
        core_mod.human_ask_active = True
        try:
            answer = ask_queue.get(timeout=20)
        except queue.Empty:
            answer = "(no answer)"
        finally:
            core_mod.human_ask_active = False
            core_mod.human_ask_queue = None
            core_mod.human_ask_message = ""
            core_mod.human_ask_choices = []
            core_mod.human_ask_owner = None
        channel.post_stream(
            display_channel.StreamDelta(text=f"world ({answer})", kind="answer")
        )
        assert channel.wait_for_stream_drain(timeout=5.0)
        return {"role": "assistant", "content": f"Hello world ({answer})"}, None

    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1")
    monkeypatch.setattr(server, "require_bearer_auth", _allow_auth)
    monkeypatch.setattr(server, "_build_task_store", InMemoryTaskStore)
    monkeypatch.setattr(server, "run_once", fake_run_once)
    app = server.build_app(credential_store=object(), sandbox_required=False)
    client = TestClient(app)

    events: list[dict] = []
    run_id = None
    ask_id = None
    with client.stream(
        "POST",
        "/agui/run",
        json={
            "threadId": "schema-thread",
            "runId": "schema-run",
            "messages": [{"role": "user", "content": "hi"}],
        },
    ) as response:
        assert response.status_code == 200
        for line in response.iter_lines():
            if not line.startswith("data: "):
                continue
            event = json.loads(line[len("data: ") :])
            events.append(event)
            if event["type"] == "RUN_STARTED":
                run_id = event["runId"]
            if event["type"] == "CUSTOM":
                ask_id = event["value"]["askId"]
                answered = client.post(
                    f"/agui/runs/{run_id}/answer",
                    json={"askId": ask_id, "answer": "yes"},
                )
                assert answered.status_code == 200
            if event["type"] in ("RUN_FINISHED", "RUN_ERROR"):
                break
    assert events[-1]["type"] == "RUN_FINISHED"
    _assert_conforms(_validator(), events)


def _def_validator(name: str):
    """A validator for one request/response ``$defs`` entry."""
    import jsonschema

    schema = json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"))
    schema.pop("anyOf", None)
    schema["$ref"] = f"#/$defs/{name}"
    return jsonschema.Draft202012Validator(schema)


def test_run_attachment_definition_matches_the_validator():
    import base64

    from uagent.a2a import agui_attachments as att

    validator = _def_validator("RunAttachment")
    good = {
        "name": "a.png",
        "mediaType": "image/png",
        "data": base64.b64encode(b"x").decode(),
    }
    assert not list(validator.iter_errors(good))
    assert att.parse_attachments([good])
    for bad in (
        {"data": "eA=="},
        {"mediaType": "png", "data": "eA=="},
        {"mediaType": "image/png", "data": "eA==", "url": "x"},
    ):
        assert list(validator.iter_errors(bad)), bad
        with pytest.raises(att.AttachmentError):
            att.parse_attachments([bad])


def test_live_session_list_and_turn_attachments_conform(
    monkeypatch: pytest.MonkeyPatch, tmp_path
):
    # Attachments are saved under the server's working directory.
    monkeypatch.chdir(tmp_path)
    import base64

    from uagent.a2a import server
    from uagent.a2a.task_store import InMemoryTaskStore

    def fake_run_once(*, user_text, task_id, history=None, attachments=None, **_kw):
        # As the engine does: build the message and report delivery.
        from uagent.a2a import agui_attachments as att
        from uagent.runtime.identity_context import record_attachment_delivery

        if attachments:
            message = att.build_user_message(user_text, list(attachments))
            record_attachment_delivery(att.delivery_report(message))
        return {"role": "assistant", "content": "ok"}, None

    store = InMemoryTaskStore()
    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1")

    async def _allow_auth():
        return {"subject": "test"}

    monkeypatch.setattr(server, "require_bearer_auth", _allow_auth)
    monkeypatch.setattr(server, "_build_task_store", lambda: store)
    monkeypatch.setattr(server, "run_once", fake_run_once)
    client = TestClient(
        server.build_app(credential_store=object(), sandbox_required=False)
    )
    streamed = client.post(
        "/agui/run",
        json={
            "threadId": "S",
            "messages": [{"role": "user", "content": "hi"}],
            "attachments": [
                {
                    "name": "n.txt",
                    "mediaType": "text/plain",
                    "data": base64.b64encode(b"note").decode(),
                }
            ],
        },
    )
    client.post("/agui/sessions/S/title", json={"title": "Titled"})

    sessions = client.get("/agui/sessions").json()["sessions"]
    turns = client.get("/agui/sessions/S/messages").json()["turns"]
    assert len(turns) == 1, "the run must have succeeded"

    item_validator = _def_validator("SessionListItem")
    for item in sessions:
        assert not [e.message for e in item_validator.iter_errors(item)]
    assert sessions[0]["title"] == "Titled"
    meta_validator = _def_validator("AttachmentMetadata")
    (meta,) = turns[0]["attachments"]
    assert not [e.message for e in meta_validator.iter_errors(meta)]
    # The delivery report: kept with the turn, and streamed as an event.
    assert meta["delivery"] == "inlined"
    events = [
        json.loads(line[len("data: ") :])
        for line in streamed.text.splitlines()
        if line.startswith("data: ")
    ]
    delivery = [e for e in events if e.get("name") == "attachment_delivery"]
    assert [a["delivery"] for a in delivery[0]["value"]["attachments"]] == ["inlined"]
    _assert_conforms(_validator(), delivery)


def test_live_capabilities_conform(monkeypatch: pytest.MonkeyPatch):
    from uagent.a2a import server
    from uagent.a2a.task_store import InMemoryTaskStore

    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1")

    async def _allow_auth():
        return {"subject": "test"}

    monkeypatch.setattr(server, "require_bearer_auth", _allow_auth)
    monkeypatch.setattr(server, "_build_task_store", InMemoryTaskStore)
    client = TestClient(
        server.build_app(credential_store=object(), sandbox_required=False)
    )

    body = client.get("/agui/capabilities").json()

    validator = _def_validator("AguiCapabilities")
    assert not [e.message for e in validator.iter_errors(body)]
