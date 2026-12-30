"""Best-effort, user-private local process registration for UAG Admin.

Records contain only the stable instance UUID and process identity. They do
not authorize requests, process termination, or privilege escalation.
"""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
from typing import Any, Iterator

import psutil

from .instance_identity import get_instance_id
from .process_identity import process_liveness, process_start_key
from ..utils.paths import get_schedules_json_path, get_state_dir

_ENTRYPOINTS = frozenset({"cli", "gui", "web", "a2a"})


_ACTIVE: dict[str, Path] = {}

_REGISTRY_DIRNAME = "process_registry"
_OWNER_DIRNAME = "scheduler_owners"
_OWNER_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")
_RECORD_NAME_RE = re.compile(r"(\d+)-(\d+)-([a-z0-9]+)\.json")

# Entrypoints of this process that are currently registered. The owner
# record is per process, so it is marked exited only with the last one.
_REGISTERED: set[str] = set()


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
        _unregister(entrypoint, record)


def _unregister(entrypoint: str, record: Path) -> None:
    """Remove a live registry record on the normal-exit path.

    The scheduler owner record stays, marked as exited: the reclaim pass
    needs death evidence for this process at the next startup. Without
    it the owner would look unrecorded and its timers would be deleted
    instead of reclaimed.
    """
    _REGISTERED.discard(entrypoint)
    if not _REGISTERED:
        try:
            _write_owner_record(exited=True)
        except Exception:
            pass
    try:
        record.unlink(missing_ok=True)
    except OSError:
        pass


def activate_tracking(entrypoint: str) -> None:
    """Best-effort registration only *after* workdir and dotenv resolution.

    Startup may call this twice (the state directory can change once the
    dotenv files are loaded). The new record is written before the old
    one is dropped, so a running process never looks exited in between.
    """
    try:
        record = _register(entrypoint)
    except Exception:
        # Optional monitoring must not abort the agent on native Windows
        # pywintypes errors; BaseException still propagates user interrupts.
        return
    previous = _ACTIVE.get(entrypoint)
    _ACTIVE[entrypoint] = record
    if previous is not None and previous != record:
        try:
            previous.unlink(missing_ok=True)
        except OSError:
            pass


