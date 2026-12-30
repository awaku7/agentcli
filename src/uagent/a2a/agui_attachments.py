"""Attachments on an AG-UI run (``POST /agui/run`` ``attachments``).

A client sends ``[{name?, mediaType, data}]`` with ``data`` base64.
Images and other files share the shape.  This module validates the
declaration, then turns it into what the engine consumes:

- images ride as ``image_url`` content parts plus the message's
  ``attachments`` list (``{type, mime, name, data_url}``), the same
  shape the Web UI path builds, so every provider sees them the way
  it already does for Web uploads;
- every attachment is also saved under the server's working
  directory (``.uagent_agui_uploads/<store namespace>/<taskId>/``), and each turn of the
  thread copies the thread's saved files into its tool workspace
  under the same relative path (``attachments/<taskId>/…``): the
  isolated MXC workspace when the sandbox is opted in (see
  ``MxcSessionManager.stage_files``), or the server's working
  directory in the A2A host mode (``--sandbox off``).  The message
  gives that workspace-relative path, so the model can process the
  file with the tools (``read_file``, ``archive_ops``,
  ``python_exec`` …) — native file input per model is a later step
  (#680);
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
import hashlib
import os
import re
import shutil
import stat
import time
import uuid
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable

from ..utils.paths import safe_file_name

# Defaults of the configurable caps (runtime/attachment_settings.py;
# --attachment-max-count / --attachment-max-total-bytes /
# --attachment-inline-max-chars on the entry points).
MAX_ATTACHMENTS = 8
MAX_TOTAL_BYTES = 10 * 1024 * 1024
NAME_MAX_CHARS = 255
MEDIA_TYPE_MAX_CHARS = 127
INLINE_TEXT_MAX_CHARS = 100_000
UPLOAD_DIR_NAME = ".uagent_agui_uploads"
WORKSPACE_DIR_NAME = "attachments"
# NN_ or NNN_: the position prefix has three digits from the 100th file
# on (--attachment-max-count allows up to 256).
_WORKSPACE_PATH_RE = re.compile(
    r"^attachments/(?P<task>[A-Za-z0-9-]{1,64})/(?P<file>[0-9]{2,3}_[A-Za-z0-9._-]{1,120})$"
)
ORPHAN_MIN_AGE_SECONDS = 600.0
_TASK_DIR_RE = re.compile(r"^[A-Za-z0-9-]{1,64}$")

# ASCII only: the media type becomes a Content-Type header on download.
_MEDIA_TYPE_RE = re.compile(r"^[A-Za-z0-9][\w.+-]*/[A-Za-z0-9][\w.+-]*$", re.ASCII)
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


def parse_attachments(raw: Any, settings: Any = None) -> list[Attachment]:
    """Validate a run's ``attachments`` field; raise AttachmentError.

    The count and total-size caps come from ``settings`` (default: the
    process's :func:`attachment_settings`).
    """
    if raw is None:
        return []
    if settings is None:
        from ..runtime.attachment_settings import attachment_settings

        settings = attachment_settings()
    max_count = settings.max_count
    max_total = settings.max_total_bytes
    if not isinstance(raw, list):
        raise AttachmentError("attachments must be a list")
    if len(raw) > max_count:
        raise AttachmentError(f"at most {max_count} attachments may be sent")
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
        if len(data) > ((max_total + 2) // 3) * 4:
            raise AttachmentError(f"attachments may total at most {max_total} bytes")
        try:
            decoded = base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError):
            raise AttachmentError("attachment data is not valid base64") from None
        total += len(decoded)
        if total > max_total:
            raise AttachmentError(f"attachments may total at most {max_total} bytes")
        items.append(Attachment(name=name, media_type=media_type, data=decoded))
    return items


def is_valid_media_type(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) <= MEDIA_TYPE_MAX_CHARS
        and bool(_MEDIA_TYPE_RE.match(value))
    )


def upload_root(workdir: str | os.PathLike[str]) -> Path:
    return Path(workdir) / UPLOAD_DIR_NAME


def upload_namespace(store: Any) -> str:
    """The upload directory name that belongs to one task store.

    Listeners started from the same working directory keep separate
    task stores, so each store gets its own directory under the upload
    root and every sweep stays inside it: a SQLite store is named after
    its database file, a store without a file gets a per-instance name
    (its uploads go with it, see ``discard_namespace``).
    """
    cached = getattr(store, "_agui_upload_namespace", None)
    if isinstance(cached, str) and cached:
        return cached
    path = getattr(store, "path", None)
    if isinstance(path, str) and path and path != ":memory:":
        digest = hashlib.sha256(str(Path(path).resolve()).encode("utf-8")).hexdigest()
        namespace = f"db-{digest[:16]}"
    else:
        namespace = f"mem-{uuid.uuid4().hex[:16]}"
    try:
        setattr(store, "_agui_upload_namespace", namespace)
    except Exception:
        pass
    return namespace


def upload_base(workdir: str | os.PathLike[str], store: Any) -> Path:
    """``<workdir>/.uagent_agui_uploads/<namespace of store>``."""
    return upload_root(workdir) / upload_namespace(store)


def discard_namespace(workdir: str | os.PathLike[str], store: Any) -> None:
    """Remove a file-less store's uploads (they cannot outlive it)."""
    namespace = upload_namespace(store)
    if namespace.startswith("mem-"):
        shutil.rmtree(upload_root(workdir) / namespace, ignore_errors=True)


def save_attachments(
    items: list[Attachment], base: str | os.PathLike[str], task_id: str
) -> list[Attachment]:
    """Write ``items`` under ``<base>/<task_id>/`` (``base``: ``upload_base``).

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
    task_dir = Path(base) / task_id
    task_dir.mkdir(parents=True, exist_ok=False)
    saved: list[Attachment] = []
    try:
        for index, item in enumerate(items, start=1):
            safe = safe_file_name(item.name, default="attachment")
            if len(safe) > 120:
                # Anything longer than 16 characters is not an extension.
                suffix = Path(safe).suffix
                suffix = suffix if len(suffix) <= 17 else ""
                safe = safe[: 120 - len(suffix)] + suffix
            file_name = f"{index:02d}_{safe}"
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
    metadata: list[dict[str, Any]], base: str | os.PathLike[str]
) -> list[tuple[str, str]]:
    """(workspace path, host file) for stored attachments still on disk.

    Only paths of the shape this module writes are accepted, and the
    host file must be a regular file (not a symlink) under ``base``, so
    stored metadata can never name another host file.
    """
    root = Path(base)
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


def discard_uploads(base: str | os.PathLike[str], task_id: str) -> None:
    """Remove one task's upload directory (a run rejected after saving)."""
    if not _TASK_DIR_RE.match(task_id):
        return
    shutil.rmtree(Path(base) / task_id, ignore_errors=True)


def sweep_orphan_uploads(
    base: str | os.PathLike[str],
    task_exists: Callable[[str], bool],
    *,
    min_age_seconds: float = ORPHAN_MIN_AGE_SECONDS,
) -> int:
    """Remove upload directories whose task is no longer stored.

    Only plain directories with task-id-shaped names directly under
    ``base`` (one store's namespace) are considered; symlinks are never followed.  A
    directory younger than ``min_age_seconds`` is left alone: a run
    saves its files just before its task record is created, and a
    sweep in between must not take them.  Returns how many
    directories were removed.
    """
    now = time.time()
    try:
        entries = list(os.scandir(base))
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
        {
            key: item[key]
            for key in ("name", "mediaType", "size", "delivery")
            if key in item
        }
        for item in meta
        if isinstance(item, dict)
    ]


