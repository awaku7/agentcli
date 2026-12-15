"""Startup catalog of Agent Skills (name, description, location).

The Agent Skills client guide asks clients to tell the model, at session
start, which skills exist: the name and description of each skill, and
where its ``SKILL.md`` is. The full body is loaded only when the model (or
the user, with ``:skills``) activates a skill.

This module builds that catalog as one system message. It is on by default
and is turned off with ``UAGENT_SKILLS_CATALOG=0``. Project skills appear
only when the project is trusted (``:skills trust``); when an untrusted
project has skills, the user is told once and the skills are left out.
"""

from __future__ import annotations

import html
import logging
import os
from dataclasses import dataclass
from typing import Any

from ..env_utils import env_get
from ..i18n import _

logger = logging.getLogger(__name__)

# Marks the catalog system message in a history. Distinct from the
# "[SKILL] " prefix of skill activation messages.
CATALOG_MARKER = "[SKILL CATALOG] "

_OFF_VALUES = ("0", "false", "no", "off")

# Projects whose hidden-skills notice was already shown in this process.
_notified_projects: set[str] = set()


@dataclass(frozen=True)
class CatalogEntry:
    name: str
    description: str
    location: str  # absolute path of SKILL.md
    scope: str


def _runtime_tools_enabled() -> bool:
    """The resolved tool setting (``core.tools_enabled``).

    Every entry point resolves ``--use-tool`` / ``--no-use-tool`` over
    ``UAGENT_USE_TOOL`` into this flag at startup, so the catalog follows
    the same decision as the round loop.
    """
    try:
        from .. import core as _core

        return bool(getattr(_core, "tools_enabled", True))
    except Exception:
        return True


def _sandboxed() -> bool:
    """Whether this context runs in Sandbox mode (fails closed).

    True when the dispatch context is bound to a sandbox, or when this is
    a Web server started with a sandbox: some Web paths (HTTP handlers,
    chat commands) run without the execution profile bound, and must not
    put host skill metadata into a room either.
    """
    import sys

    try:
        from .execution_broker import current_sandbox_enabled

        if current_sandbox_enabled():
            return True
    except Exception:
        return True
    rooms = sys.modules.get("uagent.web_impl.rooms")
    manager = getattr(rooms, "web_manager", None) if rooms is not None else None
    return bool(getattr(manager, "sandbox_enabled", False))


def catalog_enabled(tools_enabled: bool | None = None) -> bool:
    """Whether the startup catalog is sent (``UAGENT_SKILLS_CATALOG``, default on).

    Off as well when tools are disabled: without tools the model has no
    way to load a skill. ``tools_enabled`` defaults to the resolved
    runtime setting (``core.tools_enabled``). Off in Sandbox mode too:
    the skill roots are host directories, so listing them would expose
    host paths to the sandboxed session, whose tool set has no
    ``skills_load``.
    """
    value = (env_get("UAGENT_SKILLS_CATALOG", "") or "").strip().lower()
    if value in _OFF_VALUES:
        return False
    if _sandboxed():
        return False
    if tools_enabled is None:
        tools_enabled = _runtime_tools_enabled()
    return bool(tools_enabled)


def collect_catalog_entries(cwd: str | None = None) -> list[CatalogEntry]:
    """Skills to list in the catalog, one per name, highest precedence first.

    Follows the client guide's lenient loading: a skill whose frontmatter
    cannot be read at all, or that has no description, is skipped with an
    error in the log; a name problem (a mismatch with the directory, a bad
    character, a missing name) is logged as a warning and the skill is
    listed anyway, under its directory name when it has no name. When two
    skills share a name, the one under the higher-precedence root wins and
    the other is logged as shadowed. A skill with
    ``disable-model-invocation: true`` is left out (only the user runs it).
    """
    from ..tools.agent_skills_shared import (
        get_skill_roots,
        iter_skill_dirs,
        load_skill_frontmatter_only,
        skill_md_path,
        skill_model_invocable,
        validate_skill_frontmatter,
    )

    entries: list[CatalogEntry] = []
    owners: dict[str, str] = {}
    for root in get_skill_roots(cwd):
        for skill_dir in iter_skill_dirs(root.path, recursive=True):
            location = os.path.abspath(skill_md_path(skill_dir))
            try:
                fm = load_skill_frontmatter_only(skill_dir, lenient=True)
            except Exception as exc:
                logger.error("skipping skill %s: %s", location, exc)
                continue

            description = fm.get("description")
            if not isinstance(description, str) or not description.strip():
                logger.error("skipping skill %s: no description", location)
                continue

            name = fm.get("name")
            if not isinstance(name, str) or not name.strip():
                name = os.path.basename(os.path.abspath(skill_dir))
            name = name.strip()

            _ok, errors, warnings = validate_skill_frontmatter(skill_dir, fm)
            for problem in errors + warnings:
                logger.warning("skill %s: %s", location, problem)

            owner = owners.get(name)
            if owner is not None:
                logger.warning(
                    "skill %s is shadowed by %s (same name %r)", location, owner, name
                )
                continue
            owners[name] = location
            if not skill_model_invocable(fm):
                # disable-model-invocation: only the user runs it. It still
                # owns its name, so a lower-precedence skill of the same
                # name is not listed in its place.
                continue
            entries.append(
                CatalogEntry(
                    name=name,
                    description=" ".join(description.split()),
                    location=location,
                    scope=root.scope,
                )
            )
    return entries


