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

_REGISTRY_DIRNAME = "process_registry"
_TOMBSTONE_DIRNAME = "process_registry_tombstones"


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
        _remove_record(record)


def _remove_record(record: Path) -> None:
    """Remove a live registry record, keeping its tombstone first.

    A normal exit deletes the live record (UAG Admin's view), but the
    scheduler reclaim pass still needs death evidence for this
    process at the next startup: without it, the owner would look
    unrecorded and its timers would be deleted instead of reclaimed.
    The tombstone lives in a separate directory, so it never counts
    as a live registration.
    """
    try:
        _preserve_tombstone(record)
    except Exception:
        pass
    try:
        record.unlink(missing_ok=True)
    except OSError:
        pass


def _preserve_tombstone(record: Path) -> None:
    try:
        payload = json.loads(record.read_text(encoding="utf-8"))
    except Exception:
        return
    if not isinstance(payload, dict):
        return
    if not str(payload.get("scheduler_instance_id") or "").strip():
        return
    directory = _private_directory(_TOMBSTONE_DIRNAME)
    _write_record_file(directory, record.name, payload)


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


def _private_directory(dirname: str) -> Path:
    directory = get_state_dir() / dirname
    if directory.is_symlink():
        raise PermissionError("unsafe process registry directory")
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    if directory.is_symlink() or not directory.is_dir():
        raise PermissionError("unsafe process registry directory")
    if os.name != "nt" and directory.stat().st_mode & 0o077:
        raise PermissionError("process registry directory is not private")
    _windows_protect(directory)
    return directory


def _write_record_file(directory: Path, filename: str, payload: dict) -> Path:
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


def _register(entrypoint: str) -> Path:
    if entrypoint not in _ENTRYPOINTS:
        raise ValueError("invalid UAG entrypoint")

    directory = _private_directory(_REGISTRY_DIRNAME)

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
    return _write_record_file(directory, filename, payload)


class _RegistryScanError(Exception):
    """A registry directory could not be fully inspected."""


def _list_record_files(directory: Path, *, strict: bool = False) -> list[Path]:
    """List one registry directory's record files, sorted by name.

    Uses os.scandir directly: Path.glob suppresses listing errors
    (its selectors swallow OSError and yield nothing), so a directory
    that exists but cannot be listed would look empty. With
    ``strict``, a listing failure raises _RegistryScanError instead.
    """
    try:
        with os.scandir(directory) as entries:
            paths = [
                Path(entry.path) for entry in entries if entry.name.endswith(".json")
            ]
    except OSError:
        if strict:
            raise _RegistryScanError(f"cannot list registry directory: {directory}")
        return []
    return sorted(paths)


def _scan_owner_record(
    directory: Path, target: str, *, strict: bool = False
) -> dict[str, Any] | None:
    """Scan one registry directory for *target*'s record.

    With ``strict``, a record file that cannot be read or parsed
    raises _RegistryScanError instead of being skipped: the file
    might be the very owner's record, so "not found" would be a
    guess. Callers that act destructively on a "not found" result
    must use strict scans; lenient scans only serve lookups where a
    miss is harmless.
    """
    if directory.is_symlink() or not directory.is_dir():
        if strict and directory.is_symlink():
            raise _RegistryScanError(f"unsafe registry directory: {directory}")
        return None
    paths = _list_record_files(directory, strict=strict)
    for path in paths:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            if strict:
                raise _RegistryScanError(f"cannot read registry record: {path}")
            continue
        if not isinstance(payload, dict):
            continue
        if str(payload.get("scheduler_instance_id") or "").strip() == target:
            return payload
    return None


def find_scheduler_owner_record(
    scheduler_instance_id: str,
) -> dict[str, Any] | None:
    """Return the registry record written for one scheduler owner, if any.

    The registry has no index; records are small files, so this scans
    them. Anything unreadable is skipped: a record that cannot be read
    cannot confirm anything about its owner. Live records are scanned
    first; when none matches, the tombstones left by normal exits are
    scanned, so a cleanly exited owner still has a record.
    """
    target = str(scheduler_instance_id or "").strip()
    if not target:
        return None
    record = _scan_owner_record(get_state_dir() / _REGISTRY_DIRNAME, target)
    if record is not None:
        return record
    return _scan_owner_record(get_state_dir() / _TOMBSTONE_DIRNAME, target)


def scheduler_owner_confirmed_dead(
    scheduler_instance_id: str,
) -> bool | None:
    """Death evidence for one scheduler owner: True, False, or None.

    True means confirmed dead: either a tombstone exists (a tombstone
    is written only on the normal-exit path, and a scheduler instance
    id is per-process and never reused, so the tombstone itself is
    the evidence) or a live record's process is confirmed dead.
    False means a live record exists but death is not confirmed: the
    process is alive, or it cannot be inspected. None means there is
    no record and no tombstone — no evidence either way. When a
    registry directory cannot be fully inspected (a record file is
    unreadable), _RegistryScanError propagates instead of a guessed
    answer: the unreadable file might be this owner's record.
    """
    target = str(scheduler_instance_id or "").strip()
    if not target:
        return None
    live = _scan_owner_record(get_state_dir() / _REGISTRY_DIRNAME, target, strict=True)
    if live is not None:
        return process_record_is_dead(live)
    tombstone = _scan_owner_record(
        get_state_dir() / _TOMBSTONE_DIRNAME, target, strict=True
    )
    if tombstone is not None:
        return True
    return None


def forget_scheduler_owner_records(scheduler_instance_id: str) -> None:
    """Drop one scheduler owner's live records and tombstones.

    Called once a startup reclaim pass has finished with a confirmed
    dead owner, so its evidence does not linger or get processed
    again. Best-effort: anything unreadable or unremovable is left.
    """
    target = str(scheduler_instance_id or "").strip()
    if not target:
        return
    for dirname in (_REGISTRY_DIRNAME, _TOMBSTONE_DIRNAME):
        directory = get_state_dir() / dirname
        if directory.is_symlink() or not directory.is_dir():
            continue
        for path in _list_record_files(directory):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not isinstance(payload, dict):
                continue
            if str(payload.get("scheduler_instance_id") or "").strip() == target:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass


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


def process_record_is_dead(record: dict[str, Any] | None) -> bool:
    """Whether the process a registry record names is confirmed dead.

    Only two observations confirm death: the pid no longer names a
    process at all, or a live process with that pid has a different
    creation time (the pid was recycled). An inspection failure such
    as AccessDenied confirms nothing — the owner may still be
    running — so it must never authorize a reclaim or a deletion.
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
    except psutil.NoSuchProcess:
        return True
    except Exception:
        return False
    return abs(actual - create_time) >= 0.01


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
            # Remove only our own record; its PID + birth time is unique.
            _remove_record(record)
