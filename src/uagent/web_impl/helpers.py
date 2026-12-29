"""Web helper functions (split from web.py)."""

from __future__ import annotations

import base64
import json
import mimetypes
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote

from ..utils.input_history import append_input_history, load_input_history

# Same cap as util_image.image_file_to_data_url: an attachment's bytes
# ride in the message payload itself, so they stay bounded.
_ATTACHMENT_DATA_URL_MAX_BYTES = 10_000_000
_ATTACHMENT_PATH_KEYS = ("path", "saved_path", "file_path")

ANSI_ESCAPE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")

# Drop whole-line and mid-line [STATE] markers (status is sent via type=status).
_STATE_TOKEN_RE = re.compile(r"\[STATE\]\s+\w+(?:\s+\[[^\]]*\])?")


def _strip_state_markers(text: str) -> str:
    """Remove [STATE] ... tokens from log text; return empty if only status noise."""
    if not text or "[STATE]" not in text:
        return text
    cleaned = _STATE_TOKEN_RE.sub("", text)
    # If the line was only status (plus whitespace), drop it entirely.
    if not cleaned.strip():
        return ""
    return cleaned


def _load_input_history() -> list[str]:
    """Load input history from shared CLI history file."""
    return load_input_history()


def _save_input_history(text: str) -> None:
    """Append to the shared CLI history file."""
    try:
        if text.replace("\r", "").strip() not in load_input_history():
            append_input_history(text)
    except Exception:
        pass


def _attachment_mime(item: dict[str, Any], path: Any) -> str:
    """The media type an attachment entry goes to the client with."""
    for key in ("mime", "mediaType", "type"):
        value = item.get(key)
        if isinstance(value, str) and "/" in value:
            return value.strip().lower()
    guessed, _encoding = mimetypes.guess_type(str(item.get("name") or path or ""))
    if guessed:
        return guessed
    type_value = item.get("type")
    if type_value == "image":
        return "image/png"
    if type_value == "audio":
        return "audio/mpeg"
    return "application/octet-stream"


def _file_data_url(path: str, mime: str, base_dir: str | None = None) -> str | None:
    """A local file's bytes as a data URL, or None when not readable.

    A relative path resolves against ``base_dir`` (the room's base
    directory -- the same base /local-file uses), not the server
    process's working directory: a room can live elsewhere, and a
    same-named file in the server directory must never be read in
    its place.  The resolved path must stay inside ``base_dir`` --
    the same boundary /local-file enforces -- because attachment
    metadata is not a trusted producer: a crafted chat message must
    not be able to inline arbitrary server-readable files.  Without
    a ``base_dir`` there is no boundary to check against, so no
    local file is read at all.
    """
    try:
        if not base_dir:
            return None
        base = Path(base_dir).resolve()
        file_path = Path(path)
        if not file_path.is_absolute():
            file_path = base / file_path
        file_path = file_path.resolve()
        if not file_path.is_relative_to(base):
            return None
        if not file_path.is_file():
            return None
        if file_path.stat().st_size > _ATTACHMENT_DATA_URL_MAX_BYTES:
            return None
        data = file_path.read_bytes()
    except OSError:
        return None
    return f"data:{mime};base64," + base64.b64encode(data).decode("ascii")


def _enrich_attachment_entry(
    att: dict[str, Any], base_dir: str | None = None
) -> dict[str, Any]:
    """One attachment as the Web client receives it: bytes, not a path.

    The client gets a ``data_url`` (the entry's inline base64, or the
    local file's bytes) for images, audio and other files alike, and
    never the server-local path keys; a missing ``name`` is filled
    from the file name first.  An entry whose bytes cannot be
    obtained keeps no path either -- the client shows its name only.
    """
    item = dict(att)
    path = None
    for key in _ATTACHMENT_PATH_KEYS:
        if item.get(key):
            path = item[key]
            break
    if not item.get("name") and path:
        item["name"] = Path(str(path)).name
    mime = _attachment_mime(item, path)
    b64 = item.get("data_base64") or item.get("base64")
    if isinstance(b64, str) and b64 and not item.get("data_url"):
        item["data_url"] = f"data:{mime};base64,{b64}"
    if path and not item.get("data_url"):
        data_url = _file_data_url(str(path), mime, base_dir)
        if data_url:
            item["data_url"] = data_url
    for key in _ATTACHMENT_PATH_KEYS:
        item.pop(key, None)
    return item


