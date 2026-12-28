"""A work request between local peers always gets one linked answer."""

from __future__ import annotations

import json
import os
import queue
import sqlite3
import time
from types import SimpleNamespace

import psutil
import pytest

from uagent.runtime import local_messaging as lm
from uagent.runtime.local_messaging import (
    MAX_REPLY_CHARS,
    MESSAGE_KIND_REPLY,
    LocalMessageRuntime,
    LocalMessageStore,
    RequestTurn,
    reply_notice,
    reply_turn_text,
    request_turn_text,
)
from uagent.tools import local_messaging_tool


def _register(store: LocalMessageStore, *endpoint_ids: str) -> None:
    process = psutil.Process(os.getpid())
    for endpoint_id in endpoint_ids:
        store.register_endpoint(
            endpoint_id, pid=process.pid, create_time=process.create_time()
        )


def _accepted_request(store: LocalMessageStore, **kwargs) -> dict:
    kwargs.setdefault("reply_expected", True)
    store.send_message("sender", "worker", "Check the build.", **kwargs)
    (message,) = store.claim_messages("worker")
    assert store.decide_message("worker", message["message_id"], accepted=True)
    return message


@pytest.fixture()
def store(tmp_path) -> LocalMessageStore:
    store = LocalMessageStore(tmp_path / "messages.sqlite3")
    _register(store, "sender", "worker")
    return store


def test_answer_is_linked_to_its_request_and_sent_once(store) -> None:
    request = _accepted_request(store)

    def answer(text: str) -> bool:
        return store.reply_to_request(
            "worker", request["message_id"], text=text, outcome="completed"
        )

    assert answer("The build passes.") is True
    assert answer("again") is False

    (reply,) = store.claim_messages("sender")
    assert reply["message_kind"] == MESSAGE_KIND_REPLY
    assert reply["body"] == "The build passes."
    assert reply["in_reply_to"] == request["message_id"]
    assert reply["outcome"] == "completed"
    assert reply["request_body"] == "Check the build."
    # A reply is not a request: nothing can answer it automatically.
    assert not reply["reply_expected"]


def test_only_the_recipient_can_answer(store) -> None:
    request = _accepted_request(store)
    assert not store.reply_to_request(
        "sender", request["message_id"], text="forged", outcome="completed"
    )
    assert store.claim_messages("sender") == []


def test_long_answer_is_truncated(store) -> None:
    request = _accepted_request(store)
    store.reply_to_request(
        "worker", request["message_id"], text="x" * 30_000, outcome="completed"
    )
    (reply,) = store.claim_messages("sender")
    assert len(reply["body"]) == MAX_REPLY_CHARS
    assert reply["body"].endswith("[truncated]")


@pytest.mark.parametrize("accepted", [False, True])
def test_sender_is_told_when_the_peer_exits(store, accepted) -> None:
    if accepted:
        _accepted_request(store)
    else:
        store.send_message("sender", "worker", "Check it.", reply_expected=True)
    store.unregister_endpoint("worker")
    (reply,) = store.claim_messages("sender")
    assert reply["outcome"] == "peer_gone"


def test_sender_is_told_when_the_peer_crashes(store, monkeypatch) -> None:
    _accepted_request(store)
    alive = lm._process_is_alive
    with store._connect() as connection:
        connection.execute("UPDATE endpoints SET pid=1 WHERE endpoint_id='worker'")
    monkeypatch.setattr(
        lm, "_process_is_alive", lambda pid, *rest: pid != 1 and alive(pid, *rest)
    )
    assert store.list_peers(exclude_endpoint_id="sender") == []
    (reply,) = store.claim_messages("sender")
    assert reply["outcome"] == "peer_gone"


def test_missed_heartbeats_do_not_fail_running_work(store) -> None:
    """A machine waking from sleep: the process lives and still answers."""
    request = _accepted_request(store)
    with store._connect() as connection:
        connection.execute(
            "UPDATE endpoints SET heartbeat_at=0 WHERE endpoint_id='worker'"
        )
    store.cleanup()
    assert store.claim_messages("sender") == []
    assert store.reply_to_request(
        "worker", request["message_id"], text="Done.", outcome="completed"
    )
    assert store.claim_messages("sender")[0]["body"] == "Done."


def test_sender_is_told_when_a_request_expires_unread(store) -> None:
    store.send_message("sender", "worker", "Check it.", ttl=1, reply_expected=True)
    store.claim_messages("worker", now=time.time() + 5)
    (reply,) = store.claim_messages("sender")
    assert reply["outcome"] == "expired"


def test_request_from_an_older_version_gets_no_automatic_reply(store) -> None:
    request = _accepted_request(store, reply_expected=False)
    turn = RequestTurn(LocalMessageRuntime(None, store=store), request, [])
    assert turn.finish([{"role": "assistant", "content": "Done."}]) is False
    store.unregister_endpoint("worker")
    assert store.claim_messages("sender") == []
    # The model is asked to answer by hand, as before.
    assert "mode='request'" in request_turn_text(request)


def test_existing_database_gains_the_reply_columns(tmp_path) -> None:
    path = tmp_path / "messages.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE messages (message_id TEXT PRIMARY KEY, "
            "sender_endpoint_id TEXT NOT NULL, recipient_endpoint_id TEXT NOT NULL, "
            "body TEXT NOT NULL, created_at REAL NOT NULL, expires_at REAL NOT NULL, "
            "status TEXT NOT NULL, claim_owner TEXT, claim_until REAL, decided_at REAL)"
        )
    path.parent.chmod(0o700)
    store = LocalMessageStore(path)
    _register(store, "sender", "worker")
    request = _accepted_request(store)
    assert store.reply_to_request(
        "worker", request["message_id"], text="Done.", outcome="completed"
    )


