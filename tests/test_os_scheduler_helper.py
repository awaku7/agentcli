from __future__ import annotations

from datetime import datetime, timedelta, timezone
import types

from uagent.scheduler.os_payload import (
    consume_scheduled_payload,
    create_scheduled_payload,
    scheduled_payload_directory,
)
from uagent.tools import os_scheduler_helper as os_scheduler

HEX_A = "a" * 32
HEX_B = "b" * 32
NAME_A = f"uag_timer_{HEX_A}"
NAME_B = f"uag_timer_{HEX_B}"
ARGV = ["/usr/bin/python3", "-m", "uagent", "--scheduled-payload-id", HEX_A]


def _result(returncode=0, stdout="", stderr=""):
    return types.SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


class RunStub:
    """Dispatching stand-in for subprocess.run, keyed by argv prefixes."""

    def __init__(self):
        self.calls: list[list[str]] = []
        self._rules: list[tuple[object, object]] = []

    def when(self, match, result):
        self._rules.append((match, result))
        return self

    def __call__(self, args, **kwargs):
        argv = [str(a) for a in args]
        self.calls.append(argv)
        for match, result in self._rules:
            if callable(match):
                if match(argv):
                    return result(argv, kwargs) if callable(result) else result
            elif argv[: len(match)] == list(match):
                return result(argv, kwargs) if callable(result) else result
        raise AssertionError(f"unexpected command: {argv}")

    def called_with(self, prefix: list[str]) -> bool:
        return any(c[: len(prefix)] == prefix for c in self.calls)


def _future() -> datetime:
    return datetime.now(timezone.utc) + timedelta(minutes=5)


def _at_script(name: str) -> str:
    return (
        "#!/bin/sh\n"
        "# atrun uid=1000 gid=1000\n"
        "# mail user 0\n"
        "umask 22\n"
        "PWD=/home/user; export PWD\n"
        f"# {name}\n"
        f"/usr/bin/python3 -m uagent --scheduled-payload-id {name[len('uag_timer_'):]}"
        " --scheduled-payload-dir /tmp/state/scheduled_payloads\n"
    )


ATQ_OUTPUT = (
    "3\tFri Dec 18 08:00:00 2026 a user\n"
    "5\tFri Dec 18 09:00:00 2026 a user\n"
    "7\tFri Dec 18 10:00:00 2026 a user\n"
)


def _at_queue_stub() -> RunStub:
    scripts = {"3": _at_script(NAME_A), "5": _at_script(NAME_B), "7": "echo hello\n"}
    stub = RunStub()
    stub.when(["atq"], _result(0, stdout=ATQ_OUTPUT))
    stub.when(
        lambda argv: argv[:2] == ["at", "-c"],
        lambda argv, kwargs: _result(0, stdout=scripts[argv[2]]),
    )
    return stub


# ---------------------------------------------------------------------
# macOS: atrun prerequisite
# ---------------------------------------------------------------------


def test_macos_create_fails_when_atrun_not_loaded(monkeypatch):
    monkeypatch.setattr(os_scheduler, "detect_os", lambda: "darwin")
    stub = RunStub()
    stub.when(
        ["launchctl", "print"],
        _result(113, stderr='Could not find service "com.apple.atrun"'),
    )
    monkeypatch.setattr(os_scheduler.subprocess, "run", stub)

    result = os_scheduler._create_unix_schedule(NAME_A, ARGV, _future())

    assert result["ok"] is False
    assert "atrun" in result["message"]
    # The job must not be queued: `at` would accept it but never run it.
    assert not any(c[0] == "at" for c in stub.calls)


def test_macos_create_fails_when_atrun_disabled(monkeypatch):
    monkeypatch.setattr(os_scheduler, "detect_os", lambda: "darwin")
    print_output = (
        "system/com.apple.atrun = {\n"
        "\tactive count = 0\n"
        "\tpath = /System/Library/LaunchDaemons/com.apple.atrun.plist\n"
        "\ttype = LaunchDaemon\n"
        "\tstate = not running\n"
        "\tdisabled = true\n"
        "}\n"
    )
    stub = RunStub()
    stub.when(["launchctl", "print"], _result(0, stdout=print_output))
    monkeypatch.setattr(os_scheduler.subprocess, "run", stub)

    result = os_scheduler._create_unix_schedule(NAME_A, ARGV, _future())

    assert result["ok"] is False
    assert "atrun" in result["message"]
    assert not any(c[0] == "at" for c in stub.calls)


