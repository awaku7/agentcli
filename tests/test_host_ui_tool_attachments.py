"""Host-UI tool messages: tool results must reach the host.

In Web/GUI mode the bounded tool-result display replaces the tool
message in the log feed (and in the default localized display mode no
tool message is logged at all). That feed is what the Web room renders
from, so a generate_image result's attachments never reached the room
and the generated image never appeared inline. Host-UI runs therefore
log the real tool message as well -- originally only for results
whose payload carries attachments, and now for plain results too:
the room derives its outcome/elapsed display fields from the tool
message, so a plain result that is never logged can never be colored
or timed in the Web UI.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

from uagent.llm_flow_helpers import _execute_tool_calls
from uagent.tools.response_util import make_std_response


class _Cache:
    def record_file_access(self, filename):
        pass


def _run(monkeypatch, *, core, result: str) -> list[dict]:
    monkeypatch.setattr(
        "uagent.llm_flow_helpers.tools.is_parallel_safe", lambda *args: False
    )
    monkeypatch.setattr(
        "uagent.llm_flow_helpers.tools.run_tool",
        lambda name, args, **_kwargs: result,
    )
    logged: list[dict] = []
    core.log_message = logged.append
    tool_calls = [
        {
            "id": "call-1",
            "type": "function",
            "function": {"name": "generate_image", "arguments": "{}"},
        }
    ]
    _execute_tool_calls(
        tool_calls_list=tool_calls,
        messages=[],
        core=core,
        cache_mgr=_Cache(),
    )
    return logged


def _image_envelope() -> str:
    return make_std_response(
        True,
        "[OK] generated",
        {
            "saved_files": ["/tmp/gen_001.png"],
            "attachments": [
                {
                    "type": "image",
                    "mime": "image/png",
                    "name": "gen_001.png",
                    "path": "/tmp/gen_001.png",
                }
            ],
        },
    )


def _web_core() -> SimpleNamespace:
    return SimpleNamespace(
        _is_web=True,
        set_status=lambda *args: None,
        show_tool_output=False,
    )


def test_web_default_mode_logs_tool_message_with_attachments(monkeypatch) -> None:
    monkeypatch.delenv("UAGENT_SHOW_TOOL_RESULTS", raising=False)
    logged = _run(monkeypatch, core=_web_core(), result=_image_envelope())
    tool_msgs = [m for m in logged if m.get("role") == "tool"]
    assert len(tool_msgs) == 1
    payload = json.loads(tool_msgs[0]["content"])
    assert payload["d"]["attachments"][0]["path"] == "/tmp/gen_001.png"


def test_web_default_mode_logs_top_level_attachment_results(monkeypatch) -> None:
    # Sandboxed results carry "attachments" at the top level (no
    # "data"/"d" payload); they must still trigger the tool-message log.
    monkeypatch.delenv("UAGENT_SHOW_TOOL_RESULTS", raising=False)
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
                }
            ],
        }
    )
    logged = _run(monkeypatch, core=_web_core(), result=result)
    tool_msgs = [m for m in logged if m.get("role") == "tool"]
    assert len(tool_msgs) == 1
    assert tool_msgs[0]["attachments"][0]["name"] == "diagram.png"


def test_web_default_mode_logs_plain_results(monkeypatch) -> None:
    # Plain (attachment-less) results are logged for host UIs too, not
    # just attachment-carrying ones: the Web room derives the result's
    # outcome/elapsed display fields from the tool message, so leaving
    # plain results unlogged (the previous behavior) left them
    # uncolored and untimed in the default Web configuration.
    monkeypatch.delenv("UAGENT_SHOW_TOOL_RESULTS", raising=False)
    plain = make_std_response(True, "[OK] done", {"value": 1})
    logged = _run(monkeypatch, core=_web_core(), result=plain)
    tool_msgs = [m for m in logged if m.get("role") == "tool"]
    assert len(tool_msgs) == 1
    assert json.loads(tool_msgs[0]["content"])["ok"] is True


def test_web_bounded_display_mode_logs_both_messages(monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_SHOW_TOOL_RESULTS", "1")
    logged = _run(monkeypatch, core=_web_core(), result=_image_envelope())
    assert any(
        m.get("role") == "assistant" and m.get("_uagent_ui_only") for m in logged
    )
    assert len([m for m in logged if m.get("role") == "tool"]) == 1


def test_cli_logs_tool_message_once_with_attachments(monkeypatch) -> None:
    monkeypatch.delenv("UAGENT_SHOW_TOOL_RESULTS", raising=False)
    core = SimpleNamespace(set_status=lambda *args: None, show_tool_output=False)
    logged = _run(monkeypatch, core=core, result=_image_envelope())
    assert len([m for m in logged if m.get("role") == "tool"]) == 1
