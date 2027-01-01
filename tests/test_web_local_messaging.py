from __future__ import annotations

import queue
import threading
import time
from types import SimpleNamespace

import psutil
import pytest

from uagent.runtime.identity_context import IdentityResolutionError
from uagent.runtime.local_messaging import (
    LocalMessageRuntime,
    LocalMessageStore,
    external_message_text,
)
from uagent.web_impl.local_messaging import (
    _REQUEST_DELIVERY_ATTEMPTS,
    WebLocalMessagingAdapter,
    start_web_local_messaging,
    stop_web_local_messaging,
)


class _Connection:
    room_id = "private-room"
    project_id = "project-a"
    identity = SimpleNamespace(principal_id="alice", authenticated=True)

    def validate_authentication_configuration(self) -> None:
        return None

    def validate_room_access(self, *, touch_activity: bool = True) -> None:
        del touch_activity
        return None


def test_web_messaging_requires_private_room_and_honors_opt_out(monkeypatch, tmp_path):
    public_room = SimpleNamespace(
        room_id="public-room", private_session=False, project_id="project-a"
    )
    with pytest.raises(RuntimeError, match="private Web room"):
        start_web_local_messaging(public_room, _Connection())

    private_room = SimpleNamespace(
        room_id="private-room", private_session=True, project_id="project-a"
    )
    monkeypatch.setenv("UAGENT_LOCAL_MESSAGING", "off")
    with pytest.raises(RuntimeError, match="must be enabled"):
        start_web_local_messaging(private_room, _Connection())
    assert not hasattr(private_room, "_local_messaging_runtime")


