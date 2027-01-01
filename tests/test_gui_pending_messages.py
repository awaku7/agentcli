"""Messages sent from the GUI during a response."""

from __future__ import annotations

import queue
from types import SimpleNamespace
from typing import Any

import pytest

from uagent.runtime.steering import add_steering_messages
from uagent.scheckgui_impl import pending_messages
from uagent.scheckgui_impl.pending_messages import PendingMessages


@pytest.fixture
def shown(monkeypatch) -> list[str]:
    lines: list[str] = []
    monkeypatch.setattr(pending_messages, "echo_user", lines.append)
    return lines


def _message(text: str, **extra: Any) -> dict[str, Any]:
    return {"kind": "gui_user", "text": text, "images": [], "files": [], **extra}


def _turn(pending: PendingMessages):
    return pending.inbox.turn(lambda text, _messages: {"role": "user", "content": text})


def _step() -> list[str]:
    """Take what joins the response now, as the round loop does."""
    messages: list[dict[str, Any]] = []
    add_steering_messages(messages, SimpleNamespace(log_message=lambda _m: None))
    return [message["content"] for message in messages]


def test_a_message_joins_the_response_and_is_shown_there(shown) -> None:
    pending, events = PendingMessages(), queue.Queue()
    with _turn(pending):
        pending.send(events, _message("write\ntests"), waiting=True)
        assert pending.shown() == [("write tests", True)]
        assert shown == []
        assert _step() == ["write\ntests"]
        assert shown == ["write\ntests"]
        assert pending.shown() == []
    assert events.empty() and pending.next_event() is None


def test_what_the_response_did_not_take_runs_before_later_commands(shown) -> None:
    pending, events = PendingMessages(), queue.Queue()
    with _turn(pending):
        pending.send(events, _message("one"), waiting=True)
        pending.send(events, _message("two"), waiting=True)
        pending.send(events, {"kind": "command", "text": ":new"}, waiting=False)
    assert pending.shown() == [("one", False), ("two", False)]

    used = [pending.next_event(), pending.next_event()]
    assert [event["text"] for event in used] == ["one", "two"]
    assert all(pending.claim(event) for event in used)
    assert shown == ["one", "two"]
    assert pending.next_event() is None
    assert events.get_nowait()["text"] == ":new"


def test_a_message_after_a_waiting_command_does_not_overtake_it(shown) -> None:
    pending, events = PendingMessages(), queue.Queue()
    command = {"kind": "command", "text": ":sessions new"}
    with _turn(pending):
        pending.send(events, command, waiting=False)
        pending.send(events, _message("hello"), waiting=True)
        assert pending.shown() == [("hello", False)]
        assert _step() == []
    assert events.get_nowait() is command
    assert events.get_nowait()["text"] == "hello"

    # Once the command has run, messages join again.
    pending = PendingMessages()
    pending.send(events, command, waiting=False)
    assert pending.claim(command)
    with _turn(pending):
        pending.send(events, _message("hi"), waiting=True)
        assert _step() == ["hi"]


def test_a_message_with_a_file_waits_for_its_own_turn(shown) -> None:
    pending, events = PendingMessages(), queue.Queue()
    with _turn(pending):
        pending.send(events, _message("see", files=["/tmp/a.pdf"]), waiting=True)
        assert pending.shown() == [("see a.pdf", False)]
        assert _step() == []
    assert events.get_nowait()["files"] == ["/tmp/a.pdf"]


def test_the_newest_message_can_be_taken_back(shown) -> None:
    pending, events = PendingMessages(), queue.Queue()
    with _turn(pending):
        pending.send(events, _message("joins"), waiting=True)
        pending.send(events, _message("waits", files=["/tmp/a.txt"]), waiting=True)
        assert pending.take_back()["text"] == "waits"
        assert pending.take_back()["text"] == "joins"
        assert pending.take_back() is None
        assert _step() == []
    # The queue still holds the event, and the worker skips it.
    assert pending.claim(events.get_nowait()) is False
    assert pending.next_event() is None
    assert shown == []


def test_messages_can_be_kept_for_the_next_turn(shown) -> None:
    pending, events = PendingMessages(), queue.Queue()
    with _turn(pending):
        pending.send(events, _message("later"), waiting=True)
        pending.wait_for_next_turn()
        assert pending.shown() == [("later", False)]
        assert _step() == []
    event = pending.next_event()
    assert event["text"] == "later" and pending.next_event() is None
    assert pending.claim(event) and pending.shown() == []


def test_a_message_outside_a_response_is_sent_as_before(shown) -> None:
    pending, events = PendingMessages(), queue.Queue()
    event = _message("hello")
    pending.send(events, event, waiting=False)
    assert pending.shown() == []
    assert events.get_nowait() is event and "echo" not in event
    assert pending.claim(event)
    assert shown == []
