from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .email_utils import (
    parse_email,
)
from .i18n_helper import make_tool_translator
from .response_util import make_std_response
from .safe_file_ops_extras import ensure_within_workdir

_ = make_tool_translator(__file__)

BUSY_LABEL = True
STATUS_LABEL = "tool:parse_eml"

TOOL_SPEC: dict[str, Any] = {
    "load_order": -1,
    "type": "function",
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "x_parallel_safe": True,
    "function": {
        "name": "parse_eml",
        "description": _(
            "tool.description",
            default="Parse a .eml email file and extract headers (From/To/Subject/Date) and body text.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "eml",
                "email",
                "mail",
                "outlook",
                "parse email",
                "eml parser",
            ],
        ),
        "x_search_terms_en": [
            "eml",
            "email",
            "mail",
            "outlook",
            "parse email",
            "eml parser",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": _(
                        "param.path.description",
                        default="Path to the .eml file.",
                    ),
                },
                "max_body_length": {
                    "type": "integer",
                    "description": _(
                        "param.max_body_length.description",
                        default="Max characters for body extraction (default: 5000, 0 = unlimited).",
                    ),
                    "default": 5000,
                },
            },
            "required": ["path"],
        },
    },
}


def _run_tool_impl(args: dict[str, Any]) -> str:
    try:
        raw_path = str(args.get("path", "")).strip()
        max_body = int(args.get("max_body_length", 5000))

        if not raw_path:
            return json.dumps(
                {
                    "ok": False,
                    "error": _("err.path_missing", default="path is required."),
                },
                ensure_ascii=False,
            )

        safe_path = ensure_within_workdir(raw_path)
        if not os.path.isfile(safe_path):
            return json.dumps(
                {
                    "ok": False,
                    "error": _(
                        "err.file_not_found",
                        default="File not found: {path}",
                    ).format(path=safe_path),
                },
                ensure_ascii=False,
            )

        ext = Path(safe_path).suffix.lower()
        if ext != ".eml":
            return json.dumps(
                {
                    "ok": False,
                    "error": _(
                        "err.invalid_extension",
                        default="Expected .eml file, got: {ext}",
                    ).format(ext=ext),
                },
                ensure_ascii=False,
            )

        with open(safe_path, "rb") as f:
            raw_data = f.read()

        parsed = parse_email(raw_data)
        headers = parsed["headers"]
        body = parsed["body"]
        if max_body > 0 and len(body) > max_body:
            body = body[:max_body] + f"\n... [truncated at {max_body} chars]"

        attachments = parsed["attachments"]

        payload = {
            "ok": True,
            "path": safe_path,
            "headers": {
                "from": headers["from"],
                "to": headers["to"],
                "cc": headers["cc"],
                "subject": headers["subject"],
                "date": headers["date"],
                "message_id": headers["message_id"],
                "reply_to": headers["reply_to"],
            },
            "body": body,
            "attachments": attachments,
            "body_length": len(body),
            "attachment_count": len(attachments),
        }
        return json.dumps(payload, ensure_ascii=False)

    except Exception as e:
        return json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False)


def run_tool(args: dict[str, Any]) -> str:
    """Tool boundary: convert the implementation's payload to the envelope."""
    raw = _run_tool_impl(args)
    payload = json.loads(raw)
    if "ok" in payload and "msg" in payload:
        # Already an envelope (an early validation return).
        return raw
    message = payload.get("message")
    data = {
        key: value
        for key, value in payload.items()
        if key not in ("ok", "error")
        and not (key == "message" and isinstance(message, str))
    }
    if payload.get("ok", True):
        summary = message if isinstance(message, str) and message else "ok"
        return make_std_response(True, summary, data)
    error = payload.get("error")
    code = ""
    if isinstance(error, dict):
        summary = str(error.get("message") or "")
        code = str(error.get("code") or "")
        data["error"] = error
    elif error is not None:
        summary = message if isinstance(message, str) and message else str(error)
    else:
        summary = message if isinstance(message, str) else ""
    status = None
    if code == "invalid_argument":
        status = "invalid_args"
    elif code == "timeout":
        status = "timeout"
    return make_std_response(False, summary or "error", data, status=status)
