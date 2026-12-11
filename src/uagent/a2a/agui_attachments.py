"""Attachments on an AG-UI run (``POST /agui/run`` ``attachments``).

A client sends ``[{name?, mediaType, data}]`` with ``data`` base64.
Images and other files share the shape.  This module validates the
declaration, then turns it into what the engine consumes:

- images ride as ``image_url`` content parts plus the message's
  ``attachments`` list (``{type, mime, name, data_url}``), the same
  shape the Web UI path builds, so every provider sees them the way
  it already does for Web uploads;
- every attachment is also saved under the server's working
  directory (``.uagent_agui_uploads/<taskId>/``), and each turn of the
  thread copies the thread's saved files into its isolated tool
  workspace (``attachments/<taskId>/…``, see
  ``MxcSessionManager.stage_files``).  The message gives that
  workspace-relative path, so the model can process the file with the
  sandbox tools (``read_file``, ``archive_ops``, ``python_exec`` …) —
  native file input per model is a later step (#680);
- text files (``text/*`` and the common structured text types that
  decode as UTF-8) are also inlined into the message text.

The stored input message keeps only metadata (name, media type,
size, saved path) under ``metadata.aguiAttachments``; the bytes live
in the saved file.  Follow-up turns replay that metadata as a note in
the user text, so later turns still know the file and where it is.
A task's upload directory is removed once the task is no longer in
the store (session deletion, retention sweep).
"""

from __future__ import annotations

import base64
import binascii
import os
import re
import shutil
import stat
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable

MAX_ATTACHMENTS = 8
MAX_TOTAL_BYTES = 10 * 1024 * 1024
NAME_MAX_CHARS = 255
MEDIA_TYPE_MAX_CHARS = 127
INLINE_TEXT_MAX_CHARS = 100_000
UPLOAD_DIR_NAME = ".uagent_agui_uploads"
WORKSPACE_DIR_NAME = "attachments"
_WORKSPACE_PATH_RE = re.compile(
    r"^attachments/(?P<task>[A-Za-z0-9-]{1,64})/(?P<file>[0-9]{2}_[A-Za-z0-9._-]{1,120})$"
)
ORPHAN_MIN_AGE_SECONDS = 600.0
_TASK_DIR_RE = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_UNSAFE_NAME_CHARS = re.compile(r"[^A-Za-z0-9._-]+")

_MEDIA_TYPE_RE = re.compile(r"^[A-Za-z0-9][\w.+-]*/[A-Za-z0-9][\w.+-]*$")
_TEXT_MEDIA_TYPES = frozenset(
    {
        "application/json",
        "application/xml",
        "application/yaml",
        "application/x-yaml",
        "application/toml",
        "application/javascript",
        "application/x-javascript",
        "application/x-sh",
        "application/sql",
        "application/csv",
        "application/x-ndjson",
    }
)


class AttachmentError(ValueError):
    """A malformed ``attachments`` declaration (the run is rejected)."""


@dataclass(frozen=True)
class Attachment:
    name: str
    media_type: str
    data: bytes
    # Workspace-relative path (attachments/<taskId>/NN_name) once saved.
    path: str | None = None

    @property
    def is_image(self) -> bool:
        return self.media_type.startswith("image/")

    def text(self) -> str | None:
        """The decoded text of a text-like file, or None."""
        mt = self.media_type
        if not (
            mt.startswith("text/")
            or mt in _TEXT_MEDIA_TYPES
            or mt.endswith("+json")
            or mt.endswith("+xml")
        ):
            return None
        try:
            return self.data.decode("utf-8")
        except UnicodeDecodeError:
            return None

    def metadata(self) -> dict[str, Any]:
        meta: dict[str, Any] = {
            "name": self.name,
            "mediaType": self.media_type,
            "size": len(self.data),
        }
        if self.path:
            meta["path"] = self.path
        return meta