def test_web_endpoint_is_scoped_to_authenticated_private_room(monkeypatch, tmp_path):
    monkeypatch.setenv("UAGENT_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("UAGENT_LOCAL_MESSAGING", raising=False)
    room = SimpleNamespace(
        room_id="private-room",
        private_session=True,
        project_id="project-a",
    )
    adapter, peers = start_web_local_messaging(room, _Connection())
    assert peers == []
    try:
        runtime = adapter.runtime
        assert runtime is not None
        endpoint = runtime.store.active_endpoint(runtime.endpoint_id)
        assert endpoint is not None
        assert endpoint["entrypoint"] == "web"
        assert endpoint["principal_id"] == "alice"
        assert endpoint["room_id"] == "private-room"
        assert endpoint["project_id"] == "project-a"

        process = psutil.Process()
        runtime.store.register_endpoint(
            "same-scope",
            entrypoint="web",
            pid=process.pid,
            create_time=process.create_time(),
            principal_id="alice",
            room_id="private-room",
            project_id="project-a",
        )
        runtime.store.register_endpoint(
            "other-principal",
            entrypoint="web",
            pid=process.pid,
            create_time=process.create_time(),
            principal_id="bob",
            room_id="private-room",
            project_id="project-a",
        )
        runtime.store.register_endpoint(
            "other-project",
            entrypoint="web",
            pid=process.pid,
            create_time=process.create_time(),
            principal_id="alice",
            room_id="private-room",
            project_id="project-b",
        )
        listed = runtime.list_peers()
        assert [peer["endpoint_id"] for peer in listed] == ["same-scope"]
    finally:
        stop_web_local_messaging(room)
        # These test-only peers share the test process and are explicitly removed.
        store = LocalMessageStore(tmp_path / "local_messaging" / "messages.sqlite3")
        for endpoint_id in ("same-scope", "other-principal", "other-project"):
            store.unregister_endpoint(endpoint_id)
        store.close()


class _FakeRoom:
    """Room double whose add_message keeps every message, like WebRoom."""

    def __init__(self, base_dir: str) -> None:
        self.room_id = "private-room"
        self.private_session = True
        self.project_id = "project-a"
        self.base_dir = base_dir
        self.session_id = "session-a"
        self.worker_lock = threading.Lock()
        self.messages: list[dict] = []

    def add_message(self, msg) -> None:
        self.messages.append(dict(msg))


class _FakeConnection:
    room_id = "private-room"
    project_id = "project-a"

    def __init__(self) -> None:
        self.identity = SimpleNamespace(
            principal_id="alice", authenticated=True, authn_kind="local"
        )
        self.turn_context = SimpleNamespace(
            principal_id="alice", authenticated=True, authn_kind="local"
        )
        self.make_turn_calls: list[dict] = []
        self.make_turn_error: Exception | None = None

    def validate_authentication_configuration(self) -> None:
        return None

    def validate_room_access(self, *, touch_activity: bool = True) -> None:
        del touch_activity
        return None

    def make_turn(self, *, project_path: str, session_id: str):
        self.make_turn_calls.append(
            {"project_path": project_path, "session_id": session_id}
        )
        if self.make_turn_error is not None:
            raise self.make_turn_error
        return self.turn_context


def _recording_worker(calls: list, *, drops: int = 0):
    """Stub run_agent_worker.

    The first ``drops`` calls mimic the worker's busy refusal (only the
    [WARN] notice reaches the room); later calls record the started turn's
    user message in the room, like the real worker does.
    """

    def _worker(room, user_input, *args, **kwargs):
        calls.append((room, user_input, args, kwargs))
        if len(calls) <= drops:
            room.add_message(
                {
                    "role": "assistant",
                    "content": (
                        "[WARN] Another task is already running in this room. "
                        "Please retry after it completes."
                    ),
                }
            )
            return
        room.add_message({"role": "user", "content": user_input})

    return _worker


_REQUEST_EVENT = {
    "kind": "local_request_received",
    "message": {
        "sender_endpoint_id": "cli:sender",
        "body": "Please check the build.",
    },
}

_FAILURE_NOTICE = "[LOCAL] The work request from cli:sender could not be delivered."


def _failure_notices(room: _FakeRoom) -> list[dict]:
    return [
        message
        for message in room.messages
        if message.get("role") == "assistant"
        and message.get("content") == _FAILURE_NOTICE
    ]


def test_web_adapter_opts_into_request_delivery(monkeypatch, tmp_path):
    monkeypatch.setenv("UAGENT_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("UAGENT_LOCAL_MESSAGING", raising=False)
    room = SimpleNamespace(
        room_id="private-room",
        private_session=True,
        project_id="project-a",
    )
    connection = _Connection()
    adapter, peers = start_web_local_messaging(room, connection)
    assert peers == []
    try:
        assert adapter.runtime is not None
        assert adapter.runtime.deliver_requests is True
        assert adapter.connection is connection
    finally:
        stop_web_local_messaging(room)


def test_web_request_delivery_runs_worker_turn(monkeypatch, tmp_path):
    room = _FakeRoom(str(tmp_path))
    connection = _FakeConnection()
    adapter = WebLocalMessagingAdapter(
        room, "alice", "project-a", connection=connection
    )
    calls: list = []
    monkeypatch.setattr(
        "uagent.web_impl.agent_worker.run_agent_worker",
        _recording_worker(calls),
    )

    adapter._handle_event(_REQUEST_EVENT)

    expected_text = external_message_text(
        "cli:sender", "Please check the build.", reply_hint=True
    )
    assert "---BEGIN_UAGENT_EXTERNAL_CONTENT---" in expected_text
    assert len(calls) == 1
    called_room, user_input, _args, kwargs = calls[0]
    assert called_room is room
    assert user_input == expected_text
    assert kwargs["project_path"] == room.base_dir
    assert kwargs["turn_context"] is connection.turn_context
    assert kwargs["identity_context"] is connection.identity
    assert connection.make_turn_calls == [
        {"project_path": room.base_dir, "session_id": "session-a"}
    ]
    assert {"role": "user", "content": expected_text} in room.messages
    assert _failure_notices(room) == []


def _reply_adapter(monkeypatch, room, answer: str | None):
    """An adapter whose worker answers a turn; returns the replies it sends."""
    adapter = WebLocalMessagingAdapter(
        room, "alice", "project-a", connection=_FakeConnection()
    )
    sent: list = []
    adapter.runtime = SimpleNamespace(
        reply_to_request=lambda message, *, text, outcome: sent.append((outcome, text))
    )

    def _worker(room, user_input, *_args, **_kwargs):
        room.add_message({"role": "user", "content": user_input})
        if answer is not None:
            room.add_message({"role": "assistant", "content": answer})

    monkeypatch.setattr("uagent.web_impl.agent_worker.run_agent_worker", _worker)
    return adapter, sent


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ("It passes.", ("completed", "It passes.")),
        ("[FATAL] Web worker error.\nTraceback /secret/path", ("failed", "")),
        ("[INTERRUPT] Stopped by user.", ("interrupted", "")),
        (None, ("failed", "")),
    ],
)
def test_web_request_turn_is_answered(monkeypatch, tmp_path, answer, expected):
    room = _FakeRoom(str(tmp_path))
    room.add_message({"role": "assistant", "content": "earlier private answer"})
    adapter, sent = _reply_adapter(monkeypatch, room, answer)
    adapter._handle_event(_REQUEST_EVENT)
    assert sent == [expected]