def _scheduler_instance_id() -> str:
    """Scheduler owner id for this process, or "" when unavailable.

    The scheduler instance id is what persisted timers name as their
    owner, so the owner record must carry it for a later process to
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
    # UAG Admin accepts exactly these keys and ignores any other record,
    # so scheduler data lives in the separate owner record instead.
    payload = {
        "version": 1,
        "instance_id": get_instance_id(),
        "entrypoint": entrypoint,
        "pid": pid,
        "create_time": start,
    }
    try:
        _write_owner_record()
    except Exception:
        # The registry record alone still protects this process's timers:
        # see _unidentified_process_may_be_alive.
        pass
    filename = f"{pid}-{int(start * 1_000_000)}-{entrypoint}.json"
    record = _write_record_file(directory, filename, payload)
    _REGISTERED.add(entrypoint)
    return record


def schedules_key(path: Path | None = None) -> str:
    """Opaque key of one schedules file (default: this process's own).

    The schedules file can be configured apart from the state directory,
    so owner records of several schedules files may share a directory.
    """
    target = os.path.normcase(os.path.realpath(path or get_schedules_json_path()))
    return hashlib.sha256(target.encode("utf-8", "surrogatepass")).hexdigest()


def _write_owner_record(*, exited: bool = False) -> None:
    """Write this process's scheduler owner record.

    One file per scheduler instance id, named after it, so a damaged or
    unreadable file only affects its own owner.
    """
    owner = _scheduler_instance_id()
    if not _OWNER_ID_RE.fullmatch(owner):
        return
    pid = os.getpid()
    payload = {
        "version": 1,
        "scheduler_instance_id": owner,
        "pid": pid,
        "create_time": psutil.Process(pid).create_time(),
        "start_key": process_start_key(pid),
        "schedules_key": schedules_key(),
        "exited": exited,
    }
    _write_record_file(_private_directory(_OWNER_DIRNAME), f"{owner}.json", payload)


class _RegistryScanError(Exception):
    """A registry directory could not be fully inspected."""


def _list_record_files(directory: Path) -> list[Path]:
    """List one directory's record files, sorted by name.

    Uses os.scandir directly: Path.glob swallows listing errors, so a
    directory that cannot be listed would look empty. A missing
    directory is empty; any other failure raises _RegistryScanError.
    """
    if directory.is_symlink():
        raise _RegistryScanError(f"unsafe registry directory: {directory}")
    try:
        with os.scandir(directory) as entries:
            return sorted(
                Path(entry.path) for entry in entries if entry.name.endswith(".json")
            )
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise _RegistryScanError(
            f"cannot list registry directory: {directory}"
        ) from exc


def find_scheduler_owner_record(
    scheduler_instance_id: str,
) -> dict[str, Any] | None:
    """Return the record of one scheduler owner, or None if it has none.

    A record that exists but cannot be read or parsed raises
    _RegistryScanError: callers act destructively on "no record", so a
    guess is not acceptable.
    """
    target = str(scheduler_instance_id or "").strip()
    if not _OWNER_ID_RE.fullmatch(target):
        return None
    directory = get_state_dir() / _OWNER_DIRNAME
    if directory.is_symlink():
        raise _RegistryScanError(f"unsafe registry directory: {directory}")
    path = directory / f"{target}.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise _RegistryScanError(f"cannot read owner record: {path}") from exc
    if not isinstance(payload, dict) or payload.get("scheduler_instance_id") != target:
        raise _RegistryScanError(f"invalid owner record: {path}")
    return payload


def list_scheduler_owner_record_ids() -> list[str]:
    """Scheduler instance ids that have an owner record."""
    return [path.stem for path in _list_record_files(get_state_dir() / _OWNER_DIRNAME)]


def scheduler_instance_of_process(pid: int) -> str:
    """The scheduler instance id of a running UAG process, or "".

    Only for a process that uses this process's schedules file, so a timer
    stored there for the returned id reaches it.
    """
    for owner in list_scheduler_owner_record_ids():
        try:
            record = find_scheduler_owner_record(owner)
        except _RegistryScanError:
            continue
        if (
            record is not None
            and record.get("pid") == pid
            and record.get("exited") is not True
            and record.get("schedules_key") == schedules_key()
            and process_record_is_alive(record)
        ):
            return owner
    return ""


def _unidentified_process_may_be_alive() -> bool:
    """Whether a registered UAG process may run without an owner record.

    UAG versions that predate owner records only write the registry
    record, and writing the owner record can fail. The timers of such a
    process name an owner with no evidence, so while one may be running
    an unrecorded owner must not be treated as gone. The pid and birth
    time come from the file name, so a damaged record still counts.
    """
    identified: set[int] = {os.getpid()}
    for owner in list_scheduler_owner_record_ids():
        try:
            record = find_scheduler_owner_record(owner)
        except _RegistryScanError:
            continue
        if record is not None and process_record_is_alive(record):
            identified.add(int(record["pid"]))
    for path in _list_record_files(get_state_dir() / _REGISTRY_DIRNAME):
        match = _RECORD_NAME_RE.fullmatch(path.name)
        if match is None or match.group(3) not in _ENTRYPOINTS:
            continue
        pid = int(match.group(1))
        if pid in identified:
            continue
        if process_liveness(pid, int(match.group(2)) / 1_000_000) is not False:
            return True
    return False


def scheduler_owner_confirmed_dead(
    scheduler_instance_id: str,
) -> bool | None:
    """Death evidence for one scheduler owner: True, False, or None.

    True: the owner marked its own normal exit, or its process is
    confirmed gone. False: death is not confirmed -- the process is
    alive or cannot be inspected, or the owner has no record while a
    UAG process without an owner record may be running. None: no record,
    and no running process the owner could be. _RegistryScanError
    propagates when the evidence cannot be read.
    """
    target = str(scheduler_instance_id or "").strip()
    if not target:
        return None
    record = find_scheduler_owner_record(target)
    if record is not None:
        return record.get("exited") is True or process_record_is_dead(record)
    return False if _unidentified_process_may_be_alive() else None


def forget_scheduler_owner_record(scheduler_instance_id: str) -> None:
    """Drop one scheduler owner's record. Best-effort."""
    target = str(scheduler_instance_id or "").strip()
    directory = get_state_dir() / _OWNER_DIRNAME
    if not _OWNER_ID_RE.fullmatch(target) or directory.is_symlink():
        return
    try:
        (directory / f"{target}.json").unlink(missing_ok=True)
    except OSError:
        pass


def _record_liveness(record: dict[str, Any] | None) -> bool | None:
    if not isinstance(record, dict):
        return None
    return process_liveness(
        record.get("pid") or 0,
        record.get("create_time") or 0.0,
        str(record.get("start_key") or ""),
    )


def process_record_is_alive(record: dict[str, Any] | None) -> bool:
    """Whether the process a record names is confirmed to be running."""
    return _record_liveness(record) is True


def process_record_is_dead(record: dict[str, Any] | None) -> bool:
    """Whether the process a record names is confirmed gone.

    An inspection failure confirms nothing, so it never authorizes a
    reclaim or a deletion.
    """
    return _record_liveness(record) is False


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
            _unregister(entrypoint, record)
