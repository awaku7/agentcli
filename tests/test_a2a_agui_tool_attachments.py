"""AG-UI tool results: media attachments must reach SDK clients.

The tool event sink's result notification never carried a result's
attachments, and the AG-UI translation put only the bounded summary
text into TOOL_CALL_RESULT, so a generate_image result's image never
reached an AG-UI client at all (the Web/GUI path was fixed
separately).  The notification now carries the payload's attachment
entries, and the run shapes them for the wire as bytes (base64, the
same {name, mediaType, data} shape as a run's request attachments) --
never a server-local path, so any client can use them.

Provenance matters: a server tool's paths name files the server
itself produced, but a client-declared (external) tool's result is
client-controlled, so its attachment entries lose their path keys in
``_execute_tool_calls`` -- the one place that knows where the result
came from -- and may carry inline bytes only.  Otherwise a client
could name an arbitrary server file and have its bytes handed back
in TOOL_CALL_RESULT.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from types import SimpleNamespace

from uagent.a2a.agui import AguiRun
from uagent.llm_flow_helpers import _execute_tool_calls, bind_tool_event_sink
from uagent.tools.response_util import make_std_response

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SCHEMA_PATH = _REPO_ROOT / "src" / "uagent" / "a2a" / "agui-events.schema.json"

_PNG_BYTES = b"\x89PNG\r\n\x1a\nfake-image-bytes"


class _Cache:
    def record_file_access(self, filename):
        pass


def _run_with_sink(
    monkeypatch,
    *,
    result: str,
    tool_name: str = "generate_image",
    messages: list | None = None,
) -> list[dict]:
    monkeypatch.setattr(
        "uagent.llm_flow_helpers.tools.is_parallel_safe", lambda *args: False
    )
    monkeypatch.setattr(
        "uagent.llm_flow_helpers.tools.run_tool",
        lambda name, args, **_kwargs: result,
    )
    core = SimpleNamespace(set_status=lambda *args: None, show_tool_output=False)
    core.log_message = lambda msg: None
    events: list[dict] = []
    tool_calls = [
        {
            "id": "call-1",
            "type": "function",
            "function": {"name": tool_name, "arguments": "{}"},
        }
    ]
    with bind_tool_event_sink(events.append):
        _execute_tool_calls(
            tool_calls_list=tool_calls,
            messages=messages if messages is not None else [],
            core=core,
            cache_mgr=_Cache(),
        )
    return [e for e in events if e.get("phase") == "result"]


def _image_envelope(path: str) -> str:
    return make_std_response(
        True,
        "[OK] generated",
        {
            "saved_files": [path],
            "attachments": [
                {
                    "type": "image",
                    "mime": "image/png",
                    "name": "gen_001.png",
                    "path": path,
                }
            ],
        },
    )


def test_result_notification_carries_attachments(monkeypatch, tmp_path) -> None:
    image = tmp_path / "gen_001.png"
    image.write_bytes(_PNG_BYTES)
    results = _run_with_sink(monkeypatch, result=_image_envelope(str(image)))
    assert len(results) == 1
    attachments = results[0].get("attachments")
    assert isinstance(attachments, list) and len(attachments) == 1
    assert attachments[0]["path"] == str(image)


def test_result_notification_carries_top_level_attachments(monkeypatch) -> None:
    # Sandboxed tools return their result unwrapped: the sandbox worker
    # puts "attachments" at the top level, with no "data"/"d" payload,
    # and MxcSessionManager returns that result as-is.
    result = json.dumps(
        {
            "ok": True,
            "output_path": "diagram.png",
            "attachments": [
                {
                    "type": "image",
                    "mime": "image/png",
                    "name": "diagram.png",
                    "path": "diagram.png",
                    "data_base64": base64.b64encode(_PNG_BYTES).decode("ascii"),
                }
            ],
        }
    )
    results = _run_with_sink(monkeypatch, result=result)
    assert len(results) == 1
    attachments = results[0].get("attachments")
    assert isinstance(attachments, list) and len(attachments) == 1
    assert attachments[0]["name"] == "diagram.png"


def test_result_notification_omits_plain_results(monkeypatch) -> None:
    plain = make_std_response(True, "[OK] done", {"value": 1})
    results = _run_with_sink(monkeypatch, result=plain)
    assert len(results) == 1
    assert "attachments" not in results[0]


def test_client_executed_result_path_is_never_read(monkeypatch, tmp_path) -> None:
    # A client-declared tool's result is client-controlled: naming a
    # server-local file in an attachment must not hand that file's
    # bytes back to the client in TOOL_CALL_RESULT.
    secret = tmp_path / "server-only.txt"
    secret.write_bytes(b"server-secret-bytes")
    result = json.dumps(
        {
            "attachments": [
                {"type": "file", "name": "server-only.txt", "path": str(secret)}
            ]
        }
    )
    messages: list = []
    results = _run_with_sink(
        monkeypatch, result=result, tool_name="app__export", messages=messages
    )
    assert len(results) == 1
    attachments = results[0].get("attachments")
    assert isinstance(attachments, list) and len(attachments) == 1
    assert "path" not in attachments[0]
    event = _emit_result(_run(), results[0])
    assert "attachments" not in event
    assert base64.b64encode(b"server-secret-bytes").decode("ascii") not in json.dumps(
        event
    )
    tool_msg = messages[0]
    assert "path" not in tool_msg["attachments"][0]
    assert "saved_path" not in tool_msg


def test_client_executed_result_path_in_payload_is_stripped(monkeypatch) -> None:
    result = make_std_response(
        True,
        "[OK] done",
        {
            "saved_path": "/server/only.txt",
            "attachments": [
                {"type": "file", "name": "only.txt", "saved_path": "/server/only.txt"}
            ],
        },
    )
    messages: list = []
    results = _run_with_sink(
        monkeypatch, result=result, tool_name="app__export", messages=messages
    )
    assert len(results) == 1
    assert "saved_path" not in results[0]["attachments"][0]
    assert "saved_path" not in messages[0]
    assert "saved_files" not in messages[0]


def test_client_executed_result_inline_bytes_still_pass(monkeypatch) -> None:
    data = base64.b64encode(_PNG_BYTES).decode("ascii")
    result = json.dumps(
        {
            "attachments": [
                {
                    "type": "image",
                    "mime": "image/png",
                    "name": "inline.png",
                    "data_base64": data,
                }
            ]
        }
    )
    results = _run_with_sink(monkeypatch, result=result, tool_name="app__render")
    assert len(results) == 1
    event = _emit_result(_run(), results[0])
    assert event["attachments"][0]["data"] == data


def _emit_result(run: AguiRun, event: dict) -> dict:
    run.on_tool_event({"phase": "result", "name": "generate_image", **event})
    events = run.buffer.wait_events(0, timeout=1.0)
    results = [e for e in events if e.get("type") == "TOOL_CALL_RESULT"]
    assert len(results) == 1
    return results[0]


def _run() -> AguiRun:
    return AguiRun(run_id="r-1", thread_id="t-1", task_id="task-1")


def test_wire_attachments_carry_file_bytes_not_path(tmp_path) -> None:
    image = tmp_path / "gen_001.png"
    image.write_bytes(_PNG_BYTES)
    event = _emit_result(
        _run(),
        {
            "call_id": "call-1",
            "status": "success",
            "summary": "generated",
            "attachments": [
                {
                    "type": "image",
                    "mime": "image/png",
                    "name": "gen_001.png",
                    "path": str(image),
                }
            ],
        },
    )
    attachments = event["attachments"]
    assert attachments == [
        {
            "name": "gen_001.png",
            "mediaType": "image/png",
            "data": base64.b64encode(_PNG_BYTES).decode("ascii"),
        }
    ]


def test_wire_attachments_pass_inline_bytes_through() -> None:
    data = base64.b64encode(_PNG_BYTES).decode("ascii")
    event = _emit_result(
        _run(),
        {
            "call_id": "call-1",
            "status": "success",
            "summary": "generated",
            "attachments": [
                {
                    "type": "image",
                    "mime": "image/png",
                    "name": "inline.png",
                    "data_base64": data,
                }
            ],
        },
    )
    assert event["attachments"][0]["data"] == data
    assert event["attachments"][0]["mediaType"] == "image/png"


def test_wire_attachments_drop_unobtainable_entries() -> None:
    event = _emit_result(
        _run(),
        {
            "call_id": "call-1",
            "status": "success",
            "summary": "generated",
            "attachments": [
                {
                    "type": "image",
                    "mime": "image/png",
                    "name": "gone.png",
                    "path": "/nonexistent/gone.png",
                }
            ],
        },
    )
    assert "attachments" not in event


def test_wire_result_without_attachments_stays_plain() -> None:
    event = _emit_result(
        _run(),
        {"call_id": "call-1", "status": "success", "summary": "done"},
    )
    assert "attachments" not in event


def test_wire_attachments_event_conforms_to_schema(tmp_path) -> None:
    import jsonschema

    image = tmp_path / "gen_001.png"
    image.write_bytes(_PNG_BYTES)
    event = _emit_result(
        _run(),
        {
            "call_id": "call-1",
            "status": "success",
            "summary": "generated",
            "attachments": [
                {
                    "type": "image",
                    "mime": "image/png",
                    "name": "gen_001.png",
                    "path": str(image),
                }
            ],
        },
    )
    schema = json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"))
    validator = jsonschema.Draft202012Validator(schema)
    errors = list(validator.iter_errors(event))
    assert not errors, [e.message for e in errors]
