"""Copy a Web turn's uploads into the Room's sandbox workspace.

Web uploads are saved under ``<room base>/.uagent_web_uploads/<room>/``
and handed to the model by path.  With the sandbox on, the Room's tools
run only inside its isolated workspace and accept only workspace-
relative paths, so a host path is not readable there.  Before the turn
runs, each upload is copied into the workspace as
``attachments/<saved file name>`` through the manager's trusted
``stage_files`` path, and the attachment gains ``workspace_path`` for
the message to use instead of the host path.

Attachment dictionaries come from the browser, so only files that
really are this Room's uploads are copied: the resolved path must be a
regular file directly inside the Room's upload directory.  Anything else
is left as it was (and never copied into the sandbox).
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
from pathlib import Path
from typing import Any

WEB_UPLOAD_DIR_NAME = ".uagent_web_uploads"
WORKSPACE_DIR_NAME = "attachments"
# The upload route reduces names to these characters; it imposes no
# length limit, so any length the filesystem accepted is fine here.
_SAFE_FILE_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_WORKSPACE_NAME_MAX = 150
_UNSAFE_ROOM_CHARS = re.compile(r"[^A-Za-z0-9._-]+")


def room_upload_dir(room: Any) -> Path:
    """The Room's upload directory, named the way the upload route names it."""
    room_id = _UNSAFE_ROOM_CHARS.sub("_", str(getattr(room, "room_id", "") or ""))
    room_id = room_id.strip() or "default"
    base = os.path.abspath(str(getattr(room, "base_dir", "") or os.getcwd()))
    return Path(base) / WEB_UPLOAD_DIR_NAME / room_id


def _host_upload(item: dict[str, Any], upload_dir: Path) -> Path | None:
    raw = str(
        item.get("saved_path") or item.get("path") or item.get("file_path") or ""
    ).strip()
    if not raw:
        return None
    candidate = Path(raw)
    try:
        if candidate.parent.resolve(strict=True) != upload_dir.resolve(strict=True):
            return None
        mode = os.lstat(candidate).st_mode
    except (OSError, ValueError):  # ValueError: a NUL character in the path
        return None
    if not stat.S_ISREG(mode) or not _SAFE_FILE_RE.match(candidate.name):
        return None
    return candidate


def remember_upload_dir(room: Any, folder: str | os.PathLike[str]) -> None:
    """Record where the upload route saved a file of the Room.

    ``:cd`` moves the Room's upload directory, also between the upload of a
    file and the message that carries it.
    """
    folders = getattr(room, "_upload_dirs", None)
    if folders is None:
        folders = room._upload_dirs = set()
    folders.add(os.path.abspath(folder))


def _room_upload_dirs(room: Any) -> set[str]:
    return {str(room_upload_dir(room)), *getattr(room, "_upload_dirs", ())}


def is_own_upload(path: str | os.PathLike[str], room: Any) -> bool:
    """Whether ``path`` is a file that was uploaded to the Room."""
    item = {"saved_path": str(path)}
    return any(_host_upload(item, Path(d)) for d in _room_upload_dirs(room))


def own_uploads(attachments: Any, room: Any) -> list[dict[str, Any]]:
    """Return the attachments of a browser message that are the Room's uploads.

    The browser only names a file; the server reads it. Any other file is left
    out, and of each entry only the display fields are taken over.
    """
    if not isinstance(attachments, list):
        return []
    folders = _room_upload_dirs(room)
    accepted: list[dict[str, Any]] = []
    for item in attachments:
        host = None
        if isinstance(item, dict):
            for folder in folders:
                host = host or _host_upload(item, Path(folder))
        if host is None:
            continue
        entry = {
            key: item[key] for key in ("mime", "type") if isinstance(item.get(key), str)
        }
        name = " ".join(os.path.basename(str(item.get("name") or "")).split())
        entry["name"] = name[:255] or host.name
        entry["saved_path"] = entry["path"] = str(host)
        accepted.append(entry)
    if len(accepted) != len(attachments):
        try:
            from ..runtime.logging_setup import log_event

            log_event(
                "web.room.attachments_refused",
                refused=len(attachments) - len(accepted),
            )
        except Exception:
            pass
    return accepted


def workspace_name(saved_name: str) -> str:
    """The workspace file name for a saved upload (long names shortened).

    A long name keeps its head and its extension around a short hash of
    the full name, so different long names never collide.
    """
    if len(saved_name) <= _WORKSPACE_NAME_MAX:
        return saved_name
    digest = hashlib.sha256(saved_name.encode("utf-8")).hexdigest()[:12]
    stem, dot, suffix = saved_name.rpartition(".")
    extension = f".{suffix}" if dot and stem and len(suffix) <= 16 else ""
    head = saved_name[: _WORKSPACE_NAME_MAX - len(extension) - len(digest) - 1]
    return f"{head}_{digest}{extension}"


def stage_room_uploads(
    attachments: list[Any] | None, *, room: Any, manager: Any, scope: Any
) -> list[Any] | None:
    """Return ``attachments`` with ``workspace_path`` set on staged uploads.

    Best effort: when the manager cannot stage or staging fails, the
    attachments come back unchanged.  Items that already carry a
    ``workspace_path`` (staged by the parent process) are kept as they
    are.
    """
    if not attachments or manager is None or scope is None:
        return attachments
    stage = getattr(manager, "stage_files", None)
    if not callable(stage):
        return attachments
    upload_dir = room_upload_dir(room)
    staged: list[Any] = []
    pairs: list[tuple[str, Path]] = []
    pending: list[tuple[int, str]] = []
    for item in attachments:
        if not isinstance(item, dict) or item.get("workspace_path"):
            staged.append(item)
            continue
        host = _host_upload(item, upload_dir)
        if host is None:
            staged.append(item)
            continue
        relative = f"{WORKSPACE_DIR_NAME}/{workspace_name(host.name)}"
        pairs.append((relative, host))
        pending.append((len(staged), relative))
        staged.append(dict(item))
    if not pairs:
        return attachments
    try:
        error = stage(scope, pairs)
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
    if error:
        try:
            from ..runtime.logging_setup import log_event

            log_event("web.room.uploads_not_staged", error=str(error)[:200])
        except Exception:
            pass
        return attachments
    for index, relative in pending:
        staged[index]["workspace_path"] = relative
    return staged
