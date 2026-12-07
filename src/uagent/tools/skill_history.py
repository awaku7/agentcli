from __future__ import annotations

import json
import os
import re
import sys
from typing import Any, Callable

from .context import get_callbacks
from .i18n_helper import make_tool_translator

_ = make_tool_translator(__file__)


# Tools pinned while a skill is active. Auto-unload is performed by the round
# loop independently of the LLM, so a SKILL.md instruction alone cannot keep
# its tools loaded. This set is the union of every active skill's pins; the
# per-skill breakdown lives in _ACTIVE_SKILLS.
_ACTIVE_SKILL_PINNED_TOOLS: set[str] = set()

# Per-skill lifecycle records, keyed by skill identity (the frontmatter
# name, falling back to the skill directory path). Each record holds the
# tools that skill pinned and whether it registered frontmatter hooks, so
# finishing one skill leaves the other active skills untouched. Pins made
# without an identity (legacy callers) live under the anonymous key and
# are released only by a finish-all.
_ACTIVE_SKILLS: dict[str, dict[str, Any]] = {}
_ANONYMOUS_SKILL_KEY = ""

_MANAGEMENT_TOOLS = {"tool_catalog", "tool_load", "unload_tool"}


def _new_skill_record(key: str) -> dict[str, Any]:
    return {
        "key": key,
        "name": "",
        "path": "",
        "pinned_tools": set(),
        "hooks": False,
    }


def _record_for(key: str) -> dict[str, Any]:
    record = _ACTIVE_SKILLS.get(key)
    if record is None:
        record = _new_skill_record(key)
        _ACTIVE_SKILLS[key] = record
    return record


def _skill_key(name: object, path: object) -> str:
    """Skill identity: frontmatter name first, then the directory path."""
    for value in (name, path):
        if isinstance(value, str) and value.strip():
            return value.strip()
    return _ANONYMOUS_SKILL_KEY


def _sync_pinned_union() -> None:
    union: set[str] = set()
    for record in _ACTIVE_SKILLS.values():
        union |= record["pinned_tools"]
    _ACTIVE_SKILL_PINNED_TOOLS.clear()
    _ACTIVE_SKILL_PINNED_TOOLS.update(union)


def _parse_allowed_tools(allowed_tools: object) -> list[str]:
    if not isinstance(allowed_tools, str):
        return []
    names: list[str] = []
    for name in re.split(r"[\s,]+", allowed_tools.strip()):
        if name and name not in _MANAGEMENT_TOOLS:
            names.append(name)
    return names


def _release_record_pins(record: dict[str, Any]) -> list[str]:
    """Unpin the tools held only by *record*; return the released names.

    A tool another still-active skill also pins stays pinned: the pin
    store itself is not refcounted, so the sharing decision is made here
    from the per-skill records.
    """
    from ._tool_load_util import unpin_tool

    others: set[str] = set()
    for other in _ACTIVE_SKILLS.values():
        if other is not record:
            others |= other["pinned_tools"]
    released: list[str] = []
    for name in sorted(record["pinned_tools"]):
        if name not in others:
            unpin_tool(name)
            released.append(name)
    record["pinned_tools"] = set()
    _sync_pinned_union()
    return released


def pin_skill_tools(
    allowed_tools: object, *, skill_key: str | None = None
) -> list[str]:
    """Pin tools declared by a skill until the skill is finished.

    Pins are tracked per skill (see :func:`register_active_skill`); a
    re-pin under the same key replaces that skill's earlier pins.
    """
    from ._tool_load_util import pin_tool

    key = (
        skill_key if isinstance(skill_key, str) and skill_key else _ANONYMOUS_SKILL_KEY
    )
    record = _record_for(key)
    _release_record_pins(record)

    pinned: list[str] = []
    for name in _parse_allowed_tools(allowed_tools):
        pin_tool(name, reason="active Agent Skill")
        record["pinned_tools"].add(name)
        pinned.append(name)
    _sync_pinned_union()
    return pinned


