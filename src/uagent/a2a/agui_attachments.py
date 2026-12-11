"""Attachments on an AG-UI run (``POST /agui/run`` ``attachments``).

A client sends ``[{name?, mediaType, data}]`` with ``data`` base64.
Images and other files share the shape.  This module validates the
declaration, then turns it into what the engine consumes:

- images ride as ``image_url`` content parts plus the message's
  ``attachments`` list (``{type, mime, name, data_url}``), the same
  shape the Web UI path builds, so every provider sees them the way
  it already does for Web uploads;
- text files (``text/*`` and the common structured text types that
  decode as UTF-8) are inlined into the message text, because the
  A2A turn runs in an isolated task scope with no upload directory
  its tools could read;
- other files are named in the message text with their media type
  and size, so the model knows they were sent even though it cannot
  read their bytes.

The stored input message keeps only metadata (name, media type,
size) under ``metadata.aguiAttachments``; the bytes are not persisted.
Follow-up turns replay that metadata as a note in the user text, so
the conversation does not silently lose the fact that a file was
sent.
"""

from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass
from typing import Any

MAX_ATTACHMENTS = 8
MAX_TOTAL_BYTES = 10 * 1024 * 1024
NAME_MAX_CHARS = 255
MEDIA_TYPE_MAX_CHARS = 127
INLINE_TEXT_MAX_CHARS = 100_000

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
        return {"name": self.name, "mediaType": self.media_type, "size": len(self.data)}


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
            message_attachments.append(
                {
                    "type": "image",
                    "mime": item.media_type,
                    "name": item.name,
                    "data_url": data_url,
                }
            )
            continue
        message_attachments.append(
            {
                "type": "file",
                "mime": item.media_type,
                "name": item.name,
                "size": len(item.data),
            }
        )
        body = item.text()
        if body is not None:
            truncated = len(body) > INLINE_TEXT_MAX_CHARS
            if truncated:
                body = body[:INLINE_TEXT_MAX_CHARS]
            header = f"[Attached File] {item.name} ({item.media_type})"
            if truncated:
                header += f" [truncated to {INLINE_TEXT_MAX_CHARS} characters]"
            sections.append(f"{header}\n```\n{body}\n```")
        else:
            sections.append(
                f"[Attached File] {item.name} ({item.media_type}, "
                f"{len(item.data)} bytes; binary content is not readable here)"
            )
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
