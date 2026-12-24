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
from types import SimpleNamespace
import time

import pytest

from uagent.llm_flow_helpers import _execute_tool_calls
from uagent.runtime.context_manager import ContextManager
from uagent.runtime.tool_result_manager import ContextResultManager
from uagent.tools._trace import _TOOL_CALL_TIMINGS
from uagent.tools.response_util import make_std_response
from uagent.web_impl import io, rooms
from uagent.web_impl.rooms import (
    WebRoom,
    _prepare_display_message,
    _rebuild_history_display_message,
    _tool_result_ok,
)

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


class _Cache:
    def record_file_access(self, filename):
        pass


def _run_web_tool(monkeypatch: pytest.MonkeyPatch, *, result: str) -> list[dict]:
    """Execute one tool call against a Web (host-UI) core, capturing logs."""
    monkeypatch.setattr(
        "uagent.llm_flow_helpers.tools.is_parallel_safe", lambda *args: False
    )
    monkeypatch.setattr(
        "uagent.llm_flow_helpers.tools.run_tool",
        lambda name, args, **_kwargs: result,
    )
    logged: list[dict] = []
    core = SimpleNamespace(
        _is_web=True,
        set_status=lambda *args: None,
        show_tool_output=False,
        log_message=logged.append,
    )
    _execute_tool_calls(
        tool_calls_list=[
            {
                "id": "call-1",
                "type": "function",
                "function": {"name": "calculator", "arguments": "{}"},
            }
        ],
        messages=[],
        core=core,
        cache_mgr=_Cache(),
    )
    return logged


