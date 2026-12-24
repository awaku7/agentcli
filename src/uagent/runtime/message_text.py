"""Readable text of a message's content, live or read back from the store."""

from __future__ import annotations

import ast
import json
import re
from typing import Any

# A list of parts is stored as its Python repr, which starts like this.
_STORED_PARTS_PREFIX = "[{'"
# Embedded files: not needed for the text, and slow to parse.
_QUOTED_DATA_URL_RE = re.compile(r"'data:[^'\\]*'")
_MEDIA_TYPES = frozenset({"image_url", "input_image", "input_video"})
_MEDIA_DATA_URL_RE = re.compile(r"data:[\w.+/-]+;base64,([A-Za-z0-9+/]+={0,2})")


def as_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, default=str)


def _stored_parts(text: str, *, data: bool = False) -> list[dict[str, Any]] | None:
    """Return the parts a stored string stands for, or None for plain text.

    Embedded files are left empty unless ``data`` is set.
    """
    if not (text.startswith(_STORED_PARTS_PREFIX) and text.endswith("}]")):
        return None
    try:
        parts = ast.literal_eval(text if data else _QUOTED_DATA_URL_RE.sub("''", text))
    except (ValueError, SyntaxError, MemoryError, RecursionError):
        return None
    if isinstance(parts, list) and all(
        isinstance(part, dict) and isinstance(part.get("type"), str) for part in parts
    ):
        return parts
    return None


def split_content(content: Any) -> tuple[str, list[tuple[str, Any]]]:
    """Return the readable text and the inline tool calls of ``content``."""
    if content is None:
        return "", []
    if isinstance(content, str):
        parts = _stored_parts(content)
        if parts is None:
            return content, []
        content = parts
    if not isinstance(content, list):
        return as_text(content), []
    texts: list[str] = []
    calls: list[tuple[str, Any]] = []
    for block in content:
        if isinstance(block, str):
            texts.append(block)
            continue
        if not isinstance(block, dict):
            continue
        kind = str(block.get("type") or "")
        if isinstance(block.get("text"), str):
            texts.append(block["text"])
        elif kind == "tool_use":
            calls.append((str(block.get("name") or "?"), block.get("input")))
        elif kind == "tool_result":
            texts.append(split_content(block.get("content"))[0])
        elif "image" in kind:
            texts.append("[Image]")
        elif kind:
            texts.append(f"[{kind}]")
    return "\n\n".join(text for text in texts if text.strip()), calls


def content_text(content: Any) -> str:
    """Return the readable text of ``content``."""
    return split_content(content)[0]


def _media_url(part: dict[str, Any]) -> str:
    value = part.get(part["type"].replace("input_image", "image_url"))
    if isinstance(value, dict):
        value = value.get("url")
    return value if isinstance(value, str) else ""


def restore_user_content(content: Any) -> Any:
    """Undo the store's string form of a user message made of parts.

    Text alone comes back as a string. A string that is not such a form, or
    names a file the message did not carry, is returned as it is.
    """
    parts = _stored_parts(content, data=True) if isinstance(content, str) else None
    if parts is None:
        return content
    restored: list[dict[str, Any]] = []
    media = False
    for part in parts:
        if part["type"] == "text" and isinstance(part.get("text"), str):
            restored.append(part)
            continue
        url = _media_url(part)
        if part["type"] not in _MEDIA_TYPES or not url.startswith("data:"):
            return content
        match = _MEDIA_DATA_URL_RE.fullmatch(url)
        if match and len(match[1]) % 4 == 0:
            media = True
            restored.append(part)
        else:  # damaged, so a provider would reject the whole request
            restored.append({"type": "text", "text": content_text([part])})
    return restored if media else content_text(restored)


def portable_user_content(content: Any, *, images: bool) -> Any:
    """Prepare restored parts for a model other than the one they were made for.

    Images take the form every provider adapter reads, or become a text note
    when the model does not accept them. Videos, which one provider takes,
    always become a note.
    """
    if not isinstance(content, list):
        return content
    if not images:
        return content_text(content)
    result: list[Any] = []
    for part in content:
        kind = part.get("type") if isinstance(part, dict) else None
        if kind == "input_image":
            part = {"type": "image_url", "image_url": {"url": _media_url(part)}}
        elif kind == "input_video":
            part = {"type": "text", "text": content_text([part])}
        result.append(part)
    return result


__all__ = [
    "as_text",
    "content_text",
    "portable_user_content",
    "restore_user_content",
    "split_content",
]
