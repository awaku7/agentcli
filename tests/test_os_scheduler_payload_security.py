from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from types import SimpleNamespace
from xml.etree import ElementTree

import pytest

from uagent.scheduler.os_payload import (
    consume_scheduled_payload,
    create_scheduled_payload,
    scheduled_payload_directory,
)
from uagent.tools import os_scheduler_helper as os_scheduler


def test_os_schedule_keeps_prompt_and_workdir_out_of_command(monkeypatch, tmp_path):
    monkeypatch.setenv("UAGENT_STATE_DIR", str(tmp_path / "state"))
    captured = {}

    def fake_create(name, argv, at_dt):
        captured.update(name=name, argv=argv)
        return {"ok": True, "job_name": name, "message": "created"}

    monkeypatch.setattr(os_scheduler, "detect_os", lambda: "linux")
    monkeypatch.setattr(os_scheduler, "_create_unix_schedule", fake_create)
    prompt = "private prompt; $(touch SHOULD_NOT_RUN)"
    workdir = str(tmp_path / "private workspace")

    result = os_scheduler.create_os_schedule(
        at_dt=datetime.now(timezone.utc) + timedelta(minutes=1),
        message="private notice",
        on_timeout_prompt=prompt,
        workdir=workdir,
        enable_tools=["calculator"],
        session_id="session-1",
        cwd="private folder",
    )

    command_text = " ".join(captured["argv"])
    assert prompt not in command_text
    assert "private notice" not in command_text
    assert workdir not in command_text
    assert "calculator" not in command_text
    assert result["ok"]
    assert result["job_name"].endswith(result["payload_id"])

    payload = consume_scheduled_payload(
        result["payload_id"], str(scheduled_payload_directory())
    )
    assert payload["on_timeout_prompt"] == prompt
    assert payload["message"] == "private notice"
    assert payload["workdir"] == workdir
    assert payload["enable_tools"] == ["calculator"]
    assert payload["session_id"] == "session-1"
    assert payload["cwd"] == "private folder"
    assert "private folder" not in command_text
    assert payload["created_at"] < payload["due_at"]
    with pytest.raises(ValueError, match="missing or already consumed"):
        consume_scheduled_payload(
            result["payload_id"], str(scheduled_payload_directory())
        )


_TASK_NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}


def _capture_windows_task(monkeypatch, tmp_path, returncode=0):
    """Record the schtasks arguments and the task definition passed to it."""
    monkeypatch.setenv("UAGENT_STATE_DIR", str(tmp_path / "state"))
    captured = {}

    def fake_schtasks(args):
        captured["args"] = args
        captured["path"] = Path(args[args.index("/xml") + 1])
        captured["xml"] = captured["path"].read_text(encoding="utf-16")
        captured["task"] = ElementTree.fromstring(captured["path"].read_bytes())
        return SimpleNamespace(returncode=returncode, stdout="", stderr="output")

    monkeypatch.setattr(os_scheduler, "detect_os", lambda: "windows")
    monkeypatch.setattr(os_scheduler, "_run_schtasks", fake_schtasks)
    return captured


def _boundaries(task):
    return [
        datetime.fromisoformat(task.findtext(f".//t:{name}", namespaces=_TASK_NS))
        for name in ("StartBoundary", "EndBoundary")
    ]


def test_windows_task_command_contains_only_opaque_payload_reference(
    monkeypatch, tmp_path
):
    captured = _capture_windows_task(monkeypatch, tmp_path)
    monkeypatch.setattr(os_scheduler.sys, "executable", r"C:\A & B\python.exe")
    secret = "hidden prompt & whoami"
    workdir = str(tmp_path / "space & scripts")
    result = os_scheduler.create_os_schedule(
        at_dt=datetime.now(timezone.utc) + timedelta(minutes=1),
        message=secret,
        workdir=workdir,
    )
    task = captured["task"]
    for shown in (" ".join(captured["args"]), "".join(task.itertext())):
        assert secret not in shown
        assert workdir not in shown
    command = task.findtext(".//t:Command", namespaces=_TASK_NS)
    assert command == r"C:\A & B\python.exe"
    arguments = task.findtext(".//t:Arguments", namespaces=_TASK_NS)
    assert "--scheduled-payload-id " + result["payload_id"] in arguments
    assert not captured["path"].exists()
    payload = consume_scheduled_payload(
        result["payload_id"], str(scheduled_payload_directory())
    )
    assert payload["message"] == secret