# Tools the catalog tells the model to use.
SKILL_TOOLS = ("skills_load", "skills_read_file")


def ensure_skill_tools() -> list[str]:
    """Make the tools the catalog relies on available to the model.

    ``skills_load`` and ``skills_read_file`` are normally loaded on demand,
    which needs ``tool_load``; embedded mode hides that. So when a catalog
    is sent, they are loaded (after the tools the user chose, keeping that
    order) and pinned against auto-unload. Returns the names loaded now.
    """
    loaded_now: list[str] = []
    try:
        from .. import tools as _tools
        from ..tools._tool_load_util import enable_single_tool, pin_tool
    except Exception:
        return loaded_now
    try:
        # Initialize the registry first, through the cached tool manifest.
        # enable_single_tool() searches every tool module, and before the
        # registry is initialized that search imports all of them (some
        # tool imports install missing packages).
        _tools._ensure_loaded()
    except Exception as exc:
        logger.warning("could not initialize tools for the skill catalog: %s", exc)
        return loaded_now
    registered = {
        str((spec.get("function") or {}).get("name") or "")
        for spec in list(getattr(_tools, "TOOL_SPECS", []) or [])
        if isinstance(spec, dict)
    }
    for name in SKILL_TOOLS:
        if name in registered:
            continue
        try:
            if enable_single_tool(name, append=True):
                pin_tool(name, reason="used by the Agent Skills catalog")
                loaded_now.append(name)
        except Exception as exc:
            logger.warning("could not load %s for the skill catalog: %s", name, exc)
    return loaded_now


def format_catalog(entries: list[CatalogEntry]) -> str:
    """The catalog system message for ``entries`` (empty for no entries)."""
    if not entries:
        return ""
    lines = [
        CATALOG_MARKER.rstrip(),
        _("## Agent Skills"),
        _(
            "The skills below give specialized instructions for particular tasks. "
            "When a task matches a skill's description, activate the skill before "
            "doing the task: call skills_load with skill_dir set to the directory "
            "that holds its SKILL.md (load the skills_load tool first if it is not "
            "available). Relative paths in a skill are relative to that directory; "
            "read bundled files with skills_read_file only when the instructions "
            "need them."
        ),
        "<available_skills>",
    ]
    for e in entries:
        lines += [
            "  <skill>",
            f"    <name>{html.escape(e.name)}</name>",
            f"    <description>{html.escape(e.description)}</description>",
            f"    <location>{html.escape(e.location)}</location>",
            "  </skill>",
        ]
    lines.append("</available_skills>")
    return "\n".join(lines)


def _notify_hidden_project_skills(cwd: str) -> None:
    """Tell the user once per project that its skills were left out."""
    from ..tools.agent_skills_shared import untrusted_project_skill_roots

    key = os.path.normcase(os.path.realpath(cwd))
    if key in _notified_projects:
        return
    hidden = untrusted_project_skill_roots(cwd)
    if not hidden:
        return
    _notified_projects.add(key)
    text = _(
        "[skills] Project skills in %(roots)s are not loaded because this "
        "project is not trusted. Run ':skills trust' to trust it."
    ) % {"roots": ", ".join(hidden)}
    try:
        from .display_channel import post_notice

        post_notice(text, source="skills")
    except Exception:
        logger.warning("%s", text)


def build_catalog_message(
    cwd: str | None = None, *, tools_enabled: bool | None = None
) -> dict[str, Any] | None:
    """The catalog system message for this session, or None.

    None when the catalog is disabled, tools are off, or no skills are
    found (the guide asks to omit the catalog entirely then).
    """
    if not catalog_enabled(tools_enabled):
        return None
    base = cwd or os.getcwd()
    try:
        _notify_hidden_project_skills(base)
    except Exception:
        pass
    text = format_catalog(collect_catalog_entries(base))
    if not text:
        return None
    return {"role": "system", "content": text}


def is_catalog_message(message: Any) -> bool:
    if not isinstance(message, dict) or message.get("role") != "system":
        return False
    content = message.get("content")
    return isinstance(content, str) and content.startswith(CATALOG_MARKER.rstrip())


def refresh_catalog_in_messages(messages: list[Any], cwd: str | None = None) -> bool:
    """Replace the catalog in ``messages`` with a freshly built one.

    Used after the trust state changes. The new catalog takes the old one's
    place, or goes after the leading system messages when there was none;
    it is removed when no skills remain. Returns True when ``messages``
    changed.
    """
    index = next((i for i, m in enumerate(messages) if is_catalog_message(m)), None)
    new_msg = build_catalog_message(cwd)
    if index is None:
        if new_msg is None:
            return False
        ensure_skill_tools()
        index = 0
        while index < len(messages) and (
            isinstance(messages[index], dict)
            and messages[index].get("role") == "system"
        ):
            index += 1
        messages.insert(index, new_msg)
        return True
    old = messages[index]
    messages[:] = [m for m in messages if not is_catalog_message(m)]
    if new_msg is None:
        return True
    ensure_skill_tools()
    messages.insert(index, new_msg)
    return new_msg.get("content") != old.get("content")


def without_catalog(messages: list[Any]) -> list[Any]:
    """``messages`` without the catalog (a new list)."""
    return [m for m in messages if not is_catalog_message(m)]


def drop_catalog(messages: list[Any]) -> bool:
    """Remove the catalog from ``messages`` in place. True when removed."""
    kept = without_catalog(messages)
    if len(kept) == len(messages):
        return False
    messages[:] = kept
    return True