def parse_attachments(raw: Any) -> list[Attachment]:
    """Validate a run's ``attachments`` field; raise AttachmentError."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise AttachmentError("attachments must be a list")
    if len(raw) > MAX_ATTACHMENTS:
        raise AttachmentError(f"at most {MAX_ATTACHMENTS} attachments may be sent")
    items: list[Attachment] = []
    total = 0
    for index, entry in enumerate(raw):
        if not isinstance(entry, dict):
            raise AttachmentError("each attachment must be an object")
        unknown = set(entry) - {"name", "mediaType", "data"}
        if unknown:
            raise AttachmentError(
                f"attachment has unknown fields: {', '.join(sorted(unknown))}"
            )
        media_type = entry.get("mediaType")
        if not isinstance(media_type, str) or not media_type:
            raise AttachmentError("attachment mediaType must be a non-empty string")
        media_type = media_type.strip().lower()
        if len(media_type) > MEDIA_TYPE_MAX_CHARS or not _MEDIA_TYPE_RE.match(
            media_type
        ):
            raise AttachmentError("attachment mediaType must look like type/subtype")
        name = entry.get("name")
        if name is None:
            name = f"attachment-{index + 1}"
        if not isinstance(name, str):
            raise AttachmentError("attachment name must be a string")
        name = name.strip() or f"attachment-{index + 1}"
        if len(name) > NAME_MAX_CHARS or any(ord(ch) < 32 for ch in name):
            raise AttachmentError(
                f"attachment name must be at most {NAME_MAX_CHARS} printable characters"
            )
        data = entry.get("data")
        if not isinstance(data, str):
            raise AttachmentError("attachment data must be a base64 string")
        # Reject an oversized body before decoding it: longer than the
        # base64 length of MAX_TOTAL_BYTES (padding included).
        if len(data) > ((MAX_TOTAL_BYTES + 2) // 3) * 4:
            raise AttachmentError(
                f"attachments may total at most {MAX_TOTAL_BYTES} bytes"
            )
        try:
            decoded = base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError):
            raise AttachmentError("attachment data is not valid base64") from None
        total += len(decoded)
        if total > MAX_TOTAL_BYTES:
            raise AttachmentError(
                f"attachments may total at most {MAX_TOTAL_BYTES} bytes"
            )
        items.append(Attachment(name=name, media_type=media_type, data=decoded))
    return items


def upload_root(workdir: str | os.PathLike[str]) -> Path:
    return Path(workdir) / UPLOAD_DIR_NAME


def save_attachments(
    items: list[Attachment], workdir: str | os.PathLike[str], task_id: str
) -> list[Attachment]:
    """Write ``items`` under ``<workdir>/.uagent_agui_uploads/<task_id>/``.

    Returns the items with ``path`` set to the workspace-relative path
    the turn's tools will see (``attachments/<task_id>/NN_name``).  File names are the
    attachment's name reduced to safe characters, prefixed with its
    position so two attachments never collide.  On a write error the
    task's directory is removed again and the error propagates.
    """
    if not items:
        return []
    if not _TASK_DIR_RE.match(task_id):
        raise ValueError("task id is not a safe directory name")
    task_dir = upload_root(workdir) / task_id
    task_dir.mkdir(parents=True, exist_ok=False)
    saved: list[Attachment] = []
    try:
        for index, item in enumerate(items, start=1):
            safe = _UNSAFE_NAME_CHARS.sub("_", item.name).strip("._") or "attachment"
            file_name = f"{index:02d}_{safe[:120]}"
            with open(task_dir / file_name, "xb") as handle:
                handle.write(item.data)
            saved.append(
                replace(item, path=f"{WORKSPACE_DIR_NAME}/{task_id}/{file_name}")
            )
    except BaseException:
        shutil.rmtree(task_dir, ignore_errors=True)
        raise
    return saved


def workspace_files(
    metadata: list[dict[str, Any]], workdir: str | os.PathLike[str]
) -> list[tuple[str, str]]:
    """(workspace path, host file) for stored attachments still on disk.

    Only paths of the shape this module writes are accepted, and the
    host file must be a regular file (not a symlink) under the upload
    root, so stored metadata can never name another host file.
    """
    root = upload_root(workdir)
    pairs: list[tuple[str, str]] = []
    seen: set[str] = set()
    for item in metadata:
        if not isinstance(item, dict):
            continue
        path = item.get("path")
        if not isinstance(path, str) or path in seen:
            continue
        match = _WORKSPACE_PATH_RE.match(path)
        if match is None:
            continue
        host = root / match.group("task") / match.group("file")
        try:
            mode = os.lstat(host).st_mode
        except OSError:
            continue
        if not stat.S_ISREG(mode):
            continue
        seen.add(path)
        pairs.append((path, str(host)))
    return pairs


def discard_uploads(workdir: str | os.PathLike[str], task_id: str) -> None:
    """Remove one task's upload directory (a run rejected after saving)."""
    if not _TASK_DIR_RE.match(task_id):
        return
    shutil.rmtree(upload_root(workdir) / task_id, ignore_errors=True)