def test_windows_task_keeps_seconds_and_survives_a_missed_start(monkeypatch, tmp_path):
    captured = _capture_windows_task(monkeypatch, tmp_path)
    at_dt = datetime(2126, 11, 19, 23, 59, 42, tzinfo=timezone.utc)
    assert os_scheduler.create_os_schedule(at_dt=at_dt, message="notice")["ok"]
    start, end = _boundaries(captured["task"])
    assert start == at_dt
    assert end == at_dt + timedelta(days=7)
    # These options reject the timer or depend on the user's region.
    assert not {"/sd", "/st", "/et", "/z"} & {a.lower() for a in captured["args"]}
    for name, value in (
        ("StartWhenAvailable", "true"),
        ("DisallowStartIfOnBatteries", "false"),
        ("StopIfGoingOnBatteries", "false"),
        ("DeleteExpiredTaskAfter", "PT0S"),
    ):
        assert captured["task"].findtext(f".//t:{name}", namespaces=_TASK_NS) == value


def test_windows_task_never_starts_in_the_past(monkeypatch, tmp_path):
    captured = _capture_windows_task(monkeypatch, tmp_path)
    now = datetime.now(timezone.utc)
    assert os_scheduler.create_os_schedule(at_dt=now, message="notice")["ok"]
    assert _boundaries(captured["task"])[0] > now


@pytest.mark.parametrize("console_exists", [True, False])
def test_job_started_from_the_gui_runs_with_the_console_python(
    monkeypatch, console_exists
):
    gui = r"C:\Python\pythonw.exe"
    monkeypatch.setattr(os_scheduler.sys, "executable", gui)
    monkeypatch.setattr(os_scheduler.os.path, "isfile", lambda path: console_exists)
    argv = os_scheduler._build_uag_argv("a" * 32, "payloads")
    assert argv[0] == (r"C:\Python\python.exe" if console_exists else gui)


def test_windows_registration_failure_removes_files(monkeypatch, tmp_path):
    captured = _capture_windows_task(monkeypatch, tmp_path, returncode=1)
    result = os_scheduler.create_os_schedule(
        at_dt=datetime.now(timezone.utc) + timedelta(minutes=1), message="notice"
    )
    assert not result["ok"]
    assert result["message"] == "output"
    assert not captured["path"].exists()
    assert not list(scheduled_payload_directory().iterdir())


@pytest.mark.parametrize(("os_type", "count"), [("windows", 1), ("linux", 0)])
def test_launched_windows_task_is_removed(monkeypatch, os_type, count):
    calls = []
    monkeypatch.setattr(os_scheduler, "detect_os", lambda: os_type)
    monkeypatch.setattr(os_scheduler, "_run_schtasks", calls.append)
    os_scheduler.forget_launched_schedule("a" * 32)
    assert calls == [["/delete", "/tn", "uag_timer_" + "a" * 32, "/f"]] * count


def test_scheduled_payload_cli_consumes_file_and_sets_noninteractive(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("UAGENT_STATE_DIR", str(tmp_path / "state"))
    payload_id = create_scheduled_payload(
        {
            "message": "timer message",
            "on_timeout_prompt": "timer prompt",
            "workdir": str(tmp_path),
            "enable_tools": ["calculator"],
        }
    )
    forgotten = []
    monkeypatch.setattr(os_scheduler, "forget_launched_schedule", forgotten.append)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "uagent",
            "--scheduled-payload-id",
            payload_id,
            "--scheduled-payload-dir",
            str(scheduled_payload_directory()),
        ],
    )

    from uagent.util_common import parse_startup_args

    args, unknown = parse_startup_args()
    assert unknown == []
    assert args["inject_message"] == "timer prompt"
    assert args["workdir"] == str(tmp_path)
    assert args["enable_tools"] == ["calculator"]
    assert args["non_interactive"] is True
    assert forgotten == [payload_id]


def test_schtasks_invocation_uses_argv_without_shell(monkeypatch):
    calls = []

    class Result:
        returncode = 0
        stdout = b"ok"
        stderr = b""

    def fake_run(args, **kwargs):
        calls.append((args, kwargs))
        return Result()

    monkeypatch.setattr(os_scheduler.subprocess, "run", fake_run)
    os_scheduler._run_schtasks(["/delete", "/tn", "uag_timer_abc", "/f"])
    assert calls[0][0][0] == "schtasks"
    assert calls[0][1]["shell"] is False