def test_macos_create_uses_at_when_atrun_enabled(monkeypatch):
    monkeypatch.setattr(os_scheduler, "detect_os", lambda: "darwin")
    print_output = (
        "system/com.apple.atrun = {\n"
        "\tactive count = 0\n"
        "\tpath = /System/Library/LaunchDaemons/com.apple.atrun.plist\n"
        "\ttype = LaunchDaemon\n"
        "\tstate = not running\n"
        "}\n"
    )
    stub = RunStub()
    stub.when(["launchctl", "print"], _result(0, stdout=print_output))
    captured = {}

    def fake_at(argv, kwargs):
        captured.update(argv=argv, input=kwargs.get("input", ""))
        return _result(0, stderr="job 3 at Fri Dec 18 08:00:00 2026")

    stub.when(lambda argv: argv[0] == "at", fake_at)
    monkeypatch.setattr(os_scheduler.subprocess, "run", stub)

    result = os_scheduler._create_unix_schedule(NAME_A, ARGV, _future())

    assert result["ok"] is True
    assert result["job_name"] == NAME_A
    assert captured["input"].startswith(f"# {NAME_A}\n")


def test_macos_create_failure_removes_payload(monkeypatch, tmp_path):
    monkeypatch.setenv("UAGENT_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(os_scheduler, "detect_os", lambda: "darwin")
    stub = RunStub()
    stub.when(
        ["launchctl", "print"],
        _result(113, stderr='Could not find service "com.apple.atrun"'),
    )
    monkeypatch.setattr(os_scheduler.subprocess, "run", stub)

    result = os_scheduler.create_os_schedule(at_dt=_future(), message="notice")

    assert result["ok"] is False
    assert result["payload_id"] == ""
    payload_dir = scheduled_payload_directory()
    assert list(payload_dir.glob("*.json")) == []


# ---------------------------------------------------------------------
# Linux: atd prerequisite on the at fallback
# ---------------------------------------------------------------------


def _linux_at_fallback_stub(atd_rules) -> RunStub:
    stub = RunStub()
    stub.when(["systemd-run", "--version"], _result(0, stdout="systemd 255"))
    stub.when(
        ["systemd-run", "--user"],
        _result(1, stderr="Failed to connect to bus: No medium found"),
    )
    stub.when(["at", "-V"], _result(0, stderr="at version 3.2.1"))
    for match, result in atd_rules:
        stub.when(match, result)
    return stub


def test_linux_create_fails_when_atd_stopped(monkeypatch):
    monkeypatch.setattr(os_scheduler, "detect_os", lambda: "linux")
    stub = _linux_at_fallback_stub(
        [
            (["systemctl", "is-active", "atd"], _result(3, stdout="inactive\n")),
            (["pidof", "atd"], _result(1)),
        ]
    )
    monkeypatch.setattr(os_scheduler.subprocess, "run", stub)

    result = os_scheduler._create_unix_schedule(NAME_A, ARGV, _future())

    assert result["ok"] is False
    assert "atd" in result["message"]
    # Only the `at -V` availability probe may run; no job may be queued.
    assert not any(c[0] == "at" and c[1] != "-V" for c in stub.calls)


def test_linux_create_uses_at_when_atd_active_via_systemctl(monkeypatch):
    monkeypatch.setattr(os_scheduler, "detect_os", lambda: "linux")
    stub = _linux_at_fallback_stub(
        [(["systemctl", "is-active", "atd"], _result(0, stdout="active\n"))]
    )
    stub.when(
        lambda argv: argv[0] == "at" and argv[1] != "-V",
        _result(0, stderr="job 3 at Fri Dec 18 08:00:00 2026"),
    )
    monkeypatch.setattr(os_scheduler.subprocess, "run", stub)

    result = os_scheduler._create_unix_schedule(NAME_A, ARGV, _future())

    assert result["ok"] is True
    assert result["job_name"] == NAME_A


def test_linux_create_uses_at_when_atd_found_by_pidof(monkeypatch):
    monkeypatch.setattr(os_scheduler, "detect_os", lambda: "linux")
    stub = _linux_at_fallback_stub(
        [
            (["systemctl", "is-active", "atd"], _result(3, stdout="inactive\n")),
            (["pidof", "atd"], _result(0, stdout="1234\n")),
        ]
    )
    stub.when(
        lambda argv: argv[0] == "at" and argv[1] != "-V",
        _result(0, stderr="job 3 at Fri Dec 18 08:00:00 2026"),
    )
    monkeypatch.setattr(os_scheduler.subprocess, "run", stub)

    result = os_scheduler._create_unix_schedule(NAME_A, ARGV, _future())

    assert result["ok"] is True


def test_linux_systemd_success_skips_at_prerequisites(monkeypatch):
    monkeypatch.setattr(os_scheduler, "detect_os", lambda: "linux")
    stub = RunStub()
    stub.when(["systemd-run", "--version"], _result(0, stdout="systemd 255"))
    stub.when(["systemd-run", "--user"], _result(0, stderr="Running as unit: x"))
    monkeypatch.setattr(os_scheduler.subprocess, "run", stub)

    result = os_scheduler._create_unix_schedule(NAME_A, ARGV, _future())

    assert result["ok"] is True
    assert not any(c[0] in ("at", "pidof", "launchctl") for c in stub.calls)
    assert not stub.called_with(["systemctl", "is-active"])


# ---------------------------------------------------------------------
# at backend: identifier alignment between create / list / delete
# ---------------------------------------------------------------------


def test_at_list_returns_job_names_not_numeric_ids(monkeypatch):
    monkeypatch.setattr(os_scheduler, "detect_os", lambda: "darwin")
    monkeypatch.setattr(os_scheduler.subprocess, "run", _at_queue_stub())

    jobs = os_scheduler.list_os_schedules()

    assert [j["job_name"] for j in jobs] == [NAME_A, NAME_B]


def test_at_delete_resolves_name_to_numeric_id(monkeypatch, tmp_path):
    monkeypatch.setenv("UAGENT_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(os_scheduler, "detect_os", lambda: "darwin")
    create_scheduled_payload({"message": "notice"}, payload_id=HEX_A)
    stub = _at_queue_stub()
    stub.when(["atrm"], _result(0))
    monkeypatch.setattr(os_scheduler.subprocess, "run", stub)

    result = os_scheduler.delete_os_schedule(NAME_A)

    assert result["ok"] is True
    assert stub.called_with(["atrm", "3"])
    # The payload file follows the same identifier and is removed too.
    payload_dir = scheduled_payload_directory()
    assert list(payload_dir.glob("*.json")) == []
    try:
        consume_scheduled_payload(HEX_A, str(payload_dir))
    except ValueError:
        pass
    else:  # pragma: no cover
        raise AssertionError("payload should have been deleted")


def _at_script_with_env_decoy() -> str:
    # ``at -c`` reproduces the job's environment and working directory
    # before the script body, so an identifier there precedes the real
    # "# {name}" marker and must not be taken as the job's name.
    return (
        "#!/bin/sh\n"
        "# atrun uid=1000 gid=1000\n"
        "# mail user 0\n"
        "umask 22\n"
        f"DECOY={NAME_B}; export DECOY\n"
        f"PWD=/home/{NAME_B}; export PWD\n"
        f"# {NAME_A}\n"
        f"/usr/bin/python3 -m uagent --scheduled-payload-id {HEX_A}"
        " --scheduled-payload-dir /tmp/state/scheduled_payloads\n"
    )


def _at_decoy_queue_stub() -> RunStub:
    stub = RunStub()
    stub.when(["atq"], _result(0, stdout="3\tFri Dec 18 08:00:00 2026 a user\n"))
    stub.when(
        lambda argv: argv[:2] == ["at", "-c"],
        _result(0, stdout=_at_script_with_env_decoy()),
    )
    return stub


def test_at_list_ignores_identifier_in_environment_before_marker(monkeypatch):
    monkeypatch.setattr(os_scheduler, "detect_os", lambda: "darwin")
    monkeypatch.setattr(os_scheduler.subprocess, "run", _at_decoy_queue_stub())

    jobs = os_scheduler.list_os_schedules()

    assert [j["job_name"] for j in jobs] == [NAME_A]


def test_at_delete_ignores_identifier_in_environment_before_marker(monkeypatch):
    monkeypatch.setattr(os_scheduler, "detect_os", lambda: "darwin")
    stub = _at_decoy_queue_stub()
    stub.when(["atrm"], _result(0))
    monkeypatch.setattr(os_scheduler.subprocess, "run", stub)

    result = os_scheduler._delete_unix_schedule(NAME_A)

    assert result["ok"] is True
    assert stub.called_with(["atrm", "3"])


def test_at_delete_decoy_identifier_in_environment_fails(monkeypatch):
    monkeypatch.setattr(os_scheduler, "detect_os", lambda: "darwin")
    stub = _at_decoy_queue_stub()
    stub.when(["atrm"], _result(0))
    monkeypatch.setattr(os_scheduler.subprocess, "run", stub)

    result = os_scheduler._delete_unix_schedule(NAME_B)

    assert result["ok"] is False
    assert not stub.called_with(["atrm"])


def test_at_delete_unknown_name_fails(monkeypatch):
    monkeypatch.setattr(os_scheduler, "detect_os", lambda: "darwin")
    stub = _at_queue_stub()
    stub.when(["atrm"], _result(0))
    monkeypatch.setattr(os_scheduler.subprocess, "run", stub)

    result = os_scheduler._delete_unix_schedule(f"uag_timer_{'c' * 32}")

    assert result["ok"] is False
    assert not stub.called_with(["atrm"])


# ---------------------------------------------------------------------
# systemd backend: list column and delete existence
# ---------------------------------------------------------------------

LIST_TIMERS_OUTPUT = (
    "Fri 2026-12-18 07:10:00 JST 2min 15s Thu 2026-12-17 22:03:00 JST "
    f"9h 5min ago {NAME_A}.timer {NAME_A}.service\n"
    "Sat 2026-12-19 01:00:00 JST 17h Thu 2026-12-17 20:00:00 JST "
    "11h ago other-task.timer other-task.service\n"
)


def test_systemd_list_extracts_base_name_from_unit_column(monkeypatch):
    monkeypatch.setattr(os_scheduler, "detect_os", lambda: "linux")
    stub = RunStub()
    stub.when(
        ["systemctl", "--user", "list-timers"],
        _result(0, stdout=LIST_TIMERS_OUTPUT),
    )
    monkeypatch.setattr(os_scheduler.subprocess, "run", stub)

    jobs = os_scheduler._list_systemd_units()

    assert [j["job_name"] for j in jobs] == [NAME_A]


def _systemd_delete_stub(exists: bool) -> RunStub:
    stub = RunStub()
    stub.when(["systemd-run", "--version"], _result(0, stdout="systemd 255"))
    if exists:
        stub.when(
            ["systemctl", "--user", "show"],
            _result(0, stdout="LoadState=loaded\n"),
        )
    else:
        stub.when(
            ["systemctl", "--user", "show"],
            _result(1, stderr="Unit could not be found."),
        )
    stub.when(["systemctl", "--user", "stop"], _result(0))
    stub.when(["systemctl", "--user", "reset-failed"], _result(0))
    stub.when(["atq"], _result(0, stdout=""))
    return stub


def test_systemd_delete_existing_unit_stops_timer_and_service(monkeypatch):
    monkeypatch.setattr(os_scheduler, "detect_os", lambda: "linux")
    stub = _systemd_delete_stub(exists=True)
    monkeypatch.setattr(os_scheduler.subprocess, "run", stub)

    result = os_scheduler._delete_unix_schedule(NAME_A)

    assert result["ok"] is True
    assert stub.called_with(["systemctl", "--user", "stop", f"{NAME_A}.timer"])
    assert stub.called_with(["systemctl", "--user", "stop", NAME_A])


def test_systemd_delete_missing_unit_fails_without_stopping(monkeypatch):
    monkeypatch.setattr(os_scheduler, "detect_os", lambda: "linux")
    stub = _systemd_delete_stub(exists=False)
    monkeypatch.setattr(os_scheduler.subprocess, "run", stub)

    result = os_scheduler._delete_unix_schedule(NAME_A)

    assert result["ok"] is False
    assert not stub.called_with(["systemctl", "--user", "stop"])


def test_systemd_delete_does_not_succeed_via_other_units(monkeypatch):
    # Another uag timer exists, but the requested one does not: delete
    # must fail rather than report success off the other unit's presence.
    monkeypatch.setattr(os_scheduler, "detect_os", lambda: "linux")
    stub = _systemd_delete_stub(exists=False)
    stub.when(
        ["systemctl", "--user", "list-timers"],
        _result(0, stdout=LIST_TIMERS_OUTPUT),
    )
    monkeypatch.setattr(os_scheduler.subprocess, "run", stub)

    result = os_scheduler._delete_unix_schedule(f"uag_timer_{'c' * 32}")

    assert result["ok"] is False


# ---------------------------------------------------------------------
# Windows backend: TaskName column
# ---------------------------------------------------------------------

SCHTASKS_CSV = (
    '"HostName","TaskName","Next Run Time","Status","Logon Mode",'
    '"Last Run Time","Last Result","Author","Task To Run","Start In",'
    '"Comment","Scheduled Task State"\n'
    f'"DESKTOP-TEST","\\{NAME_A}","2026/12/18 7:10:00","Ready",'
    '"Interactive only","2026/12/17 22:00:00","0","DESKTOP-TEST\\user",'
    '"python -m uagent","C:\\work","At logon time","Enabled"\n'
    '"DESKTOP-TEST","\\Microsoft\\Windows\\UpdateOrchestrator\\Reboot",'
    '"N/A","Ready","Interactive only","2026/12/17 20:00:00","0",'
    '"Microsoft","reboot.exe","","","Enabled"\n'
)


def test_windows_list_uses_taskname_column(monkeypatch):
    def fake_schtasks(args):
        return types.SimpleNamespace(returncode=0, stdout=SCHTASKS_CSV, stderr="")

    monkeypatch.setattr(os_scheduler, "_run_schtasks", fake_schtasks)

    jobs = os_scheduler._list_windows_schedules()

    assert [j["job_name"] for j in jobs] == [NAME_A]
