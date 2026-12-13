"""A2A input-required: store, task model, human_ask routing, engine result.

The server and client sides (HTTP) are covered in
``test_a2a_input_required_server.py``.
"""

from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace

import pytest

from uagent.a2a.engine import _input_request_message
from uagent.a2a.models import REPLAY_KEY, internal_statuses_for_task_state
from uagent.a2a.models import task_to_model
from uagent.a2a.task_store import (
    InMemoryTaskStore,
    SQLiteTaskStore,
    TaskRecord,
    TaskStatus,
)
from uagent.runtime.input_request import (
    InputRequest,
    InputRequestSlot,
    collect_input_request,
    current_slot,
    input_requested,
)


def _stores(tmp_path):
    return [InMemoryTaskStore(), SQLiteTaskStore(str(tmp_path / "tasks.db"))]


QUESTION = {
    "messageId": "q-1",
    "role": "ROLE_AGENT",
    "parts": [{"text": "From where?"}],
    REPLAY_KEY: "I looked up flights.\nI asked the requester:\nFrom where?",
}
ANSWER = {
    "messageId": "a-1",
    "role": "ROLE_USER",
    "parts": [{"text": "From Tokyo"}],
}


# ---------------------------------------------------------------------------
# Task store


@pytest.mark.parametrize("kind", [0, 1])
def test_store_moves_a_task_through_input_required(tmp_path, kind) -> None:
    store = _stores(tmp_path)[kind]
    store.create(TaskRecord(id="t", input_message={"contextId": "c"}))

    asked = store.transition(
        "t",
        TaskStatus.IN_PROGRESS.value,
        TaskStatus.INPUT_REQUIRED.value,
        history=[QUESTION],
    )
    assert asked is not None
    assert store.get("t").status == "INPUT_REQUIRED"
    assert store.get("t").history == [QUESTION]

    resumed = store.transition(
        "t",
        TaskStatus.INPUT_REQUIRED.value,
        TaskStatus.IN_PROGRESS.value,
        history=[QUESTION, ANSWER],
    )
    assert resumed is not None
    assert store.get("t").history == [QUESTION, ANSWER]

    store.transition("t", TaskStatus.IN_PROGRESS.value, TaskStatus.INPUT_REQUIRED.value)
    cancelled = store.transition(
        "t", TaskStatus.INPUT_REQUIRED.value, TaskStatus.CANCELLED.value
    )
    assert cancelled is not None
    assert store.get("t").status == "CANCELLED"
    # A finished task does not come back to input-required.
    assert (
        store.transition(
            "t", TaskStatus.CANCELLED.value, TaskStatus.INPUT_REQUIRED.value
        )
        is None
    )


@pytest.mark.parametrize("kind", [0, 1])
def test_restart_recovery_keeps_waiting_tasks(tmp_path, kind) -> None:
    # A task waiting for input runs no turn, so a restart leaves it
    # waiting instead of failing it like an interrupted turn.
    store = _stores(tmp_path)[kind]
    store.create(TaskRecord(id="waiting", input_message={}))
    store.transition(
        "waiting",
        TaskStatus.IN_PROGRESS.value,
        TaskStatus.INPUT_REQUIRED.value,
        history=[QUESTION],
    )
    store.create(TaskRecord(id="running", input_message={}))

    recovered = {rec.id for rec in store.recover_incomplete()}

    assert recovered == {"running"}
    assert store.get("waiting").status == "INPUT_REQUIRED"
    assert store.get("waiting").history == [QUESTION]


def test_sqlite_store_adds_the_history_column_to_an_old_database(tmp_path) -> None:
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as conn:
        conn.execute("""
            CREATE TABLE tasks (
                id TEXT PRIMARY KEY, created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL, status TEXT NOT NULL,
                input_message TEXT, output_message TEXT, error TEXT,
                checkpoint TEXT
            )
            """)
        conn.execute(
            "INSERT INTO tasks VALUES ('old', 't', 't', 'SUCCEEDED', "
            '\'{"contextId": "c"}\', NULL, NULL, NULL)'
        )

    store = SQLiteTaskStore(str(path))

    assert store.get("old").history == []
    store.create(TaskRecord(id="new", input_message={}, history=[ANSWER]))
    assert store.get("new").history == [ANSWER]


# ---------------------------------------------------------------------------
# Task model


