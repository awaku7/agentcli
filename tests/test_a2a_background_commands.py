"""Background commands of A2A runs: news for the model and for the client."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from uagent.a2a import engine  # noqa: E402
from uagent.a2a.agui import AguiRun  # noqa: E402
from uagent.a2a.background_commands import (  # noqa: E402
    BackgroundCommands,
    ConversationCommands,
)
from uagent.tools import exec_background, exec_kill_tool, python_exec_tool  # noqa: E402


def _start(commands, code: str) -> exec_background.BackgroundExec:
    known = set(exec_background.list_exec_ids())
    with exec_background.bind_notice_sink(commands):
        python_exec_tool.run_tool({"code": code, "background": True})
    (exec_id,) = set(exec_background.list_exec_ids()) - known
    return exec_background.get_exec(exec_id)


def _wait(condition) -> None:
    deadline = time.monotonic() + 20
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.02)


def _notice(exec_id: str = "exec-x", state: str = "completed") -> dict:
    return {"exec_id": exec_id, "tool": "bash_exec", "label": "make", "state": state}


def test_commands_report_to_their_own_conversation() -> None:
    first, second = BackgroundCommands(), BackgroundCommands()
    entry = _start(first, "print('built')")
    _wait(lambda: not first.empty and entry.finished_event.is_set())
    _wait(lambda: first._for_model)
    assert second.empty
    text = first.take_model_text()
    assert entry.exec_id in text and "exec_poll" in text
    assert first.take_model_text() == ""  # told once


def test_result_that_was_read_or_stopped_needs_no_notice() -> None:
    commands = BackgroundCommands()
    entry = _start(commands, "print('built')")
    _wait(lambda: commands._for_model)
    exec_background.poll_exec(entry.exec_id, wait_ms=5000)
    assert commands.take_model_text() == ""

    seen: list[dict] = []
    commands.attach(seen.append)
    seen.clear()
    entry = _start(commands, "import time; time.sleep(60)")
    exec_kill_tool.run_tool({"exec_id": entry.exec_id})
    _wait(lambda: seen)
    assert seen[0]["state"] == "killed"
    assert commands.take_model_text() == ""


def test_news_waits_for_the_next_run_of_the_conversation() -> None:
    conversations = ConversationCommands()
    first_run: list[dict] = []
    with conversations.use("thread") as commands:
        commands.attach(first_run.append)
        commands.started("exec-x", "bash_exec", "make")
        assert commands.detach(first_run.append)[0]["label"] == "make"
    commands.finished(_notice())
    assert first_run == []

    with conversations.use("other") as other:
        assert other.empty
    next_run: list[dict] = []
    with conversations.use("thread") as commands:
        commands.attach(next_run.append)
        assert [item["exec_id"] for item in next_run] == ["exec-x"]
        assert "exec-x" in commands.take_model_text()
        commands.detach(next_run.append)
    assert not conversations._items


def test_overlapping_runs_both_hear_the_news() -> None:
    commands = BackgroundCommands()
    first: list[dict] = []
    second: list[dict] = []
    commands.attach(first.append)
    commands.attach(second.append)
    commands.finished(_notice("exec-1"))
    commands.detach(second.append)
    commands.finished(_notice("exec-2"))
    assert [item["exec_id"] for item in first] == ["exec-1", "exec-2"]
    assert [item["exec_id"] for item in second] == ["exec-1"]


def test_uncollected_news_is_bounded() -> None:
    conversations = ConversationCommands()
    for number in range(300):
        with conversations.use(str(number)) as commands:
            for _ in range(40):
                commands.finished(_notice())
    assert len(conversations._items) <= 256
    assert "299" in conversations._items
    assert len(commands._for_client) == 32


@pytest.mark.parametrize("stop_reason", ["", "max_tool_rounds"])
def test_model_continues_when_a_command_ended_during_the_turn(stop_reason) -> None:
    commands = BackgroundCommands()
    commands.finished(_notice())
    messages = [{"role": "assistant", "content": "started it"}]
    turns = []

    def run_turn() -> None:
        turns.append(messages[-1])
        messages.append({"role": "assistant", "content": "it is built"})

    engine._apply_background_notices(
        messages,
        run_turn,
        commands=commands,
        stop_reason=lambda: stop_reason,
        cancelled=lambda: False,
    )
    if stop_reason:
        assert turns == []
        assert not commands.empty  # kept for the next run
        return
    assert len(turns) == 1
    assert turns[0]["role"] == "user" and "exec-x" in turns[0]["content"]
    assert messages[-1]["content"] == "it is built"


def _serve(monkeypatch, fake):
    from fastapi.testclient import TestClient

    from uagent.a2a import server
    from uagent.a2a.task_store import InMemoryTaskStore

    async def allow():
        return {"subject": "test"}

    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1")
    monkeypatch.setattr(server, "require_bearer_auth", allow)
    monkeypatch.setattr(server, "_build_task_store", InMemoryTaskStore)
    monkeypatch.setattr(server, "run_once", fake)
    return TestClient(
        server.build_app(credential_store=object(), sandbox_required=False)
    )


def _run(client, run_id: str, text: str) -> list[dict]:
    payload = {
        "threadId": "thread",
        "runId": run_id,
        "messages": [{"role": "user", "content": text}],
    }
    with client.stream("POST", "/agui/run", json=payload) as response:
        assert response.status_code == 200
        return [
            json.loads(line[len("data: ") :])
            for line in response.iter_lines()
            if line.startswith("data: ")
        ]


def test_client_hears_of_a_command_that_outlives_its_run(monkeypatch, tmp_path) -> None:
    jsonschema = pytest.importorskip("jsonschema")
    release = tmp_path / "release"
    code = (
        "import os, time\n"
        f"while not os.path.exists({str(release)!r}): time.sleep(0.02)\n"
        "raise SystemExit(3)"
    )

    def fake_run_once(*, user_text, task_id, history=None):
        sink = exec_background.current_notice_sink()
        if user_text == "start":
            _start(sink, code)
        return {"role": "assistant", "content": sink.take_model_text() or "ok"}, None

    client = _serve(monkeypatch, fake_run_once)
    started = _run(client, "run-1", "start")
    (left,) = started[-1]["backgroundCommands"]
    assert left["toolName"] == "python_exec"

    release.touch()
    entry = exec_background.get_exec(left["execId"])
    _wait(lambda: entry.notice_sink._for_client)
    follow_up = _run(client, "run-2", "and?")
    (news,) = [e for e in follow_up if e.get("name") == "background_command"]
    assert news["value"]["execId"] == left["execId"]
    assert news["value"]["state"] == "failed"
    assert news["value"]["exitCode"] == 3
    assert follow_up[0]["type"] == "RUN_STARTED"
    assert follow_up[-1]["type"] == "RUN_FINISHED"
    assert left["execId"] in follow_up[-1]["result"]
    assert "backgroundCommands" not in follow_up[-1]

    schema = Path(engine.__file__).with_name("agui-events.schema.json")
    validator = jsonschema.Draft202012Validator(
        json.loads(schema.read_text(encoding="utf-8"))
    )
    for event in started + follow_up:
        assert not list(validator.iter_errors(event)), event


def test_secrets_in_a_command_are_masked() -> None:
    run = AguiRun(run_id="r", thread_id="t", task_id="task")
    secret = "sk-abcdefghijklmnopqrstuvwxyz123456"
    label = f"curl -H 'Authorization: Bearer {secret}' https://example.com"
    run.on_background_command({**_notice(), "label": label})
    (event,) = run.buffer.wait_events(0, timeout=0.1)
    assert secret not in json.dumps(event)
