"""AG-UI prototype endpoint on the A2A server.

The fake turn uses the real seams the translation layer taps: it
posts stream deltas to the bound display relay channel, fires the
llm_flow_helpers tool event sink, and drives the process-global
human_ask state exactly like the human_ask tool does (register a
queue, expose the question, block until the answer arrives).
"""

from __future__ import annotations

import json
import queue

import pytest
from fastapi.testclient import TestClient

from uagent import core as core_mod
from uagent.a2a import server
from uagent.a2a.task_store import InMemoryTaskStore
from uagent.llm_flow_helpers import (
    _notify_tool_event,
    bind_tool_event_sink,
    tool_event_sink,
)
from uagent.runtime import display_channel
from uagent.runtime.identity_context import external_interrupt_owner

# Assembled dynamically: a credential-shaped literal in this file
# would be redacted on write and the masking assertion below would
# silently stop testing anything.
_FAKE_SECRET = "sk-" + "live-" + "0123456789abcdef"


async def _allow_auth():
    return {"subject": "test"}


def _fake_run_once(*, user_text, task_id, history=None):
    channel = display_channel.stream_relay()
    assert channel is not None
    channel.post_stream(
        display_channel.StreamDelta(text="thinking about it", kind="reasoning")
    )
    channel.post_stream(display_channel.StreamDelta(text="Hello ", kind="answer"))
    # Sync with the pump so the tool events below cannot overtake the
    # text events in the run's buffer.
    assert channel.wait_for_stream_drain(timeout=5.0)

    sink = tool_event_sink()
    assert sink is not None
    sink(
        {
            "phase": "start",
            "name": "read_file",
            "call_id": "call-1",
            "args": {"path": "notes.txt", "api_key": _FAKE_SECRET},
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

    # human_ask, driven through the same core state the tool uses.
    # The tool publishes the bound external-interrupt owner (this
    # run) with the ask, so the watcher can verify ownership.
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


def _serve(monkeypatch: pytest.MonkeyPatch, *, gate: bool) -> TestClient:
    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1" if gate else "0")
    monkeypatch.setattr(server, "require_bearer_auth", _allow_auth)
    monkeypatch.setattr(server, "_build_task_store", InMemoryTaskStore)
    monkeypatch.setattr(server, "run_once", _fake_run_once)
    app = server.build_app(credential_store=object(), sandbox_required=False)
    return TestClient(app)


def _read_events(lines, *, until) -> list:
    events = []
    for line in lines:
        if not line.startswith("data: "):
            continue
        event = json.loads(line[len("data: ") :])
        events.append(event)
        if until(event):
            break
    return events


def _is_terminal(event) -> bool:
    return event["type"] in ("RUN_FINISHED", "RUN_ERROR")


def _parse_sse_body(text: str) -> list:
    return [
        json.loads(line[len("data: ") :])
        for line in text.splitlines()
        if line.startswith("data: ")
    ]


_EXPECTED_TYPES = [
    "RUN_STARTED",
    "REASONING_START",
    "REASONING_MESSAGE_START",
    "REASONING_MESSAGE_CONTENT",
    "REASONING_MESSAGE_END",
    "REASONING_END",
    "TEXT_MESSAGE_START",
    "TEXT_MESSAGE_CONTENT",
    "TEXT_MESSAGE_END",
    "TOOL_CALL_START",
    "TOOL_CALL_ARGS",
    "TOOL_CALL_END",
    "TOOL_CALL_RESULT",
    "CUSTOM",
    "TEXT_MESSAGE_START",
    "TEXT_MESSAGE_CONTENT",
    "TEXT_MESSAGE_END",
    "RUN_FINISHED",
]

# The AG-UI 1.0 event schemas are closed: each event type carries
# only its own fields (plus the base timestamp / metadata).  The
# replay sequence number rides in metadata.seq; threadId / runId
# appear only on the run lifecycle events that define them.
_BASE_KEYS = {"type", "timestamp", "metadata"}
_ALLOWED_KEYS = {
    "RUN_STARTED": _BASE_KEYS | {"threadId", "runId", "protocolVersion"},
    "RUN_FINISHED": _BASE_KEYS | {"threadId", "runId", "outcome", "result"},
    "RUN_ERROR": _BASE_KEYS | {"message", "code"},
    "TEXT_MESSAGE_START": _BASE_KEYS | {"messageId", "role"},
    "TEXT_MESSAGE_CONTENT": _BASE_KEYS | {"messageId", "delta"},
    "TEXT_MESSAGE_END": _BASE_KEYS | {"messageId"},
    "REASONING_START": _BASE_KEYS | {"messageId"},
    "REASONING_MESSAGE_START": _BASE_KEYS | {"messageId", "role"},
    "REASONING_MESSAGE_CONTENT": _BASE_KEYS | {"messageId", "delta"},
    "REASONING_MESSAGE_END": _BASE_KEYS | {"messageId"},
    "REASONING_END": _BASE_KEYS | {"messageId"},
    "TOOL_CALL_START": _BASE_KEYS | {"toolCallId", "toolCallName"},
    "TOOL_CALL_ARGS": _BASE_KEYS | {"toolCallId", "delta"},
    "TOOL_CALL_END": _BASE_KEYS | {"toolCallId"},
    "TOOL_CALL_RESULT": _BASE_KEYS | {"messageId", "toolCallId", "content", "role"},
    "CUSTOM": _BASE_KEYS | {"name", "value"},
}


def _assert_schema_shapes(events) -> None:
    for event in events:
        allowed = _ALLOWED_KEYS[event["type"]]
        assert set(event) <= allowed, (event["type"], set(event) - allowed)


def test_agui_gate_off_returns_404(monkeypatch):
    with _serve(monkeypatch, gate=False) as client:
        response = client.post(
            "/agui/run",
            json={"messages": [{"role": "user", "content": "hi"}]},
        )
        assert response.status_code == 404
        assert client.get("/agui/runs/run-1/events").status_code == 404


def test_agui_run_streams_events_and_answer_roundtrip(monkeypatch):
    with _serve(monkeypatch, gate=True) as client:
        with client.stream(
            "POST",
            "/agui/run",
            json={
                "threadId": "thread-1",
                "runId": "run-1",
                "messages": [{"role": "user", "content": "hi"}],
            },
        ) as response:
            assert response.status_code == 200
            lines = response.iter_lines()
            events = _read_events(lines, until=lambda e: e["type"] == "CUSTOM")
            ask = events[-1]
            assert ask["name"] == "human_ask"
            assert ask["value"]["message"] == "Proceed with the plan?"
            assert ask["value"]["choices"] == ["yes", "no"]
            assert ask["value"]["secret"] is False

            # A mismatched ask id is refused while the ask is pending.
            refused = client.post(
                "/agui/runs/run-1/answer",
                json={"askId": "not-the-ask", "answer": "yes"},
            )
            assert refused.status_code == 409

            answered = client.post(
                "/agui/runs/run-1/answer",
                json={"askId": ask["value"]["askId"], "answer": "yes"},
            )
            assert answered.status_code == 200
            events += _read_events(lines, until=_is_terminal)

        assert [e["type"] for e in events] == _EXPECTED_TYPES
        _assert_schema_shapes(events)
        assert [e["metadata"]["seq"] for e in events] == list(range(len(events)))
        assert events[0]["threadId"] == "thread-1"
        assert events[0]["runId"] == "run-1"
        assert events[-1]["threadId"] == "thread-1"
        assert events[-1]["runId"] == "run-1"
        assert all("timestamp" in e for e in events)

        start = next(e for e in events if e["type"] == "TOOL_CALL_START")
        args_event = next(e for e in events if e["type"] == "TOOL_CALL_ARGS")
        result = next(e for e in events if e["type"] == "TOOL_CALL_RESULT")
        assert start["toolCallId"] == result["toolCallId"] == "call-1"
        assert start["toolCallName"] == "read_file"
        call_args = json.loads(args_event["delta"])
        assert call_args["path"] == "notes.txt"
        # The secret-looking argument value was masked before the
        # event existed; it appears nowhere in the whole stream.
        assert call_args["api_key"] != _FAKE_SECRET
        assert _FAKE_SECRET not in json.dumps(events)
        assert result["messageId"]
        assert result["metadata"]["status"] == "success"
        assert result["content"] == "read 3 lines"

        finished = events[-1]
        assert finished["type"] == "RUN_FINISHED"
        assert finished["outcome"] == {"type": "success"}
        assert finished["result"] == "Hello world (yes)"

        # The ask is spent: a second answer no longer matches.
        late = client.post(
            "/agui/runs/run-1/answer",
            json={"askId": ask["value"]["askId"], "answer": "yes"},
        )
        assert late.status_code == 409

        # Reconnect path: replay the whole run, or from a seq.
        replay = client.get("/agui/runs/run-1/events")
        assert replay.status_code == 200
        replayed = _parse_sse_body(replay.text)
        assert [e["type"] for e in replayed] == _EXPECTED_TYPES
        partial = client.get("/agui/runs/run-1/events", params={"seq": 3})
        partial_events = _parse_sse_body(partial.text)
        assert partial_events[0]["metadata"]["seq"] == 3
        assert [e["type"] for e in partial_events] == _EXPECTED_TYPES[3:]
        assert client.get("/agui/runs/no-such-run/events").status_code == 404
        assert (
            client.post(
                "/agui/runs/no-such-run/answer",
                json={"askId": "x", "answer": "y"},
            ).status_code
            == 404
        )


def test_agui_cancel_finishes_run_as_cancelled(monkeypatch):
    with _serve(monkeypatch, gate=True) as client:
        with client.stream(
            "POST",
            "/agui/run",
            json={
                "threadId": "thread-cancel",
                "runId": "run-cancel",
                "messages": [{"role": "user", "content": "hi"}],
            },
        ) as response:
            assert response.status_code == 200
            lines = response.iter_lines()
            events = _read_events(lines, until=lambda e: e["type"] == "CUSTOM")
            cancelled = client.post("/agui/runs/run-cancel/cancel")
            assert cancelled.status_code == 200
            events += _read_events(lines, until=_is_terminal)
        assert events[-1]["type"] == "RUN_FINISHED"
        assert events[-1]["outcome"] == {"type": "cancelled"}
        assert client.post("/agui/runs/no-such-run/cancel").status_code == 404
        # Release the fake turn still blocked on its ask queue so the
        # worker thread can finish.
        pending_queue = core_mod.human_ask_queue
        if pending_queue is not None:
            pending_queue.put("cancel")


def test_tool_event_sink_is_noop_when_unbound():
    assert tool_event_sink() is None
    # Must not raise: every existing frontend runs with no sink bound.
    _notify_tool_event(
        {"phase": "start", "name": "read_file", "call_id": "c1", "args": {}}
    )
    _notify_tool_event(
        {
            "phase": "result",
            "name": "read_file",
            "call_id": "c1",
            "status": "success",
            "summary": "ok",
        }
    )


def test_tool_event_notification_drains_queued_stream_deltas():
    import threading

    from uagent.a2a.agui import AguiRun, pump_display_channel

    channel = display_channel.DisplayChannel()
    run = AguiRun(run_id="r-order", thread_id="t", task_id="task-order")
    stop = threading.Event()
    pump = threading.Thread(
        target=pump_display_channel, args=(channel, run, stop), daemon=True
    )
    pump.start()
    try:
        with (
            display_channel.bind_stream_relay(channel),
            bind_tool_event_sink(run.on_tool_event),
        ):
            channel.post_stream(
                display_channel.StreamDelta(text="Hello ", kind="answer")
            )
            # No manual drain here: the production notification path
            # must serialize the tool events behind the queued text.
            _notify_tool_event(
                {
                    "phase": "start",
                    "name": "read_file",
                    "call_id": "c1",
                    "args": {"path": "notes.txt"},
                }
            )
            _notify_tool_event(
                {
                    "phase": "result",
                    "name": "read_file",
                    "call_id": "c1",
                    "status": "success",
                    "summary": "ok",
                }
            )
    finally:
        stop.set()
        pump.join(timeout=5)
    events = run.buffer.wait_events(0, timeout=0.1)
    assert [e["type"] for e in events] == [
        "TEXT_MESSAGE_START",
        "TEXT_MESSAGE_CONTENT",
        "TEXT_MESSAGE_END",
        "TOOL_CALL_START",
        "TOOL_CALL_ARGS",
        "TOOL_CALL_END",
        "TOOL_CALL_RESULT",
    ]


def test_close_open_message_splits_streamed_answers():
    from uagent.a2a.agui import AguiRun

    run = AguiRun(run_id="r-split", thread_id="t", task_id="task-split")
    run.on_stream_delta("{}", "answer")
    # The structured-output repair turn supersedes the failed
    # answer: the boundary gives its answer a fresh message instead
    # of concatenating the two into one.
    run.close_open_message()
    run.on_stream_delta('{"x": 1}', "answer")
    run.close_open_message()
    events = run.buffer.wait_events(0, timeout=0.1)
    assert [e["type"] for e in events] == [
        "TEXT_MESSAGE_START",
        "TEXT_MESSAGE_CONTENT",
        "TEXT_MESSAGE_END",
        "TEXT_MESSAGE_START",
        "TEXT_MESSAGE_CONTENT",
        "TEXT_MESSAGE_END",
    ]
    starts = [e for e in events if e["type"] == "TEXT_MESSAGE_START"]
    assert starts[0]["messageId"] != starts[1]["messageId"]
    contents = [e["delta"] for e in events if e["type"] == "TEXT_MESSAGE_CONTENT"]
    assert contents == ["{}", '{"x": 1}']


def test_tool_event_sink_swallows_sink_errors():
    def broken_sink(_event):
        raise RuntimeError("boom")

    seen: list = []
    with bind_tool_event_sink(broken_sink):
        _notify_tool_event(
            {"phase": "start", "name": "read_file", "call_id": "c1", "args": {}}
        )
    with bind_tool_event_sink(seen.append):
        _notify_tool_event(
            {"phase": "start", "name": "read_file", "call_id": "c1", "args": {}}
        )
    assert len(seen) == 1
    assert tool_event_sink() is None


def test_agui_duplicate_active_run_id_is_refused(monkeypatch):
    with _serve(monkeypatch, gate=True) as client:
        with client.stream(
            "POST",
            "/agui/run",
            json={
                "threadId": "thread-dup",
                "runId": "run-dup",
                "messages": [{"role": "user", "content": "hi"}],
            },
        ) as response:
            assert response.status_code == 200
            lines = response.iter_lines()
            events = _read_events(lines, until=lambda e: e["type"] == "CUSTOM")
            # The first run is still active (blocked on its ask), so a
            # second run reusing its id must not hijack the registry.
            refused = client.post(
                "/agui/run",
                json={
                    "threadId": "thread-dup",
                    "runId": "run-dup",
                    "messages": [{"role": "user", "content": "hi again"}],
                },
            )
            assert refused.status_code == 409
            answered = client.post(
                "/agui/runs/run-dup/answer",
                json={
                    "askId": events[-1]["value"]["askId"],
                    "answer": "yes",
                },
            )
            assert answered.status_code == 200
            events += _read_events(lines, until=_is_terminal)
        assert events[-1]["type"] == "RUN_FINISHED"


def test_tool_args_are_bounded_and_stay_valid_json():
    from uagent.a2a.agui import AguiRun

    run = AguiRun(run_id="r", thread_id="t", task_id="task")
    run.on_tool_event(
        {
            "phase": "start",
            "name": "create_file",
            "call_id": "c1",
            "args": {"path": "big.txt", "content": "x" * 5000},
        }
    )
    events = run.buffer.wait_events(0, timeout=0.1)
    args_event = next(e for e in events if e["type"] == "TOOL_CALL_ARGS")
    # The delta still parses as one JSON document, and the oversized
    # string value was cut down instead of shipped whole.
    parsed = json.loads(args_event["delta"])
    assert parsed["path"] == "big.txt"
    assert len(parsed["content"]) < 1000
    assert len(args_event["delta"]) < 1500


def _set_ask_state(
    *, active, ask_queue=None, message="", choices=(), secret=False, owner=None
):
    setattr(core_mod, "human_ask_active", active)
    setattr(core_mod, "human_ask_queue", ask_queue)
    setattr(core_mod, "human_ask_message", message)
    setattr(core_mod, "human_ask_choices", list(choices))
    setattr(core_mod, "human_ask_is_password", secret)
    setattr(core_mod, "human_ask_owner", owner)


def _clear_ask_state():
    _set_ask_state(active=False)


def test_watcher_distinguishes_successive_asks_without_inactive_gap():
    from uagent.a2a.agui import AguiRun, HumanAskWatcher

    run = AguiRun(run_id="r-asks", thread_id="t", task_id="task")
    run.on_stream_delta("working", "answer")  # the run is executing
    watcher = HumanAskWatcher(run, poll_interval=0.01)
    first_queue: queue.Queue = queue.Queue()
    second_queue: queue.Queue = queue.Queue()
    try:
        _set_ask_state(active=True, ask_queue=first_queue, message="first?", owner=run)
        watcher._poll_once(core_mod)
        first_ask = run.pending_ask
        assert first_ask is not None and first_ask["message"] == "first?"

        # The first ask is answered elsewhere and a second ask starts
        # without the active flag ever dropping between polls.
        _set_ask_state(
            active=True, ask_queue=second_queue, message="second?", owner=run
        )
        watcher._poll_once(core_mod)
        second_ask = run.pending_ask
        assert second_ask is not None and second_ask["message"] == "second?"
        assert second_ask["askId"] != first_ask["askId"]

        # The stale ask id can no longer be answered, and trying does
        # not leak the answer into either queue.
        assert run.deliver_answer(first_ask["askId"], "stale") is False
        assert first_queue.empty() and second_queue.empty()
        assert run.deliver_answer(second_ask["askId"], "fresh") is True
        assert second_queue.get_nowait() == "fresh"
        assert first_queue.empty()
    finally:
        _clear_ask_state()


def test_watcher_emits_an_owned_question_before_any_run_output():
    from uagent.a2a.agui import AguiRun, HumanAskWatcher

    run = AguiRun(run_id="r-early-ask", thread_id="t", task_id="task")
    watcher = HumanAskWatcher(run, poll_interval=0.01)
    ask_queue: queue.Queue = queue.Queue()
    try:
        # A different run's ask is not mirrored, even though this run
        # has produced no activity of its own either.
        other_queue: queue.Queue = queue.Queue()
        _set_ask_state(
            active=True, ask_queue=other_queue, message="not mine?", owner=object()
        )
        watcher._poll_once(core_mod)
        assert run.pending_ask is None
        events = run.buffer.wait_events(0, timeout=0.1)
        assert not any(e["type"] == "CUSTOM" for e in events)

        # This run's own ask is mirrored at once, before any stream
        # delta or tool event: a parallel-safe tool needing
        # confirmation blocks on the answer before its tool-start
        # event is emitted, and a non-streaming turn emits no deltas
        # before its tools run, so waiting for activity would strand
        # the approval until it timed out.
        assert not run.is_executing
        _set_ask_state(active=True, ask_queue=ask_queue, message="whose?", owner=run)
        watcher._poll_once(core_mod)
        assert run.pending_ask is not None
        assert run.pending_ask["message"] == "whose?"
        assert run.deliver_answer(run.pending_ask["askId"], "yes") is True
        assert ask_queue.get_nowait() == "yes"
        assert other_queue.empty()
    finally:
        _clear_ask_state()


def test_watcher_never_adopts_another_executing_runs_question():
    from uagent.a2a.agui import AguiRun, HumanAskWatcher

    owner_run = AguiRun(run_id="r-owner", thread_id="t", task_id="task-a")
    other_run = AguiRun(run_id="r-other", thread_id="t", task_id="task-b")
    # Both runs are executing at the same time (concurrency > 1), so
    # the is_executing check alone cannot tell their asks apart.
    owner_run.on_stream_delta("working", "answer")
    other_run.on_stream_delta("working too", "answer")
    owner_watcher = HumanAskWatcher(owner_run, poll_interval=0.01)
    other_watcher = HumanAskWatcher(other_run, poll_interval=0.01)
    ask_queue: queue.Queue = queue.Queue()
    try:
        _set_ask_state(
            active=True, ask_queue=ask_queue, message="mine?", owner=owner_run
        )
        other_watcher._poll_once(core_mod)
        # The other run must not present this ask as its own: its
        # client's answer would land in the owner's queue and
        # authorize the owner's confirmation.
        assert other_run.pending_ask is None
        events = other_run.buffer.wait_events(0, timeout=0.1)
        assert not any(e["type"] == "CUSTOM" for e in events)

        owner_watcher._poll_once(core_mod)
        ask = owner_run.pending_ask
        assert ask is not None and ask["message"] == "mine?"
        assert owner_run.deliver_answer(ask["askId"], "yes") is True
        assert ask_queue.get_nowait() == "yes"

        # An ask with no registered owner is nobody's approval: an
        # executing run leaves it alone as well.
        _set_ask_state(active=True, ask_queue=ask_queue, message="unowned?")
        owner_watcher._poll_once(core_mod)
        assert owner_run.pending_ask is None
    finally:
        _clear_ask_state()


def test_registry_evicts_only_finished_runs():
    from uagent.a2a import agui
    from uagent.a2a.agui import AguiRun

    with agui._RUNS_LOCK:
        agui._RUNS.clear()
    runs = [
        agui.register_run(AguiRun(run_id=f"r-{i}", thread_id="t", task_id=f"task-{i}"))
        for i in range(agui._RUN_REGISTRY_MAX + 3)
    ]
    # Nothing is evicted while every run is still active, even past
    # the registry cap.
    assert all(agui.get_run(run.run_id) is run for run in runs)

    runs[0].emit_run_finished(outcome="success")
    agui.register_run(AguiRun(run_id="r-new", thread_id="t", task_id="task-new"))
    assert agui.get_run("r-0") is None
    assert agui.get_run("r-1") is runs[1]
    with agui._RUNS_LOCK:
        agui._RUNS.clear()


def _quiet_run_once(*, user_text, task_id, history=None):
    # A non-streaming turn: no deltas are posted to the relay at all
    # (the production final-answer path prints elsewhere); the answer
    # exists only in the returned message.
    return {"role": "assistant", "content": "quiet final answer"}, None


def test_agui_non_streaming_answer_still_becomes_a_text_message(monkeypatch):
    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1")
    monkeypatch.setattr(server, "require_bearer_auth", _allow_auth)
    monkeypatch.setattr(server, "_build_task_store", InMemoryTaskStore)
    monkeypatch.setattr(server, "run_once", _quiet_run_once)
    app = server.build_app(credential_store=object(), sandbox_required=False)
    with TestClient(app) as client:
        with client.stream(
            "POST",
            "/agui/run",
            json={
                "threadId": "thread-quiet",
                "runId": "run-quiet",
                "messages": [{"role": "user", "content": "hi"}],
            },
        ) as response:
            assert response.status_code == 200
            events = _read_events(response.iter_lines(), until=_is_terminal)
    _assert_schema_shapes(events)
    types = [e["type"] for e in events]
    assert types == [
        "RUN_STARTED",
        "TEXT_MESSAGE_START",
        "TEXT_MESSAGE_CONTENT",
        "TEXT_MESSAGE_END",
        "RUN_FINISHED",
    ]
    content = next(e for e in events if e["type"] == "TEXT_MESSAGE_CONTENT")
    assert content["delta"] == "quiet final answer"
    assert events[-1]["result"] == "quiet final answer"


def test_fallback_answer_is_not_duplicated_after_streaming():
    from uagent.a2a.agui import AguiRun

    run = AguiRun(run_id="r-dup", thread_id="t", task_id="task")
    run.on_stream_delta("streamed answer", "answer")
    run.emit_answer_if_not_streamed("streamed answer")
    events = run.buffer.wait_events(0, timeout=0.1)
    contents = [e for e in events if e["type"] == "TEXT_MESSAGE_CONTENT"]
    assert len(contents) == 1
    assert contents[0]["delta"] == "streamed answer"


def test_watcher_marks_tool_confirmations_as_approvals():
    from uagent.a2a.agui import AguiRun, HumanAskWatcher

    run = AguiRun(run_id="r-approval", thread_id="t", task_id="task")
    run.on_stream_delta("working", "answer")  # the run is executing
    watcher = HumanAskWatcher(run, poll_interval=0.01)
    ask_queue: queue.Queue = queue.Queue()
    try:
        _set_ask_state(
            active=True,
            ask_queue=ask_queue,
            message="Allow the side-effecting tool 'delete_file' to run?",
            choices=["yes", "no"],
            owner=run,
        )
        setattr(
            core_mod,
            "human_ask_confirmation",
            {
                "tool": "delete_file",
                "args": {"path": "old.txt", "api_key": _FAKE_SECRET},
            },
        )
        watcher._poll_once(core_mod)
        events = run.buffer.wait_events(0, timeout=0.1)
        custom = next(e for e in events if e["type"] == "CUSTOM")
        value = custom["value"]
        assert value["kind"] == "approval"
        assert value["toolName"] == "delete_file"
        assert value["toolArgs"]["path"] == "old.txt"
        assert value["toolArgs"]["api_key"] != _FAKE_SECRET
        assert _FAKE_SECRET not in json.dumps(events)
        assert run.pending_ask["kind"] == "approval"
    finally:
        setattr(core_mod, "human_ask_confirmation", None)
        _clear_ask_state()


def test_watcher_marks_plain_questions_as_questions():
    from uagent.a2a.agui import AguiRun, HumanAskWatcher

    run = AguiRun(run_id="r-question", thread_id="t", task_id="task")
    run.on_stream_delta("working", "answer")
    watcher = HumanAskWatcher(run, poll_interval=0.01)
    ask_queue: queue.Queue = queue.Queue()
    try:
        _set_ask_state(active=True, ask_queue=ask_queue, message="Proceed?", owner=run)
        watcher._poll_once(core_mod)
        events = run.buffer.wait_events(0, timeout=0.1)
        custom = next(e for e in events if e["type"] == "CUSTOM")
        assert custom["value"]["kind"] == "question"
        assert "toolName" not in custom["value"]
    finally:
        _clear_ask_state()


def test_watcher_reads_the_ask_state_as_one_snapshot():
    import threading

    from uagent.a2a.agui import AguiRun, HumanAskWatcher

    run = AguiRun(run_id="r-snap", thread_id="t", task_id="task")
    run.on_stream_delta("working", "answer")
    watcher = HumanAskWatcher(run, poll_interval=0.01)
    first_queue: queue.Queue = queue.Queue()
    second_queue: queue.Queue = queue.Queue()
    lock = core_mod.human_ask_lock
    try:
        _set_ask_state(
            active=True,
            ask_queue=first_queue,
            message="first?",
            owner=run,
        )
        setattr(
            core_mod,
            "human_ask_confirmation",
            {"tool": "first_tool", "args": {}},
        )
        # Hold the registration lock (as the asking thread does
        # while it swaps one ask for the next) and replace the whole
        # ask state.  A poll starting now must wait for the lock and
        # then emit the second ask as one consistent whole — never
        # the first ask's queue with the second ask's message/args.
        lock.acquire()
        poller = threading.Thread(target=watcher._poll_once, args=(core_mod,))
        poller.start()
        _set_ask_state(
            active=True,
            ask_queue=second_queue,
            message="second?",
            owner=run,
        )
        setattr(
            core_mod,
            "human_ask_confirmation",
            {"tool": "second_tool", "args": {}},
        )
        lock.release()
        poller.join(timeout=5)
        assert not poller.is_alive()
        ask = run.pending_ask
        assert ask is not None
        assert ask["message"] == "second?"
        assert ask["kind"] == "approval"
        # The captured answer queue is the second ask's: an answer
        # reaches the displayed operation, not the first ask's.
        assert run.deliver_answer(ask["askId"], "yes") is True
        assert second_queue.get_nowait() == "yes"
        assert first_queue.empty()
        events = run.buffer.wait_events(0, timeout=0.1)
        custom = next(e for e in events if e["type"] == "CUSTOM")
        assert custom["value"]["toolName"] == "second_tool"
    finally:
        setattr(core_mod, "human_ask_confirmation", None)
        _clear_ask_state()
