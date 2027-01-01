"""Messages sent to a Web room during a response."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

from uagent.web_impl import rooms as rooms_module
from uagent.web_impl.pending_messages import MAX_PENDING, PendingMessage
from uagent.web_impl.process_workers import RoomWorkerPool
from uagent.web_impl.rooms import WebRoom


def _wait(predicate, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    pytest.fail("timed out")


@pytest.fixture
def room(monkeypatch):
    """A room whose turn runs in this process."""
    monkeypatch.setattr(rooms_module.web_manager, "room_worker_pool", None)
    return WebRoom("pending")


def _message(room, text: str, ran: list[str], **extra: Any) -> PendingMessage:
    def run() -> None:
        with room.worker_lock:
            ran.append(text)

    return PendingMessage(text, text, extra.pop("attachments", []), "me", run, **extra)


def _turn(room):
    return room.steering_inbox.turn(
        lambda text, _messages: {"role": "user", "content": text}
    )


def _taken(room) -> list[str]:
    return [item.text for item in room.steering_inbox.take()]


def _shown(room) -> list[tuple[str, bool]]:
    return [(item["text"], item["joins"]) for item in room.pending_messages.snapshot()]


def test_a_free_room_starts_the_turn_itself(room) -> None:
    assert not room.pending_messages.add(_message(room, "hi", []), may_join=True)
    assert _shown(room) == []


def test_a_message_joins_or_runs_as_the_next_turn(room) -> None:
    ran: list[str] = []
    pending = room.pending_messages
    with room.worker_lock:
        with _turn(room):
            assert pending.add(_message(room, "one", ran), may_join=True)
            assert _shown(room) == [("one", True)]
            assert _taken(room) == ["one"]
            assert _shown(room) == []
            assert pending.add(_message(room, "two", ran), may_join=True)
            assert pending.add(_message(room, "three", ran), may_join=True)
        # The response ended without taking them.
        assert _shown(room) == [("two", False), ("three", False)]
        assert ran == []
    _wait(lambda: ran == ["two", "three"])
    assert not pending


def test_what_cannot_join_waits_and_is_not_overtaken(room) -> None:
    ran: list[str] = []
    pending = room.pending_messages
    with room.worker_lock, _turn(room):
        files = [{"name": "a.txt", "saved_path": "/srv/uploads/a.txt"}]
        pending.add(_message(room, "file", ran, attachments=files), may_join=True)
        pending.add(_message(room, "after", ran), may_join=True)
        assert _shown(room) == [("file", False), ("after", False)]
        assert pending.snapshot()[0]["files"] == ["a.txt"]
        assert "/srv/uploads" not in str(pending.snapshot())
        assert _taken(room) == []
    _wait(lambda: ran == ["file", "after"])


def test_a_message_can_be_edited_or_kept_for_the_next_turn(room) -> None:
    ran: list[str] = []
    returned: list[str] = []
    pending = room.pending_messages

    def give_back(message: PendingMessage) -> None:
        returned.append(message.text)

    with room.worker_lock, _turn(room):
        pending.add(_message(room, "edit", ran), may_join=True)
        pending.withdraw("edit", "someone else", give_back)
        assert _shown(room) == [("edit", True)]
        pending.withdraw("edit", "me", give_back)
        assert returned == ["edit"] and _shown(room) == []

        pending.add(_message(room, "later", ran), may_join=True)
        pending.withdraw("later", None)
        assert _shown(room) == [("later", False)]
        assert _taken(room) == []
    _wait(lambda: ran == ["later"])
    assert returned == ["edit"]


def test_later_messages_wait_with_the_one_kept_for_the_next_turn(room) -> None:
    ran: list[str] = []
    pending = room.pending_messages
    with room.worker_lock, _turn(room):
        for text in ("one", "two", "three"):
            pending.add(_message(room, text, ran), may_join=True)
        pending.withdraw("two", "me")
        assert _shown(room) == [("one", True), ("two", False), ("three", False)]
        assert _taken(room) == ["one"]
    _wait(lambda: ran == ["two", "three"])


def test_the_list_is_limited(room) -> None:
    with room.worker_lock:
        for index in range(MAX_PENDING):
            message = _message(room, str(index), [])
            assert room.pending_messages.add(message, may_join=False)
        assert not room.pending_messages.add(_message(room, "x", []), may_join=False)


def test_a_failed_turn_does_not_hold_up_the_next(room) -> None:
    ran: list[str] = []
    failing = _message(room, "no access", ran)

    def fail() -> None:
        raise PermissionError

    failing.run = fail
    with room.worker_lock:
        room.pending_messages.add(failing, may_join=False)
        room.pending_messages.add(_message(room, "ok", ran), may_join=False)
    _wait(lambda: ran == ["ok"])


def _steered_child(connection, payload):
    """Run the real child and worker around rounds that wait for messages."""
    from uagent.runtime import runtime_plugins
    from uagent.runtime.steering import add_steering_messages
    from uagent.web_impl import agent_worker
    from uagent.web_impl.process_workers import _child_turn
    from uagent.web_impl.rooms import web_manager

    runtime_plugins.load_plugins_status_at_startup = lambda **kwargs: ([], "")
    agent_worker.providers.make_client = lambda bound_core: ("openai", None, "offline")

    def run_rounds(provider, client, model, history, **kwargs):
        core = kwargs["core"]
        question = next(m for m in reversed(history) if m["role"] == "user")
        if question["content"] == "start":
            web_manager.worker_room.add_message({"role": "tool", "content": "working"})
            deadline = time.monotonic() + 20
            while not add_steering_messages(history, core):
                assert time.monotonic() < deadline
                time.sleep(0.02)
            # Let a message arrive that no step takes any more.
            web_manager.worker_room.add_message({"role": "tool", "content": "ending"})
            while not web_manager.worker_room.steering_inbox._items:
                assert time.monotonic() < deadline
                time.sleep(0.02)
        answer = {"role": "assistant", "content": "answer"}
        history.append(answer)
        core.log_message(answer)

    agent_worker.llm_util.run_llm_rounds = run_rounds
    _child_turn(connection, payload)


def test_messages_reach_the_turn_in_its_own_process(monkeypatch, tmp_path) -> None:
    from uagent import core
    from uagent.tools import _tool_load_util

    monkeypatch.setenv("UAGENT_PROVIDER", "offline-test")
    monkeypatch.setenv("UAGENT_IDENTITY_MODE", "local")
    monkeypatch.setenv("UAGENT_HISTORY_FILE", str(tmp_path / "history"))
    monkeypatch.setattr(core, "session_store", None, raising=False)
    monkeypatch.setattr(core, "auto_pilot_active", False)
    monkeypatch.setattr(_tool_load_util, "get_enabled_tool_names", lambda: [])
    pool = RoomWorkerPool(1, target=_steered_child)
    monkeypatch.setattr(rooms_module.web_manager, "room_worker_pool", pool)
    room = WebRoom("steered")
    room.base_dir = str(tmp_path)
    room.history_initialized = True
    room.history = [{"role": "system", "content": "offline"}]
    room.active_connections = [True]

    def send(text: str) -> None:
        room.pending_messages.add(
            PendingMessage(
                text,
                text,
                [],
                "me",
                lambda: pool.run(room, text, steerable=True, wait_for_room=True),
            ),
            may_join=room.turn_principal_id is not None,
        )

    def seen(content: str) -> bool:
        return any(message["content"] == content for message in list(room.messages))

    first = threading.Thread(
        target=pool.run, args=(room, "start"), kwargs={"steerable": True}
    )
    try:
        first.start()
        _wait(lambda: seen("working"), 60)
        send("write tests too")
        _wait(lambda: seen("ending"))
        assert not room.pending_messages
        send("and then")
        first.join(30)
        _wait(
            lambda: [m["content"] for m in room.messages].count("answer") == 2
            and not room.worker_lock.locked(),
            60,
        )
    finally:
        pool.shutdown()
        first.join(10)

    said = [m["content"] for m in room.history if m["role"] in {"user", "assistant"}]
    assert said == ["start", "write tests too", "answer", "and then", "answer"]
    assert [m["content"] for m in room.messages if m["role"] == "user"] == [
        "start",
        "write tests too",
        "and then",
    ]
    assert not room.pending_messages


@pytest.mark.parametrize(
    ("profile", "starter", "joins"),
    [
        ("remote", "me", True),
        ("remote", "another person", False),
        ("local_trusted", "another person", True),
        # The turn of a local peer, for example.
        ("local_trusted", None, False),
    ],
)
def test_only_the_person_who_asked_adds_to_the_response(
    room, monkeypatch, profile, starter, joins
) -> None:
    from uagent.web_impl import routes_ws

    monkeypatch.setattr(
        routes_ws.web_manager, "execution_profile", profile, raising=False
    )
    turns: list[dict[str, Any]] = []

    def run_turn(_room, text, _attachments, **kwargs) -> None:
        turns.append({"text": text, **kwargs})

    monkeypatch.setattr(routes_ws, "run_agent_worker", run_turn)
    connection = SimpleNamespace(
        identity=SimpleNamespace(principal_id="me"),
        make_turn=lambda **_kwargs: "my turn",
    )
    room.turn_principal_id = starter
    with room.worker_lock, _turn(room):
        assert routes_ws._keep_pending_message(room, connection, None, "hi", [], "id1")
        assert room.pending_messages.snapshot() == [
            {"id": "id1", "text": "hi", "files": [], "joins": joins}
        ]
    # The turn that follows runs as the sender.
    _wait(lambda: bool(turns))
    assert turns[0]["turn_context"] == "my turn"
    assert turns[0]["client_message_id"] == "id1"
    assert turns[0]["steerable"] and turns[0]["wait_for_room"]