def sweep_orphan_uploads(
    workdir: str | os.PathLike[str],
    task_exists: Callable[[str], bool],
    *,
    min_age_seconds: float = ORPHAN_MIN_AGE_SECONDS,
) -> int:
    """Remove upload directories whose task is no longer stored.

    Only plain directories with task-id-shaped names directly under
    the upload root are considered; symlinks are never followed.  A
    directory younger than ``min_age_seconds`` is left alone: a run
    saves its files just before its task record is created, and a
    sweep in between must not take them.  Returns how many
    directories were removed.
    """
    now = time.time()
    root = upload_root(workdir)
    try:
        entries = list(os.scandir(root))
    except OSError:
        return 0
    removed = 0
    for entry in entries:
        if not _TASK_DIR_RE.match(entry.name):
            continue
        try:
            mode = entry.stat(follow_symlinks=False).st_mode
        except OSError:
            continue
        if not stat.S_ISDIR(mode):
            continue
        try:
            if now - entry.stat(follow_symlinks=False).st_mtime < min_age_seconds:
                continue
        except OSError:
            continue
        try:
            if task_exists(entry.name):
                continue
        except Exception:
            continue
        shutil.rmtree(entry.path, ignore_errors=True)
        removed += 1
    return removed


def public_metadata(meta: Any) -> list[dict[str, Any]]:
    """Stored metadata as the session history returns it (no server path)."""
    if not isinstance(meta, list):
        return []
    return [
        {key: item[key] for key in ("name", "mediaType", "size") if key in item}
        for item in meta
        if isinstance(item, dict)
    ]


def stored_metadata(items: list[Attachment]) -> list[dict[str, Any]]:
    return [item.metadata() for item in items]


def metadata_note(meta: Any) -> str:
    """One line per stored attachment, for replaying earlier turns."""
    if not isinstance(meta, list):
        return ""
    lines: list[str] = []
    for item in meta:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "attachment")
        media_type = str(item.get("mediaType") or "application/octet-stream")
        path = item.get("path")
        if isinstance(path, str) and path:
            lines.append(f"[Attached: {name} ({media_type}) at {path}]")
        else:
            lines.append(f"[Attached: {name} ({media_type})]")
    return "\n".join(lines)


def build_user_message(text: str, items: list[Attachment]) -> dict[str, Any]:
    """The engine's user message for ``text`` plus ``items``."""
    sections: list[str] = [text] if text.strip() else []
    message_attachments: list[dict[str, Any]] = []
    image_parts: list[dict[str, Any]] = []
    for item in items:
        if item.is_image:
            data_url = f"data:{item.media_type};base64," + base64.b64encode(
                item.data
            ).decode("ascii")
            image_parts.append({"type": "image_url", "image_url": {"url": data_url}})
            entry: dict[str, Any] = {
                "type": "image",
                "mime": item.media_type,
                "name": item.name,
                "data_url": data_url,
            }
            if item.path:
                entry["saved_path"] = item.path
                sections.append(
                    f"[Attached Image] {item.name}\n[Image Path] {item.path}"
                )
            message_attachments.append(entry)
            continue
        entry = {
            "type": "file",
            "mime": item.media_type,
            "name": item.name,
            "size": len(item.data),
        }
        if item.path:
            entry["saved_path"] = item.path
        message_attachments.append(entry)
        header = (
            f"[Attached File] {item.name} ({item.media_type}, {len(item.data)} bytes)"
        )
        if item.path:
            header += f"\n[File Path] {item.path}"
        body = item.text()
        if body is not None:
            truncated = len(body) > INLINE_TEXT_MAX_CHARS
            if truncated:
                body = body[:INLINE_TEXT_MAX_CHARS]
                header += (
                    f"\n[Inline copy truncated to {INLINE_TEXT_MAX_CHARS} characters;"
                    " read the file for the rest]"
                )
            sections.append(f"{header}\n```\n{body}\n```")
        elif item.path:
            sections.append(
                f"{header}\n[Not inlined: process the file at the path above "
                "with tools]"
            )
        else:
            sections.append(f"{header}\n[Content not available here]")
    content_text = "\n\n".join(sections)
    message: dict[str, Any]
    if image_parts:
        parts: list[dict[str, Any]] = (
            [{"type": "text", "text": content_text}] if content_text else []
        )
        message = {"role": "user", "content": parts + image_parts}
    else:
        message = {"role": "user", "content": content_text}
    if message_attachments:
        message["attachments"] = message_attachments
    return message
