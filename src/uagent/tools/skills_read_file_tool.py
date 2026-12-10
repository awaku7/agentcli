# tools/skills_read_file_tool.py
"""skills_read_file_tool implementation for Agent Skills."""

from __future__ import annotations

import json
import os
from typing import Any

from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

from .agent_skills_shared import (
    DEFAULT_MAX_READ_FILE_BYTES,
    _read_text_file,
    safe_resolve_skill_relative_path,
)

STATUS_LABEL = "tool:skills_read_file"

# One call returns at most this many lines (``max_lines`` default) and
# never more than ``_MAX_RETURN_CHARS`` characters, so a single large
# reference cannot fill the context; ``next_start_line`` continues.
DEFAULT_MAX_LINES = 500
_MAX_LINES_LIMIT = 5000
_MAX_RETURN_CHARS = 60_000

TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "function": {
        "name": "skills_read_file",
        "description": _(
            "tool.description",
            default="Safely reads a text file under a skill directory using a relative path, a range of lines at a time (start_line / max_lines; 500 lines by default). The result reports total_lines and next_start_line to continue. Path traversal is blocked.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "skills_read_file",
                "skills read file",
                "open file",
                "read file",
                "file contents",
                "text file",
            ],
        ),
        "x_search_terms_en": [
            "skills_read_file",
            "skills read file",
            "open file",
            "read file",
            "file contents",
            "text file",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "skill_dir": {
                    "type": "string",
                    "description": _(
                        "param.skill_dir.description", default="The skill directory."
                    ),
                },
                "relative_path": {
                    "type": "string",
                    "description": _(
                        "param.relative_path.description",
                        default="The relative path from the skill root (e.g., references/REFERENCE.md).",
                    ),
                },
                "start_line": {
                    "type": "integer",
                    "description": _(
                        "param.start_line.description",
                        default="First line to return, counting from 1 (default: 1).",
                    ),
                    "default": 1,
                },
                "max_lines": {
                    "type": "integer",
                    "description": _(
                        "param.max_lines.description",
                        default="Maximum number of lines to return (default: 500, at most 5000).",
                    ),
                    "default": DEFAULT_MAX_LINES,
                },
                "maxb": {
                    "type": "integer",
                    "description": _(
                        "param.maxb.description",
                        default="Maximum number of bytes to read (default: 5,000,000).",
                    ),
                    "default": DEFAULT_MAX_READ_FILE_BYTES,
                },
            },
            "required": ["skill_dir", "relative_path"],
        },
    },
}