def _is_routed_document(entry: dict[str, Any]) -> bool:
    from ..attachment_routing import document_attachment_data

    return document_attachment_data(entry) is not None


# How an attachment reached the model (issue #680, "Report what
# happened"). Every attachment is also saved and named by path;
# ``delivery`` says what the model got beyond that path:
# - native: the provider's own input form (an image part, a PDF
#   document, inline audio);
# - inlined: its text, copied into the message (possibly truncated);
# - path: nothing more; the model reads the saved file with tools.
DELIVERY_NATIVE = "native"
DELIVERY_INLINED = "inlined"
DELIVERY_PATH = "path"


def delivery_report(
    message: Any, *, provider: str | None = None, model: str | None = None
) -> list[dict[str, Any]]:
    """Per-attachment delivery of a built user message, in attachment order.

    ``index`` is the attachment's position in the run's ``attachments``
    (``build_user_message`` adds one message attachment per item).

    With ``provider``, natively routed documents are checked as the
    provider's adapter sends them: against the request-wide page and size
    budget (newest first), and, for OpenAI, documents other than PDFs only
    on the Responses API (the next round's transport, predicted as the
    routing does).  One that is not sent is reported as ``path``.
    """
    attachments = message.get("attachments") if isinstance(message, dict) else None
    pdf_allowed: set[int] | None = None
    documents = False
    if provider is not None and isinstance(message, dict):
        from ..attachment_routing import (
            request_pdf_allowance,
            request_pdf_budget,
            responses_transport,
        )

        prov = provider.strip().lower()
        documents = prov == "openai" and responses_transport(prov, model)
        budget = request_pdf_budget(prov, model)
        if budget is not None:
            pdf_allowed = request_pdf_allowance(
                [message],
                page_budget=budget[0],
                byte_budget=budget[1],
                documents=documents,
            )
    report: list[dict[str, Any]] = []
    for index, entry in enumerate(attachments or []):
        if not isinstance(entry, dict):
            continue
        delivery = str(entry.get("delivery") or DELIVERY_PATH)
        if (
            delivery == DELIVERY_NATIVE
            and pdf_allowed is not None
            and _is_routed_document(entry)
            and id(entry) not in pdf_allowed
        ):
            delivery = DELIVERY_PATH
        item: dict[str, Any] = {
            "index": index,
            "name": str(entry.get("name") or ""),
            "mediaType": str(entry.get("mime") or ""),
            "delivery": delivery,
        }
        if entry.get("inlineTruncated"):
            item["inlineTruncated"] = True
        report.append(item)
    return report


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


