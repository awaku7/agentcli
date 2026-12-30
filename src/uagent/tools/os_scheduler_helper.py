from __future__ import annotations

import csv
import ntpath
import os
import platform
import re
import shlex
import subprocess
import sys
import tempfile
import types
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from ..scheduler.os_payload import (
    create_scheduled_payload,
    delete_scheduled_payload,
    scheduled_payload_directory,
)

from ..util_tools import strip_surrogates
from .i18n_helper import make_tool_translator

_ = make_tool_translator(__file__)

_JOB_PREFIX = "uag_timer_"
_JOB_NAME_RE = re.compile(r"^uag_timer_([0-9a-f]{32})$")
_JOB_NAME_IN_TEXT_RE = re.compile(r"uag_timer_[0-9a-f]{32}")
# The at job script carries its uag job name only in the dedicated
# whole-line comment marker written by _run_at ("# {name}"). The
# ``at -c`` output also reproduces the job's environment and working
# directory before that marker, and those may legitimately contain
# another uag_timer_<hex> identifier, so the first identifier found
# anywhere in the script is not necessarily this job's name.
_AT_JOB_MARKER_RE = re.compile(r"(?m)^# (uag_timer_[0-9a-f]{32})[ \t]*\r?$")


def detect_os() -> str:
    system = platform.system().lower()
    if system in ("windows", "darwin", "linux"):
        return system
    return _("os_sched.unknown", default="unknown")


def _console_python() -> str:
    """The interpreter for the job, which is a CLI run.

    A GUI started with ``pythonw.exe`` has no standard output, and a CLI
    started the same way ends before it sends the prompt.
    """
    head, tail = ntpath.split(sys.executable)
    if tail.lower() == "pythonw.exe":
        console = ntpath.join(head, "python.exe")
        if os.path.isfile(console):
            return console
    return sys.executable


def _build_uag_argv(payload_id: str, payload_dir: str) -> list[str]:
    """Build an argv containing no prompt, arguments, or credentials."""
    return [
        _console_python(),
        # By its path: the OS starts the job without this process's import path,
        # which is all that finds a UAG run from a source folder.
        str(Path(__file__).resolve().parents[1] / "scheduled_launch.py"),
        "--scheduled-payload-id",
        payload_id,
        "--scheduled-payload-dir",
        payload_dir,
    ]


def _generate_job_name(payload_id: str | None = None) -> str:
    return _JOB_PREFIX + (payload_id or uuid.uuid4().hex)


def create_os_schedule(
    at_dt: datetime,
    message: str,
    on_timeout_prompt: str = "",
    workdir: str | None = None,
    job_name: str | None = None,
    enable_tools: list[str] | None = None,
    session_id: str = "",
    cwd: str = "",
) -> dict[str, Any]:
    """Create an OS-level scheduled task.

    Returns dict with keys: ok, job_name, message, raw_output
    """
    os_type = detect_os()
    if job_name:
        match = _JOB_NAME_RE.fullmatch(str(job_name))
        if match is None:
            return {
                "ok": False,
                "job_name": str(job_name),
                "message": "Invalid OS scheduler job name",
            }
        payload_id = match.group(1)
    else:
        payload_id = uuid.uuid4().hex
    payload_id = create_scheduled_payload(
        {
            "message": message,
            "on_timeout_prompt": on_timeout_prompt,
            "workdir": os.path.abspath(workdir) if workdir else "",
            "enable_tools": list(enable_tools or []),
            "session_id": session_id,
            "cwd": cwd,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "due_at": at_dt.isoformat(),
        },
        payload_id=payload_id,
    )
    payload_dir = scheduled_payload_directory().resolve(strict=True)
    name = _generate_job_name(payload_id)
    argv = _build_uag_argv(payload_id, str(payload_dir))

    # Convert to local time for OS scheduler (schtasks / at use local TZ).
    local_dt = at_dt.astimezone()
    try:
        if os_type == "windows":
            result = _create_windows_schedule(name, argv, local_dt)
        elif os_type in ("darwin", "linux"):
            result = _create_unix_schedule(name, argv, local_dt)
        else:
            result = {
                "ok": False,
                "job_name": name,
                "message": f"Unsupported OS: {os_type}",
            }
    except Exception as exc:
        delete_scheduled_payload(payload_id, payload_dir)
        return {"ok": False, "job_name": name, "message": str(exc)}
    if not result.get("ok"):
        delete_scheduled_payload(payload_id, payload_dir)
    result["payload_id"] = payload_id if result.get("ok") else ""
    return result