def unpin_skill_tools(skill_key: str | None = None) -> list[str]:
    """Release tool pins created for one skill, or for every skill.

    With *skill_key*, only that skill's pins are released (tools another
    active skill also pins stay pinned) and only its hooks are
    unregistered. Without it, all skill pins and hooks are released
    (the historical behavior).
    """
    if skill_key is None:
        from ._tool_load_util import unpin_tool

        names = sorted(_ACTIVE_SKILL_PINNED_TOOLS)
        for name in names:
            unpin_tool(name)
        _ACTIVE_SKILLS.clear()
        _ACTIVE_SKILL_PINNED_TOOLS.clear()
        _clear_engine_skill_hooks()
        return names

    record = _ACTIVE_SKILLS.pop(skill_key, None)
    if record is None:
        return []
    released = _release_record_pins(record)
    if record.get("hooks"):
        _unregister_engine_skill_hooks(skill_key)
    return released


def clear_active_skills() -> list[str]:
    """Release every active skill's pins and hooks (session reset)."""
    return unpin_skill_tools()


def restore_active_skills_from_messages(
    messages: list[dict[str, Any]] | None,
) -> list[str]:
    """Reconcile active-skill state with a loaded session's messages.

    Active skills (and their frontmatter hooks) are process-global, so
    switching conversations must not carry the previous session's
    skills into the new one. Every currently active skill is released
    first; then each skill whose ``[SKILL]`` message is present in
    *messages* is re-registered from its current SKILL.md frontmatter
    (pins and hooks). Best-effort per skill: a skill whose file can no
    longer be read stays inactive. Returns the re-registered keys.
    """
    clear_active_skills()
    prefix = _skills_marker_prefix()
    restored: list[str] = []
    seen: set[str] = set()
    for message in messages or []:
        if not isinstance(message, dict) or message.get("role") != "system":
            continue
        content = message.get("content")
        if not isinstance(content, str) or not content.startswith(prefix):
            continue
        name, path = _parse_skill_header(content)
        if not path:
            continue
        key = _skill_key(name, path)
        if key in seen:
            continue
        seen.add(key)
        try:
            from .agent_skills_shared import load_skill_doc

            doc = load_skill_doc(path)
        except Exception:
            continue
        info = register_active_skill(
            name=doc.frontmatter.get("name") or name,
            path=doc.path,
            allowed_tools=doc.frontmatter.get("allowed-tools"),
            hooks=doc.frontmatter.get("hooks"),
        )
        restored.append(info["skill"])
    return restored


def active_skills() -> dict[str, dict[str, Any]]:
    """Return a snapshot of the active skill records."""
    return {
        key: {
            "name": record["name"],
            "path": record["path"],
            "pinned_tools": sorted(record["pinned_tools"]),
            "hooks": bool(record["hooks"]),
        }
        for key, record in _ACTIVE_SKILLS.items()
    }


# ---------------------------------------------------------------------------
# Frontmatter hooks (engine overlay)
# ---------------------------------------------------------------------------


def _register_engine_skill_hooks(key: str, hooks: object, *, root: str) -> bool:
    try:
        from ..hooks_engine import register_skill_hooks

        return bool(register_skill_hooks(key, hooks, root=root))
    except Exception:
        return False


def _unregister_engine_skill_hooks(key: str) -> None:
    try:
        from ..hooks_engine import unregister_skill_hooks

        unregister_skill_hooks(key)
    except Exception:
        pass


def _clear_engine_skill_hooks() -> None:
    try:
        from ..hooks_engine import clear_skill_hooks

        clear_skill_hooks()
    except Exception:
        pass