@pytest.mark.parametrize(
    ("added", "expected"),
    [
        # Another turn started before the answer was read.
        (
            [
                {"role": "assistant", "content": "It passes."},
                {
                    "role": "user",
                    "content": "private question",
                    "_uagent_turn_start": True,
                },
                {"role": "assistant", "content": "private answer"},
            ],
            ("completed", "It passes."),
        ),
        (
            [
                {
                    "role": "user",
                    "content": "private question",
                    "_uagent_turn_start": True,
                },
                {"role": "assistant", "content": "private answer"},
            ],
            ("failed", ""),
        ),
        # The round loop's own user message does not end the turn.
        (
            [
                {"role": "assistant", "content": "Let me draw."},
                {"role": "tool", "content": "raw"},
                {"role": "user", "content": "Check the picture."},
                {"role": "assistant", "content": "It is ready."},
            ],
            ("completed", "It is ready."),
        ),
        # The turn stopped after a tool call without a final answer.
        (
            [
                {"role": "assistant", "content": "Let me look."},
                {"role": "tool", "content": "raw"},
            ],
            ("failed", ""),
        ),
    ],
)
def test_web_turn_result_is_limited_to_the_request(added, expected):
    messages = [
        {"role": "assistant", "content": "earlier"},
        {"role": "user", "content": "request"},
        *added,
    ]
    assert WebLocalMessagingAdapter._turn_result("request", messages) == expected


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        # A UserPromptSubmit hook's reason looks like an answer in the room.
        ("blocked", ("rejected", "")),
        # The round loop returns normally after a stop or an LLM error.
        ("interrupted", ("interrupted", "")),
        ("error", ("failed", "")),
    ],
)
def test_web_turn_that_ended_early_is_not_an_answer(
    monkeypatch, tmp_path, reason, expected
):
    room = _FakeRoom(str(tmp_path))
    adapter, sent = _reply_adapter(monkeypatch, room, "text")
    from uagent.web_impl import agent_worker

    worker = agent_worker.run_agent_worker

    def _ends_early(room, *args, **kwargs):
        worker(room, *args, **kwargs)
        room.last_turn_reason = reason

    monkeypatch.setattr(agent_worker, "run_agent_worker", _ends_early)
    adapter._handle_event(_REQUEST_EVENT)
    assert sent == [expected]
    # The next turn does not inherit the reason.
    monkeypatch.setattr(agent_worker, "run_agent_worker", worker)
    adapter._handle_event(_REQUEST_EVENT)
    assert sent[1] == ("completed", "text")


def test_web_request_turn_outcome_is_captured_before_the_next_turn(
    monkeypatch, tmp_path
):
    room = _FakeRoom(str(tmp_path))
    connection = _FakeConnection()
    adapter = WebLocalMessagingAdapter(
        room, "alice", "project-a", connection=connection
    )

    def _worker(room, user_input, *args, **kwargs):
        room.add_message({"role": "user", "content": user_input})
        room.add_message({"role": "assistant", "content": "The answer."})
        room.last_turn_reason = ""
        # The real worker captures the outcome into turn_outcome in its
        # finally, before releasing the room's worker lock.
        box = kwargs.get("turn_outcome")
        if box is not None:
            box.append(
                (
                    str(getattr(room, "last_turn_reason", "") or ""),
                    list(room.messages),
                )
            )
        # A next turn starts as soon as the lock is free and overwrites
        # the shared room state before the caller can read it.
        room.last_turn_reason = "blocked"
        room.add_message(
            {
                "role": "user",
                "content": "another turn",
                "_uagent_turn_start": True,
            }
        )
        room.add_message({"role": "assistant", "content": "another answer"})

    monkeypatch.setattr("uagent.web_impl.agent_worker.run_agent_worker", _worker)

    shown, reason = adapter._start_request_turn(
        "the request",
        project_path=room.base_dir,
        turn_context=connection.turn_context,
        identity_context=connection.identity,
    )

    assert reason == ""
    assert shown == [
        {"role": "user", "content": "the request"},
        {"role": "assistant", "content": "The answer."},
    ]
    assert adapter._turn_result("the request", shown, reason) == (
        "completed",
        "The answer.",
    )