# Formats the sandbox tools read directly (see runtime/sandbox_worker.py):
# document_extract dispatches on the file suffix, archive_ops reads zip.
_DOCUMENT_SUFFIXES = frozenset(
    {".pdf", ".docx", ".pptx", ".xlsx", ".odt", ".eml", ".rtf"}
)
_ARCHIVE_SUFFIXES = frozenset({".zip"})


def _tool_hint(path: str, media_type: str = "") -> str:
    """Which sandbox tool reads a saved file, for the model."""
    if media_type.startswith("audio/"):
        # Transcribed by the host on the sandbox's behalf
        # (runtime/sandbox_host_broker.py).
        return "[Not inlined: transcribe it with audio_transcribe on the path above]"
    suffix = Path(path).suffix.lower()
    if suffix in _DOCUMENT_SUFFIXES:
        return "[Not inlined: read its text with document_extract on the path " "above]"
    if suffix in _ARCHIVE_SUFFIXES:
        return "[Not inlined: list or extract it with archive_ops on the path above]"
    return "[Not inlined: process the file at the path above with tools]"


def build_user_message(
    text: str,
    items: list[Attachment],
    *,
    provider: str | None = None,
    model: str | None = None,
    settings: Any = None,
) -> dict[str, Any]:
    """The engine's user message for ``text`` plus ``items``.

    With ``provider`` given, :func:`attachment_routing.route_attachment`
    decides whether an image also goes as an image part (else by path
    only).  Without it every image goes as an image part, as before.
    """
    if settings is None:
        from ..runtime.attachment_settings import attachment_settings

        settings = attachment_settings()
    inline_max = settings.inline_max_chars
    sections: list[str] = [text] if text.strip() else []
    message_attachments: list[dict[str, Any]] = []
    image_parts: list[dict[str, Any]] = []
    for item in items:
        native_image = item.is_image
        if native_image and provider is not None:
            from ..attachment_routing import NATIVE, route_attachment

            native_image = (
                route_attachment(
                    media_type=item.media_type,
                    size=len(item.data),
                    provider=provider,
                    model=model,
                    settings=settings,
                )
                == NATIVE
            )
        if item.is_image and not native_image:
            # By path only: the model reads it with tools, if at all.
            entry = {
                "type": "file",
                "mime": item.media_type,
                "name": item.name,
                "size": len(item.data),
                "native": False,
                "delivery": DELIVERY_PATH,
            }
            if item.path:
                entry["saved_path"] = item.path
                sections.append(
                    f"[Attached Image] {item.name}\n[Image Path] {item.path}\n"
                    "[Not sent as an image to this model: process the file at "
                    "the path above with tools]"
                )
            else:
                sections.append(
                    f"[Attached Image] {item.name}\n[Content not available here]"
                )
            message_attachments.append(entry)
            continue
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
                "delivery": DELIVERY_NATIVE,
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
        # The shared routing may send this file natively too (an adapter
        # reads ``data_url``); otherwise no adapter may.
        native_file = False
        if provider is not None:
            from ..attachment_routing import (
                NATIVE,
                needs_page_count,
                pdf_page_count,
                route_attachment,
            )

            pages = (
                pdf_page_count(item.data) if needs_page_count(item.media_type) else None
            )
            native_file = (
                route_attachment(
                    media_type=item.media_type,
                    size=len(item.data),
                    provider=provider,
                    model=model,
                    settings=settings,
                    page_count=pages,
                )
                == NATIVE
            )
            if native_file and pages is not None:
                # Adapters budget pages across the request.
                entry["pages"] = pages
        if native_file:
            entry["data_url"] = f"data:{item.media_type};base64," + base64.b64encode(
                item.data
            ).decode("ascii")
            entry["delivery"] = DELIVERY_NATIVE
        else:
            entry["native"] = False
            entry["delivery"] = DELIVERY_PATH
        message_attachments.append(entry)
        header = (
            f"[Attached File] {item.name} ({item.media_type}, {len(item.data)} bytes)"
        )
        if item.path:
            header += f"\n[File Path] {item.path}"
        body = item.text() if inline_max > 0 else None
        if body is not None:
            truncated = len(body) > inline_max
            if truncated:
                body = body[:inline_max]
                header += (
                    f"\n[Inline copy truncated to {inline_max} characters;"
                    " read the file for the rest]"
                )
            sections.append(f"{header}\n```\n{body}\n```")
            if not native_file:
                entry["delivery"] = DELIVERY_INLINED
                if truncated:
                    entry["inlineTruncated"] = True
        elif item.path and item.text() is not None:
            # A text file with inlining turned off.
            sections.append(
                f"{header}\n[Not inlined: read it with read_file on the path above]"
            )
        elif item.path:
            sections.append(f"{header}\n{_tool_hint(item.path, item.media_type)}")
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