def _apply_skill_hooks(record: dict[str, Any], hooks: object) -> tuple[bool, list[str]]:
    """Register *hooks* for the record's skill; return (ok, event names).

    An invalid definition is dropped with a warning and never blocks
    the skill itself: the skill loads without hooks.
    """
    key = record["key"]
    display = record["name"] or record["path"] or key
    root = ""
    if record["path"]:
        try:
            root = os.path.abspath(record["path"])
        except (OSError, TypeError, ValueError):
            root = record["path"]
    if key and _register_engine_skill_hooks(key, hooks, root=root):
        events = sorted(str(e) for e in hooks.keys()) if isinstance(hooks, dict) else []
        print(
            _(
                "skill.hooks_registered",
                default="[skills] {name} registered hooks ({events})",
                name=display,
                events=", ".join(events),
            ),
            file=sys.stderr,
        )
        record["hooks"] = True
        return True, events
    # Invalid (or unidentifiable) definition: drop any hooks an earlier
    # load of this skill registered, warn, and continue without hooks.
    if key:
        _unregister_engine_skill_hooks(key)
    print(
        _(
            "skill.hooks_invalid",
            default="[skills] Ignoring the invalid hooks definition of skill {name}.",
            name=display,
        ),
        file=sys.stderr,
    )
    record["hooks"] = False
    return False, []


def register_active_skill(
    *,
    name: object = None,
    path: object = None,
    allowed_tools: object = None,
    hooks: object = None,
) -> dict[str, Any]:
    """Register a loaded skill as active: pin its tools, add its hooks.

    Re-registering the same skill replaces its pins and hooks. When
    *hooks* is None the skill declares no hooks and any hooks from an
    earlier load of the same skill are removed.
    """
    key = _skill_key(name, path)
    record = _record_for(key)
    if isinstance(name, str) and name.strip():
        record["name"] = name.strip()
    if isinstance(path, str) and path.strip():
        record["path"] = path.strip()

    pinned = pin_skill_tools(allowed_tools, skill_key=key)

    hook_events: list[str] = []
    hooks_ok = False
    if hooks is not None:
        hooks_ok, hook_events = _apply_skill_hooks(record, hooks)
    elif record.get("hooks"):
        _unregister_engine_skill_hooks(key)
        record["hooks"] = False

    return {
        "skill": key,
        "pinned_tools": pinned,
        "hooks_registered": hooks_ok,
        "hook_events": hook_events,
    }


def update_skill_hooks(
    *,
    name: object = None,
    path: object = None,
    hooks: object = None,
) -> dict[str, Any]:
    """Update only the hooks of an active skill (pins untouched).

    Used by apply paths that insert the skill message themselves and
    historically did not pin tools (the APM apply path).
    """
    key = _skill_key(name, path)
    record = _record_for(key)
    if isinstance(name, str) and name.strip():
        record["name"] = name.strip()
    if isinstance(path, str) and path.strip():
        record["path"] = path.strip()

    hook_events: list[str] = []
    hooks_ok = False
    if hooks is not None:
        hooks_ok, hook_events = _apply_skill_hooks(record, hooks)
    elif record.get("hooks"):
        _unregister_engine_skill_hooks(key)
        record["hooks"] = False

    return {
        "skill": key,
        "pinned_tools": sorted(record["pinned_tools"]),
        "hooks_registered": hooks_ok,
        "hook_events": hook_events,
    }


# ---------------------------------------------------------------------------
# Skill messages
# ---------------------------------------------------------------------------


def _skills_marker_prefix() -> str:
    return "".join(map(chr, (91, 83, 75, 73, 76, 76, 93, 32)))


def _parse_skill_header(content: str) -> tuple[str, str]:
    """Return (name, path) from a skill message's header line."""
    prefix = _skills_marker_prefix()
    header = content.splitlines()[0] if content else ""
    if not header.startswith(prefix):
        return "", ""
    fields = header[len(prefix) :]

    name = ""
    if fields.startswith("name="):
        rest = fields[len("name=") :]
        for marker in (" path=", " skill_md=", " allowed-tools="):
            rest = rest.split(marker, 1)[0]
        name = rest.strip()

    path = ""
    _, separator, rest = fields.partition(" path=")
    if separator:
        for marker in (" skill_md=", " allowed-tools="):
            rest = rest.split(marker, 1)[0]
        path = rest.strip()

    return name, path


