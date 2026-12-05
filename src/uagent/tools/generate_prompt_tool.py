from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from ..runtime.tool_execution_result import ToolExecutionText
from .arg_util import get_path, get_str
from .context import get_callbacks
from .i18n_helper import make_tool_translator
from .response_util import make_std_response
from .safe_file_ops_extras import ensure_within_workdir

_ = make_tool_translator(__file__)

BUSY_LABEL = True
STATUS_LABEL = "tool:generate_prompt"


def _json_err(message: str, **extra: Any) -> str:
    obj: dict[str, Any] = {"ok": False, "error": message}
    obj.update(extra)
    # Mark the outcome out-of-band: the generated prompt text is arbitrary
    # file content and must never be mistaken for an implementation error.
    return ToolExecutionText(json.dumps(obj, ensure_ascii=False), status="failed")


TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "x_parallel_safe": True,
    "function": {
        "name": "generate_prompt",
        "description": _(
            "tool.description",
            default="Generate a prompt string from a file using a Python format template.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "generate_prompt",
                "generate prompt",
                "template prompt",
                "file to prompt",
                "prompt string",
                "format template",
            ],
        ),
        "x_search_terms_en": [
            "generate_prompt",
            "generate prompt",
            "template prompt",
            "file to prompt",
            "prompt string",
            "format template",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": _(
                        "param.path.description",
                        default="Path of the input file (must be under workdir).",
                    ),
                },
                "template": {
                    "type": "string",
                    "description": _(
                        "param.template.description",
                        default=(
                            "Python format template. Example: '{lines} lines\n\n{content}'."
                        ),
                    ),
                },
            },
            "required": ["template"],
            "additionalProperties": False,
        },
    },
}


def _run_tool_impl(args: dict[str, Any]) -> str:
    cb = get_callbacks()

    raw_path = get_path(args, "path", get_path(args, "filename", ""))
    if not raw_path:
        msg = _(
            "err.path_missing",
            default="[generate_prompt error] path/filename is not specified",
        )
        return _json_err(msg)

    template = get_str(args, "template", "")
    if not template:
        msg = _(
            "err.template_missing",
            default="[generate_prompt error] template is not specified",
        )
        return _json_err(msg)

    try:
        safe_path = ensure_within_workdir(raw_path)
    except Exception as e:
        return _json_err(f"[generate_prompt error] {type(e).__name__}: {e}")

    try:
        p = Path(safe_path)
        if not p.is_file():
            return _json_err(
                _(
                    "err.not_a_file",
                    default="[generate_prompt error] not a file: {path}",
                ).format(path=str(p))
            )

        # Keep it simple: treat as UTF-8 text; replace undecodable bytes.
        content = p.read_text(encoding="utf-8", errors="replace")
        lines = content.count("\n") + (
            1 if content and not content.endswith("\n") else 0
        )
        bsz = p.stat().st_size

        vars_map: dict[str, Any] = {
            "content": content,
            "lines": lines,
            "bytes": bsz,
            "basename": os.path.basename(str(p)),
            "path": str(p),
        }

        try:
            out = template.format(**vars_map)
        except KeyError as e:
            return _json_err(
                _(
                    "err.bad_template",
                    default="[generate_prompt error] template has unknown key: {key}",
                ).format(key=str(e)),
                available=list(vars_map.keys()),
            )
        except Exception as e:
            return _json_err(
                f"[generate_prompt error] template format failed: {type(e).__name__}: {e}"
            )

        if cb.truncate_output:
            return cb.truncate_output("generate_prompt", out, limit=10000)
        return out

    except Exception as e:
        return _json_err(f"[generate_prompt error] {type(e).__name__}: {e}")


def run_tool(args: dict[str, Any]) -> str:
    """Tool boundary: implementation errors (marked out-of-band by
    _json_err) become failure envelopes and generated text becomes a
    success envelope with the text in d, whatever its content is."""
    raw = _run_tool_impl(args)
    if getattr(raw, "_uag_execution_status", None) == "failed":
        try:
            payload = json.loads(raw)
        except (ValueError, TypeError):
            payload = None
        if isinstance(payload, dict):
            return make_std_response(False, str(payload.get("error") or "error"))
        return make_std_response(False, str(raw))
    text = raw if isinstance(raw, str) else str(raw)
    return make_std_response(True, text.splitlines()[0] if text else "", {"text": text})
