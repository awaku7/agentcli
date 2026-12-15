"""Turn a model-initiated ``skills_load`` into a skill activation message.

When the model loads a skill itself (usually from the startup skill
catalog), the skill's instructions arrive as a tool result. Tool results
are bounded (``UAGENT_TOOL_RESULT_MAX_CHARS``) and summarized like any other
message, so a long skill could be cut in the middle or summarized away
while it is still in use, and loading it again re-sent the whole body.

The Agent Skills client guide asks clients to keep skill content out of
compaction and to deduplicate activations. ``:skills`` already does both
with a user-form skill message (``util_message.build_skill_user_message``):
it is never truncated, every compaction path keeps it while the skill is
active, and its path marks the skill as active. This module gives a
model-initiated load the same form:

- The tool result becomes a short note (path, bundled files, hooks) and
  the instructions follow as a user-form skill message, appended after all
  of the round's tool results.
- A skill that is already active is not sent again; the tool result says
  so.
- A Responses API continuation cannot take a user message after tool
  outputs, so there the body stays in the tool result (which is exempt from
  the tool-result size limit) and only the activation is recorded.
"""

from __future__ import annotations

import json
import os
from typing import Any

SKILLS_LOAD_TOOL = "skills_load"


def _loaded_payload(tool_result: str) -> dict[str, Any] | None:
    """The successful ``skills_load`` payload in *tool_result*, if any."""
    try:
        payload = json.loads(tool_result)
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    inner = payload.get("d")
    if isinstance(inner, dict) and "body_markdown" in inner:
        payload = inner
    if not isinstance(payload.get("body_markdown"), str):
        return None
    path = payload.get("path")
    if not isinstance(path, str) or not path.strip():
        return None
    return payload


def _finish_skill_available() -> bool:
    try:
        from .. import tools as _tools

        return any(
            isinstance(spec, dict)
            and isinstance(spec.get("function"), dict)
            and spec["function"].get("name") == "finish_skill"
            for spec in (_tools.get_tool_specs() or [])
        )
    except Exception:
        return False


def _already_active(messages: list[dict[str, Any]], path: str) -> bool:
    """Whether *path* is active with its instructions already in context."""
    from ..util_message import _has_active_skill_path

    if _has_active_skill_path(messages, path):
        return True
    try:
        from ..tools.skill_history import skill_message_content

        return bool(skill_message_content(path))
    except Exception:
        return False


def activate_loaded_skill(
    tool_result: str,
    messages: list[dict[str, Any]],
    *,
    inline: bool,
) -> tuple[str, dict[str, Any] | None]:
    """Rewrite a ``skills_load`` tool result as an activation.

    Returns ``(tool_result, skill_message)``. *skill_message* is the
    user-form message to append after the round's tool results, or None.
    *inline* is False for a Responses API continuation, where no user
    message may follow the tool outputs. A result that is not a successful
    load is returned unchanged.
    """
    payload = _loaded_payload(tool_result)
    if payload is None:
        return tool_result, None

    path = os.path.abspath(payload["path"])
    frontmatter = payload.get("frontmatter")
    if not isinstance(frontmatter, dict):
        frontmatter = {}
    name = str(frontmatter.get("name") or os.path.basename(path) or "").strip()
    summary: dict[str, Any] = {"path": path, "name": name}

    if _already_active(messages, path):
        summary["already_active"] = True
        summary["note"] = (
            "This skill is already active; its instructions are earlier in "
            "the conversation. Keep following them."
        )
        return json.dumps(summary, ensure_ascii=False, indent=2), None

    from ..util_message import build_skill_user_message

    skill = {
        "name": name,
        "path": path,
        "skill_md": os.path.join(path, "SKILL.md"),
    }
    doc = {
        "frontmatter": frontmatter,
        "body_markdown": payload["body_markdown"],
    }
    message = build_skill_user_message(
        skill=skill, doc=doc, include_finish_skill=_finish_skill_available()
    )
    try:
        from ..tools.skill_history import set_skill_message_content

        set_skill_message_content(path, message["content"])
    except Exception:
        pass

    if not inline:
        return tool_result, None

    summary["loaded"] = True
    for key in ("resources", "resources_truncated", "hooks_registered"):
        if key in payload:
            summary[key] = payload[key]
    if "allowed_tools_ignored" in payload:
        summary["allowed_tools_ignored"] = payload["allowed_tools_ignored"]
    summary["note"] = (
        "The skill's instructions follow in the next message. Follow them; "
        "relative paths in them are relative to the skill's path."
    )
    return json.dumps(summary, ensure_ascii=False, indent=2), message