def test_default_mode_plain_result_reaches_room_with_outcome(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # In the default display mode the executor logs the plain tool
    # message for host UIs, and the Web worker's patched log_message
    # routes role="tool" messages to the room -- so a plain result is
    # delivered live and carries its outcome, not just attachments.
    monkeypatch.delenv("UAGENT_SHOW_TOOL_RESULTS", raising=False)
    logged = _run_web_tool(
        monkeypatch,
        result=make_std_response(False, "[ERR] boom", {"value": 1}),
    )
    tool_msgs = [m for m in logged if m.get("role") == "tool"]
    assert len(tool_msgs) == 1

    room = WebRoom("room-live-plain")
    room.add_message(dict(tool_msgs[0]))

    display = room.messages[-1]
    assert display["tool_result"] is True
    assert display["tool_ok"] is False


def test_prepare_display_message_derives_outcome_from_history() -> None:
    history_msg = {
        "role": "tool",
        "name": "cmd_exec_json",
        "content": json.dumps({"ok": False, "msg": "boom"}),
        "tool_call_id": "call-9",
    }

    display = _prepare_display_message(history_msg)

    assert display["tool_call_id"] == "call-9"
    assert display["tool_result"] is True
    assert display["tool_ok"] is False
    # Elapsed time cannot be recovered from history.
    assert "tool_elapsed_seconds" not in display


def test_prepare_display_message_leaves_trace_without_outcome() -> None:
    trace_msg = {"role": "tool", "name": "read_file", "content": "Running read_file"}

    display = _prepare_display_message(trace_msg)

    assert "tool_result" not in display
    assert "tool_ok" not in display


_RAW_ARGUMENT_SENTINEL = "raw-argument-sentinel"


def _assistant_msg_with_tool_calls() -> dict:
    return {
        "role": "assistant",
        "content": "checking",
        "tool_calls": [
            {
                "id": "call-1",
                "type": "function",
                "function": {
                    "name": "cmd_exec_json",
                    "arguments": json.dumps({"command": _RAW_ARGUMENT_SENTINEL}),
                },
            }
        ],
    }


def test_prepare_display_message_strips_raw_tool_calls() -> None:
    # Raw tool_calls carry unmasked arguments; the display payload
    # broadcast to room members must never contain them. The UI
    # renders the separate masked trace messages instead.
    history_msg = _assistant_msg_with_tool_calls()

    display = _prepare_display_message(history_msg)

    assert "tool_calls" not in display
    assert _RAW_ARGUMENT_SENTINEL not in json.dumps(display)
    # The stored history message keeps its tool_calls for the LLM.
    assert history_msg["tool_calls"]

    # The masked trace message still renders through the same path.
    trace = _prepare_display_message(
        {"role": "tool", "name": "cmd_exec_json", "content": "Running cmd_exec_json"}
    )
    assert trace["content"] == "Running cmd_exec_json"


def test_rebuild_history_display_message_strips_raw_tool_calls() -> None:
    history_msg = _assistant_msg_with_tool_calls()

    display = _rebuild_history_display_message(history_msg)

    assert "tool_calls" not in display
    assert _RAW_ARGUMENT_SENTINEL not in json.dumps(display)
    assert history_msg["tool_calls"]


def test_rebuild_history_display_message_restores_outcome() -> None:
    # The reconnect snapshot and :load rebuild display copies from the
    # stored history through this path; the outcome must be re-derived
    # there or the color is lost on rebuild.
    history_msg = {
        "role": "tool",
        "name": "read_file",
        "content": json.dumps({"ok": True, "d": {}}),
        "tool_call_id": "call-3",
    }

    display = _rebuild_history_display_message(history_msg)

    assert display["tool_call_id"] == "call-3"
    assert display["tool_result"] is True
    assert display["tool_ok"] is True
    assert "tool_elapsed_seconds" not in display


def _projected_content(
    monkeypatch: pytest.MonkeyPatch, result: str, *, artifact_threshold: str = "100000"
) -> str:
    """Run one tool call and return the stored content (projected if large)."""
    monkeypatch.setenv("UAGENT_TOOL_RESULT_MAX_CHARS", "12000")
    monkeypatch.setenv(
        "UAGENT_TOOL_RESULT_ARTIFACT_THRESHOLD_CHARS", artifact_threshold
    )
    monkeypatch.setattr(
        "uagent.llm_flow_helpers.tools.is_parallel_safe", lambda *args: False
    )
    monkeypatch.setattr(
        "uagent.llm_flow_helpers.tools.run_tool",
        lambda name, args, **_kwargs: result,
    )
    core = SimpleNamespace(
        show_tool_output=False,
        set_status=lambda *args: None,
        log_message=lambda message: None,
        record_tool_result=lambda record, history: None,
        context_manager=ContextManager(
            result_manager=ContextResultManager(max_preview_rows=500)
        ),
    )
    messages: list[dict] = []
    _execute_tool_calls(
        tool_calls_list=[
            {
                "id": "call-1",
                "type": "function",
                "function": {"name": "calculator", "arguments": "{}"},
            }
        ],
        messages=messages,
        core=core,
        cache_mgr=_Cache(),
    )
    return str(messages[0]["content"])


def test_projected_envelope_outcome_recovered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    failed = _projected_content(
        monkeypatch,
        make_std_response(False, "[ERR] boom", {"log": "x" * 30000}),
    )
    assert "[tool result projected by ContextResultManager]" in failed
    assert _tool_result_ok(failed) is False

    succeeded = _projected_content(
        monkeypatch,
        make_std_response(
            True,
            "[OK] done",
            {"rows": [{"i": i, "v": "y" * 80} for i in range(400)]},
        ),
    )
    assert "[tool result projected by ContextResultManager]" in succeeded
    assert _tool_result_ok(succeeded) is True


def test_projected_artifact_preview_outcome_recovered(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Small envelopes projected only for their artifact reference keep
    # the complete envelope in the preview, which parses outright.
    monkeypatch.setenv("UAGENT_WORKDIR", str(tmp_path))
    monkeypatch.setenv("UAGENT_STATE_DIR", str(tmp_path / "state"))

    content = _projected_content(
        monkeypatch,
        json.dumps({"ok": False, "message": "saved safely"}),
        artifact_threshold="10",
    )

    assert "[tool result projected by ContextResultManager]" in content
    assert _tool_result_ok(content) is False


def test_projected_non_envelope_stays_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A nested "ok" inside the payload is not the envelope's outcome:
    # the preview does not end with the envelope tail, so no color.
    nested = _projected_content(
        monkeypatch, json.dumps({"a": "x" * 20000, "z": {"ok": True}})
    )
    assert "[tool result projected by ContextResultManager]" in nested
    assert _tool_result_ok(nested) is None

    plain = _projected_content(monkeypatch, "header\n" + "x" * 30000)
    assert "[tool result projected by ContextResultManager]" in plain
    assert _tool_result_ok(plain) is None


def test_rebuilt_history_shows_messages_with_images_as_text():
    parts = [
        {"type": "text", "text": "what is this?"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}},
    ]
    # As kept in the room, and as read back from the session store.
    for content in (parts, str(parts)):
        shown = _rebuild_history_display_message({"role": "user", "content": content})
        assert shown["content"] == "what is this?\n\n[Image]"
