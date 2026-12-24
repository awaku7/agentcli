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


def as_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, default=str)


def _stored_parts(text: str) -> list[dict[str, Any]] | None:
    """Return the parts a stored string stands for, or None for plain text."""
    if not (text.startswith(_STORED_PARTS_PREFIX) and text.endswith("}]")):
        return None
    try:
        parts = ast.literal_eval(_QUOTED_DATA_URL_RE.sub("''", text))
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


__all__ = ["as_text", "content_text", "split_content"]