class _Runtime:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    def reply_to_request(self, _message, *, text, outcome) -> bool:
        self.sent.append((outcome, text))
        return True


_OLD = [
    {"role": "user", "content": "private question"},
    {"role": "assistant", "content": "private answer"},
]


@pytest.mark.parametrize(
    ("added", "outcome", "expected"),
    [
        (
            [
                {"role": "user", "content": "request"},
                {"role": "assistant", "content": "", "tool_calls": [{"id": "1"}]},
                {"role": "tool", "content": "raw"},
                {"role": "assistant", "content": "The answer."},
            ],
            None,
            ("completed", "The answer."),
        ),
        # The round reported its own error and left no answer.
        ([{"role": "user", "content": "request"}], None, ("failed", "")),
        # Blocked before its user message was added: nothing earlier leaks.
        ([], None, ("failed", "")),
        ([], "rejected", ("rejected", "")),
        (
            [
                {"role": "user", "content": "request"},
                {"role": "assistant", "content": "half"},
            ],
            "interrupted",
            ("interrupted", ""),
        ),
    ],
)
def test_turn_sends_only_what_it_added(added, outcome, expected) -> None:
    runtime = _Runtime()
    messages = list(_OLD)
    turn = RequestTurn(runtime, {}, messages)
    messages.extend(added)
    if outcome:
        turn.outcome = outcome
    turn.finish(messages)
    assert runtime.sent == [expected]


@pytest.mark.parametrize(
    ("reason", "outcome"), [("interrupted", "interrupted"), ("error", "failed")]
)
def test_round_loop_stop_or_error_is_reported(reason, outcome) -> None:
    """The round loop returns normally after F12 or an LLM error."""
    runtime = _Runtime()
    turn = RequestTurn(runtime, {}, [])
    turn.finish([{"role": "assistant", "content": "half"}], round_reason=reason)
    assert runtime.sent == [(outcome, "")]


def test_turn_finds_the_answer_after_history_was_compacted() -> None:
    runtime = _Runtime()
    messages = [dict(item) for item in _OLD * 5]
    turn = RequestTurn(runtime, {}, messages)
    messages[:] = [
        {"role": "system", "content": "summary"},
        {"role": "user", "content": "request"},
        {"role": "assistant", "content": "The answer."},
    ]
    turn.finish(messages)
    assert runtime.sent == [("completed", "The answer.")]


def test_two_running_peers_exchange_one_request_and_one_answer(tmp_path) -> None:
    store = LocalMessageStore(tmp_path / "messages.sqlite3")
    queues = {name: queue.Queue() for name in ("a", "b")}
    peers = {
        name: LocalMessageRuntime(
            events,
            endpoint_id=name,
            store=store,
            poll_interval=0.1,
            deliver_requests=True,
            announce_peers=False,
        )
        for name, events in queues.items()
    }
    for peer in peers.values():
        peer.start()
    try:
        store.send_message("a", "b", "Check the build.", reply_expected=True)
        request = queues["b"].get(timeout=5)
        assert request["kind"] == "local_request_received"
        text = request_turn_text(request["message"])
        assert "automatically" in text and "mode='request'" not in text

        messages: list[dict] = []
        turn = RequestTurn(peers["b"], request["message"], messages)
        messages += [
            {"role": "user", "content": text},
            {"role": "assistant", "content": "It passes."},
        ]
        assert turn.finish(messages) is True

        reply = queues["a"].get(timeout=5)
        assert reply["kind"] == "local_reply_received"
        turn_text = reply_turn_text(reply["message"])
        assert "It passes." in turn_text
        assert "'Check the build.'" in turn_text
        assert request["message"]["message_id"] in turn_text
        # No reply hint: an answer must not start another round trip.
        assert "To reply to the sender" not in turn_text
        time.sleep(0.4)
        assert queues["a"].empty() and queues["b"].empty()
    finally:
        for peer in peers.values():
            peer.stop()


def test_notice_strips_control_characters_and_names_the_outcome() -> None:
    message = {
        "sender_endpoint_id": "cli:b",
        "body": "ok\x1b[31m",
        "outcome": "completed",
    }
    assert "\x1b" not in reply_notice(message)
    assert "peer_gone" in reply_notice({**message, "outcome": "peer_gone"})


def _use_endpoint(monkeypatch, store, entrypoint: str) -> None:
    monkeypatch.setattr(
        local_messaging_tool,
        "_store_for_active_endpoint",
        lambda: (SimpleNamespace(entrypoint=entrypoint), store, "sender"),
    )


def test_tool_requests_expect_a_reply(store, monkeypatch) -> None:
    _use_endpoint(monkeypatch, store, "cli")
    local_messaging_tool.run_tool(
        {"action": "send", "mode": "request", "recipient": "worker", "message": "Hi"}
    )
    assert store.claim_messages("worker")[0]["reply_expected"] == 1


def test_a2a_inbox_returns_replies(store, monkeypatch) -> None:
    from uagent.runtime import identity_context

    _use_endpoint(monkeypatch, store, "a2a")
    monkeypatch.setattr(
        identity_context,
        "get_current_turn_context",
        lambda: SimpleNamespace(entry_point="a2a"),
    )
    request = _accepted_request(store)
    store.reply_to_request(
        "worker", request["message_id"], text="Done.", outcome="completed"
    )
    result = json.loads(local_messaging_tool.run_tool({"action": "inbox"}))
    (item,) = result["d"]["messages"]
    assert item["in_reply_to"] == request["message_id"]
    assert item["outcome"] == "completed"
    assert "Done." in item["status"]
