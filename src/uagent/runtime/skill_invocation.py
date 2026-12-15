"""Run a skill by name: ``:skills <name>`` and the ``:<name>`` shortcut.

Commands always win over skills. Built-in ``:`` commands include file
operations such as ``:rm`` and ``:mv``, so a skill (possibly from a trusted
project) must never change what such a command does. A skill whose name is
taken by a command is still reachable as ``:skills <name>``; ``:skills``
lists such skills with a hint.

Plugin skills can also be named ``<plugin>:<skill>``, as in Claude Code
(``/plugin:skill``). ``:<plugin>:<skill>`` reaches one only when the plugin
has no command of that name (commands win), so ``:skills <plugin>:<skill>``
is the reliable form.
"""

from __future__ import annotations

import os
from typing import Any

# ``:skills`` subcommands handled before a skill name (see
# ``util_cmd_session._handle_cmd_skills``). Dynamic subcommands registered
# by tool modules (install, uninstall, apm, ...) are added at runtime.
SKILLS_SUBCOMMANDS = frozenset(
    {
        "list",
        "find",
        "search",
        "grep",
        "active",
        "status",
        "show",
        "clear",
        "off",
        "unset",
        "reset",
        "trust",
        "untrust",
        "trusted",
    }
)


def command_names() -> set[str]:
    """Names of every top-level ``:`` command (built-in and dynamic)."""
    names: set[str] = set()
    try:
        from ..plugin_shared import RESERVED_COLON_COMMANDS

        names |= {str(n).lower() for n in RESERVED_COLON_COMMANDS}
    except Exception:
        pass
    try:
        from ..tools._dynamic_commands import get_dynamic_commands_map

        names |= {str(n).lower() for n in get_dynamic_commands_map()}
    except Exception:
        pass
    return names


def skills_subcommand_names() -> set[str]:
    """Words that ``:skills <word>`` treats as a subcommand, not a skill."""
    names = set(SKILLS_SUBCOMMANDS)
    try:
        from ..tools._dynamic_commands import get_dynamic_commands_map

        names |= {str(n).lower() for n in get_dynamic_commands_map().get("skills", [])}
    except Exception:
        pass
    names.discard("")
    return names


def shortcut_conflict(name: str) -> bool:
    """Whether ``:<name>`` runs a command instead of the skill."""
    head = str(name or "").strip().lower().split(":", 1)[0]
    return bool(head) and head in command_names()


def subcommand_conflict(name: str) -> bool:
    """Whether ``:skills <name>`` runs a subcommand instead of the skill."""
    return str(name or "").strip().lower() in skills_subcommand_names()


def _plugin_of(item: dict[str, Any]) -> str:
    """The plugin a skill comes from (``.../plugins/<plugin>/skills/...``)."""
    parts = os.path.normpath(str(item.get("path") or "")).split(os.sep)
    for index in range(len(parts) - 2):
        if parts[index] == "plugins" and parts[index + 2] == "skills":
            return parts[index + 1]
    return ""


def find_skill(items: list[Any], name: str) -> dict[str, Any] | None:
    """The skill *name* refers to among ``skills_list`` rows, or None.

    *name* is a skill name or ``<plugin>:<skill>``. A shadowed skill (one
    whose name a higher-precedence skill owns) is matched only through its
    plugin form; when several installations of the same plugin skill
    match, the highest-precedence one (``precedence``) wins.
    """
    wanted = str(name or "").strip()
    if not wanted:
        return None
    plugin = ""
    skill_name = wanted
    if ":" in wanted:
        plugin, skill_name = wanted.split(":", 1)
    candidates: list[dict[str, Any]] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("name") or "").strip() != skill_name:
            continue
        if plugin:
            if _plugin_of(item) == plugin:
                candidates.append(item)
        elif not item.get("shadowed_by"):
            candidates.append(item)
    if not candidates:
        return None
    return min(
        candidates,
        key=lambda item: (
            item.get("precedence")
            if isinstance(item.get("precedence"), int)
            else float("inf")
        ),
    )


# Completion snapshot: the skill names the user can run, refreshed at most
# every few seconds (completion runs on every key press).
_COMPLETION_TTL_SECONDS = 10.0
_completion_cache: dict[str, Any] = {"key": None, "at": 0.0, "skills": []}


def invocable_skills(
    *, max_age: float = _COMPLETION_TTL_SECONDS
) -> list[dict[str, str]]:
    """Skills the user can run by name, for completion and command pickers.

    Each entry has ``name`` (a skill name, or ``<plugin>:<skill>`` for a
    plugin's skill) and ``description``. Skills hidden with
    ``user-invocable: false`` are left out; a shadowed skill appears only in
    its plugin form. Cached for *max_age* seconds per working directory.
    """
    import time

    key = os.getcwd()
    now = time.monotonic()
    cache = _completion_cache
    if cache["key"] == key and now - float(cache["at"]) < max_age:
        return list(cache["skills"])

    skills: list[dict[str, str]] = []
    try:
        import json

        from ..tools.skills_list_tool import run_tool as skills_list_tool

        res = json.loads(skills_list_tool({"root_dir": "", "recursive": True}))
        rows = res.get("d", {}).get("skills") if isinstance(res, dict) else None
    except Exception:
        rows = None
    seen: set[str] = set()
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or row.get("user_invocable") is False:
            continue
        name = str(row.get("name") or "").strip()
        if not name:
            continue
        description = " ".join(str(row.get("description") or "").split())
        names = [] if row.get("shadowed_by") else [name]
        plugin = _plugin_of(row)
        if plugin:
            names.append(f"{plugin}:{name}")
        for entry in names:
            if entry not in seen:
                seen.add(entry)
                skills.append({"name": entry, "description": description})
    skills.sort(key=lambda s: s["name"])
    cache.update({"key": key, "at": now, "skills": skills})
    return list(skills)


def clear_completion_cache() -> None:
    _completion_cache.update({"key": None, "at": 0.0, "skills": []})


def skills_picker_choices(known: set[str]) -> list[dict[str, str]]:
    """Extra ``:skills`` choices for the Web command picker.

    The built-in ``trust`` / ``untrust`` / ``trusted`` subcommands, then the
    skills the user can run by name. *known* holds the subcommands already
    listed. A skill named like a ``:skills`` subcommand (``clear``,
    ``trust``) is left out: selecting it would run the subcommand.
    """
    choices = [
        {"name": sub, "summary": "", "usage": f":skills {sub}"}
        for sub in ("trust", "untrust", "trusted")
        if sub not in known
    ]
    taken = {str(n).lower() for n in known} | skills_subcommand_names()
    for skill in invocable_skills():
        if skill["name"].lower() in taken:
            continue
        choices.append(
            {
                "name": skill["name"],
                "summary": skill["description"],
                "usage": f":skills {skill['name']} [request]",
            }
        )
    return choices
