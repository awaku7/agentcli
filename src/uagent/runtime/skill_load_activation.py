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
  so. If its definition changed since (the file was edited), the earlier
  activation ends and the new instructions are delivered instead.
- A Responses API continuation cannot take a user message after tool
  outputs, so there the body stays in the tool result (which is exempt from
  the tool-result size limit), marked with ``SKILL_LOAD_KEY``. The skill
  counts as active only while that tool message is in the history, so once
  history shrinking drops it, the model can load the skill again.
"""

from __future__ import annotations

import hashlib
import json
import os
from typing import Any

SKILLS_LOAD_TOOL = "skills_load"

# Marks a tool message that carries a skill's instructions (Responses API
# continuation): ``{"path": ..., "definition_sha256": ...}``. Keys starting
# with ``_uagent_`` never reach a provider.
SKILL_LOAD_KEY = "_uagent_skill_load"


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


def _same_path(a: str, b: str) -> bool:
    try:
        return os.path.normcase(os.path.realpath(a)) == os.path.normcase(
            os.path.realpath(b)
        )
    except (OSError, TypeError, ValueError):
        return False


def definition_digest(frontmatter: dict[str, Any], body: str) -> str:
    """Digest of a skill definition (frontmatter and body) as loaded."""
    data = json.dumps(
        {"frontmatter": frontmatter, "body": body},
        ensure_ascii=False,
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _retire_markers(messages: list[dict[str, Any]], path: str) -> None:
    """Drop ``SKILL_LOAD_KEY`` from the tool messages of a superseded load."""
    for message in messages or []:
        if not isinstance(message, dict) or message.get("role") != "tool":
            continue
        marked = message.get(SKILL_LOAD_KEY)
        if isinstance(marked, dict) and _same_path(str(marked.get("path") or ""), path):
            message.pop(SKILL_LOAD_KEY, None)


def _stored_as_artifact(tool_result: str) -> bool:
    """Whether *tool_result* is large enough to be replaced by a preview."""
    try:
        from .history import tool_result_artifact_threshold

        threshold = int(tool_result_artifact_threshold())
    except Exception:
        return False
    return threshold > 0 and len(tool_result) > threshold


def _runtime_active(path: str) -> bool:
    try:
        from ..tools.skill_history import is_skill_runtime_active

        return bool(is_skill_runtime_active(path=path))
    except Exception:
        return False


def _activation_state(
    messages: list[dict[str, Any]],
    path: str,
    *,
    digest: str,
    body: str,
    hooks_sha256: str,
) -> str:
    """``"same"``, ``"changed"`` or ``""`` (not active) for *path*.

    The skill is active when its instructions are still in the history: an
    active user-form skill message (``:skills`` or an earlier model load),
    or a tool message marked with ``SKILL_LOAD_KEY`` while the skill is
    active at runtime (``finish_skill`` and ``:skills clear`` end it but
    leave the tool message in place). It is ``"same"`` when every such
    activation has the loaded definition, and ``"changed"`` otherwise.
    """
    from ..util_message import SKILL_RECORD_KEY, is_active_skill_user_message

    states: list[bool] = []
    for message in messages or []:
        if not isinstance(message, dict):
            continue
        if is_active_skill_user_message(message):
            record = message.get(SKILL_RECORD_KEY) or {}
            if not _same_path(str(record.get("path") or ""), path):
                continue
            recorded = record.get("definition_sha256")
            if isinstance(recorded, str) and recorded:
                states.append(recorded == digest)
            else:
                # A :skills activation records no digest: compare the body
                # and the hooks it was confirmed with.
                content = str(message.get("content") or "")
                states.append(
                    body.strip() in content
                    and str(record.get("hooks_sha256") or "") == hooks_sha256
                )
        elif message.get("role") == "tool":
            marked = message.get(SKILL_LOAD_KEY)
            if not isinstance(marked, dict):
                continue
            if not _same_path(str(marked.get("path") or ""), path):
                continue
            if not _runtime_active(path):
                continue
            states.append(marked.get("definition_sha256") == digest)
    if not states:
        return ""
    return "same" if all(states) else "changed"


def activate_loaded_skill(
    tool_result: str,
    messages: list[dict[str, Any]],
    *,
    inline: bool,
) -> tuple[str, dict[str, Any] | None, dict[str, str] | None]:
    """Rewrite a ``skills_load`` tool result as an activation.

    Returns ``(tool_result, skill_message, marker)``. *skill_message* is
    the user-form message to append after the round's tool results, or
    None. *marker* is set when the tool message itself carries the
    instructions and must be marked with it under ``SKILL_LOAD_KEY`` (the
    path and the definition digest), else None. A repeat load of an
    unchanged active skill returns ``already_active``; a changed definition
    ends the earlier activation and is delivered again (``superseded``). *inline* is False for a Responses API continuation, where
    no user message may follow the tool outputs. A result that is not a
    successful load is returned unchanged.
    """
    payload = _loaded_payload(tool_result)
    if payload is None:
        return tool_result, None, None

    path = os.path.abspath(payload["path"])
    frontmatter = payload.get("frontmatter")
    if not isinstance(frontmatter, dict):
        frontmatter = {}
    name = str(frontmatter.get("name") or os.path.basename(path) or "").strip()
    summary: dict[str, Any] = {"path": path, "name": name}
    body = payload["body_markdown"]
    digest = definition_digest(frontmatter, body)

    from ..util_message import (
        SKILL_RECORD_KEY,
        _skill_hooks_digest,
        build_skill_user_message,
    )

    state = _activation_state(
        messages,
        path,
        digest=digest,
        body=body,
        hooks_sha256=_skill_hooks_digest(frontmatter.get("hooks")),
    )
    if state == "same":
        summary["already_active"] = True
        summary["note"] = (
            "This skill is already active; its instructions are earlier in "
            "the conversation. Keep following them."
        )
        return json.dumps(summary, ensure_ascii=False, indent=2), None, None
    if state == "changed":
        # The definition changed since it was activated: end the earlier
        # activation (its message stays as ordinary history) and deliver
        # the new instructions, which the loader has already registered.
        try:
            from ..tools.skill_history import _clear_skill_messages

            _clear_skill_messages(messages, skill=path)
        except Exception:
            pass
        _retire_markers(messages, path)
        summary["superseded"] = True

    marker = {"path": path, "definition_sha256": digest}
    if not inline:
        if _stored_as_artifact(tool_result):
            # Only a preview reaches the model, so the instructions are not
            # in context: do not mark it as an activation.
            return tool_result, None, None
        return tool_result, None, marker

    skill = {
        "name": name,
        "path": path,
        "skill_md": os.path.join(path, "SKILL.md"),
    }
    doc = {"frontmatter": frontmatter, "body_markdown": body}
    message = build_skill_user_message(
        skill=skill,
        doc=doc,
        include_finish_skill=_finish_skill_available(),
        selected_by_user=False,
    )
    message[SKILL_RECORD_KEY]["definition_sha256"] = digest
    try:
        # Lets the Claude/xAI compaction paths re-send it while active.
        from ..tools.skill_history import set_skill_message_content

        set_skill_message_content(path, message["content"])
    except Exception:
        pass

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
    return json.dumps(summary, ensure_ascii=False, indent=2), message, None