_UPLOAD_DIR_NAME = ".uagent_web_uploads"
# How agent_worker names the files of a message, for the model: a "[label] name"
# and a "[label] path" line for each, after the text. The labels are translated.
# The readable text of a stored message has a "[Image]" for each picture after it.
_UPLOAD_PAIR = r"\[[^\]\n]+\] [^\n]*\n\[[^\]\n]+\] [^\n]*"
_UPLOAD_LINES_RE = re.compile(
    rf"(?:\A|\n\n)({_UPLOAD_PAIR}(?:\n{_UPLOAD_PAIR})*)(?:\s*\[[^\]\n]+\])*\s*\Z"
)


def _split_uploads(
    text: str, base_dir: str | None = None
) -> tuple[str, list[dict[str, Any]]]:
    """Split a user's message into what was typed and the files sent with it.

    The files get the address of ``/local-file``, which checks the reader's
    access to the Room, instead of their bytes: a conversation with many
    pictures must stay quick to open. A file that is gone keeps its name only.
    Text that does not name uploads of a Room is returned unchanged.
    """
    match = _UPLOAD_LINES_RE.search(text)
    if match is None:
        return text, []
    lines = match[1].splitlines()
    uploads: list[dict[str, Any]] = []
    for name_line, path_line in zip(lines[::2], lines[1::2]):
        name = name_line.split("] ", 1)[1]
        parts = re.split(r"[\\/]", path_line.split("] ", 1)[1])
        if len(parts) < 3 or parts[-3] != _UPLOAD_DIR_NAME or ".." in parts[-2:]:
            return text, []
        room_id, file_name = parts[-2:]
        mime = mimetypes.guess_type(file_name)[0] or "application/octet-stream"
        item: dict[str, Any] = {
            "name": name,
            "mime": mime,
            "type": "image" if mime.startswith("image/") else "file",
        }
        relative = f"{_UPLOAD_DIR_NAME}/{room_id}/{file_name}"
        if base_dir and (Path(base_dir) / relative).is_file():
            item["url"] = f"/local-file?path={quote(relative)}&room_id={quote(room_id)}"
        uploads.append(item)
    return text[: match.start()], uploads


def _enrich_message_attachments(
    msg: dict[str, Any], base_dir: str | None = None
) -> dict[str, Any]:
    display_msg = dict(msg or {})

    # Try to extract attachments from tool result JSON content.
    # Only tool messages are trusted producers of the envelope format:
    # parsing it out of a user (or assistant) message would let a
    # crafted chat text name arbitrary files for inlining.
    attachments = display_msg.get("attachments")
    if (not isinstance(attachments, list) or not attachments) and display_msg.get(
        "role"
    ) == "tool":
        content = display_msg.get("content", "")
        if isinstance(content, str) and content.strip().startswith("{"):
            try:
                parsed = json.loads(content)
                if isinstance(parsed, dict):
                    # make_response format: {"ok": ..., "data": {"attachments": [...]}}
                    # Standard envelope format: {"ok": ..., "d": {"attachments": [...]}}
                    data = parsed.get("data")
                    if not isinstance(data, dict):
                        data = parsed.get("d")
                    if isinstance(data, dict):
                        data_attachments = data.get("attachments")
                        if isinstance(data_attachments, list) and data_attachments:
                            attachments = data_attachments
                            display_msg["attachments"] = attachments
                    # Also check top-level attachments in parsed
                    top_att = parsed.get("attachments")
                    if isinstance(top_att, list) and top_att:
                        attachments = top_att
                        display_msg["attachments"] = attachments
            except (json.JSONDecodeError, TypeError):
                pass

    if isinstance(attachments, list) and attachments:
        enriched = []
        for att in attachments:
            if not isinstance(att, dict):
                enriched.append(att)
                continue
            enriched.append(_enrich_attachment_entry(att, base_dir))
        display_msg["attachments"] = enriched
        # Simplify content for tool messages with image attachments
        role = display_msg.get("role")
        if role == "tool":
            c = display_msg.get("content", "")
            if isinstance(c, str) and c.strip().startswith("{"):
                try:
                    parsed = json.loads(c)
                    if isinstance(parsed, dict):
                        msg_text = parsed.get("message", "")
                        if msg_text:
                            display_msg["content"] = msg_text
                except (json.JSONDecodeError, TypeError):
                    pass
    return display_msg


def _lang_from_accept_language(v: str | None) -> str:
    """Parse Accept-Language and return 'ja' or 'en'.

    Web policy (B): browser language is authoritative.
    """
    if not v:
        return "en"
    s = str(v)
    # Simple parse: split by comma, take primary tags, keep order
    parts: list[str] = []
    for item in s.split(","):
        item = item.strip()
        if not item:
            continue
        tag = item.split(";", 1)[0].strip().lower()
        if tag:
            parts.append(tag)
    for tag in parts:
        if tag.startswith("ja"):
            return "ja"
    return "en"
