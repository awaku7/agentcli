"""finish_skill_tool implementation to explicitly end a skill session."""

from __future__ import annotations

import json
from typing import Any

from .context import get_callbacks
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

STATUS_LABEL = "tool:finish_skill"

TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "function": {
        "name": "finish_skill",
        "description": _(
            "tool.description",
            default="Signal that the current skill's tasks are complete. (Use ONLY during skill execution based on SKILL.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "finish_skill",
                "finish skill",
                "complete skill",
                "end skill",
                "skill done",
                "mark done",
                "signal complete",
                "finish task",
                "stop instructions",
                "end loop",
            ],
        ),
        "x_search_terms_en": [
            "finish_skill",
            "finish skill",
            "complete skill",
            "end skill",
            "skill done",
            "mark done",
            "signal complete",
            "finish task",
            "stop instructions",
            "end loop",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "message": {
                    "type": "string",
                    "description": _(
                        "param.message.description",
                        default="Optional final message to the user.",
                    ),
                },
                "skill": {
                    "type": "string",
                    "description": _(
                        "param.skill.description",
                        default="Optional skill name or skill directory path. When given, only that skill is finished; when omitted, all active skills are finished.",
                    ),
                },
            },
            "required": [],
        },
    },
}


def run_tool(args: dict[str, Any]) -> str:
    message = (args or {}).get("message") or "Skill execution finished."
    skill = (args or {}).get("skill")

    cb = get_callbacks().finish_skill
    if cb is not None:
        try:
            if isinstance(skill, str) and skill.strip():
                try:
                    raw = cb(message, skill.strip())
                except TypeError:
                    # Older one-argument callbacks finish everything.
                    raw = cb(message)
            else:
                raw = cb(message)
        except Exception:
            raw = None
        if isinstance(raw, str) and raw:
            try:
                payload = json.loads(raw)
            except ValueError:
                payload = None
            if isinstance(payload, dict):
                if "ok" in payload and "msg" in payload:
                    return raw
                note = payload.get("message")
                return make_std_response(
                    True,
                    note if isinstance(note, str) and note else "finished",
                    {
                        key: value
                        for key, value in payload.items()
                        if key not in ("status", "message")
                    },
                )
            return make_std_response(True, raw.splitlines()[0], {"text": raw})

    return make_std_response(True, message)