def delete_os_schedule(job_name: str) -> dict[str, Any]:
    """Delete an OS-level scheduled task and its unconsumed one-shot payload."""
    os_type = detect_os()
    if os_type == "windows":
        result = _delete_windows_schedule(job_name)
    elif os_type in ("darwin", "linux"):
        result = _delete_unix_schedule(job_name)
    else:
        return {
            "ok": False,
            "job_name": job_name,
            "message": f"Unsupported OS: {os_type}",
        }
    if result.get("ok") and str(job_name).startswith(_JOB_PREFIX):
        payload_id = str(job_name)[len(_JOB_PREFIX) :]
        try:
            delete_scheduled_payload(payload_id)
        except ValueError:
            pass
    return result


def list_os_schedules() -> list[dict[str, Any]]:
    """List all OS-level scheduled tasks created by uag."""
    os_type = detect_os()
    if os_type == "windows":
        return _list_windows_schedules()
    elif os_type in ("darwin", "linux"):
        return _list_unix_schedules()
    return []


# =====================================================================
# Windows (schtasks)
# =====================================================================


def _run_schtasks(args: list[str]) -> types.SimpleNamespace:
    result = subprocess.run(
        ["schtasks", *args], capture_output=True, text=False, shell=False, timeout=30
    )
    stdout = _decode_schtasks_output(result.stdout)
    stderr = _decode_schtasks_output(result.stderr)
    return types.SimpleNamespace(
        returncode=result.returncode, stdout=stdout, stderr=stderr
    )


def _decode_schtasks_output(data: bytes) -> str:
    for encoding in ["utf-8", "cp932", "shift_jis", "latin-1"]:
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace")


# How long a missed one-shot task may still start (the PC was off or asleep
# at the set time). The task removes itself after that.
_WINDOWS_START_WINDOW = timedelta(days=7)
# The Task Scheduler never runs a task whose start time has passed before the
# registration finishes.
_WINDOWS_MIN_LEAD = timedelta(seconds=5)

_WINDOWS_TASK_XML = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Triggers>
    <TimeTrigger>
      <StartBoundary>{start}</StartBoundary>
      <EndBoundary>{end}</EndBoundary>
      <Enabled>true</Enabled>
    </TimeTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <DeleteExpiredTaskAfter>PT0S</DeleteExpiredTaskAfter>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{command}</Command>
      <Arguments>{arguments}</Arguments>
    </Exec>
  </Actions>