def _same_path(a: str, b: str) -> bool:
    if not a or not b:
        return False
    if a == b:
        return True
    try:
        return os.path.normcase(
            os.path.realpath(os.path.abspath(a))
        ) == os.path.normcase(os.path.realpath(os.path.abspath(b)))
    except (OSError, TypeError, ValueError):
        return False


def _find_skill_record(skill: str) -> dict[str, Any] | None:
    """Resolve a skill name/path string to its active record, if any."""
    if not skill:
        return None
    record = _ACTIVE_SKILLS.get(skill)
    if record is not None:
        return record
    for candidate in _ACTIVE_SKILLS.values():
        if candidate["name"] and candidate["name"] == skill:
            return candidate
        if candidate["path"] and _same_path(candidate["path"], skill):
            return candidate
    return None


def _message_matches_skill(
    content: str, record: dict[str, Any] | None, raw: str
) -> bool:
    msg_name, msg_path = _parse_skill_header(content)
    if record is not None:
        if record["name"] and msg_name and msg_name == record["name"]:
            return True
        if record["path"] and msg_path and _same_path(msg_path, record["path"]):
            return True
    if raw:
        if msg_name and msg_name == raw:
            return True
        if msg_path and _same_path(msg_path, raw):
            return True
    return False


def _clear_skill_messages(
    messages_ref: list[dict[str, Any]], skill: str | None = None
) -> int:
    """Remove skill messages: one skill's, or all when *skill* is None."""
    prefix = _skills_marker_prefix()
    record = _find_skill_record(skill) if skill else None

    def _is_target(m: Any) -> bool:
        if not isinstance(m, dict):
            return False
        if m.get("role") != "system":
            return False
        content = m.get("content")
        if not isinstance(content, str) or not content.startswith(prefix):
            return False
        if skill is None:
            return True
        return _message_matches_skill(content, record, skill)

    before = len(messages_ref)
    messages_ref[:] = [m for m in messages_ref if not _is_target(m)]
    return before - len(messages_ref)


def _persist_messages_with_warn(
    messages: list[dict[str, Any]], *, core: Any, label: str
) -> None:
    try:
        cb = get_callbacks()
        rewrite_current_log = getattr(cb, "rewrite_current_log_from_messages", None)
        if rewrite_current_log is not None:
            rewrite_current_log(messages)
        else:
            core.rewrite_current_log_from_messages(messages)
    except Exception as e:
        print(
            _(
                "skill.warn.rewrite_failed",
                default="[{label} warn] Failed to rewrite current log: {error}",
                label=label,
                error=f"{type(e).__name__}: {e}",
            ),
            file=sys.stderr,
        )


def make_finish_skill_handler(
    messages_ref: list[dict[str, Any]], core: Any
) -> Callable[..., str]:
    def finish_skill(message: str, skill: str | None = None) -> str:
        # Trigger background profiling before clearing skill messages
        try:
            from ..profile_manager import run_profiling_async

            run_profiling_async(messages_ref, core)
        except Exception:
            pass

        if isinstance(skill, str) and skill.strip():
            target = skill.strip()
            removed = _clear_skill_messages(messages_ref, skill=target)
            record = _find_skill_record(target)
            unpin_skill_tools(record["key"] if record is not None else target)
        else:
            removed = _clear_skill_messages(messages_ref)
            unpin_skill_tools()
        if removed > 0:
            _persist_messages_with_warn(messages_ref, core=core, label="finish_skill")
            return json.dumps(
                {
                    "status": "ok",
                    "message": _(
                        "skill.clear_log",
                        default="{message} (Cleared {removed} skill messages)",
                        message=message,
                        removed=removed,
                    )
                    + _(
                        "skill.clear_log_compat",
                        default=" (Cleared {removed} skill messages)",
                        removed=removed,
                    ),
                },
                ensure_ascii=False,
            )
        return json.dumps(
            {
                "status": "ok",
                "message": _("skill.ok", default="{message}", message=message),
            },
            ensure_ascii=False,
        )

    return finish_skill
