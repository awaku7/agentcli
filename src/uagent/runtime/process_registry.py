"""Best-effort, user-private local process registration for UAG Admin.

Records contain only the stable instance UUID and process identity. They do
not authorize requests, process termination, or privilege escalation.
"""

from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import secrets
from typing import Any, Iterator

import psutil

from .instance_identity import get_instance_id
from ..utils.paths import get_state_dir

_ENTRYPOINTS = frozenset({"cli", "gui", "web", "a2a"})


_ACTIVE: dict[str, Path] = {}


def _windows_protect(path: Path) -> None:
    """Enforce an owner-only protected DACL before storing any process record."""
    if os.name != "nt":
        return
    import win32api
    import win32con
    import win32security

    token = win32security.OpenProcessToken(
        win32api.GetCurrentProcess(), win32con.TOKEN_QUERY
    )
    sid = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
    dacl = win32security.ACL()
    dacl.AddAccessAllowedAce(win32security.ACL_REVISION, win32con.GENERIC_ALL, sid)
    descriptor = win32security.SECURITY_DESCRIPTOR()
    descriptor.SetSecurityDescriptorOwner(sid, False)
    descriptor.SetSecurityDescriptorDacl(True, dacl, False)
    descriptor.SetSecurityDescriptorControl(
        win32security.SE_DACL_PROTECTED, win32security.SE_DACL_PROTECTED
    )
    win32security.SetFileSecurity(
        str(path),
        win32security.OWNER_SECURITY_INFORMATION
        | win32security.DACL_SECURITY_INFORMATION,
        descriptor,
    )

    actual = win32security.GetFileSecurity(
        str(path),
        win32security.OWNER_SECURITY_INFORMATION
        | win32security.DACL_SECURITY_INFORMATION,
    )
    control, _ = actual.GetSecurityDescriptorControl()
    actual_acl = actual.GetSecurityDescriptorDacl()
    if (
        actual.GetSecurityDescriptorOwner() != sid
        or not control & win32security.SE_DACL_PROTECTED
        or actual_acl is None
        or actual_acl.GetAceCount() != 1
    ):
        raise PermissionError("UAG process registry Windows ACL is not private")
    ace = actual_acl.GetAce(0)
    if (
        ace[0][0] != win32security.ACCESS_ALLOWED_ACE_TYPE
        or ace[0][1] != 0
        or ace[2] != sid
    ):
        raise PermissionError("UAG process registry DACL is not owner-only")


def clear_tracking(entrypoint: str) -> None:
    record = _ACTIVE.pop(entrypoint, None)
    if record is not None:
        try:
            record.unlink(missing_ok=True)
        except OSError:
            pass


def activate_tracking(entrypoint: str) -> None:
    """Best-effort registration only *after* workdir and dotenv resolution."""
    clear_tracking(entrypoint)
    try:
        _ACTIVE[entrypoint] = _register(entrypoint)
    except Exception:
        # Optional monitoring must not abort the agent on native Windows
        # pywintypes errors; BaseException still propagates user interrupts.
        pass


def _scheduler_instance_id() -> str:
    """Scheduler owner id for this process, or "" when unavailable.

    The scheduler instance id is what persisted timers name as their
    owner, so the registry record must carry it for a later process to
    confirm whether that owner is still alive. Registration stays
    best-effort: a missing scheduler id only means this process's
    timers cannot be reclaimed after it dies.
    """
    try:
        from ..scheduler.identity import scheduler_instance_id

        return str(scheduler_instance_id() or "")
    except Exception:
        return ""


def _register(entrypoint: str) -> Path:
    if entrypoint not in _ENTRYPOINTS:
        raise ValueError("invalid UAG entrypoint")

    directory = get_state_dir() / "process_registry"
    if directory.is_symlink():
        raise PermissionError("unsafe process registry directory")
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    if directory.is_symlink() or not directory.is_dir():
        raise PermissionError("unsafe process registry directory")
    if os.name != "nt" and directory.stat().st_mode & 0o077:
        raise PermissionError("process registry directory is not private")
    _windows_protect(directory)

    pid = os.getpid()
    start = psutil.Process(pid).create_time()
    identity = get_instance_id()
    payload = {
        "version": 1,
        "instance_id": identity,
        "scheduler_instance_id": _scheduler_instance_id(),
        "entrypoint": entrypoint,
        "pid": pid,
        "create_time": start,
    }
    filename = f"{pid}-{int(start * 1_000_000)}-{entrypoint}.json"
    target = directory / filename
    pending = directory / f".{filename}.{secrets.token_hex(8)}.tmp"
    descriptor = os.open(str(pending), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            json.dump(payload, output, ensure_ascii=True, separators=(",", ":"))
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        _windows_protect(pending)
        os.replace(pending, target)
    finally:
        pending.unlink(missing_ok=True)
    return target


def find_scheduler_owner_record(
    scheduler_instance_id: str,
) -> dict[str, Any] | None:
    """Return the registry record written for one scheduler owner, if any.

    The registry has no index; records are small files, so this scans
    them. Anything unreadable is skipped: a record that cannot be read
    cannot confirm anything about its owner.
    """
    target = str(scheduler_instance_id or "").strip()
    if not target:
        return None
    directory = get_state_dir() / "process_registry"
    if directory.is_symlink() or not directory.is_dir():
        return None
    try:
        paths = sorted(directory.glob("*.json"))
    except OSError:
        return None
    for path in paths:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(payload, dict):
            continue
        if str(payload.get("scheduler_instance_id") or "").strip() == target:
            return payload
    return None


def process_record_is_alive(record: dict[str, Any] | None) -> bool:
    """Whether the process a registry record names is still that process.

    The pid alone is not enough: pids are reused. The record's process
    creation time must also match the live process with that pid, so a
    new process that recycled the pid does not count as the owner.
    """
    if not isinstance(record, dict):
        return False
    try:
        pid = int(record.get("pid") or 0)
        create_time = float(record.get("create_time") or 0.0)
    except (TypeError, ValueError):
        return False
    if pid <= 0 or create_time <= 0.0:
        return False
    try:
        actual = psutil.Process(pid).create_time()
    except Exception:
        return False
    return abs(actual - create_time) < 0.01


@contextmanager
def tracked_process(entrypoint: str) -> Iterator[None]:
    """Register one running entrypoint without disrupting UAG if unavailable."""
    record = None
    try:
        record = _register(entrypoint)
    except Exception:
        # Optional monitoring must not abort the agent on native Windows
        # pywintypes errors; BaseException still propagates user interrupts.
        pass

    try:
        yield
    finally:
        if record is not None:
            try:
                # Remove only our own record; its PID + birth time is unique.
                record.unlink(missing_ok=True)
            except OSError:
                pass