</Task>
"""


def _windows_task_xml(argv: list[str], at_dt: datetime) -> str:
    """Build the definition of a one-shot task.

    The schtasks options cannot express this timer: ``/z`` needs an end
    time, an end time brings a repetition of at least one minute and ten by
    default, ``/sd`` takes the date in the format of the user's region, and
    ``/st`` drops the seconds. They also leave out running a missed task
    later and running on battery power.
    """

    def boundary(value: datetime) -> str:
        return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    start = max(at_dt, datetime.now(timezone.utc) + _WINDOWS_MIN_LEAD)
    # argv contains only the interpreter, fixed module/flag names, and a
    # validated opaque payload ID (never the prompt or workdir).
    command = escape(argv[0])
    arguments = escape(subprocess.list2cmdline(argv[1:]))
    return _WINDOWS_TASK_XML.format(
        start=boundary(start),
        end=boundary(start + _WINDOWS_START_WINDOW),
        command=command,
        arguments=arguments,
    )


def _create_windows_schedule(
    name: str, argv: list[str], at_dt: datetime
) -> dict[str, Any]:
    fd, xml_path = tempfile.mkstemp(prefix="uag_timer_", suffix=".xml")
    try:
        with os.fdopen(fd, "w", encoding="utf-16") as stream:
            stream.write(_windows_task_xml(argv, at_dt))
        result = _run_schtasks(["/create", "/tn", name, "/xml", xml_path, "/f"])
    finally:
        try:
            os.unlink(xml_path)
        except OSError:
            pass
    return {
        "ok": result.returncode == 0,
        "job_name": name,
        "raw_output": (result.stdout + result.stderr).strip(),
        "message": result.stdout.strip() or result.stderr.strip() or "OK",
    }


def forget_launched_schedule(payload_id: str) -> None:
    """Remove the Windows task that has just started this process.

    A task stays registered until its end boundary, days after it ran, and
    would still be listed as a pending timer. Removing the definition leaves
    the running process alone. Best effort: the end boundary removes it too.
    """
    if detect_os() != "windows":
        return
    try:
        _delete_windows_schedule(_generate_job_name(payload_id))
    except Exception:
        pass


def _delete_windows_schedule(name: str) -> dict[str, Any]:
    result = _run_schtasks(["/delete", "/tn", name, "/f"])
    return {
        "ok": result.returncode == 0,
        "job_name": name,
        "raw_output": (result.stdout + result.stderr).strip(),
        "message": result.stdout.strip() or result.stderr.strip() or "Deleted",
    }


def _list_windows_schedules() -> list[dict[str, Any]]:
    result = _run_schtasks(["/query", "/fo", "csv", "/v"])
    if result.returncode != 0:
        return []
    jobs: list[dict[str, Any]] = []
    for line in result.stdout.strip().split("\n"):
        if _JOB_PREFIX not in line:
            continue
        try:
            row = next(csv.reader([line]))
        except Exception:
            continue
        if len(row) < 2:
            continue
        # schtasks CSV columns are "HostName", "TaskName", ... -- the task
        # name is the second column (not the host name in the first) and
        # carries a leading backslash, e.g. "\uag_timer_<hex>".
        job_name = row[1].strip().lstrip("\\")
        if not job_name.startswith(_JOB_PREFIX):
            continue
        jobs.append({"job_name": job_name, "raw": line})
    return jobs


# =====================================================================
# Linux: systemd-run (primary) / at (fallback)
# =====================================================================


def _has_systemd() -> bool:
    try:
        r = subprocess.run(
            ["systemd-run", "--version"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return r.returncode == 0
    except Exception:
        return False


def _calc_delta_seconds(at_dt: datetime) -> int:
    now = datetime.now().astimezone()
    return max(1, int((at_dt - now).total_seconds()))


def _try_systemd_run(name: str, argv: list[str], at_dt: datetime) -> dict[str, Any]:
    if not _has_systemd():
        return {"ok": False, "job_name": name, "message": "systemd not available"}
    delta = _calc_delta_seconds(at_dt)
    try:
        proc = subprocess.run(
            [
                "systemd-run",
                "--user",
                "--unit",
                name,
                "--on-active",
                str(delta),
                "--collect",
                "--",
                *argv,
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        out = (proc.stdout + proc.stderr).strip()
        return {
            "ok": proc.returncode == 0,
            "job_name": name,
            "raw_output": out,
            "message": out or "OK",
        }
    except FileNotFoundError:
        return {"ok": False, "job_name": name, "message": "systemd-run not found"}
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "st": "tout",
            "job_name": name,
            "message": "systemd-run timed out",
        }
    except Exception as e:
        return {"ok": False, "job_name": name, "message": str(e)}


def _systemd_unit_exists(name: str) -> bool:
    """Return True when the timer or service unit for *name* is loaded."""
    for suffix in (".timer", ".service"):
        try:
            proc = subprocess.run(
                [
                    "systemctl",
                    "--user",
                    "show",
                    "--property=LoadState",
                    name + suffix,
                ],
                capture_output=True,
                text=True,
                timeout=10,
            )
        except Exception:
            continue
        if proc.returncode == 0 and proc.stdout.strip() == "LoadState=loaded":
            return True
    return False


def _delete_systemd_unit(name: str) -> dict[str, Any]:
    if not _systemd_unit_exists(name):
        return {
            "ok": False,
            "job_name": name,
            "message": f"Systemd unit {name} not found",
        }
    try:
        # Stop the timer as well as the service: stopping only the service
        # leaves a pending timer armed, and the job would still fire.
        subprocess.run(
            ["systemctl", "--user", "stop", name + ".timer"],
            capture_output=True,
            timeout=15,
        )
        subprocess.run(
            ["systemctl", "--user", "stop", name],
            capture_output=True,
            timeout=15,
        )
        subprocess.run(
            ["systemctl", "--user", "reset-failed", name + ".timer", name],
            capture_output=True,
            timeout=15,
        )
        return {"ok": True, "job_name": name, "message": f"Systemd unit {name} stopped"}
    except Exception as e:
        return {"ok": False, "job_name": name, "message": str(e)}


def _list_systemd_units() -> list[dict[str, Any]]:
    try:
        proc = subprocess.run(
            ["systemctl", "--user", "list-timers", "--all", "--no-legend"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if proc.returncode != 0:
            return []
        jobs: list[dict[str, Any]] = []
        for line in proc.stdout.strip().split("\n"):
            # list-timers columns: NEXT LEFT LAST PASSED UNIT ACTIVATES.
            # UNIT is "<name>.timer" and the last column (ACTIVATES) is
            # "<name>.service"; both share the base name returned at
            # creation time, so extract that instead of a raw column.
            match = _JOB_NAME_IN_TEXT_RE.search(line)
            if match:
                jobs.append({"job_name": match.group(0), "raw": line})
        return jobs
    except Exception:
        return []


# =====================================================================
# Unix fallback: at command (Linux / macOS)
# =====================================================================


def _is_at_available() -> bool:
    try:
        r = subprocess.run(["at", "-V"], capture_output=True, timeout=5)
        return r.returncode == 0
    except Exception:
        return False


def _is_atd_running() -> bool:
    """Return True when the atd daemon is running (Linux at fallback).

    ``at`` happily queues jobs even when atd is stopped, and those jobs
    then never run, so queueing alone is not proof of a working backend.
    """
    try:
        proc = subprocess.run(
            ["systemctl", "is-active", "atd"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if proc.returncode == 0 and proc.stdout.strip() == "active":
            return True
    except Exception:
        pass
    # Non-systemd systems (or a unit under a different name): fall back
    # to looking for the daemon process itself.
    try:
        proc = subprocess.run(
            ["pidof", "atd"], capture_output=True, text=True, timeout=5
        )
        return proc.returncode == 0
    except Exception:
        return False


def _is_atrun_enabled() -> bool:
    """Return True when the macOS atrun daemon is loaded.

    atrun ships disabled on macOS: ``at`` accepts jobs into the queue,
    but nothing ever executes them until the LaunchDaemon is loaded.
    """
    try:
        proc = subprocess.run(
            ["launchctl", "print", "system/com.apple.atrun"],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except Exception:
        return False
    if proc.returncode != 0:
        return False
    # A service disabled via ``launchctl disable`` stays printable, but
    # launchd will not run it.
    return not re.search(r"(?m)^\s*disabled\s*=\s*(?:true|1)\s*$", proc.stdout or "")


def _at_jobs() -> list[tuple[str, str, str]]:
    """List uag jobs in the at queue as (job id, job name, atq line).

    The numeric at job id is an implementation detail of the backend;
    callers identify jobs by the uag job name written into the job
    script at creation time, matching the identifier create returns.
    """
    atq = subprocess.run(["atq"], capture_output=True, text=True, timeout=15)
    if atq.returncode != 0:
        return []
    jobs: list[tuple[str, str, str]] = []
    for line in atq.stdout.splitlines():
        parts = line.split()
        if not parts:
            continue
        job_id = parts[0]
        try:
            check = subprocess.run(
                ["at", "-c", job_id],
                capture_output=True,
                text=True,
                timeout=15,
            )
        except Exception:
            continue
        if check.returncode != 0:
            continue
        match = _AT_JOB_MARKER_RE.search(check.stdout or "")
        if match:
            jobs.append((job_id, match.group(1), line))
    return jobs


def _run_at(name: str, argv: list[str], at_dt: datetime) -> dict[str, Any]:
    time_str = at_dt.strftime("%H:%M")
    date_str = at_dt.strftime("%Y-%m-%d")
    try:
        proc = subprocess.run(
            ["at", f"{time_str} {date_str}"],
            input=f"# {name}"
            + chr(10)
            + shlex.join(strip_surrogates(arg) for arg in argv)
            + chr(10),
            capture_output=True,
            text=True,
            timeout=15,
        )
        return {
            "ok": proc.returncode == 0,
            "raw_output": (proc.stdout + proc.stderr).strip(),
            "message": proc.stdout.strip() or proc.stderr.strip() or "OK",
        }
    except FileNotFoundError:
        return {
            "ok": False,
            "raw_output": "",
            "message": (
                "'at' command not found. "
                "On Linux: apt install at. "
                "On macOS: enable atrun with 'sudo launchctl load -w "
                "/System/Library/LaunchDaemons/com.apple.atrun.plist'."
            ),
        }
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "st": "tout",
            "raw_output": "",
            "message": "at command timed out",
        }
    except Exception as e:
        return {"ok": False, "raw_output": "", "message": str(e)}


def _create_unix_schedule(
    name: str, argv: list[str], at_dt: datetime
) -> dict[str, Any]:
    os_type = detect_os()
    # Linux: launch argv directly through systemd, never via ``sh -c``.
    if os_type == "linux":
        result = _try_systemd_run(name, argv, at_dt)
        if result.get("ok"):
            return result
        if not _is_at_available():
            return result
        if not _is_atd_running():
            return {
                "ok": False,
                "job_name": name,
                "message": (
                    "The 'at' fallback cannot be used because the atd "
                    "daemon is not running; the job would never run. "
                    "Start it with 'sudo systemctl enable --now atd'."
                ),
            }
    elif os_type == "darwin":
        if not _is_atrun_enabled():
            return {
                "ok": False,
                "job_name": name,
                "message": (
                    "The 'at' command cannot be used because atrun is "
                    "disabled on macOS; the job would never run. Enable "
                    "it with 'sudo launchctl load -w "
                    "/System/Library/LaunchDaemons/com.apple.atrun.plist'."
                ),
            }
    # at consumes a shell command; quote every argument using POSIX rules.
    result = _run_at(name, argv, at_dt)
    result["job_name"] = name
    return result


def _delete_unix_schedule(name: str) -> dict[str, Any]:
    # systemd (Linux primary backend): succeed only when the target unit
    # itself exists, never because some other uag unit happens to exist.
    if detect_os() == "linux" and _has_systemd():
        if _systemd_unit_exists(name):
            return _delete_systemd_unit(name)
    # at queue (Linux fallback / macOS): resolve the job name to the
    # numeric at job id, then remove that job.
    try:
        for job_id, job_name, _raw in _at_jobs():
            if job_name != name:
                continue
            removed = subprocess.run(
                ["atrm", job_id], capture_output=True, text=True, timeout=15
            )
            if removed.returncode != 0:
                return {
                    "ok": False,
                    "job_name": name,
                    "message": (
                        removed.stderr or removed.stdout or "atrm failed"
                    ).strip(),
                }
            return {
                "ok": True,
                "job_name": name,
                "message": f"Deleted at job {job_id}",
            }
        return {"ok": False, "job_name": name, "message": "Job not found"}
    except FileNotFoundError:
        return {"ok": False, "job_name": name, "message": "'at' command not found"}
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "st": "tout",
            "job_name": name,
            "message": "Command timed out",
        }
    except Exception as e:
        return {"ok": False, "job_name": name, "message": str(e)}


def _list_unix_schedules() -> list[dict[str, Any]]:
    jobs: list[dict[str, Any]] = []
    # Try systemd units on Linux
    if detect_os() == "linux" and _has_systemd():
        jobs = _list_systemd_units()
    # Also check the at queue. Report the uag job name (the identifier
    # returned at creation time), not the numeric at job id, so a listed
    # job can be passed straight back to delete.
    try:
        for _job_id, job_name, raw in _at_jobs():
            jobs.append({"job_name": job_name, "raw": raw})
    except Exception:
        pass
    return jobs