def test_web_repeated_request_gets_the_new_answer():
    start = {"_uagent_turn_start": True}
    messages = [
        {"role": "user", "content": "request", **start},
        {"role": "assistant", "content": "old"},
        {"role": "user", "content": "other", **start},
        {"role": "assistant", "content": "private"},
        {"role": "user", "content": "request", **start},
        {"role": "assistant", "content": "new"},
    ]
    result = WebLocalMessagingAdapter._turn_result("request", messages)
    assert result == ("completed", "new")


def test_web_request_that_cannot_start_is_answered(monkeypatch, tmp_path):
    room = _FakeRoom(str(tmp_path))
    adapter, sent = _reply_adapter(monkeypatch, room, "unused")
    adapter.connection.make_turn_error = PermissionError("expired")
    adapter._handle_event(_REQUEST_EVENT)
    assert sent == [("rejected", "")]
    assert len(_failure_notices(room)) == 1


@pytest.mark.parametrize("can_start", [True, False])
def test_web_reply_runs_a_turn_or_is_shown(monkeypatch, tmp_path, can_start):
    room = _FakeRoom(str(tmp_path))
    adapter, sent = _reply_adapter(monkeypatch, room, "Thanks.")
    if not can_start:
        adapter.connection.make_turn_error = PermissionError("expired")
    adapter._handle_event(
        {
            "kind": "local_reply_received",
            "message": {
                "sender_endpoint_id": "cli:worker",
                "body": "It passes.",
                "outcome": "completed",
            },
        }
    )
    assert "It passes." in room.messages[0]["content"]
    assert [item["role"] for item in room.messages] == (
        ["user", "assistant"] if can_start else ["assistant"]
    )
    # The answer to a reply is never sent back.
    assert sent == []


def test_web_request_delivery_waits_for_busy_room(monkeypatch, tmp_path):
    room = _FakeRoom(str(tmp_path))
    connection = _FakeConnection()
    adapter = WebLocalMessagingAdapter(
        room, "alice", "project-a", connection=connection
    )
    calls: list = []
    worker_called = threading.Event()

    def _worker(room, user_input, *args, **kwargs):
        calls.append((room, user_input, args, kwargs))
        room.add_message({"role": "user", "content": user_input})
        worker_called.set()

    monkeypatch.setattr("uagent.web_impl.agent_worker.run_agent_worker", _worker)
    room.worker_lock.acquire()
    thread = threading.Thread(target=adapter._handle_event, args=(_REQUEST_EVENT,))
    thread.start()
    try:
        assert not worker_called.wait(timeout=0.3)
        assert calls == []
    finally:
        room.worker_lock.release()
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert len(calls) == 1
    assert _failure_notices(room) == []


def test_web_request_delivery_retries_after_busy_refusal(monkeypatch, tmp_path):
    room = _FakeRoom(str(tmp_path))
    connection = _FakeConnection()
    adapter = WebLocalMessagingAdapter(
        room, "alice", "project-a", connection=connection
    )
    calls: list = []
    monkeypatch.setattr(
        "uagent.web_impl.agent_worker.run_agent_worker",
        _recording_worker(calls, drops=1),
    )

    adapter._handle_event(_REQUEST_EVENT)

    assert len(calls) == 2
    expected_text = external_message_text(
        "cli:sender", "Please check the build.", reply_hint=True
    )
    assert {"role": "user", "content": expected_text} in room.messages
    assert _failure_notices(room) == []


def test_web_request_delivery_failure_notice_after_bounded_retries(
    monkeypatch, tmp_path
):
    room = _FakeRoom(str(tmp_path))
    connection = _FakeConnection()
    adapter = WebLocalMessagingAdapter(
        room, "alice", "project-a", connection=connection
    )
    calls: list = []
    monkeypatch.setattr(
        "uagent.web_impl.agent_worker.run_agent_worker",
        _recording_worker(calls, drops=_REQUEST_DELIVERY_ATTEMPTS + 1),
    )

    adapter._handle_event(_REQUEST_EVENT)

    assert len(calls) == _REQUEST_DELIVERY_ATTEMPTS
    assert len(_failure_notices(room)) == 1


