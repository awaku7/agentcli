"""Regression checks for Web tool result status display fields.

The CLI colors a tool result by outcome and shows the elapsed time
for calls that took >= 1s. The Web UI mirrors that from display-only
fields the room attaches to the result's display copy: ``tool_result``
marks a real result (as opposed to the masked pre-execution trace),
``tool_ok`` carries the envelope outcome, and ``tool_elapsed_seconds``
the time between the trace and the result. These checks pin the
server fields and the frontend contract that renders them.
"""

from __future__ import annotations

import json
from pathlib import Path
import time

import pytest

from uagent.tools._trace import _TOOL_CALL_TIMINGS
from uagent.web_impl import io, rooms
from uagent.web_impl.rooms import WebRoom

ROOT = Path(__file__).resolve().parents[1]

MESSAGE_SVELTE = "frontend/src/lib/components/Message.svelte"


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _trace(monkeypatch: pytest.MonkeyPatch, room: WebRoom, name: str) -> None:
    monkeypatch.setattr(rooms, "get_context_web_room", lambda: room)
    io.web_tool_trace(name, f"Running {name}")


def _add_result(room: WebRoom, name: str, content: str, call_id: str = "call-1"):
    room.add_message(
        {
            "role": "tool",
            "name": name,
            "content": content,
            "tool_call_id": call_id,
        }
    )
    return room.messages[-1]


def test_result_after_trace_carries_status_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    room = WebRoom("room-status")
    _trace(monkeypatch, room, "read_file")

    display = _add_result(
        room, "read_file", json.dumps({"ok": True, "st": "ok", "d": {}})
    )

    assert display["tool_result"] is True
    assert display["tool_ok"] is True
    assert 0 <= display["tool_elapsed_seconds"] < 5


def test_trace_message_has_no_status_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    room = WebRoom("room-trace-only")
    _trace(monkeypatch, room, "read_file")

    trace = room.messages[-1]
    assert "tool_result" not in trace
    assert "tool_ok" not in trace
    assert "tool_elapsed_seconds" not in trace


def test_result_ok_false_envelope() -> None:
    room = WebRoom("room-failure")

    display = _add_result(
        room, "cmd_exec_json", json.dumps({"ok": False, "msg": "boom"})
    )

    assert display["tool_result"] is True
    assert display["tool_ok"] is False


def test_result_info_prefixed_envelope() -> None:
    room = WebRoom("room-info-envelope")

    display = _add_result(
        room, "generate_image", '[INFO]\n{"ok": false, "msg": "nope"}'
    )

    assert display["tool_result"] is True
    assert display["tool_ok"] is False


def test_result_external_content_wrapped_envelope() -> None:
    room = WebRoom("room-wrapped-failure")

    display = _add_result(
        room,
        "search_web",
        "---BEGIN_UAGENT_EXTERNAL_CONTENT---\n"
        + json.dumps({"ok": False, "msg": "boom"})
        + "\n---END_UAGENT_EXTERNAL_CONTENT---",
    )

    assert display["tool_result"] is True
    assert display["tool_ok"] is False


def test_result_external_content_wrapped_info_envelope() -> None:
    room = WebRoom("room-wrapped-info")

    display = _add_result(
        room,
        "fetch_url",
        "---BEGIN_UAGENT_EXTERNAL_CONTENT---\n[INFO]\n"
        + json.dumps({"ok": True})
        + "\n---END_UAGENT_EXTERNAL_CONTENT---",
    )

    assert display["tool_result"] is True
    assert display["tool_ok"] is True


def test_result_elapsed_uses_completion_time_not_delivery_time() -> None:
    room = WebRoom("room-completion-elapsed")
    # The call finished 2s after its trace, but its result message is
    # only delivered much later (e.g. it waited for a parallel batch).
    started = time.monotonic() - 30.0
    _TOOL_CALL_TIMINGS["call-done"] = [started, started + 2.0]

    display = _add_result(room, "search_web", json.dumps({"ok": True}), "call-done")

    assert display["tool_elapsed_seconds"] == pytest.approx(2.0)
    assert "call-done" not in _TOOL_CALL_TIMINGS


def test_result_without_envelope_has_no_tool_ok() -> None:
    room = WebRoom("room-plain-result")

    display = _add_result(room, "legacy_tool", "plain text result")

    assert display["tool_result"] is True
    assert "tool_ok" not in display


def test_result_without_trace_has_no_elapsed() -> None:
    room = WebRoom("room-no-trace")

    display = _add_result(room, "read_file", json.dumps({"ok": True}))

    assert display["tool_result"] is True
    assert display["tool_ok"] is True
    assert "tool_elapsed_seconds" not in display


def test_elapsed_starts_are_consumed_fifo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    room = WebRoom("room-fifo")
    _trace(monkeypatch, room, "read_file")
    _trace(monkeypatch, room, "read_file")

    first = _add_result(room, "read_file", json.dumps({"ok": True}), "call-1")
    second = _add_result(room, "read_file", json.dumps({"ok": True}), "call-2")
    third = _add_result(room, "read_file", json.dumps({"ok": True}), "call-3")

    assert "tool_elapsed_seconds" in first
    assert "tool_elapsed_seconds" in second
    assert "tool_elapsed_seconds" not in third


def test_add_message_does_not_mutate_caller_dict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    room = WebRoom("room-no-mutation")
    _trace(monkeypatch, room, "read_file")
    msg = {
        "role": "tool",
        "name": "read_file",
        "content": json.dumps({"ok": True}),
        "tool_call_id": "call-1",
    }

    room.add_message(msg)

    assert "tool_result" not in msg
    assert "tool_ok" not in msg
    assert "tool_elapsed_seconds" not in msg


def test_message_svelte_colors_result_summary_by_outcome() -> None:
    source = _read(MESSAGE_SVELTE)

    assert "msg.tool_result === true" in source
    assert "msg.tool_ok === true" in source
    assert "msg.tool_ok === false" in source
    assert "'#22c55e'" in source
    assert "'#ef4444'" in source


def test_message_svelte_appends_elapsed_at_or_above_one_second() -> None:
    source = _read(MESSAGE_SVELTE)

    assert "typeof msg.tool_elapsed_seconds === 'number'" in source
    assert "msg.tool_elapsed_seconds >= 1" in source
    assert "msg.tool_elapsed_seconds.toFixed(1)" in source


def test_shipped_bundle_contains_tool_result_status() -> None:
    bundle = _read("src/uagent/static/assets/index.js")

    assert "tool_result" in bundle
    assert "tool_elapsed_seconds" in bundle
    assert "#22c55e" in bundle
    assert "#ef4444" in bundle
