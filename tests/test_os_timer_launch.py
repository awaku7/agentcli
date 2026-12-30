"""An OS timer starts the UAG that set it, and a failure is not silent."""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest

import uagent
from uagent.scheduler import SchedulerService, SchedulerStore, os_failures, utc_now
from uagent.scheduler.os_failures import take_failed_timer_lines
from uagent.scheduler.os_payload import (
    create_scheduled_payload,
    scheduled_payload_directory,
)
from uagent.tools.os_scheduler_helper import _build_uag_argv

_LAUNCHER = Path(uagent.__file__).with_name("scheduled_launch.py")


@pytest.fixture
def payloads(tmp_path, monkeypatch):
    monkeypatch.setenv("UAGENT_STATE_DIR", str(tmp_path / "state"))
    create_scheduled_payload({"message": "first"}, payload_id="0" * 32)
    directory = scheduled_payload_directory()
    (directory / f"{'0' * 32}.json").unlink()
    return directory


def _run_copy(tmp_path, payloads, entry, *, payload_id="a" * 32):
    """Run the launcher in a source folder that is not on the import path."""
    package = tmp_path / "source with space" / "src" / "uagent"
    package.mkdir(parents=True)
    shutil.copy(_LAUNCHER, package)
    (package / "__init__.py").write_text("", encoding="utf-8")
    # A module that must not hide the standard library's.
    (package / "json.py").write_text("raise RuntimeError('wrong')", encoding="utf-8")
    (package / "cli_entry.py").write_text(entry, encoding="utf-8")
    (payloads / f"{payload_id}.json").write_text(
        json.dumps({"on_timeout_prompt": "check the build", "message": "m"}),
        encoding="utf-8",
    )
    environment = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    argv = [sys.executable, str(package / _LAUNCHER.name)]
    argv += ["--scheduled-payload-id", payload_id]
    argv += ["--scheduled-payload-dir", str(payloads)]
    return subprocess.run(
        argv,
        cwd=os.path.abspath(os.sep),
        env=environment,
        capture_output=True,
        text=True,
    )


def test_job_runs_the_launcher_by_its_path():
    argv = _build_uag_argv("a" * 32, "payloads")
    assert Path(argv[1]) == _LAUNCHER.resolve()
    assert "-m" not in argv


def test_source_folder_works_without_installation(tmp_path, payloads):
    entry = (
        "import sys, uagent, colorsys\n"
        "def main():\n"
        "    print(uagent.__file__, sys.argv[1])\n"
        "    return 0\n"
    )
    result = _run_copy(tmp_path, payloads, entry)
    assert result.returncode == 0, result.stderr
    assert "source with space" in result.stdout
    assert "--scheduled-payload-id" in result.stdout
    assert not list(payloads.glob("*.failed"))


@pytest.mark.parametrize(
    ("body", "shown"),
    [
        ("raise ModuleNotFoundError('No module named x')", "No module named x"),
        ("print('[FATAL] bad key', file=sys.stderr); sys.exit(1)", "[FATAL] bad key"),
        ("sys.exit('stopped')", "stopped"),
        ("print('no answer', file=sys.stderr); return 3", "no answer"),
        # A failed request goes to stdout, here before an unrelated line.
        (
            "print('BUSY\\r  \\r[OpenAI Error] Connection error\\nrefused\\n[INFO] x');"
            " print('note', file=sys.stderr); return 1",
            "([OpenAI Error] Connection error refused)",
        ),
        (
            "sys.__stderr__.write('[FATAL] no provider set\\nfix'); sys.exit(2)",
            "no provider set",
        ),
    ],
)
def test_failure_is_shown_once(tmp_path, payloads, body, shown):
    result = _run_copy(tmp_path, payloads, f"import sys\ndef main():\n    {body}\n")
    assert result.returncode != 0
    lines = take_failed_timer_lines()
    assert len(lines) == 1
    assert "check the build" in lines[0]
    assert shown in lines[0]
    assert take_failed_timer_lines() == []
    assert list(payloads.iterdir()) == []


def test_open_uag_shows_the_failure(tmp_path, payloads):
    record = {"label": "check the build", "error": "Traceback\nboom\n"}
    (payloads / f"{'a' * 32}.failed").write_text(json.dumps(record), encoding="utf-8")
    events = queue.Queue()
    service = SchedulerService(
        events, store=SchedulerStore(tmp_path / "s.sqlite3"), instance_id="open"
    )
    service._show_failed_os_timers()
    service._show_failed_os_timers()
    event = events.get_nowait()
    assert events.empty()
    assert event["kind"] == "schedule_notice"
    assert "boom" in event["text"]


def test_only_long_overdue_payloads_count_as_never_started(payloads, monkeypatch):
    def add(payload_id, due_at):
        create_scheduled_payload(
            {"on_timeout_prompt": payload_id[0], "due_at": due_at},
            payload_id=payload_id * 32,
        )

    add("a", (utc_now() + timedelta(hours=1)).isoformat())
    # Missed while the computer was off: the OS may still start it.
    add("b", (utc_now() - timedelta(days=6)).isoformat())
    add("c", (utc_now() - timedelta(days=9)).isoformat())
    add("d", "")
    # A job of ``at`` still runs when its daemon comes back.
    monkeypatch.setattr(os_failures, "_MISSED_STARTS_EXPIRE", False)
    assert take_failed_timer_lines() == []
    monkeypatch.setattr(os_failures, "_MISSED_STARTS_EXPIRE", True)
    lines = take_failed_timer_lines()
    assert len(lines) == 1
    assert ": c (" in lines[0]
    assert sorted(path.name[0] for path in payloads.iterdir()) == ["a", "b", "d"]