def test_web_request_delivery_revalidation_failure_posts_notice(monkeypatch, tmp_path):
    room = _FakeRoom(str(tmp_path))
    connection = _FakeConnection()
    connection.make_turn_error = IdentityResolutionError(
        "OIDC session is invalid or expired"
    )
    adapter = WebLocalMessagingAdapter(
        room, "alice", "project-a", connection=connection
    )
    calls: list = []
    monkeypatch.setattr(
        "uagent.web_impl.agent_worker.run_agent_worker",
        _recording_worker(calls),
    )

    adapter._handle_event(_REQUEST_EVENT)

    assert calls == []
    assert len(connection.make_turn_calls) == 1
    assert len(_failure_notices(room)) == 1


def test_web_request_delivery_without_connection_posts_notice(monkeypatch, tmp_path):
    room = _FakeRoom(str(tmp_path))
    adapter = WebLocalMessagingAdapter(room, "alice", "project-a")
    calls: list = []
    monkeypatch.setattr(
        "uagent.web_impl.agent_worker.run_agent_worker",
        _recording_worker(calls),
    )

    adapter._handle_event(_REQUEST_EVENT)

    assert calls == []
    assert len(_failure_notices(room)) == 1


def test_web_request_delivery_aborts_when_stopped_during_busy_wait(
    monkeypatch, tmp_path
):
    room = _FakeRoom(str(tmp_path))
    connection = _FakeConnection()
    adapter = WebLocalMessagingAdapter(
        room, "alice", "project-a", connection=connection
    )
    calls: list = []
    monkeypatch.setattr(
        "uagent.web_impl.agent_worker.run_agent_worker",
        _recording_worker(calls),
    )
    room.worker_lock.acquire()
    thread = threading.Thread(target=adapter._handle_event, args=(_REQUEST_EVENT,))
    thread.start()
    try:
        time.sleep(0.3)
        adapter.stop()
        thread.join(timeout=5)
        assert not thread.is_alive()
    finally:
        room.worker_lock.release()
    assert calls == []
    assert _failure_notices(room) == []


def test_web_peer_status_is_displayed_without_starting_agent_turn(
    monkeypatch, tmp_path
):
    identity = SimpleNamespace(principal_id="alice", authenticated=True)
    connection = _Connection()
    connection.identity = identity
    room = SimpleNamespace(
        room_id="private-room",
        private_session=True,
        project_id="project-a",
        base_dir=str(tmp_path),
        session_id="session-a",
        worker_lock=threading.Lock(),
        _lifecycle_lock=threading.Lock(),
        active_connections=[object()],
        _connection_contexts={1: connection},
    )
    connection.make_turn = lambda **_kwargs: SimpleNamespace(project_id="project-a")
    connection.revalidate_identity = lambda: identity
    connection.validate_room_access = lambda **_kwargs: None
    connection.validate_authentication_configuration = lambda: None
    store = LocalMessageStore(tmp_path / "messages.sqlite3")
    runtime = LocalMessageRuntime(
        queue.Queue(),
        entrypoint="web",
        endpoint_id="web:target",
        principal_id="alice",
        room_id="private-room",
        project_id="project-a",
        store=store,
        receive_messages=False,
        announce_peers=False,
    )
    runtime.start()
    adapter = WebLocalMessagingAdapter(room, "alice", "project-a")
    adapter.runtime = runtime
    sender_process = psutil.Process()
    store.register_endpoint(
        "web:sender",
        entrypoint="web",
        pid=sender_process.pid,
        create_time=sender_process.create_time(),
        principal_id="alice",
        room_id="private-room",
        project_id="project-a",
    )
    calls = []
    monkeypatch.setattr(
        "uagent.web_impl.agent_worker.run_agent_worker",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )
    shown = []
    room.add_message = shown.append

    try:
        adapter._handle_event(
            {
                "kind": "local_status_received",
                "message": {
                    "sender_endpoint_id": "web:sender",
                    "body": "Checking status sharing",
                },
            }
        )
        assert calls == []
        assert len(shown) == 1
        assert shown[0]["role"] == "assistant"
        assert shown[0]["content"].startswith(
            "Message from local UAG endpoint web:sender."
        )
        assert "Checking status sharing" in shown[0]["content"]
        assert "---BEGIN_UAGENT_EXTERNAL_CONTENT---" in shown[0]["content"]
        adapter._handle_event(
            {
                "kind": "local_message_received",
                "message": {
                    "sender_endpoint_id": "web:sender",
                    "body": "Do not inject this request.",
                },
            }
        )
        assert calls == []
    finally:
        runtime.stop()
        store.unregister_endpoint("web:sender")


