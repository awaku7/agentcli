from __future__ import annotations

import json

import pytest

from uagent.cli_impl.exec_notices import format_exec_notice
from uagent.cli_impl.sub_agent_jobs import format_job_notice, handle_cli_job_command
from uagent.i18n import reset_contextvar_locale, set_contextvar_locale
from uagent.runtime.tool_result_manager import ContextResultManager, display_summary
from uagent.tools import exec_background, exec_poll_tool
from uagent.tools._trace import emit_tool_result_tree_line


@pytest.fixture
def in_language():
    tokens = []
    yield lambda lang: tokens.append(set_contextvar_locale(lang))
    for token in reversed(tokens):
        reset_contextvar_locale(token)


def test_display_uses_the_tools_message_not_its_field_names():
    value = {"ok": True, "msg": "[exec_poll] exec-1 done\nmore", "d": {"stdout": ""}}
    assert display_summary(value, "exec_poll") == "exec-1 done …"
    record, projections = ContextResultManager().process(value, tool_name="exec_poll")
    assert "summary=exec-1 done …" in projections.ui_display
    # The stored summary can reach the model again; a tool message may quote
    # external content, so it stays out of it.
    assert "done" not in record.summary


def test_display_strips_terminal_control_sequences():
    value = {"ok": True, "msg": "\x1b[2J\x1b]0;title\x07 hello\x00"}
    shown = display_summary(value, "web")
    assert "\x1b" not in shown and "\x00" not in shown and "\x07" not in shown
    assert shown.endswith("hello")


def test_result_and_notice_lines_follow_the_language(in_language, capsys):
    in_language("ja")
    emit_tool_result_tree_line("some_tool", "failed", "x")
    assert "失敗: x" in capsys.readouterr().out
    notice = {
        "exec_id": "exec-1",
        "tool": "bash_exec",
        "state": "failed",
        "returncode": 2,
        "elapsed_sec": 1.0,
        "unread_output": True,
    }
    text = format_exec_notice(notice)
    assert (
        text == "[exec-1 bash_exec] 失敗 (終了コード 2, 1.0s) - 未読の出力があります。"
    )
    job = {"job_id": "sa_1", "agent_name": "planner", "event": "started"}
    assert format_job_notice(job) == "[JOB sa_1 planner] 開始"
    assert handle_cli_job_command(":jobs extra", manager=object(), owner=object())
    assert "使い方: :jobs" in capsys.readouterr().out


@pytest.mark.parametrize("running", [True, False])
def test_poll_shows_new_output_or_says_there_is_none(
    in_language, monkeypatch, capsys, running
):
    in_language("en")
    snapshot = {
        "exec_id": "exec-1",
        "tool": "bash_exec",
        "running": running,
        "status": "running" if running else "finished",
        "returncode": None if running else 0,
        "stdout": "".join(f"line {i}\n" for i in range(10)),
        "stderr": "",
        "stdout_truncated": False,
        "stderr_truncated": False,
        "elapsed_sec": 1.0,
    }
    monkeypatch.setattr(exec_background, "poll_exec", lambda *_: dict(snapshot))
    result = json.loads(exec_poll_tool.run_tool({"exec_id": "exec-1"}))
    shown = capsys.readouterr().out
    assert "6 more lines" in shown
    assert "line 9" in shown and "line 5" not in shown
    assert "no new output" not in result["msg"]

    snapshot["stdout"] = ""
    result = json.loads(exec_poll_tool.run_tool({"exec_id": "exec-1"}))
    assert capsys.readouterr().out == ""
    assert result["msg"].endswith("no new output")