def _run_tool_impl(args: dict[str, Any]) -> str:
    if not isinstance(args, dict):
        return make_std_response(
            False,
            _("err.invalid_args", default="[tool error] invalid args"),
            status="invalid_args",
        )

    skill_dir = args.get("skill_dir")
    relative_path = args.get("relative_path")
    max_bytes = args.get("maxb", DEFAULT_MAX_READ_FILE_BYTES)

    if not isinstance(skill_dir, str) or not skill_dir.strip():
        return make_std_response(
            False,
            _(
                "err.skill_dir_required",
                default="[tool error] skill_dir must be a non-empty string",
            ),
            status="invalid_args",
        )
    if not isinstance(relative_path, str) or not relative_path.strip():
        return make_std_response(
            False,
            _(
                "err.relative_path_required",
                default="[tool error] relative_path must be a non-empty string",
            ),
            status="invalid_args",
        )
    if not isinstance(max_bytes, int) or max_bytes <= 0:
        return make_std_response(
            False,
            _(
                "err.max_bytes_positive",
                default="[tool error] max_bytes must be a positive integer",
            ),
            status="invalid_args",
        )

    start_line = args.get("start_line", 1)
    max_lines = args.get("max_lines", DEFAULT_MAX_LINES)
    if start_line is None:
        start_line = 1
    if max_lines is None:
        max_lines = DEFAULT_MAX_LINES
    if (
        isinstance(start_line, bool)
        or not isinstance(start_line, int)
        or start_line < 1
    ):
        return make_std_response(
            False,
            _(
                "err.start_line_positive",
                default="[tool error] start_line must be an integer of 1 or more",
            ),
            status="invalid_args",
        )
    if (
        isinstance(max_lines, bool)
        or not isinstance(max_lines, int)
        or not 1 <= max_lines <= _MAX_LINES_LIMIT
    ):
        return make_std_response(
            False,
            _(
                "err.max_lines_range",
                default="[tool error] max_lines must be an integer from 1 to 5000",
            ),
            status="invalid_args",
        )

    skill_dir = skill_dir.strip()
    relative_path = relative_path.strip()

    resolved = safe_resolve_skill_relative_path(skill_dir, relative_path)
    if not os.path.isfile(resolved):
        return json.dumps(
            {"ok": False, "error": f"File not found: {resolved}", "path": resolved},
            ensure_ascii=False,
            indent=2,
        )

    # This tool is for text references only. Reading Office/PDF/image archives
    # as UTF-8 can expand binary bytes into a massive LLM payload and exhaust
    # the context window. Use the format-specific index tool instead.
    binary_extensions = {
        ".7z",
        ".doc",
        ".docx",
        ".gif",
        ".jpeg",
        ".jpg",
        ".pdf",
        ".png",
        ".ppt",
        ".pptx",
        ".rar",
        ".xls",
        ".xlsm",
        ".xlsx",
        ".zip",
    }
    extension = os.path.splitext(resolved)[1].lower()
    try:
        with open(resolved, "rb") as handle:
            magic = handle.read(8)
    except OSError:
        magic = b""
    if extension in binary_extensions or magic.startswith((b"PK\x03\x04", b"%PDF-")):
        return json.dumps(
            {
                "ok": False,
                "error": "Binary/document file rejected by skills_read_file; use the format-specific index tool instead.",
                "path": resolved,
                "recommended_tool": "excel2idx for Excel, pdf2idx for PDF, ppt2idx for PowerPoint, or document_extract for Word/ODT",
            },
            ensure_ascii=False,
            indent=2,
        )

    content = _read_text_file(resolved, max_bytes=max_bytes)
    return json.dumps(
        _select_lines(resolved, content, start_line=start_line, max_lines=max_lines),
        ensure_ascii=False,
        indent=2,
    )


def _select_lines(
    path: str, content: str, *, start_line: int, max_lines: int
) -> dict[str, Any]:
    """The requested line range of ``content`` plus what is needed to go on.

    ``end_line`` is the last line returned (``start_line - 1`` when the
    start is past the end). A line longer than the character budget is
    cut; ``line_truncated`` says so and the next call starts after it.
    """
    lines = content.splitlines(keepends=True)
    total = len(lines)
    picked: list[str] = []
    used = 0
    line_truncated = False
    index = start_line - 1
    while index < total and len(picked) < max_lines:
        line = lines[index]
        if used + len(line) > _MAX_RETURN_CHARS:
            if not picked:
                picked.append(line[:_MAX_RETURN_CHARS])
                line_truncated = True
                index += 1
            break
        picked.append(line)
        used += len(line)
        index += 1
    end_line = start_line - 1 + len(picked)
    result: dict[str, Any] = {
        "ok": True,
        "path": path,
        "content": "".join(picked),
        "start_line": start_line,
        "end_line": end_line,
        "total_lines": total,
        "has_more": end_line < total,
    }
    if end_line < total:
        result["next_start_line"] = end_line + 1
    if line_truncated:
        result["line_truncated"] = True
    return result


def run_tool(args: dict[str, Any]) -> str:
    """Tool boundary: JSON payloads become the standard envelope and
    site-converted error envelopes pass through untouched."""
    raw = _run_tool_impl(args)
    try:
        payload = json.loads(raw)
    except (ValueError, TypeError):
        payload = None
    if isinstance(payload, dict):
        if "ok" in payload and "msg" in payload:
            return raw
        data = {
            key: value
            for key, value in payload.items()
            if key not in ("ok", "message", "error")
        }
        if isinstance(payload.get("error"), dict):
            data["error"] = payload["error"]
        message = payload.get("message")
        if not (isinstance(message, str) and message):
            error = payload.get("error")
            if isinstance(error, dict):
                message = str(error.get("message") or "error")
            elif error:
                message = str(error)
            else:
                message = "ok" if payload.get("ok", True) else "error"
        status = None
        err = payload.get("error")
        if isinstance(err, str):
            if err == "invalid_argument":
                status = "invalid_args"
            elif err == "timeout":
                status = "timeout"
        return make_std_response(
            bool(payload.get("ok", True)), message, data, status=status
        )
    text = raw if isinstance(raw, str) else str(raw)
    return make_std_response(False, text)