async def _async_noop(*_args, **_kwargs):
    return None


def test_websocket_connect_starts_local_messaging_for_precreated_private_room(
    monkeypatch,
):
    """Local messaging must start even when the room already exists.

    create_my_private_room() creates the room via get_room() before the
    first WebSocket connect, so get_or_create_room reports
    room_created=False on connect. Gating the local-messaging start on
    room_created would leave API-created private rooms without it.
    """
    import asyncio
    import json

    from fastapi import WebSocketDisconnect

    from uagent.runtime import local_messaging as runtime_local_messaging
    from uagent.runtime.identity_context import IdentityContext
    from uagent.web_impl import local_messaging as web_local_messaging
    from uagent.web_impl import routes_ws
    from uagent.web_impl.rooms import WebRoom

    room = WebRoom("api-created-room")
    room.connect = _async_noop
    room.disconnect = lambda _socket: None
    monkeypatch.setattr(
        routes_ws.web_manager,
        "get_or_create_room",
        lambda _room_id: (room, False),
    )
    monkeypatch.setattr(routes_ws, "validate_websocket_origin", lambda _ws: None)
    monkeypatch.setattr(
        routes_ws, "trusted_ingress_carrier_for_request", lambda _ws: object()
    )
    monkeypatch.setattr(
        routes_ws, "_bootstrap_room_on_connect", lambda _room, **_kwargs: None
    )
    monkeypatch.setattr(routes_ws.core, "session_store", None, raising=False)
    monkeypatch.setattr(
        runtime_local_messaging, "local_messaging_enabled", lambda: True
    )
    started = []
    monkeypatch.setattr(
        web_local_messaging,
        "start_web_local_messaging",
        lambda started_room, _connection: started.append(started_room),
    )

    identity = IdentityContext("alice", True, "oidc")

    class Connection:
        session_id = "session-a"
        private_session = True
        project_id = "project-a"

        def __init__(self):
            self.identity = identity

        def validate_authentication_configuration(self):
            return None

        def validate_room_access(self, *, touch_activity=True):
            return None

        def make_turn(self, **_kwargs):
            return None

    monkeypatch.setattr(
        routes_ws, "resolve_web_connection", lambda _ws, _room_id: Connection()
    )

    class Socket:
        query_params = {"room": "api-created-room", "lang": "en"}

        def __init__(self):
            self.sent = False

        async def receive_text(self):
            if self.sent:
                raise WebSocketDisconnect(code=1000)
            self.sent = True
            return json.dumps({"type": "ping"})

        async def close(self, code=1000):
            return None

    asyncio.run(routes_ws.websocket_endpoint(Socket()))
    assert started == [room]


def test_concurrent_starts_create_only_one_adapter(monkeypatch, tmp_path):
    """Two simultaneous connects for one room must share a single adapter.

    Without per-room serialization both starts pass the existing-adapter
    check before either publishes, so each builds its own adapter and
    runtime; the one that loses the assignment race leaks its endpoint
    and delivery thread. Slowing adapter startup makes the overlap
    deterministic.
    """
    monkeypatch.setenv("UAGENT_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("UAGENT_LOCAL_MESSAGING", raising=False)
    room = SimpleNamespace(
        room_id="private-room",
        private_session=True,
        project_id="project-a",
    )
    original_start = WebLocalMessagingAdapter.start
    start_calls = []

    def slow_start(self):
        start_calls.append(self)
        time.sleep(0.2)
        return original_start(self)

    monkeypatch.setattr(WebLocalMessagingAdapter, "start", slow_start)
    results = []
    errors = []

    def run_start():
        try:
            results.append(start_web_local_messaging(room, _Connection()))
        except Exception as exc:  # pragma: no cover - failure path
            errors.append(exc)

    threads = [threading.Thread(target=run_start) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    try:
        assert not errors
        assert len(start_calls) == 1
        assert len(results) == 2
        assert results[0][0] is results[1][0]
    finally:
        stop_web_local_messaging(room)