def test_input_required_task_names_its_question_and_full_history() -> None:
    rec = SimpleNamespace(
        id="t",
        status="INPUT_REQUIRED",
        updated_at="2026-12-13T00:00:00Z",
        input_message={
            "messageId": "m-1",
            "contextId": "c",
            "role": "ROLE_USER",
            "parts": [{"text": "Book a flight"}],
        },
        output_message=None,
        error=None,
        history=[QUESTION],
    )

    task = task_to_model(rec)

    assert task.status.state == "TASK_STATE_INPUT_REQUIRED"
    assert task.status.message.parts[0].text == "From where?"
    assert task.status.message.taskId == "t"
    assert task.status.message.contextId == "c"
    assert [m.role for m in task.history] == ["ROLE_USER", "ROLE_AGENT"]
    assert task.artifacts == []
    # The replay text is server-private.
    dumped = json.dumps(task.model_dump())
    assert REPLAY_KEY not in dumped
    assert "I looked up flights" not in dumped


def test_completed_task_keeps_its_exchanges_but_no_status_message() -> None:
    rec = SimpleNamespace(
        id="t",
        status="SUCCEEDED",
        updated_at="2026-12-13T00:00:00Z",
        input_message={"role": "ROLE_USER", "parts": [{"text": "Book a flight"}]},
        output_message={"role": "assistant", "content": "Booked"},
        error=None,
        history=[QUESTION, ANSWER],
    )

    task = task_to_model(rec)

    assert task.status.state == "TASK_STATE_COMPLETED"
    assert task.status.message is None
    texts = [m.parts[0].text for m in task.history]
    assert texts == ["Book a flight", "From where?", "From Tokyo", "Booked"]


def test_input_required_filter_maps_to_the_internal_status() -> None:
    assert internal_statuses_for_task_state("TASK_STATE_INPUT_REQUIRED") == (
        "INPUT_REQUIRED",
    )


# ---------------------------------------------------------------------------
# human_ask inside an A2A task turn


def _ask(args: dict) -> dict:
    from uagent.tools import human_ask_tool

    return json.loads(human_ask_tool.run_tool(args))


def test_human_ask_in_a_task_turn_records_the_question() -> None:
    slot = InputRequestSlot()
    with collect_input_request(slot):
        assert current_slot() is slot
        result = _ask({"message": "Which date?", "choices": ["Mon", "Tue"]})
        assert input_requested() is True
        # Only the first question of a turn is kept.
        _ask({"message": "And the time?"})

    assert current_slot() is None
    assert input_requested() is False
    assert result["ok"] is True
    assert result["d"]["input_required"] is True
    assert slot.request == InputRequest(message="Which date?", choices=("Mon", "Tue"))


def test_human_ask_does_not_request_secrets_from_the_requester() -> None:
    slot = InputRequestSlot()
    with collect_input_request(slot):
        result = _ask({"message": "API key?", "is_password": True})

    assert result["ok"] is False
    assert slot.request is None


def test_tool_confirmations_do_not_become_input_requests() -> None:
    slot = InputRequestSlot()
    with collect_input_request(slot):
        _ask(
            {
                "message": "Allow write_file?",
                "confirmation": True,
                "_confirmation_args": {},
                "_auto_pilot_tool": "write_file",
            }
        )

    assert slot.request is None


# ---------------------------------------------------------------------------
# Engine result of a turn that asked


def test_engine_reports_the_question_and_a_replay_of_the_work() -> None:
    turn = [
        {"role": "assistant", "content": "Let me check.", "tool_calls": []},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"function": {"name": "search_flights", "arguments": '{"to": "NYC"}'}},
                {"function": {"name": "human_ask", "arguments": "{}"}},
            ],
        },
        {"role": "tool", "name": "search_flights", "content": "3 flights found"},
        {"role": "tool", "name": "human_ask", "content": "sent"},
    ]

    msg = _input_request_message(turn, InputRequest("From where?", ("HND", "NRT")))

    assert msg["input_required"] is True
    assert msg["content"] == "From where?\n1. HND\n2. NRT"
    replay = msg["replay"]
    assert "Said: Let me check." in replay
    assert 'Called search_flights: {"to": "NYC"}' in replay
    assert "Result of search_flights: 3 flights found" in replay
    assert "human_ask" not in replay
    assert replay.endswith("From where?\n1. HND\n2. NRT")


def test_engine_replay_is_bounded() -> None:
    turn = [
        {"role": "tool", "name": "read_file", "content": "x" * 5000} for _ in range(20)
    ]

    replay = _input_request_message(turn, InputRequest("OK?"))["replay"]

    assert len(replay) < 9000
    assert "earlier steps omitted" in replay
    assert "truncated" in replay
