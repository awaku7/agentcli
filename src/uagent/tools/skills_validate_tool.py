# tools/skills_validate_tool.py
"""skills_validate_tool implementation for Agent Skills."""

from __future__ import annotations

import json
import os
from typing import Any

from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

from .agent_skills_shared import (
    load_skill_frontmatter_only,
    skill_md_path,
    validate_skill_frontmatter,
)

STATUS_LABEL = "tool:skills_validate"

TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "function": {
        "name": "skills_validate",
        "description": _(
            "tool.description",
            default="Validates a skill directory (SKILL.md) according to the Agent Skills spec and returns errors and warnings.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "skills_validate",
                "skills validate",
                "agent skill",
                "skill management",
                "skill file",
                "SKILL.md",
            ],
        ),
        "x_search_terms_en": [
            "skills_validate",
            "skills validate",
            "agent skill",
            "skill management",
            "skill file",
            "SKILL.md",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "skill_dir": {
                    "type": "string",
                    "description": _(
                        "param.skill_dir.description",
                        default="The skill directory (must contain SKILL.md).",
                    ),
                },
                "strict": {
                    "type": "boolean",
                    "description": _(
                        "param.strict.description",
                        default="Whether to treat validation warnings as errors (default: false).",
                    ),
                    "default": False,
                },
            },
            "required": ["skill_dir"],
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
    strict = bool(args.get("strict", False))

    if not isinstance(skill_dir, str) or not skill_dir.strip():
        return make_std_response(
            False,
            _(
                "err.skill_dir_required",
                default="[tool error] skill_dir must be a non-empty string",
            ),
            status="invalid_args",
        )

    skill_dir = skill_dir.strip()
    skill_md = skill_md_path(skill_dir)
    if not os.path.isfile(skill_md):
        out = {
            "ok": False,
            "errors": [f"SKILL.md not found: {os.path.abspath(skill_md)}"],
            "warnings": [],
        }
        return json.dumps(out, ensure_ascii=False, indent=2)

    try:
        fm = load_skill_frontmatter_only(skill_dir)
    except Exception as e:
        out = {
            "ok": False,
            "errors": [f"Failed to parse SKILL.md frontmatter: {e!r}"],
            "warnings": [],
        }
        return json.dumps(out, ensure_ascii=False, indent=2)

    ok, errors, warnings = validate_skill_frontmatter(skill_dir, fm, strict=strict)
    out = {"ok": ok, "errors": errors, "warnings": warnings}
    return json.dumps(out, ensure_ascii=False, indent=2)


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
