"""Session / memory / skill related :commands (skills, clean, load, shrink, mem, ...).

Moved from util_tools.py.
"""

from __future__ import annotations

import datetime as _datetime
from contextlib import contextmanager
from contextvars import ContextVar
import glob
import json
import os
import re
import sys
import time
import unicodedata
from typing import Any

from . import tools
from .env_utils import env_get
from .i18n import _
from .tools import long_memory as personal_long_memory
from .tools.context import get_callbacks
from .runtime.session_command_service import SessionCommandService
from .runtime.session_store_keywords import session_title
from .runtime.session_restore import apply_persisted_state, bind_session
from .util_common import CommandResult
from .util_message import (
    _extract_last_cwd_from_messages,
    _format_cwd_system_content,
    _format_skill_system_content,
    _has_active_skill_path,
    _insert_cwd_system_message,
    _read_session_metadata,
    _read_raw_log_messages,
    _skills_marker_prefix,
    insert_tools_system_message,
)

# Default translation function used when core.tr is not provided.
tr = _
tr_ = _

_SESSION_SELECTION_CONTEXT: ContextVar[Any] = ContextVar(
    "session_selection_context", default=None
)


@contextmanager
def bind_session_selection_context(owner: Any):
    """Keep Web command selection state on its room rather than shared core."""
    token = _SESSION_SELECTION_CONTEXT.set(owner)
    try:
        yield
    finally:
        _SESSION_SELECTION_CONTEXT.reset(token)


class RoomSessionBusyError(RuntimeError):
    """A running Web turn owns the room history and continuation state."""


@contextmanager
def guard_room_session_command(
    room: Any, command_name: str, *, serialize_all: bool = False
):
    """Serialize session-changing Web commands with the room's worker."""
    if not serialize_all and command_name not in {"load", "cont", "sessions"}:
        yield
        return
    if not room.worker_lock.acquire(blocking=False):
        raise RoomSessionBusyError(
            "A turn is running in this room; retry after it ends"
        )
    try:
        yield
    finally:
        room.worker_lock.release()


def _session_selection_owner(core: Any) -> Any:
    owner = _SESSION_SELECTION_CONTEXT.get()
    return core if owner is None else owner


@contextmanager
def bind_room_session_runtime(core: Any, room: Any):
    """Install a loaded room's state while the Web global worker lock is held."""
    if not getattr(room, "session_id", None):
        yield
        return
    missing = object()
    names = (
        "session_id",
        "_session_store_active_id",
        "responses_state",
        "tool_context",
        "agent_state_manager",
        "mcp_request_generation",
    )
    previous = {name: getattr(core, name, missing) for name in names}
    bound_session_id = room.session_id
    callbacks = get_callbacks()
    callback_state = (callbacks.session_id, callbacks.session_store)
    try:
        bind_session(core, room.session_id, getattr(core, "session_store", None))
        for name in names[2:]:
            if hasattr(room, name):
                setattr(core, name, getattr(room, name))
        yield
    finally:
        # A :load may have replaced this room's session mid-turn. Do not
        # overwrite its newly restored continuation with the old worker state.
        if room.session_id == bound_session_id:
            for name in names[2:]:
                if hasattr(room, name) and hasattr(core, name):
                    setattr(room, name, getattr(core, name))
        for name, value in previous.items():
            if value is missing:
                if hasattr(core, name):
                    delattr(core, name)
            else:
                setattr(core, name, value)
        callbacks.session_id, callbacks.session_store = callback_state


def _restore_skill_command_hint(text: str) -> str:
    """Keep the executable ``:skills clear`` command untranslated."""
    return re.sub(r":skills\s*\S+(?=\s*[\(（])", ":skills clear", text)


def _format_session_timestamp(value: Any) -> str:
    """Render SQLite UTC timestamps in the user's local timezone."""
    raw = str(value or "").strip()
    if not raw:
        return "-"
    try:
        parsed = _datetime.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            # SQLite strftime('now') stores UTC without an offset.
            parsed = parsed.replace(tzinfo=_datetime.timezone.utc)
        return parsed.astimezone().strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError, OverflowError):
        return raw


def _session_preview(value: Any, limit: int = 100) -> str:
    """Return a compact single-line preview for a stored session message."""
    text = " ".join(str(value or "").split())
    if not text:
        return "-"
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _print_session_list_row(
    index: int,
    row: dict[str, Any],
    *,
    indent: str = "",
    matches: int | None = None,
    hit: str | None = None,
) -> None:
    """Print one session in the shared list-view format.

    ``:sessions list --verbose``, ``:load`` (no args), ``:sessions load`` (no
    args), ``:logs --verbose`` (sqlite) and ``:sessions search`` share this so the
    overview stays consistent: header + summary/first/last + id. ``search``
    adds ``matches`` to the header and one ``hit`` line before the id line.
    """
    header = f"{indent}[{index}] {_format_session_timestamp(row.get('created_at'))} | "
    if matches is not None:
        header += f"matches: {matches} | "
    message_count = row.get("message_count")
    if message_count is None:
        header += f"{row.get('project') or '-'}"
    else:
        header += f"{message_count} messages | {row.get('project') or '-'}"
    print(header)
    print(f"{indent}    summary: {_session_preview(row.get('summary'))}")
    if row.get("keywords"):
        print(f"{indent}    keywords: {_session_preview(row['keywords'])}")
    print(f"{indent}    first: {_session_preview(row.get('first_message'))}")
    print(f"{indent}    last:  {_session_preview(row.get('last_message'))}")
    if hit is not None:
        print(f"{indent}    hit: {hit}")
    entry_point = str(row.get("entry_point") or "").strip()
    if entry_point:
        print(f"{indent}    id: {row['session_id']} | {entry_point}")
    else:
        print(f"{indent}    id: {row['session_id']}")


def _print_session_compact_row(
    index: int,
    row: dict[str, Any],
    *,
    indent: str = "",
) -> None:
    """Print the one-line overview used by ``:sessions list``.

    The full row is useful when selecting/loading a session, but is too noisy
    for a plain inventory. Keep the index, timestamp, project, and a short
    description so the compact view remains useful without expanding every
    session into several lines.
    """
    message_count = row.get("message_count")
    count = f"{message_count} messages" if message_count is not None else "-"
    description = session_title(row) or "-"
    project = row.get("project") or "-"
    print(
        f"{indent}[{index}] {_format_session_timestamp(row.get('created_at'))} | "
        f"{count} | {project} | {description} | id: {row['session_id']}"
    )


def _tr(text: str) -> str:
    """Translate ``text`` but never return an empty string.

    Some catalogs contain ``msgstr ""`` entries (e.g. ``[load] SQLite session
    loaded`` in ja). gettext then returns ``""`` and the header line silently
    disappears, so fall back to the source text in that case.
    """
    try:
        translated = _(text)
    except Exception:
        return text
    if isinstance(translated, str) and translated:
        return translated
    return text


def _session_detail_row(store: Any, session_id: str) -> dict[str, Any] | None:
    """Return the list-view row for a session (summary/first/last included).

    ``store.get_session()`` only returns the raw ``sessions`` row, so loaded
    detail blocks would print ``-`` for summary/first/last. ``list_sessions()``
    carries those joined fields, so prefer it and fall back to ``get_session()``.
    """
    try:
        for row in store.list_sessions():
            try:
                if str(row.get("session_id")) == str(session_id):
                    return row
            except Exception:
                continue
    except Exception:
        pass
    try:
        row = store.get_session(session_id)
        return dict(row) if isinstance(row, dict) else None
    except Exception:
        return None


def _print_timers_since_last_message(messages: list[Any], *, prefix: str) -> None:
    """Say how many timers ran in a session after the user last wrote in it."""
    from .scheduler.delivery import TIMER_TEXT_PREFIX

    count = 0
    for message in reversed(messages):
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        if not str(message.get("content") or "").startswith(TIMER_TEXT_PREFIX):
            break
        count += 1
    if count:
        print(
            _("%(prefix)s  timers run since your last message: %(count)d")
            % {"prefix": prefix, "count": count}
        )


def _print_session_loaded_detail(
    session_row: dict[str, Any] | None,
    loaded_count: int,
    *,
    prefix: str,
) -> None:
    """Print the shared loaded-session detail block.

    ``prefix`` is ``[load]`` or ``[sessions]`` so each command keeps its
    own tag while the item layout stays identical.
    """
    if session_row is None:
        return
    print(
        _("%(prefix)s  created: %(created)s")
        % {
            "prefix": prefix,
            "created": _format_session_timestamp(session_row.get("created_at")),
        }
    )
    print(
        _("%(prefix)s  project: %(project)s")
        % {"prefix": prefix, "project": session_row.get("project") or "-"}
    )
    print(
        _("%(prefix)s  messages: %(count)d") % {"prefix": prefix, "count": loaded_count}
    )
    summary = _session_preview(session_row.get("summary"))
    if summary != "-":
        print(
            _("%(prefix)s  summary: %(summary)s")
            % {"prefix": prefix, "summary": summary}
        )
    print(
        _("%(prefix)s  first: %(first)s")
        % {
            "prefix": prefix,
            "first": _session_preview(session_row.get("first_message")),
        }
    )
    print(
        _("%(prefix)s  last:  %(last)s")
        % {"prefix": prefix, "last": _session_preview(session_row.get("last_message"))}
    )


def _capture_outgoing_session(
    messages_ref: list[dict[str, Any]] | None, *, core: Any
) -> tuple[list[dict[str, Any]], str, str] | None:
    """Snapshot the outgoing conversation for session-end consolidation.

    The snapshot — messages, session id, memory project — must be
    taken BEFORE a load applies the destination's context: restoring
    a SQLite session rebinds the session id and the workdir first, so
    a snapshot taken afterwards would consolidate the outgoing
    conversation under the destination's id (marking the wrong
    session as covered) and into the destination project's memory.
    When a Web room owns the selection, the room's base directory
    names the project: ``Room.set_base_dir()`` never changes the
    process workdir, so the plain resolution would fall back to the
    server's startup directory instead.
    Returns None when there is nothing to snapshot.
    """
    try:
        if not messages_ref:
            return None
        from .runtime.memory_scope import resolve_memory_project
        from .runtime.session_store import project_id_from_path

        owner = _session_selection_owner(core)
        session_id = str(
            getattr(owner, "session_id", None)
            or getattr(core, "_session_store_active_id", "")
            or getattr(core, "session_id", "")
            or getattr(core, "SESSION_ID", "")
            or ""
        )
        project = resolve_memory_project()
        base_dir = str(getattr(owner, "base_dir", "") or "").strip()
        if base_dir and not str(env_get("UAGENT_MEMORY_PROJECT", "") or "").strip():
            # A Web room owns the selection: its directory, not the
            # process workdir, names the outgoing conversation's
            # project. The explicit UAGENT_MEMORY_PROJECT override
            # (already applied by resolve_memory_project) still wins.
            project = project_id_from_path(base_dir)
        return list(messages_ref), session_id, project
    except Exception:
        return None


def _consolidate_captured_session(
    captured: tuple[list[dict[str, Any]], str, str] | None, *, core: Any
) -> None:
    """Fire session-end consolidation for a captured outgoing session.

    Best-effort — a failure here must never block the switch itself.
    """
    try:
        if not captured:
            return
        from .runtime.memory_consolidation import run_session_end_consolidation

        messages, session_id, project = captured
        run_session_end_consolidation(
            messages, core, session_id=session_id, project=project
        )
    except Exception:
        pass


def _consolidate_outgoing_session(
    messages_ref: list[dict[str, Any]] | None, *, core: Any
) -> None:
    """Capture and consolidate the outgoing conversation in one step.

    For load paths that apply no destination context first (log-file
    loads); SQLite loads capture before restoring and consolidate
    after, via :func:`_capture_outgoing_session` and
    :func:`_consolidate_captured_session`.
    """
    _consolidate_captured_session(
        _capture_outgoing_session(messages_ref, core=core), core=core
    )


def _holds_only_a_timer_run(row: dict[str, Any]) -> bool:
    """Whether a session was made by an OS timer and never continued."""
    from .scheduler.delivery import TIMER_TEXT_PREFIX

    first = str(row.get("first_message") or "")
    return first.startswith(TIMER_TEXT_PREFIX) and first == row.get("last_message")


def _refuse_session_of_running_timer(store: Any, session_id: str) -> bool:
    """Tell the user when a timer is adding to a session right now.

    Otherwise the session is taken for this process before its history is
    read, so a timer that fires meanwhile does not use it. The caller hands it
    back with ``_note_open_session`` in case it does not open it after all.
    """
    try:
        if store.claim_session_for_user(session_id):
            return False
    except Exception:
        # A failing check must not keep the user out of a conversation.
        return False
    print(
        _(
            "[load] A timer is running in this conversation. Open it again when "
            "the timer has finished."
        )
    )
    return True


def _note_open_session(store: Any, *, core: Any) -> None:
    """Record the session that is open after an attempt to load another one."""
    note = getattr(store, "note_open_session", None)
    current = getattr(core, "session_id", None)
    if callable(note) and current:
        note(current)


def _restore_sqlite_session_context(
    target: str, loaded: list[dict[str, Any]], *, core: Any, store: Any
) -> list[dict[str, Any]] | None:
    """Share the post-load context switch between :load and :sessions load.

    Applies tool-call boundary cleanup, restores the current system prompt
    when the stored session has none, marks the session most-recently-used,
    and restores tool context / Responses state. Returns the message list
    to put into the active context, or ``None`` when nothing loadable
    remains.
    """
    sanitize = getattr(core, "sanitize_messages_for_tools", None)
    if callable(sanitize):
        loaded = sanitize(loaded)
    if not loaded:
        return None
    _restore_session_tools(loaded)
    _clear_session_skills()
    restore_service = SessionCommandService(store)
    restore_plan = restore_service.build_restore_plan(
        target,
        loaded,
        system_prompt=getattr(core, "SYSTEM_PROMPT", None),
    )
    loaded = restore_plan.messages
    try:
        store.touch_session(target)
    except Exception as touch_exc:
        print(
            _("[load warn] Failed to update SQLite session recency: %(error)s")
            % {"error": touch_exc},
            file=sys.stderr,
        )
    owner = _session_selection_owner(core)
    if owner is core:
        bind_session(core, target, store)
        _restore_session_workdir(target, loaded, core=core, store=store)
    else:
        # A Web room owns its active session; do not rebind shared CLI/core
        # persistence or callbacks while another room is selecting history.
        owner.session_id = target
        owner._session_store_active_id = target
        owner.responses_state = {}
        owner.tool_context = {}
        from .runtime.agent_state import AgentStateManager

        owner.agent_state_manager = AgentStateManager()
        owner.mcp_request_generation = 0
        session_row = store.get_session(target)
        workdir_plan = SessionCommandService.plan_workdir(
            target,
            message_workdir=_extract_last_cwd_from_messages(loaded),
            session_project_path=(
                session_row.get("project_path") if session_row else None
            ),
            current_workdir=getattr(owner, "base_dir", None),
        )
        if workdir_plan is not None and callable(getattr(owner, "set_base_dir", None)):
            owner.set_base_dir(workdir_plan.target_path)
    apply_persisted_state(owner, restore_plan)
    return loaded


def _restore_session_workdir(
    target: str,
    messages: list[dict[str, Any]],
    *,
    core: Any,
    store: Any,
) -> str | None:
    """Restore the last workdir recorded by a SQLite session, if available."""
    message_workdir = _extract_last_cwd_from_messages(messages)
    session_project_path = None
    if not message_workdir:
        try:
            session_row = store.get_session(target)
            session_project_path = (
                session_row.get("project_path") if session_row else None
            )
        except Exception:
            session_project_path = None
    workdir_plan = SessionCommandService.plan_workdir(
        target,
        message_workdir=message_workdir,
        session_project_path=session_project_path,
    )
    if workdir_plan is None:
        return None
    target_cwd = workdir_plan.target_path
    try:
        previous = workdir_plan.previous_path
        if os.path.normcase(previous) == os.path.normcase(target_cwd):
            return previous
        os.chdir(target_cwd)
        current = os.getcwd()
        marker = {
            "role": "system",
            "content": _format_cwd_system_content(
                event="load",
                path=current,
                extra={"prev": previous, "session_id": target},
            ),
        }
        _insert_cwd_system_message(messages, marker)
        try:
            core.log_message(marker)
        except Exception:
            pass
        print(_("[load] workdir = %(path)s") % {"path": current})
        return current
    except Exception as exc:
        print(
            _("[load warn] Failed to chdir from loaded session: %(etype)s: %(err)s")
            % {"etype": type(exc).__name__, "err": exc},
            file=sys.stderr,
        )
        return None


def _session_tool_names(messages: list[dict[str, Any]]) -> set[str]:
    """Collect tool names referenced by a saved conversation."""
    names: set[str] = set()

    def add(value: Any) -> None:
        if isinstance(value, str) and value.strip():
            names.add(value.strip())

    def add_load_target(call_name: Any, arguments: Any) -> None:
        if str(call_name or "") not in {"tool_load", "load_tool"}:
            return
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except (TypeError, json.JSONDecodeError):
                return
        if isinstance(arguments, dict):
            add(
                arguments.get("name")
                or arguments.get("tool_name")
                or arguments.get("target")
            )

    for message in messages or []:
        if not isinstance(message, dict):
            continue
        if str(message.get("role") or "").lower() == "tool":
            add(message.get("name"))
        for call in message.get("tool_calls") or []:
            if not isinstance(call, dict):
                continue
            function = call.get("function")
            if isinstance(function, dict):
                add(function.get("name"))
                add_load_target(function.get("name"), function.get("arguments"))
            add(call.get("name"))
            add_load_target(call.get("name"), call.get("arguments"))
        # Responses API function-call items are commonly stored without role.
        if message.get("type") in {"function_call", "tool_call"}:
            add(message.get("name"))
    return names


def _restore_session_tools(messages: list[dict[str, Any]]) -> list[str]:
    """Best-effort re-enable tools referenced by a loaded session."""
    try:
        from .tools._tool_load_util import enable_single_tool
    except Exception:
        return []
    try:
        from . import tools as _tools

        visible_names = {
            str(spec.get("function", {}).get("name"))
            for spec in (_tools.get_tool_specs() or [])
            if isinstance(spec, dict) and isinstance(spec.get("function"), dict)
        }
    except Exception:
        visible_names = set()
    restored: list[str] = []
    for name in sorted(_session_tool_names(messages)):
        if name in visible_names:
            continue
        try:
            if enable_single_tool(name):
                restored.append(name)
        except Exception:
            # A removed tool or unavailable optional dependency must not make
            # the rest of the session unloadable.
            continue
    return restored


def _note_skill_reset() -> None:
    """Mark the bound Web room's skills as reset for its workers.

    Clearing skills here only releases registrations in this process.
    A pooled Web worker keeps its own registrations across turns --
    including direct ones an in-turn ``skills_load`` made, which no
    history message backs -- so the room carries a fresh reset token
    with its state and the worker drops the room's registrations when
    it sees the token change (``skill_history``'s
    ``apply_skill_reset_generation``).  Outside Web command handling
    no room is bound and there is no worker to notify.
    """
    try:
        room = _SESSION_SELECTION_CONTEXT.get()
        if room is None or not getattr(room, "room_id", None):
            return
        from uuid import uuid4

        room.skill_reset_generation = uuid4().hex
        # The reset also retires the room's direct-activation
        # snapshot: a replacement worker restores from it at turn
        # start, so leaving it would resurrect the skills this
        # reset just cleared.
        room.skill_activation_snapshot = []
    except Exception:
        pass


def _clear_session_skills() -> None:
    """Release the current owner's active skills on a session switch.

    Without this the previous session's hooks would keep firing in the
    loaded session, against its working directory. The release is
    scoped to the current owner (the Web room bound by the routes
    around command handling, or the default owner on the CLI): another
    room's in-flight skills keep their pins and hooks. The loaded
    session's own skills are not re-registered (the same treatment
    tool pins already had): loading a skill again re-activates its
    pins and hooks.
    """
    try:
        from .tools.skill_history import clear_active_skills

        clear_active_skills()
    except Exception:
        # A failure here must not make the session unloadable.
        pass
    _note_skill_reset()


def _load_skill_tools() -> None:
    """Make the tools used by Agent Skills visible to the next LLM round.

    Skill tools are not all preloaded. The ``:skills`` command is an explicit
    request to work with skills, so it can load individual tools on demand.
    Only the core read/list/validate tools are preloaded here.  Installation,
    marketplace search, uninstall, and ``finish_skill`` have separate
    lifecycles and should remain opt-in.
    """
    try:
        from .tools._tool_load_util import _find_tool_modules, enable_single_tool

        skill_tool_names = {
            "skills_list",
            "skills_load",
            "skills_validate",
            "skills_read_file",
        }
        discovered_names: set[str] = set()
        for _module_name, module in _find_tool_modules():
            spec = getattr(module, "TOOL_SPEC", None)
            function = spec.get("function", {}) if isinstance(spec, dict) else {}
            name = function.get("name") if isinstance(function, dict) else None
            if isinstance(name, str) and name in skill_tool_names:
                discovered_names.add(name)

        for name in sorted(discovered_names):
            # A failed optional tool (for example, one with a missing
            # dependency) must not make the :skills command unusable.
            try:
                enable_single_tool(name)
            except Exception:
                pass
    except Exception:
        # Skill listing/loading below has its own imports and error reporting.
        # Keep this convenience preload best-effort so it cannot change the
        # existing command behaviour when a tool module is unavailable.
        pass


_HOOK_DETAIL_MAX_CHARS = 500
_VALIDATION_LINES_MAX = 10


def _describe_skill_hooks(hooks: Any) -> list[str]:
    """One line per hook of a frontmatter ``hooks`` definition.

    Shows what each hook would do (the command, the HTTP target, the MCP
    tool) so the user approves the hooks themselves, not only the skill
    name. Long payloads are cut with an explicit "+N chars" marker so a
    truncated command never looks complete. Machine values (event,
    matcher, type) stay untranslated.
    """
    from .hooks_engine import SUPPORTED_TYPES

    lines: list[str] = []
    if not isinstance(hooks, dict):
        return lines
    for event, groups in hooks.items():
        if not isinstance(groups, list):
            continue
        for group in groups:
            if not isinstance(group, dict):
                continue
            # Same precedence as hooks_engine.find_matching_hooks: a group
            # whose own type is supported runs as a flat hook (its matcher
            # and nested hooks are ignored); otherwise its nested hooks run.
            if group.get("type") in SUPPORTED_TYPES:
                matcher = None
                entries = [group]
            else:
                matcher = group.get("matcher")
                nested = group.get("hooks")
                entries = (
                    [h for h in nested if isinstance(h, dict)]
                    if isinstance(nested, list)
                    else []
                )
            for hook in entries:
                hook_type = str(hook.get("type") or "?")
                if hook_type == "command":
                    detail = str(hook.get("command") or "")
                elif hook_type == "http":
                    detail = " ".join(
                        str(hook.get(k) or "") for k in ("method", "url") if hook.get(k)
                    )
                elif hook_type == "mcp_tool":
                    detail = "/".join(
                        str(hook.get(k) or "") for k in ("server", "tool")
                    )
                else:
                    detail = ""
                detail = detail.replace("\r", "\\r").replace("\n", "\\n")
                if len(detail) > _HOOK_DETAIL_MAX_CHARS:
                    rest = len(detail) - _HOOK_DETAIL_MAX_CHARS
                    detail = f"{detail[:_HOOK_DETAIL_MAX_CHARS]}... (+{rest} chars)"
                where = f"{event} [{matcher}]" if matcher else str(event)
                lines.append(f"  - {where}: {hook_type} {detail}".rstrip())
    return lines


def _skill_hooks_snapshot(skill_dir: str) -> tuple[Any, str | None]:
    """Read the skill's ``hooks`` once: ``(hooks, digest)``.

    The confirmation shows exactly this snapshot and the activation is
    checked against its digest, so a file changed between reads can never
    be activated on the strength of a confirmation that showed something
    else. Parsed leniently, like ``skills_load``, so a skill the loader
    accepts can be confirmed. ``digest`` is None when SKILL.md cannot be
    read.
    """
    try:
        from .tools.agent_skills_shared import load_skill_frontmatter_only
        from .util_message import _skill_hooks_digest

        frontmatter = load_skill_frontmatter_only(skill_dir, lenient=True)
        hooks = frontmatter.get("hooks") if isinstance(frontmatter, dict) else None
        return hooks, _skill_hooks_digest(hooks)
    except Exception:
        return None, None


def _skill_confirmation_details(skill: dict[str, Any], hooks: Any) -> str:
    """Extra text shown above the ``:skills`` confirmation question.

    Lists the hooks the skill would register (warning when any of them
    executes something) and the validation problems ``skills_list``
    found, so neither is approved unseen. ``hooks`` is the snapshot from
    :func:`_skill_hooks_snapshot`. Empty when there is nothing to show.
    """
    sections: list[str] = []
    if hooks is not None:
        try:
            from .hooks_engine import validate_skill_hooks
            from .tools.tool_policy import _skill_hooks_are_executable

            valid = validate_skill_hooks(hooks)
            executable = valid and _skill_hooks_are_executable(hooks)
        except Exception:
            valid, executable = False, False
        hook_lines = _describe_skill_hooks(hooks) if valid else []
        if hook_lines:
            block = [_("Hooks this skill registers (they run on later events):")]
            block.extend(hook_lines)
            if executable:
                block.append(
                    _(
                        "Warning: these hooks run commands or call services "
                        "(command / http / mcp_tool) without asking again."
                    )
                )
            sections.append("\n".join(block))

    problems: list[str] = []
    for key in ("errors", "warnings"):
        values = skill.get(key) if isinstance(skill, dict) else None
        if isinstance(values, list):
            problems.extend(str(v) for v in values if str(v).strip())
    if problems:
        block = [_("Validation problems found in this skill:")]
        block.extend(f"  - {p}" for p in problems[:_VALIDATION_LINES_MAX])
        if len(problems) > _VALIDATION_LINES_MAX:
            block.append(f"  - ... (+{len(problems) - _VALIDATION_LINES_MAX})")
        sections.append("\n".join(block))
    return "\n\n".join(sections)


def _invalidate_system_instruction_state(core: Any, client: Any, depname: str) -> None:
    """Make the next round resend the changed system messages.

    If the next Responses API call continued an older
    previous_response_id, the server would not see a newly inserted or
    changed system message. Clear only the continuation once; the next
    successful response stores a fresh previous_response_id for
    subsequent turns. Gemini/Vertex caches contain the previous system
    instructions too, so they are cleared and recreated by the next round.
    """
    try:
        from .core import clear_responses_continuation

        clear_responses_continuation()
    except Exception:
        pass

    try:
        state = getattr(core, "responses_state", {})
        provider = (
            str(state.get("provider", "")).lower() if isinstance(state, dict) else ""
        )
        if provider in ("gemini", "vertexai"):
            from .providers.gemini_cache_mgr import GeminiCacheManager

            GeminiCacheManager(depname).clear_cache(client)
    except Exception:
        pass


def _skills_project_dir() -> str:
    """The project directory ``:skills trust`` acts on.

    A Web room binds itself while its command runs, and its ``base_dir``
    can differ from the server's working directory; use the room's
    directory then, otherwise the current working directory.
    """
    owner = _SESSION_SELECTION_CONTEXT.get()
    base_dir = getattr(owner, "base_dir", None)
    if isinstance(base_dir, str) and base_dir and os.path.isdir(base_dir):
        return base_dir
    return os.getcwd()


def refresh_skill_catalog(
    messages_ref: list[dict[str, Any]],
    client: Any = None,
    depname: str = "",
    *,
    core: Any = None,
    project_dir: str | None = None,
) -> bool:
    """Rebuild the skill catalog in ``messages_ref`` after a change.

    Called when the trust state or the tool setting changes: the catalog
    follows both (it is dropped while tools are off). When the history
    changes, the next round resends the system messages and the history
    is persisted. Returns True when ``messages_ref`` changed.
    """
    try:
        from .runtime.skills_catalog import refresh_catalog_in_messages

        changed = refresh_catalog_in_messages(
            messages_ref, project_dir or _skills_project_dir()
        )
    except Exception:
        return False
    if not changed:
        return False
    room = _SESSION_SELECTION_CONTEXT.get()
    if room is not None and getattr(room, "room_id", None):
        # A Web room command runs with only the room's selection bound,
        # not its session runtime: the global core's continuation and log
        # belong to another session. Drop the room's own continuation so
        # its next turn resends the system messages. Nothing is persisted:
        # the catalog, like project instructions, is not restored by
        # :load, so the saved log does not need it.
        state = getattr(room, "responses_state", None)
        if isinstance(state, dict):
            state.pop("previous_response_id", None)
            state.pop("active_response_id", None)
        return True
    # The catalog is a system message: resend it next round.
    _invalidate_system_instruction_state(core, client, depname)
    if core is not None:
        _persist_messages_with_warn(messages_ref, core=core, label="skills")
    return True


def _handle_cmd_skills_trust(
    sub: str,
    messages_ref: list[dict[str, Any]],
    client: Any = None,
    depname: str = "",
    *,
    core: Any = None,
) -> CommandResult:
    """``:skills trust`` / ``untrust`` / ``trusted``.

    Project skills (``./.agents/skills``, ``./skills`` and so on) are found
    only in trusted projects, so a repository cannot add instructions
    without the user's consent. ``trust`` records the current directory,
    ``untrust`` removes it, and ``trusted`` lists the recorded projects.
    """
    from .tools.agent_skills_shared import (
        is_project_trusted,
        load_trusted_projects,
        trust_project,
        untrust_project,
    )

    project_dir = _skills_project_dir()
    if sub == "trusted":
        projects = load_trusted_projects()
        if not projects:
            print(_("[skills] No trusted projects."))
        for p in projects:
            print(f"- {p}")
        if is_project_trusted(project_dir):
            print(_("[skills] The current project is trusted."))
        else:
            print(_("[skills] The current project is not trusted."))
        return CommandResult()

    if sub == "trust":
        path, changed = trust_project(project_dir)
        msg = (
            _("[skills] Trusted project skills in %(path)s")
            if changed
            else _("[skills] Already trusted: %(path)s")
        )
    else:
        path, changed = untrust_project(project_dir)
        msg = (
            _("[skills] No longer trusting project skills in %(path)s")
            if changed
            else _("[skills] Not in the trusted list: %(path)s")
        )
    print(msg % {"path": path})

    if changed:
        refresh_skill_catalog(
            messages_ref, client, depname, core=core, project_dir=project_dir
        )
    return CommandResult()


def _skill_invocation_hint(item: dict[str, Any], number: int) -> str:
    """How to run a listed skill whose ``:<name>`` is taken by a command."""
    from .runtime.skill_invocation import shortcut_conflict, subcommand_conflict

    name = str(item.get("name") or "").strip()
    if not name or not shortcut_conflict(name):
        return ""
    if subcommand_conflict(name):
        return "    " + _(
            ":%(name)s is a command; run this skill with :skills %(number)d"
        ) % {"name": name, "number": number}
    return "    " + _(
        ":%(name)s is a command; run this skill with :skills %(name)s"
    ) % {"name": name}


def _append_skill_request(
    messages_ref: list[dict[str, Any]], request_text: str
) -> None:
    """Add the request typed after ``:<skill-name>`` as the user's message."""
    text = str(request_text or "").strip()
    if text:
        messages_ref.append({"role": "user", "content": text})


def invoke_skill_shortcut(
    command: str,
    arg: str,
    messages_ref: list[dict[str, Any]],
    client: Any,
    depname: str,
    *,
    core: Any,
    tr: Any,
) -> CommandResult | None:
    """``:<skill-name> [request]`` when no command has that name.

    Returns None when *command* names no skill the user can run, so the
    caller reports an unknown command. Commands are dispatched before this,
    so a skill never replaces a command.
    """
    from .runtime.skill_invocation import find_skill

    name = str(command or "").strip()
    if not name:
        return None
    try:
        from uagent.tools.skills_list_tool import run_tool as skills_list_tool

        res = json.loads(skills_list_tool({"root_dir": "", "recursive": True}))
        items = res.get("d", {}).get("skills") if isinstance(res, dict) else None
    except Exception:
        return None
    skill = find_skill(items if isinstance(items, list) else [], name)
    if skill is None or skill.get("user_invocable") is False:
        return None
    return _handle_cmd_skills(
        "",
        messages_ref,
        client,
        depname,
        core=core,
        tr=tr,
        exact_name=name,
        request_text=arg,
    )


def _handle_cmd_skills(
    arg: str,
    messages_ref: list[dict[str, Any]],
    client: Any,
    depname: str,
    *,
    core: Any,
    tr: Any,
    exact_name: str | None = None,
    request_text: str = "",
) -> CommandResult:
    """``:skills`` and its subcommands.

    ``exact_name`` (the ``:<name>`` shortcut) selects that skill directly
    without trying subcommands. ``request_text`` is sent as a user message
    after the skill is applied (``:<name> <request>``).
    """
    # ``:skills`` is the explicit opt-in point for the skill tool family.
    _load_skill_tools()

    if exact_name is None:
        # Try dynamic subcommands (e.g., install, uninstall)
        res = tools.handle_dynamic_command(
            "skills",
            arg,
            messages_ref=messages_ref,
            client=client,
            depname=depname,
            core=core,
            tr=tr,
        )
        if res is not None:
            return res

    a = (arg or "").strip() if exact_name is None else ""
    if a.lower() in ("trust", "untrust", "trusted"):
        return _handle_cmd_skills_trust(
            a.lower(), messages_ref, client, depname, core=core
        )

    if a.lower() in ("clear", "off", "unset", "reset"):
        from .tools.skill_history import _clear_skill_messages_detailed

        removed, finished = _clear_skill_messages_detailed(messages_ref)
        if finished:
            # User-form skill messages stay in the history as ordinary
            # text (deleting them would rewrite the history); tell the
            # model, once, that these skills no longer apply.
            from .util_message import SKILL_NOTE_KEY

            messages_ref.append(
                {
                    "role": "user",
                    "content": _(
                        "[Skill finished] %(names)s. Stop following the instructions of these skills."
                    )
                    % {"names": ", ".join(finished)},
                    SKILL_NOTE_KEY: True,
                }
            )
        # Clearing the skill messages ends every active skill: release
        # their tool pins and frontmatter hooks as well.
        try:
            from .tools.skill_history import clear_active_skills

            clear_active_skills()
        except Exception:
            pass
        _note_skill_reset()
        if removed <= 0:
            print(_("[skills] No active skill messages to clear."))
            return CommandResult()
        _persist_messages_with_warn(messages_ref, core=core, label="skills")
        print(_("[skills] Cleared %(n)d skill message(s).") % {"n": removed})
        return CommandResult()

    if a.lower() in ("active", "status", "show", "list"):
        prefix = _skills_marker_prefix()
        active = []
        from .util_message import is_active_skill_user_message, skill_record_of

        for m in messages_ref or []:
            if not isinstance(m, dict):
                continue
            if is_active_skill_user_message(m):
                record = skill_record_of(m) or {}
                active.append(
                    f"name={record.get('name') or ''} path={record.get('path')}"
                )
                continue
            if m.get("role") != "system":
                continue
            content = m.get("content")
            if not isinstance(content, str):
                continue
            if not content.startswith(prefix):
                continue
            # Show header only (first line)
            line = content.splitlines()[0].strip()
            if line.startswith(prefix):
                line = line[len(prefix) :].strip()
            active.append(line)

        if not active:
            print(_("[skills] No active skills."))
            return CommandResult()

        print(_("[skills] Active skills: %(n)d") % {"n": len(active)})
        for i, line in enumerate(active, start=1):
            print(_("[%(i)d] %(line)s") % {"i": i, "line": line})
        return CommandResult()

    try:
        from uagent.tools.human_ask_tool import run_tool as human_ask
        from uagent.tools.skills_list_tool import run_tool as skills_list_tool
        from uagent.tools.skills_load_tool import run_tool as skills_load_tool

        try:
            from uagent.tools import tools as loaded_tools
        except Exception:
            loaded_tools = None

        res_json = skills_list_tool(
            {
                "root_dir": "",
                "recursive": True,
                "include_invalid": True,
                "strict": False,
            }
        )
        try:
            items = res_json if isinstance(res_json, list) else json.loads(res_json)
        except (TypeError, json.JSONDecodeError) as exc:
            detail = str(res_json).strip()[:300]
            raise ValueError(f"skills_list returned invalid JSON: {detail!r}") from exc
        if isinstance(items, dict) and isinstance(items.get("d"), dict):
            # Standard envelope: the skill rows live in d.
            items = items["d"].get("skills") or []
        if not isinstance(items, list):
            items = []

        # A skill name (or <plugin>:<skill>) selects that skill directly:
        # ``:skills pdf`` and the ``:pdf`` shortcut.
        from .runtime.skill_invocation import find_skill

        named_skill = None
        wanted_name = exact_name
        search_form = (
            a.split(maxsplit=1)[0].lower()
            in {
                "list",
                "find",
                "search",
                "grep",
            }
            if a
            else False
        )
        if wanted_name is None and a and not a.isdigit() and not search_form:
            # (``:skills find <keyword>`` and the other search forms keep
            # their meaning even when a skill has that name.)
            wanted_name = a
        if wanted_name:
            named_skill = find_skill(items, wanted_name)
            if named_skill is None and exact_name is None and " " in wanted_name:
                # ``:skills <name> <request>``
                head, rest = wanted_name.split(maxsplit=1)
                named_skill = find_skill(items, head)
                if named_skill is not None:
                    wanted_name = head
                    request_text = request_text or rest
            if named_skill is not None and named_skill.get("user_invocable") is False:
                print(
                    _(
                        "[skills] %(name)s can only be used by the model (user-invocable: false)."
                    )
                    % {"name": wanted_name}
                )
                return CommandResult()

        # user-invocable: false hides a skill from the user (the model can
        # still load it).
        items = [
            it
            for it in items
            if not (isinstance(it, dict) and it.get("user_invocable") is False)
        ]
        if named_skill is not None:
            items = [named_skill]

        # Filter by keyword if provided (e.g. :skills list forecast, :skills find forecast)
        search_keyword = ""
        a_lower = a.strip().lower()
        for prefix in ("list ", "find ", "search ", "grep "):
            if a_lower.startswith(prefix):
                search_keyword = a_lower[len(prefix) :].strip()
                break
        if search_keyword:
            filtered = []
            for it in items:
                if not isinstance(it, dict):
                    continue
                name = (it.get("name") or "").lower()
                desc = (it.get("description") or "").lower()
                if search_keyword in name or search_keyword in desc:
                    filtered.append(it)
            if filtered:
                items = filtered
            else:
                print(
                    _("[skills] No skills matching '%(kw)s'.") % {"kw": search_keyword}
                )
                return CommandResult()

        if not items:
            print(_("[skills] No skills found."))
            return CommandResult()

        selected_idx: int | None = 0 if named_skill is not None else None
        a_norm = unicodedata.normalize("NFKC", a).strip()
        # Check if arg is a number for direct selection
        if named_skill is None and a_norm.isdigit():
            n = int(a_norm)
            if 1 <= n <= len(items):
                selected_idx = n - 1
            else:
                print(_("[skills] Out of range: %(n)d") % {"n": n})
                return CommandResult()

        # If not direct selection, show list and ask
        if selected_idx is None:
            print(_("[skills] Found %(n)d skills") % {"n": len(items)})
            for i, it in enumerate(items, start=1):
                if not isinstance(it, dict):
                    continue
                name = it.get("name") or "(unknown)"
                desc = it.get("description") or ""
                ok = bool(it.get("ok"))
                ok_mark = "OK" if ok else "WARN"
                print(
                    _("[%(i)d] (%(ok)s) %(name)s: %(desc)s")
                    % {"i": i, "ok": ok_mark, "name": name, "desc": desc}
                )
                # Lifecycle state is a stable machine-readable value; keep it
                # untranslated so it matches the JSON/API representation.
                print(f"    lifecycle_state={it.get('lifecycle_state') or 'draft'}")
                hint = _skill_invocation_hint(it, i)
                if hint:
                    print(hint)

            sel_msg = _(
                "Select a skill number to run. Enter c to cancel.\n"
                "Tip: :skills clear  (remove applied skills)\n"
                "Enter number:"
            )

            sel_msg = _restore_skill_command_hint(sel_msg)

            while selected_idx is None:
                sel_json = human_ask({"message": sel_msg})
                try:
                    sel = (
                        sel_json if isinstance(sel_json, dict) else json.loads(sel_json)
                    )
                except (TypeError, json.JSONDecodeError) as exc:
                    raise ValueError(
                        f"human_ask returned invalid JSON: {str(sel_json).strip()[:300]!r}"
                    ) from exc
                if isinstance(sel, dict) and isinstance(sel.get("d"), dict):
                    # Standard envelope: the reply lives in d.
                    sel = sel["d"]
                user_reply = unicodedata.normalize(
                    "NFKC", (sel.get("user_reply") or "")
                ).strip()
                low = user_reply.lower()
                if low in ("c", "cancel"):
                    print(_("[skills] Cancelled."))
                    return CommandResult()
                if not user_reply.isdigit():
                    print(_("[skills] Please enter a number or c."))
                    continue
                n = int(user_reply)
                if n < 1 or n > len(items):
                    print(_("[skills] Out of range: %(n)d") % {"n": n})
                    continue
                selected_idx = n - 1

        skill = items[selected_idx]
        if not isinstance(skill, dict):
            print(_("[skills] Invalid selection."))
            return CommandResult()

        name = skill.get("name") or "(unknown)"
        skill_dir = skill.get("path")
        if not isinstance(skill_dir, str) or not skill_dir.strip():
            print(_("[skills] Selected skill has no path."))
            return CommandResult()

        # A [SKILL] message in the history alone is not "already
        # active": after a session switch/restore the runtime pins and
        # hooks were cleared while the messages stayed, so selecting
        # the skill again is the explicit reactivation path and must
        # reach confirmation and registration. Only a skill whose
        # runtime state is still live is a duplicate selection.
        reactivating_skill = False
        if _has_active_skill_path(messages_ref, skill_dir):
            runtime_active = True
            try:
                from .tools.skill_history import is_skill_runtime_active

                runtime_active = is_skill_runtime_active(
                    name=skill.get("name"), path=skill_dir
                )
            except Exception:
                runtime_active = True
            if runtime_active:
                print(_("[skills] Already active: %(name)s") % {"name": name})
                if str(request_text or "").strip():
                    # ``:<name> <request>`` with the skill already active:
                    # send the request without activating it again.
                    _append_skill_request(messages_ref, request_text)
                    _persist_messages_with_warn(messages_ref, core=core, label="skills")
                    return CommandResult(run_llm=True)
                return CommandResult()
            reactivating_skill = True

        from .util_message import skill_injection_mode

        injection_mode = skill_injection_mode()
        if injection_mode == "system":
            confirm_msg = _(
                "Run this skill as a system-level instruction and keep it active in this session?\n\n"
                "Name: %(name)s\n"
                "Path: %(path)s\n\n"
                "Proceed? Enter y to run, or c to cancel."
            ) % {"name": name, "path": os.path.abspath(skill_dir)}
        else:
            confirm_msg = _(
                "Run this skill and keep it active in this session?\n\n"
                "Name: %(name)s\n"
                "Path: %(path)s\n\n"
                "Proceed? Enter y to run, or c to cancel."
            ) % {"name": name, "path": os.path.abspath(skill_dir)}
        shown_hooks, confirmed_digest = _skill_hooks_snapshot(skill_dir)
        details = _skill_confirmation_details(skill, shown_hooks)
        if details:
            confirm_msg = details + "\n\n" + confirm_msg

        conf_json = human_ask({"message": confirm_msg})
        try:
            conf = conf_json if isinstance(conf_json, dict) else json.loads(conf_json)
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError(
                f"human_ask returned invalid JSON: {str(conf_json).strip()[:300]!r}"
            ) from exc
        if isinstance(conf, dict) and isinstance(conf.get("d"), dict):
            # Standard envelope: the reply lives in d.
            conf = conf["d"]
        conf_reply = (conf.get("user_reply") or "").strip().lower()
        if conf_reply not in ("y", "yes"):
            print(_("[skills] Cancelled."))
            return CommandResult()

        from .tools.agent_skills_shared import user_skill_invocation

        with user_skill_invocation():
            doc_json = skills_load_tool({"skill_dir": skill_dir})
        try:
            doc = doc_json if isinstance(doc_json, dict) else json.loads(doc_json)
            if isinstance(doc, dict) and isinstance(doc.get("d"), dict):
                # Standard envelope: the skill doc lives in d.
                doc = doc["d"]
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError(
                f"skills_load returned invalid JSON: {str(doc_json).strip()[:300]!r}"
            ) from exc
        if not isinstance(doc, dict):
            raise ValueError("skills_load returned non-dict")

        # The hooks registered by skills_load must be the ones the user
        # just saw: if SKILL.md changed in between, undo the activation.
        loaded_frontmatter = doc.get("frontmatter")
        if not isinstance(loaded_frontmatter, dict):
            loaded_frontmatter = {}
        try:
            from .util_message import _skill_hooks_digest

            loaded_digest = _skill_hooks_digest(loaded_frontmatter.get("hooks"))
        except Exception:
            loaded_digest = None
        if confirmed_digest is None or loaded_digest != confirmed_digest:
            try:
                from .tools.skill_history import _skill_key, unpin_skill_tools

                unpin_skill_tools(
                    _skill_key(
                        loaded_frontmatter.get("name") or skill.get("name"),
                        skill_dir,
                    )
                )
            except Exception:
                pass
            print(
                _(
                    "[skills] Cancelled: the hooks of %(name)s changed after "
                    "confirmation. Run :skills again to review them."
                )
                % {"name": name}
            )
            return CommandResult()

        # Register the skill as active (per skill): pin the tools it
        # declares so the round-loop auto-unloader cannot remove them
        # while the skill is active, and register any frontmatter hooks.
        # skills_load above already registered it; registering again under
        # the same identity replaces the entry, so this stays idempotent.
        try:
            from .tools.skill_history import register_active_skill

            frontmatter = doc.get("frontmatter")
            if not isinstance(frontmatter, dict):
                frontmatter = {}
            allowed_tools = frontmatter.get("allowed-tools")
            if allowed_tools is None:
                allowed_tools = skill.get("allowed_tools")
            register_active_skill(
                name=skill.get("name") or frontmatter.get("name"),
                path=skill_dir,
                allowed_tools=allowed_tools,
                hooks=frontmatter.get("hooks"),
            )
        except Exception:
            # Skill execution should still work if optional pinning fails.
            pass

        try:
            tool_specs = (
                loaded_tools.get_tool_specs() if loaded_tools is not None else []
            )
        except Exception:
            tool_specs = []
        has_finish_skill = any(
            isinstance(spec, dict)
            and isinstance(spec.get("function"), dict)
            and spec["function"].get("name") == "finish_skill"
            for spec in (tool_specs or [])
        )
        if reactivating_skill:
            # End the restored activation before adding the fresh one, so
            # reactivation does not duplicate the instructions (a system
            # message is removed; a user-form message is marked finished).
            try:
                from .tools.skill_history import (
                    _clear_skill_messages as _clear_one_skill_messages,
                )

                _clear_one_skill_messages(messages_ref, skill=skill_dir)
            except Exception:
                pass

        if injection_mode != "system":
            # Default: the skill is this turn's user message, appended at
            # the current position. The history before it is unchanged, so
            # the prompt cache, the Responses continuation and the Gemini
            # cache all stay valid (nothing to clear).
            from .util_message import build_skill_user_message

            skill_user_msg = build_skill_user_message(
                skill=skill,
                doc=doc,
                include_finish_skill=has_finish_skill,
            )
            messages_ref.append(skill_user_msg)
            try:
                from .tools.skill_history import set_skill_message_content

                set_skill_message_content(skill_dir, skill_user_msg["content"])
            except Exception:
                pass
            _append_skill_request(messages_ref, request_text)
            _persist_messages_with_warn(messages_ref, core=core, label="skills")
            print(_("[skills] Applied: %(name)s") % {"name": name})
            return CommandResult(run_llm=True)

        content = _format_skill_system_content(
            skill=skill,
            doc=doc,
            include_finish_skill=has_finish_skill,
        )
        skill_system_msg = {"role": "system", "content": content}
        _insert_cwd_system_message(messages_ref, skill_system_msg)

        # A newly applied skill changes the system instructions.
        _invalidate_system_instruction_state(core, client, depname)

        _append_skill_request(messages_ref, request_text)
        _persist_messages_with_warn(messages_ref, core=core, label="skills")
        print(_("[skills] Applied: %(name)s") % {"name": name})
        return CommandResult(run_llm=True)

    except Exception as e:
        print(
            _("[skills error] %(etype)s: %(err)s")
            % {"etype": type(e).__name__, "err": e}
        )

    return CommandResult()


def _default_clean_threshold() -> int:
    """Default max user-turn count for short-log cleanup.

    Override with UAGENT_CLEAN_THRESHOLD (positive int). Falls back to 5.
    """
    raw = (env_get("UAGENT_CLEAN_THRESHOLD", "") or "").strip()
    if raw:
        try:
            n = int(raw)
            if n >= 0:
                return n
        except Exception:
            pass
    return 5


def _count_user_turns(messages: list[Any] | None) -> int:
    """Count user turns (role == user). Commands/system/tool rows are ignored."""
    n = 0
    for m in messages or []:
        if isinstance(m, dict) and m.get("role") == "user":
            n += 1
    return n


def _parse_clean_threshold(arg: str, *, tr: Any) -> int | None:
    threshold = _default_clean_threshold()
    a = (arg or "").strip()
    if not a:
        return threshold

    try:
        return int(a)
    except Exception:
        print(
            tr(
                "[clean] Invalid argument: %(arg)r (specify number=threshold; default is %(default)d)"
            )
            % {"arg": a, "default": threshold}
        )
        return None


def _collect_clean_targets(
    *,
    core: Any,
    threshold: int,
    tr: Any,
) -> tuple[bool, list[str], dict[str, int]]:
    try:
        log_files = core.find_log_files(exclude_current=False)
    except Exception as e:
        print(
            _("[clean error] Failed to get log list: %(etype)s: %(err)s")
            % {"etype": type(e).__name__, "err": e}
        )
        return False, [], {}

    targets: list[str] = []
    counts: dict[str, int] = {}

    for p in log_files:
        try:
            msgs = core.load_conversation_from_log(p)
            user_turns = _count_user_turns(msgs)
            counts[p] = user_turns
            if user_turns <= threshold:
                targets.append(p)
        except Exception as e:
            print(
                _("[clean warn] Skipped (parse failed): %(path)s (%(etype)s: %(err)s)")
                % {"path": p, "etype": type(e).__name__, "err": e}
            )

    return True, targets, counts


def _confirm_clean_delete(
    *, core: Any, threshold: int, targets: list[str], tr: Any
) -> bool:
    try:
        from uagent.tools.human_ask_tool import run_tool as human_ask

        cmd = ":clean"
        body_tpl = _(
            "will delete conversation log files (scheck_log_*.jsonl) from disk.\n"
            "Log dir: %(dir)s\n"
            "Rule: user turns (role=user) <= %(threshold)d\n"
            "Targets: %(n)d\n\n"
            "Proceed? Enter y to run, or c to cancel."
        )
        body = (tr(body_tpl) if callable(tr) else body_tpl) % {
            "dir": getattr(core, "BASE_LOG_DIR", "(unknown)"),
            "threshold": threshold,
            "n": len(targets),
        }
        res_json = human_ask({"message": f"{cmd} {body}"})
        res = json.loads(res_json)
        if isinstance(res, dict) and isinstance(res.get("d"), dict):
            # Standard envelope: the reply lives in d.
            res = res["d"]
        user_reply = (res.get("user_reply") or "").strip().lower()
        if user_reply not in ("y", "yes"):
            print(_("[clean] Cancelled."))
            return False
        return True
    except Exception as e:
        print(
            _("[clean error] Confirmation failed: %(etype)s: %(err)s")
            % {"etype": type(e).__name__, "err": e}
        )
        return False


def _delete_clean_targets(targets: list[str], *, tr: Any) -> tuple[int, int]:
    deleted = 0
    failed = 0
    for p in targets:
        try:
            os.remove(p)
            deleted += 1
        except Exception as e:
            failed += 1
            print(
                _("[clean warn] Delete failed: %(path)s (%(etype)s: %(err)s)")
                % {"path": p, "etype": type(e).__name__, "err": e}
            )

    return deleted, failed


def _maybe_discard_short_session_log(
    *,
    core: Any,
    messages_ref: list[dict[str, Any]],
    tr: Any,
) -> None:
    """On exit, drop the current session log if it has few user turns.

    Silent no-op when the log is missing or above threshold. No confirmation
    (exit path); threshold matches :clean default / UAGENT_CLEAN_THRESHOLD.
    """
    threshold = _default_clean_threshold()
    user_turns = _count_user_turns(messages_ref)
    if user_turns > threshold:
        return

    log_path = getattr(core, "LOG_FILE", None)
    if not isinstance(log_path, str) or not log_path:
        return
    if not os.path.exists(log_path):
        return

    try:
        os.remove(log_path)
        print(
            tr(
                "[clean] Discarded short session log (user turns=%(n)d <= %(threshold)d): %(path)s"
            )
            % {"n": user_turns, "threshold": threshold, "path": log_path}
        )
    except Exception as e:
        print(
            _(
                "[clean warn] Failed to discard session log: %(path)s (%(etype)s: %(err)s)"
            )
            % {"path": log_path, "etype": type(e).__name__, "err": e},
            file=sys.stderr,
        )


def _sweep_short_session_logs(
    *,
    core: Any,
    tr: Any,
    exclude_current: bool = True,
    quiet: bool = False,
) -> tuple[int, int]:
    """Delete leftover short session logs without confirmation.

    Intended for startup (crashed/killed sessions) and other maintenance paths.
    Current session is excluded by default so a fresh log is never removed.
    Returns (deleted, failed).
    """
    threshold = _default_clean_threshold()
    try:
        log_files = core.find_log_files(exclude_current=exclude_current)
    except Exception as e:
        if not quiet:
            print(
                _(
                    "[clean warn] Startup sweep skipped (list failed): %(etype)s: %(err)s"
                )
                % {"etype": type(e).__name__, "err": e},
                file=sys.stderr,
            )
        return 0, 0

    targets: list[str] = []
    for path in log_files:
        try:
            msgs = core.load_conversation_from_log(path)
            if _count_user_turns(msgs) <= threshold:
                targets.append(path)
        except Exception as e:
            if not quiet:
                print(
                    _(
                        "[clean warn] Startup sweep skipped (parse failed): %(path)s (%(etype)s: %(err)s)"
                    )
                    % {"path": path, "etype": type(e).__name__, "err": e}
                )

    if not targets:
        return 0, 0

    deleted, failed = _delete_clean_targets(targets, tr=tr)
    if not quiet and (deleted or failed):
        print(
            tr(
                "[clean] Startup sweep: deleted=%(deleted)d, failed=%(failed)d "
                "(threshold=%(threshold)d user turns)."
            )
            % {"deleted": deleted, "failed": failed, "threshold": threshold}
        )
    return deleted, failed


def _print_storage_sizes(store: Any, *, details: bool = False) -> None:
    size, unused = store.storage_sizes()
    print(
        _(
            "[sessions] Conversation store: %(size)d MB, unused: %(unused)d MB, messages in the old form: %(old)d"
        )
        % {
            "size": size // 1_000_000,
            "unused": unused // 1_000_000,
            "old": store.old_message_count(),
        },
        flush=True,
    )
    if details:
        for used, rows, name in store.storage_report()[:15]:
            print(f"  {used / 1_000_000:9.1f} MB  {name}  ({rows})")


def _handle_sqlite_clean(*, core: Any, threshold: int) -> bool:
    """Clean short SQLite sessions while preserving the active session."""
    store = getattr(core, "session_store", None)
    if store is None:
        return False
    current_id = getattr(core, "session_id", None)
    targets: list[tuple[str, int]] = []
    try:
        for row in store.list_sessions():
            session_id = row["session_id"]
            if session_id == current_id:
                continue
            count = sum(
                1
                for msg in store.list_messages(session_id)
                if msg.get("role") == "user"
            )
            if count <= threshold:
                targets.append((session_id, count))
    except Exception as exc:
        print("[clean] SQLite session scan failed: " + str(exc))
        return True
    if not targets:
        print(f"[clean] No SQLite sessions to delete (threshold={threshold}).")
        return True
    print(f"[clean] SQLite sessions to delete: {len(targets)}")
    for session_id, count in targets:
        print(f" - ({count} user turns) {session_id}")
    try:
        from uagent.tools.human_ask_tool import run_tool as human_ask

        response = human_ask(
            {
                "message": (
                    f"Delete {len(targets)} SQLite session(s) with <= {threshold} user turns? "
                    "Enter y to run, or c to cancel."
                )
            }
        )
        parsed = response if isinstance(response, dict) else json.loads(response)
        if isinstance(parsed, dict) and isinstance(parsed.get("d"), dict):
            # Standard envelope: the reply lives in d.
            parsed = parsed["d"]
        if str(parsed.get("user_reply") or "").strip().lower() not in {"y", "yes"}:
            print("[clean] Cancelled.")
            return True
    except Exception as exc:
        print("[clean] Confirmation failed: " + str(exc))
        return True
    deleted = 0
    for session_id, _session_summary in targets:
        try:
            store.delete_session(session_id)
            deleted += 1
        except Exception as exc:
            print(f"[clean] Failed to delete {session_id}: {exc}")
    try:
        store.vacuum()
    except Exception as exc:
        print("[clean] SQLite vacuum failed: " + str(exc))
    print(f"[clean] SQLite done: deleted={deleted}, failed={len(targets) - deleted}")
    return True


def _handle_cmd_clean(arg: str, *, core: Any, tr: Any) -> bool:
    threshold = _parse_clean_threshold(arg, tr=tr)
    if threshold is None:
        return True

    if (
        os.environ.get("UAGENT_SESSION_BACKEND", "sqlite").strip().lower() == "sqlite"
        and getattr(core, "session_store", None) is not None
    ):
        return _handle_sqlite_clean(core=core, threshold=threshold)

    ok, targets, counts = _collect_clean_targets(core=core, threshold=threshold, tr=tr)
    if not ok:
        return True

    if not targets:
        print(
            _(
                "[clean] No logs to delete (threshold=%(threshold)d user turns).\nLog dir: %(dir)s"
            )
            % {
                "threshold": threshold,
                "dir": getattr(core, "BASE_LOG_DIR", "(unknown)"),
            }
        )
        return True

    print(
        _("[clean] Logs to delete (<= %(threshold)d user turns): %(n)d")
        % {"threshold": threshold, "n": len(targets)}
    )
    for p in targets:
        c = counts.get(p, -1)
        print(tr(" - (%(count)d user turns) %(path)s") % {"count": c, "path": p})

    if not _confirm_clean_delete(
        core=core, threshold=threshold, targets=targets, tr=tr
    ):
        return True

    deleted, failed = _delete_clean_targets(targets, tr=tr)
    print(
        _("[clean] Done: deleted=%(deleted)d, failed=%(failed)d")
        % {"deleted": deleted, "failed": failed}
    )
    return True


def _prepend_loaded_log_to_current(
    *,
    core: Any,
    source_log_path: str,
    tr: Any,
) -> None:
    try:
        from uagent.tools.human_ask_tool import run_tool as human_ask

        cur_log = getattr(core, "LOG_FILE", None)
        if not isinstance(cur_log, str) or not cur_log:
            return

        cmd = ":load"
        body_tpl = _(
            "will overwrite the current session log file and prepend the loaded log (no backup).\n\n"
            "Current log: %(cur_log)s\n"
            "Source log: %(src_log)s\n\n"
            "Proceed? Enter y to run, or c to cancel."
        )
        body = (tr(body_tpl) if callable(tr) else body_tpl) % {
            "cur_log": cur_log,
            "src_log": source_log_path,
        }
        res_json2 = human_ask({"message": f"{cmd} {body}"})
        res2 = json.loads(res_json2)
        if isinstance(res2, dict) and isinstance(res2.get("d"), dict):
            # Standard envelope: the reply lives in d.
            res2 = res2["d"]
        user_reply2 = (res2.get("user_reply") or "").strip().lower()
        if user_reply2 not in ("y", "yes"):
            print(_("[load] Prepend to current log was cancelled."))
            return

        loaded_lines: list[str] = []
        try:
            with open(source_log_path, encoding="utf-8") as f:
                loaded_lines = f.read().splitlines(True)
        except Exception as e:
            print(
                _("[load warn] Failed to read source log: %(etype)s: %(err)s")
                % {"etype": type(e).__name__, "err": e},
                file=sys.stderr,
            )
            loaded_lines = []

        cur_lines: list[str] = []
        try:
            if os.path.exists(cur_log):
                with open(cur_log, encoding="utf-8") as f:
                    cur_lines = f.read().splitlines(True)
        except Exception as e:
            print(
                _("[load warn] Failed to read current log: %(etype)s: %(err)s")
                % {"etype": type(e).__name__, "err": e},
                file=sys.stderr,
            )
            cur_lines = []

        marker = {
            "role": "system",
            "content": f"[LOG] :load prepend source={os.path.abspath(source_log_path)}",
        }
        marker_line = json.dumps(marker, ensure_ascii=False) + "\n"

        try:
            os.makedirs(os.path.dirname(cur_log) or ".", exist_ok=True)
            with open(cur_log, "w", encoding="utf-8") as f:
                f.write(marker_line)
                for ln in loaded_lines:
                    f.write(ln)
                for ln in cur_lines:
                    f.write(ln)
            print(_("[load] Prepended to current log: %(path)s") % {"path": cur_log})
        except Exception as e:
            print(
                _("[load warn] Failed to rewrite current log: %(etype)s: %(err)s")
                % {"etype": type(e).__name__, "err": e},
                file=sys.stderr,
            )
            return
    except Exception as e:
        print(
            _("[load error] Failed: %(etype)s: %(err)s")
            % {"etype": type(e).__name__, "err": e}
        )
        return


def _start_new_session(
    messages_ref: list[dict[str, Any]], *, core: Any, store: Any, depname: str
) -> str:
    """Switch the host to a fresh session and return its id.

    The conversation so far stays stored under the old id. The new one gets the
    messages a freshly started host would build, except that instruction files the
    user already chose are kept without asking again.
    """
    from .runtime.agent_state import AgentStateManager
    from .runtime.runtime_memory import append_long_memory_system_messages
    from .runtime.session_command_service import SessionRestorePlan
    from .runtime.session_store import project_id_from_path
    from .util_message import build_initial_messages, build_long_memory_system_message

    outgoing = _capture_outgoing_session(messages_ref, core=core)
    old_id = str(getattr(core, "session_id", "") or "")
    try:
        entry_point = str(store.get_session(old_id).get("entry_point") or "cli")
    except Exception:
        entry_point = "cli"
    workdir = os.getcwd()
    new_id = store.create_session(
        project=project_id_from_path(workdir),
        project_path=workdir,
        entry_point=entry_point,
    ).session_id
    # Bind first: building the messages also logs them to the active session.
    bind_session(core, new_id, store)
    try:
        fresh = build_initial_messages(
            core=core,
            role_prompt=getattr(core, "_role_prompt", None),
            depname=depname or None,
            reuse_instruction_selection=True,
        )
        append_long_memory_system_messages(
            core=core,
            messages=fresh,
            build_long_memory_system_message_fn=build_long_memory_system_message,
            personal_long_memory_mod=personal_long_memory,
        )
    except Exception:
        bind_session(core, old_id, store)
        store.delete_session(new_id)
        raise
    _clear_session_skills()
    apply_persisted_state(core, SessionRestorePlan(new_id, fresh, {}, None))
    core.agent_state_manager = AgentStateManager()
    core.mcp_request_generation = 0
    # The hosts keep references to this list, so change it in place.
    messages_ref[:] = fresh
    _inject_session_start_hooks(messages_ref, core=core)
    _consolidate_captured_session(outgoing, core=core)
    return new_id


def _inject_session_start_hooks(messages: list[dict[str, Any]], *, core: Any) -> None:
    """Run SessionStart hooks for a session started in a running host."""
    if getattr(core, "_sandbox_enabled", False):
        # Startup runs hooks under the sandbox's own profile, which is not
        # available here; do not run them with other rights.
        return
    try:
        from .hooks_engine import (
            fire_session_start,
            inject_hook_context,
            take_pending_session_hook_texts,
        )

        inject_hook_context(
            messages,
            fire_session_start(),
            event_name="SessionStart",
            replace_event=False,
        )
        take_pending_session_hook_texts()
    except Exception:
        pass


def _handle_cmd_sessions(
    arg: str,
    *,
    messages_ref: list[dict[str, Any]] | None = None,
    client: Any = None,
    depname: str = "",
    core: Any,
    tr: Any,
) -> bool:
    """Search opt-in SQLite session history from the CLI."""
    parts = (arg or "").strip().split()
    command = parts[0].lower() if parts else ""
    store = getattr(core, "session_store", None)
    session_id = getattr(_session_selection_owner(core), "session_id", None)
    if command in {"export", "import-uag"}:
        # Passphrases must never pass through chat, Web commands, tool args,
        # command history or the model. Web has dedicated authenticated APIs.
        if getattr(core, "_is_web", False):
            print(_("Use the authenticated session transfer API in Web."))
            return True
        if store is None:
            print(_("[sessions] Session store is not enabled."))
            return True
        import shlex
        from .session_cli import read_cli_passphrase, read_passphrase
        from .runtime.session_portability import export_file, import_file

        try:
            operands = [p.strip("\"'") for p in shlex.split(arg, posix=False)][1:]
            if command == "export" and len(operands) == 2:
                export_file(
                    store,
                    operands[0],
                    operands[1],
                    read_passphrase(
                        confirm=True,
                        prompt_fn=lambda prompt: read_cli_passphrase(core, prompt),
                    ),
                )
                print(_("Encrypted session exported."))
            elif command == "import-uag" and len(operands) == 1:
                imported = import_file(
                    store,
                    operands[0],
                    read_passphrase(
                        prompt_fn=lambda prompt: read_cli_passphrase(core, prompt)
                    ),
                )
                print(_("Imported session: %(id)s") % {"id": imported.session_id})
            else:
                print(
                    _(
                        "Usage: :sessions export <id> <file.uag> | :sessions import-uag <file.uag>"
                    )
                )
        except Exception:
            print(_("Session transfer failed; check the file and passphrase."))
        return True
    if command == "resume":
        command = "load"
    if command == "prune":
        if store is None:
            print(_("[sessions] Session store is not enabled."))
            return True
        args = parts[1:]
        if "--keep" not in args:
            print(_("[sessions] Usage: :sessions prune --keep <N> [--dry-run|--yes]"))
            return True
        try:
            keep_index = args.index("--keep") + 1
            keep = int(args[keep_index])
            if keep < 0:
                raise ValueError
        except (ValueError, IndexError):
            print(_("[sessions] --keep must be a non-negative integer."))
            return True
        confirmed = "--yes" in args or "-y" in args
        dry_run = "--dry-run" in args or not confirmed
        rows = store.list_sessions()
        prune_plan = SessionCommandService.plan_prune(
            rows,
            keep,
            active_session_id=session_id,
        )
        candidates = list(prune_plan.candidates)
        print(
            _("[sessions] Prune plan: keep newest %(keep)d, candidates=%(count)d")
            % {"keep": keep, "count": len(candidates)}
        )
        for row in candidates:
            print(
                _("  %(id)s | %(created_at)s | %(count)d messages")
                % {
                    "id": row["session_id"],
                    "created_at": _format_session_timestamp(row.get("created_at")),
                    "count": row.get("message_count", 0),
                }
            )
        if not candidates:
            return True
        if dry_run:
            print(
                _(
                    "[sessions] Dry run; nothing deleted. Add --yes to delete these sessions."
                )
            )
            return True
        deleted = 0
        for row in candidates:
            try:
                store.delete_session(str(row["session_id"]))
                deleted += 1
            except Exception as exc:
                print(
                    _("[sessions] Failed to delete %(id)s: %(error)s")
                    % {"id": row["session_id"], "error": exc}
                )
        try:
            store.vacuum()
        except Exception as exc:
            print(_("[sessions] VACUUM failed: %(error)s") % {"error": exc})
        print(
            _("[sessions] Pruned %(deleted)d/%(total)d session(s).")
            % {"deleted": deleted, "total": len(candidates)}
        )
        return True
    if command == "summarize":
        if store is None or client is None or not depname:
            print(_("[sessions] Session store or LLM is not enabled."))
            return True
        debug_raw = env_get("UAGENT_SESSION_SUMMARY_DEBUG", "") or ""
        session_summary_debug = debug_raw.strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }

        def _debug_session_summary(event: str, **fields: Any) -> None:
            """Emit opt-in summary diagnostics without logging message content."""
            if not session_summary_debug:
                return
            try:
                print(
                    "[session-summary-debug] "
                    + json.dumps(
                        {"event": event, **fields},
                        ensure_ascii=False,
                        default=str,
                    ),
                    file=sys.stderr,
                )
            except Exception:
                # Diagnostic output must not change summary behavior.
                pass

        force = "--force" in parts[1:]
        target = next((p for p in parts[1:] if not p.startswith("--")), "")
        rows = store.list_sessions()
        summarize_plan = SessionCommandService.plan_summarize(
            rows,
            target=target,
            limit=10,
        )
        # Keep the bulk summarize operation bounded. list_sessions() is
        # ordered for display, so this means the first ten records shown to
        # the user (while an explicit target still works as expected).
        rows = list(summarize_plan.rows)
        print(
            _("[sessions] Summarizing %(count)d session(s)...") % {"count": len(rows)}
        )
        command_started = time.monotonic()
        done = skipped = failed = 0
        interrupted = False
        for index, row in enumerate(rows, start=1):
            sid = str(row["session_id"])
            if not force and row.get("summary"):
                # Only skip when the existing summary is still current: a
                # session whose conversation continued after the summary was
                # created (e.g. :load + more turns, then :exit) must be
                # re-summarized, otherwise the stored summary goes stale.
                try:
                    summary_is_stale = store.summary_is_stale(sid)
                except Exception:
                    summary_is_stale = False
                if not summary_is_stale:
                    print(
                        _("[%(index)d/%(total)d] %(id)s  skipped")
                        % {"index": index, "total": len(rows), "id": sid}
                    )
                    skipped += 1
                    continue
            session_started = time.monotonic()
            try:
                # Summarize every stored message in the selected session. The
                # shared compressor handles long histories in token-budgeted
                # chunks. Unlike live-history compression, do not preserve a
                # recent-message tail in this durable session overview.
                stored = store.list_messages(sid)
                if len(stored) < 2:
                    print(
                        _("[%(index)d/%(total)d] %(id)s  skipped (too short)")
                        % {"index": index, "total": len(rows), "id": sid}
                    )
                    skipped += 1
                    continue
                _debug_session_summary(
                    "session_input",
                    session_id=sid,
                    stored_message_count=len(stored),
                    stored_roles=[str(m.get("role") or "") for m in stored],
                    stored_content_chars=[
                        len(str(m.get("content") or "")) for m in stored
                    ],
                    compression_input_count=len(stored),
                    keep_last=0,
                )
                from .llm_message_helpers import (
                    _is_history_summary_message,
                    _strip_history_summary_prefix,
                )

                compressed = core.compress_history_with_llm(
                    client=client,
                    depname=depname,
                    messages=stored,
                    keep_last=0,
                    emit_log=False,
                )
                recognized_summary_messages = [
                    m for m in compressed if _is_history_summary_message(m)
                ]
                _debug_session_summary(
                    "compression_output",
                    session_id=sid,
                    output_message_count=len(compressed),
                    output_shapes=[
                        {
                            "role": str(m.get("role") or ""),
                            "content_type": type(m.get("content")).__name__,
                            "content_chars": len(str(m.get("content") or "")),
                            "recognized_as_summary": _is_history_summary_message(m),
                        }
                        for m in compressed
                    ],
                    recognized_summary_count=len(recognized_summary_messages),
                )
                # A very large final logical turn can be split by the history
                # compressor: it summarizes a safe prefix and returns the
                # suffix as a tail. Fold that tail into the summary before
                # persisting it, rather than silently dropping session content.
                for _tail_pass in range(len(stored) + 1):
                    summary_index = next(
                        (
                            position
                            for position, message in enumerate(compressed)
                            if _is_history_summary_message(message)
                        ),
                        None,
                    )
                    if summary_index is None:
                        break
                    tail = compressed[summary_index + 1 :]
                    if not tail:
                        break

                    continued = core.compress_history_with_llm(
                        client=client,
                        depname=depname,
                        messages=[compressed[summary_index], *tail],
                        keep_last=0,
                        emit_log=False,
                    )
                    continued_summary_index = next(
                        (
                            position
                            for position, message in enumerate(continued)
                            if _is_history_summary_message(message)
                        ),
                        None,
                    )
                    if continued_summary_index is None:
                        raise RuntimeError(
                            "LLM returned no summary for the remaining session tail"
                        )
                    continued_tail = continued[continued_summary_index + 1 :]
                    if len(continued_tail) >= len(tail):
                        raise RuntimeError(
                            "LLM did not consume the remaining session tail"
                        )
                    compressed = continued
                else:
                    raise RuntimeError(
                        "Session summary did not consume all selected messages"
                    )

                # The summary prefix is translated according to the active
                # locale, so do not search for the English literal here.
                # Use the same helper as history compression/loading.
                summary = next(
                    (
                        _strip_history_summary_prefix(str(m.get("content", "")))
                        for m in compressed
                        if _is_history_summary_message(m)
                    ),
                    "",
                )
                if not summary:
                    _debug_session_summary(
                        "summary_not_found",
                        session_id=sid,
                        recognized_summary_count=len(recognized_summary_messages),
                        extracted_summary_chars=len(summary),
                    )
                    raise RuntimeError("LLM returned no summary")
                store.save_session_summary(sid, summary)
                print(
                    _("[%(index)d/%(total)d] %(id)s  saved")
                    % {"index": index, "total": len(rows), "id": sid}
                    + f" ({time.monotonic() - session_started:.1f}s)"
                )
                done += 1
            except KeyboardInterrupt:
                # Ctrl+C during a summarize LLM call should abort the
                # remaining sessions and exit cleanly (KeyboardInterrupt is a
                # BaseException, so `except Exception` would let it escape).
                print(
                    _("[%(index)d/%(total)d] %(id)s  interrupted (Ctrl+C)")
                    % {"index": index, "total": len(rows), "id": sid}
                    + f" ({time.monotonic() - session_started:.1f}s)"
                )
                interrupted = True
                break
            except Exception as exc:
                _debug_session_summary(
                    "session_error",
                    session_id=sid,
                    error_type=type(exc).__name__,
                    error_message_chars=len(str(exc)),
                )
                print(
                    _("[%(index)d/%(total)d] %(id)s  failed: %(error)s")
                    % {"index": index, "total": len(rows), "id": sid, "error": exc}
                    + f" ({time.monotonic() - session_started:.1f}s)"
                )
                failed += 1
        if interrupted:
            print(
                _(
                    "[sessions] Interrupted: %(done)d summarized, %(skipped)d skipped, %(failed)d failed"
                )
                % {"done": done, "skipped": skipped, "failed": failed}
                + f" ({time.monotonic() - command_started:.1f}s)"
            )
        else:
            print(
                _(
                    "[sessions] Complete: %(done)d summarized, %(skipped)d skipped, %(failed)d failed"
                )
                % {"done": done, "skipped": skipped, "failed": failed}
                + f" ({time.monotonic() - command_started:.1f}s)"
            )
        return True
    if command == "import":
        if store is None:
            print(_("[sessions] Session store is not enabled."))
            return True
        # This command runs inside the CLI, not through a shell, so ``~`` is
        # not expanded automatically.
        source = os.path.expanduser(parts[1]) if len(parts) > 1 else ""
        project = parts[2] if len(parts) > 2 else None
        if not source:
            print(_("[sessions] Usage: :sessions import <jsonl_path> [project]"))
            return True
        sources = (
            sorted(glob.glob(os.path.join(source, "scheck_log_*.jsonl")))
            if os.path.isdir(source)
            else [source]
        )
        if not sources:
            print(_("[sessions] No JSONL logs found."))
            return True
        imported_count = 0
        try:
            for source_path in sources:
                store.import_jsonl(source_path, project=project)
                imported_count += 1
            print(_("[sessions] JSONL imported: %(count)d") % {"count": imported_count})
        except Exception as exc:
            print(_("[sessions] Import failed: " + str(exc)))
        return True
    if command == "new":
        if store is None:
            print(_("[sessions] Session store is not enabled."))
        elif _session_selection_owner(core) is not core or getattr(
            core, "_is_web", False
        ):
            # A Web room is bound to its session; the UI opens another room.
            print("[sessions] " + _("In the Web UI, use the New session button."))
        elif not any(item.get("role") == "user" for item in messages_ref or []):
            print("[sessions] " + _("This session is still empty."))
        else:
            try:
                new_id = _start_new_session(
                    messages_ref, core=core, store=store, depname=depname
                )
                print("[sessions] " + _("New session started."))
                print(_tr("  id: %(id)s") % {"id": new_id})
            except Exception as exc:
                print(f"[sessions] {exc}")
        return True
    if command == "load":
        if store is None:
            print(_("[sessions] Session store is not enabled."))
            return True
        if messages_ref is None:
            print(_("[sessions] Usage: :sessions load [<index|session_id>]"))
            return True
        # Share the selection + restore flow with :load so both commands
        # behave the same. Quoted IDs from the web UI are unwrapped the
        # same way.
        target = parts[1] if len(parts) > 1 else ""
        if len(target) >= 2 and target[0] == target[-1] and target[0] in {'"', "'"}:
            target = target[1:-1]
        try:
            sessions = [
                row for row in store.list_sessions() if row["session_id"] != session_id
            ]
        except Exception as exc:
            print(_("[sessions] Load failed: " + str(exc)))
            return True
        if not target:
            _session_selection_owner(core)._session_search_results = {
                index: row["session_id"] for index, row in enumerate(sessions)
            }
            if not sessions:
                print(_("[sessions] No sessions available."))
                return True
            print(_("[sessions] Select a session (newest first):"))
            for index, row in enumerate(sessions):
                _print_session_list_row(index, row)
            print(_("[sessions] Usage: :sessions load [<index|session_id>]"))
            return True
        resolution = SessionCommandService.resolve_load_target(
            target,
            sessions,
            search_results=getattr(
                _session_selection_owner(core), "_session_search_results", None
            ),
        )
        if resolution.error:
            print(_("[sessions] Session index out of range."))
            return True
        if resolution.target is not None:
            target = resolution.target
        if target == session_id:
            print(_("[sessions] Session is already active."))
            return True
        if _refuse_session_of_running_timer(store, target):
            return True
        # Snapshot the outgoing conversation before the restore below
        # rebinds the session id and workdir to the destination.
        outgoing = _capture_outgoing_session(messages_ref, core=core)
        try:
            loaded = store.list_messages(target)
            if not loaded:
                print(_("[sessions] Session has no messages."))
                return True
            restored = _restore_sqlite_session_context(
                target, loaded, core=core, store=store
            )
            if not restored:
                print(_("[sessions] Session has no loadable messages."))
                return True
            _consolidate_captured_session(outgoing, core=core)
            messages_ref.clear()
            messages_ref.extend(restored)
            print(_tr("[sessions] Session loaded"))
            print(_tr("  id: %(id)s") % {"id": target})
            try:
                session_row = _session_detail_row(store, target)
            except Exception:
                session_row = None
            _print_session_loaded_detail(
                session_row, len(restored), prefix="[sessions]"
            )
            _print_timers_since_last_message(restored, prefix="[sessions]")
            print(
                _(
                    "[sessions] Conversation loaded into the current context; "
                    "you can continue by entering a message."
                )
            )
        except Exception as exc:
            print(_("[sessions] Load failed: " + str(exc)))
        finally:
            _note_open_session(store, core=core)
        return True
    if command == "pdf":
        if store is None:
            print(_("[sessions] Session store is not enabled."))
            return True
        from .util_pdf_export import (
            export_session_pdf,
            parse_pdf_options,
            result_message,
        )

        parsed = parse_pdf_options(parts[1:])
        if parsed is None or not parsed[0]:
            print(
                _(
                    "[sessions] Usage: :sessions pdf <session_id> [output.pdf] [--max N|all] [--full]"
                )
            )
            return True
        operands, options = parsed
        target = operands[0]
        output_path = operands[1] if len(operands) > 1 else f"session-{target}.pdf"
        try:
            result = export_session_pdf(store, target, output_path, **options)
            print(result_message(result))
        except Exception as exc:
            print(_("[sessions] PDF export failed: " + str(exc)))
        return True
    if command in {"artifact-cleanup", "artifacts"}:
        report_fn = getattr(core, "artifact_cleanup_report", None)
        cleanup_fn = getattr(core, "artifact_cleanup", None)
        if not callable(report_fn):
            print(_("[sessions] Session store is not enabled."))
            return True
        execute = any(flag in parts[1:] for flag in ("--yes", "-y", "-yes"))
        try:
            report = (
                cleanup_fn(execute=True)
                if execute and callable(cleanup_fn)
                else report_fn()
            )
            print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
        except Exception as exc:
            print(_("[sessions] Artifact cleanup failed: %(err)s") % {"err": exc})
        return True

    if command == "list":
        if store is None:
            print(_("[sessions] Session store is not enabled."))
            return True
        verbose = any(flag in parts[1:] for flag in ("--verbose", "-v"))
        show_all = "--all" in parts[1:]
        sessions = store.list_sessions()
        visible = sessions if show_all else sessions[:10]
        # Resolve indices only against displayed rows. Keep the active session
        # and preserve the mapping when a subsequent load re-queries the store.
        _session_selection_owner(core)._session_search_results = {
            index: row["session_id"] for index, row in enumerate(visible)
        }
        for index, row in enumerate(visible):
            if verbose:
                _print_session_list_row(index, row)
            else:
                _print_session_compact_row(index, row)
        if not show_all and len(sessions) > len(visible):
            print(f"[sessions] {len(visible)}/{len(sessions)} | :sessions list --all")
        return True
    if command == "delete":
        if store is None or not session_id:
            print(_("[sessions] Session store is not enabled."))
            return True
        target = parts[1] if len(parts) > 1 else ""
        confirmed = "--yes" in parts[2:] or "-y" in parts[2:]
        if not target or not confirmed:
            print(_("[sessions] Usage: :sessions delete <session_id> --yes"))
            return True
        if target == session_id:
            print(_("[sessions] Cannot delete the active session."))
            return True
        try:
            store.delete_session(target)
            print(_("[sessions] Session deleted."))
        except Exception as exc:
            print(_("[sessions] Delete failed: " + str(exc)))
        return True
    if command == "vacuum":
        if store is None:
            print(_("[sessions] Session store is not enabled."))
            return True
        try:
            store.vacuum()
            print(_("[sessions] Database vacuum completed."))
        except Exception as exc:
            print(_("[sessions] Vacuum failed: " + str(exc)))
        return True
    if command in {"size", "compact"}:
        if store is None:
            print(_("[sessions] Session store is not enabled."))
            return True
        try:
            if command == "size":
                _print_storage_sizes(store, details=True)
            else:
                store.compact_now(asked=True)
        except Exception as exc:
            print(f"[sessions] {command}: {exc}")
        return True
    if command != "search":
        print(
            ":sessions list [--verbose] | new | load [<index|session_id>] | search <query> | delete <session_id> --yes | vacuum | size | compact | pdf <session_id> [output.pdf] [--max N|all] [--full] | import <jsonl_path>"
        )
        return True
    query_parts = parts[1:]
    project = None
    sort_keys = ["date", "matches"]
    if "--sort" in query_parts:
        sort_index = query_parts.index("--sort")
        if sort_index + 1 >= len(query_parts):
            print(
                _(
                    "[sessions] Usage: :sessions search <query> [--sort date|matches|date,matches]"
                )
            )
            return True
        requested_sort = query_parts[sort_index + 1].split(",")
        if not requested_sort or any(
            key not in {"date", "matches"} for key in requested_sort
        ):
            print(_("[sessions] --sort must contain date and/or matches."))
            return True
        sort_keys = list(dict.fromkeys(requested_sort))
        del query_parts[sort_index : sort_index + 2]
    if "--project" in query_parts:
        index = query_parts.index("--project")
        if index + 1 < len(query_parts):
            project = query_parts[index + 1]
            del query_parts[index : index + 2]
    query = " ".join(query_parts).strip()
    store = getattr(core, "session_store", None)
    if store is None:
        print(_("[sessions] Session store is not enabled."))
        return True
    if not query:
        print(":sessions search <query>")
        return True
    service = SessionCommandService(store)
    try:
        search_results = service.search(
            query,
            project=project,
            sort_keys=tuple(sort_keys),
        )
    except Exception as exc:
        print(_("[sessions] Search failed: " + str(exc)))
        return True
    if not search_results:
        print(_("[sessions] No matching sessions."))
        return True
    # Both load commands use the most recently displayed numbered view.
    _session_selection_owner(core)._session_search_results = {
        index: result.row["session_id"] for index, result in enumerate(search_results)
    }
    print(_("[sessions] Matches: " + str(len(search_results))))
    for index, result in enumerate(search_results):
        _print_session_list_row(
            index,
            result.row,
            matches=result.matches,
            hit=f"{result.hit_role}: {_session_preview(result.hit_content)}",
        )
    print(_("[sessions] Usage: :sessions load [<index|session_id>]"))
    return True


def _handle_cmd_load(
    arg: str,
    messages_ref: list[dict[str, Any]],
    *,
    core: Any,
    tr: Any,
    use_last_displayed_view: bool = True,
    workdir: str | None = None,
) -> bool:
    """Load a stored session into the current conversation.

    ``workdir`` limits numeric selection to sessions whose final workdir
    equals it (:cont). ``None`` considers every workdir.
    """
    no_workdir_sessions = tr(
        "[logs] No sessions found for this workdir. Use :logs --global to list all workdirs."
    )
    if (
        os.environ.get("UAGENT_SESSION_BACKEND", "sqlite").strip().lower() == "sqlite"
        and getattr(core, "session_store", None) is not None
    ):
        store = core.session_store
        try:
            sessions = [
                row
                for row in (
                    store.list_sessions()
                    if workdir is None
                    else store.list_sessions(workdir=workdir)
                )
                if row["session_id"]
                != getattr(_session_selection_owner(core), "session_id", None)
                # :cont goes back to what the user was doing.
                and not (workdir is not None and _holds_only_a_timer_run(row))
            ]
        except Exception as exc:
            print(
                _("[load error] SQLite session listing failed: %(error)s")
                % {"error": exc}
            )
            return True
        if workdir is not None and not sessions:
            print(no_workdir_sessions)
            return True
        target = (arg or "").strip()
        # The web UI quotes session IDs when sending :load. Remove only a
        # matching outer quote pair; SQLite session IDs themselves are bare.
        if len(target) >= 2 and target[0] == target[-1] and target[0] in {'"', "'"}:
            target = target[1:-1]
        if not target:
            _session_selection_owner(core)._session_search_results = {
                index: row["session_id"] for index, row in enumerate(sessions)
            }
            if not sessions:
                print(_("[load] No SQLite sessions available."))
                return True
            print(_("[load] Select a session (newest first):"))
            for index, row in enumerate(sessions):
                _print_session_list_row(index, row, indent="  ")
            print(_("[load] Usage: :load <index|session_id>"))
            return True
        resolution = SessionCommandService.resolve_load_target(
            target,
            sessions,
            search_results=(
                getattr(_session_selection_owner(core), "_session_search_results", None)
                if use_last_displayed_view
                else None
            ),
        )
        if resolution.error:
            print("[load] Session index out of range.")
            return True
        if resolution.target is not None:
            target = resolution.target
        if target == getattr(_session_selection_owner(core), "session_id", None):
            print("[load] Session is already active.")
            return True
        if _refuse_session_of_running_timer(store, target):
            return True
        # Snapshot the outgoing conversation before the restore below
        # rebinds the session id and workdir to the destination.
        outgoing = _capture_outgoing_session(messages_ref, core=core)
        try:
            loaded = store.list_messages(target)
            if not loaded:
                print("[load] Session has no messages.")
                return True
            # Shared with :sessions load: tool-call boundary cleanup, system
            # prompt restore, recency update, and tool/Responses restore.
            restored = _restore_sqlite_session_context(
                target, loaded, core=core, store=store
            )
            if not restored:
                print("[load] Session has no loadable messages.")
                return True
            _consolidate_captured_session(outgoing, core=core)
            messages_ref.clear()
            messages_ref.extend(restored)
            print(_tr("[load] SQLite session loaded"))
            print(_tr("  id: %(id)s") % {"id": target})
            try:
                session_row = _session_detail_row(store, target)
            except Exception:
                session_row = None
            _print_session_loaded_detail(session_row, len(restored), prefix="[load]")
            _print_timers_since_last_message(restored, prefix="[load]")
            print(
                _(
                    "[load] Conversation loaded into the current context; "
                    "you can continue by entering a message."
                )
            )
        except Exception as exc:
            print("[load error] Failed: " + str(exc))
        finally:
            _note_open_session(store, core=core)
        return True

    if not arg:
        print(_(":load <index|path>"))
        return True

    # Numeric indices refer to the most recent :logs listing when one
    # was shown and the caller wants it (it may be filtered by workdir,
    # and it may legitimately be empty); otherwise to all log files.
    files = None
    if use_last_displayed_view:
        try:
            files = core.last_log_view(_session_selection_owner(core))
        except Exception:
            files = None
    if files is None:
        files = core.find_log_files(exclude_current=True)
    if workdir is not None:
        from .core_impl.logs import filter_logs_by_workdir

        files = filter_logs_by_workdir(files, workdir)
        if not files:
            print(no_workdir_sessions)
            return True
    if arg.isdigit():
        idx = int(arg)
        if idx < 0 or idx >= len(files):
            print(tr("Specified index %(idx)d is out of range.") % {"idx": idx})
            return True
        target_path = files[idx]
    else:
        target_path = arg

    try:
        new_messages = core.load_conversation_from_log(target_path)
    except FileNotFoundError:
        print(tr("Log file not found: %(path)s") % {"path": target_path})
        return True
    except Exception as e:
        print(
            _("[load error] %(etype)s: %(err)s") % {"etype": type(e).__name__, "err": e}
        )
        return True

    _restore_session_tools(new_messages)
    _clear_session_skills()
    new_messages = insert_tools_system_message(new_messages, core=core)
    _consolidate_outgoing_session(messages_ref, core=core)
    messages_ref.clear()
    messages_ref.extend(new_messages)

    try:
        cb = get_callbacks()
        append_history = getattr(cb, "prompt_history_append", None)
        if callable(append_history):
            for msg in new_messages:
                if msg.get("role") != "user":
                    continue
                content = msg.get("content")
                if isinstance(content, str) and content.strip():
                    append_history(content)
    except Exception:
        pass

    # Auto-restore cwd from the loaded log (no confirmation).
    # Note: extract from the RAW log lines because load_conversation_from_log
    # strips non-[SKILL]/[HOOK] system messages (including [CWD] markers).
    try:
        raw_log_messages = _read_raw_log_messages(target_path)
        target_cwd = _extract_last_cwd_from_messages(raw_log_messages)
        if not target_cwd:
            metadata = _read_session_metadata(target_path)
            target_cwd = metadata.get("project_path")
        if (
            isinstance(target_cwd, str)
            and target_cwd.strip()
            and os.path.isdir(target_cwd)
        ):
            prev = os.getcwd()
            os.chdir(target_cwd)
            now = os.getcwd()

            # Record the cwd change triggered by :load.
            try:
                msg = {
                    "role": "system",
                    "content": _format_cwd_system_content(
                        event="load",
                        path=now,
                        extra={"prev": prev, "log": os.path.abspath(target_path)},
                    ),
                }
                _insert_cwd_system_message(messages_ref, msg)
                core.log_message(msg)
            except Exception:
                pass

            print(_("[load] workdir = %(path)s") % {"path": now})
    except Exception as e:
        print(
            _("[load warn] Failed to chdir from loaded log: %(etype)s: %(err)s")
            % {"etype": type(e).__name__, "err": e},
            file=sys.stderr,
        )

    print(_("Loaded log: %(path)s") % {"path": target_path})
    print(_("Conversation message count: %(n)d") % {"n": len(messages_ref)})

    # Restore the newest Responses state from the loaded log only when it is
    # structurally valid and matches the active provider/model.  The source
    # log remains intact; the current session continues in the current log.
    try:
        old_state = dict(getattr(core, "responses_state", {}) or {})
        loaded_state = None
        read_state = getattr(core, "latest_responses_state", None)
        if callable(read_state):
            loaded_state = read_state(target_path)

        current_provider = (
            str(
                old_state.get("provider")
                or getattr(core, "provider", "")
                or getattr(core, "_responses_provider", "")
                or ""
            )
            .strip()
            .lower()
        )
        current_model = str(
            old_state.get("model")
            or getattr(core, "depname", "")
            or getattr(core, "model", "")
            or ""
        ).strip()

        if hasattr(core, "responses_state"):
            core.responses_state.clear()
        if hasattr(core, "tool_context"):
            core.tool_context.clear()
        read_tool_ctx = getattr(core, "latest_tool_context", None)
        if callable(read_tool_ctx):
            for tool_name, context in read_tool_ctx(target_path).items():
                if isinstance(tool_name, str) and isinstance(context, dict):
                    core.tool_context[tool_name] = context

        if isinstance(loaded_state, dict):
            rid = str(loaded_state.get("response_id") or "").strip()
            loaded_provider = str(loaded_state.get("provider") or "").strip().lower()
            loaded_model = str(loaded_state.get("model") or "").strip()
            status = str(loaded_state.get("status") or "").strip().lower()
            supported = loaded_provider in {"openai", "azure"}
            same_provider = not current_provider or loaded_provider == current_provider
            same_model = not current_model or loaded_model == current_model
            validated = True
            if (
                supported
                and rid
                and getattr(core, "_responses_client", None) is not None
            ):
                try:
                    from .providers.responses_manager import ResponsesManager

                    ResponsesManager(
                        getattr(core, "_responses_client"),
                        provider=loaded_provider,
                        model=loaded_model,
                    ).retrieve(rid)
                except Exception:
                    validated = False
            if (
                rid.startswith("resp_")
                and status == "completed"
                and supported
                and same_provider
                and same_model
                and validated
            ):
                core.responses_state.update(
                    {
                        "provider": loaded_provider,
                        "model": loaded_model,
                        "previous_response_id": rid,
                        "last_response_status": "completed",
                    }
                )

        if hasattr(core, "_save_responses_state"):
            core._save_responses_state()
    except Exception:
        # Loading the conversation must still succeed if state inspection fails.
        try:
            if hasattr(core, "responses_state"):
                core.responses_state.clear()
            if hasattr(core, "_save_responses_state"):
                core._save_responses_state()
        except Exception:
            pass

    _prepend_loaded_log_to_current(core=core, source_log_path=target_path, tr=tr)
    return True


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
            _("[%(label)s warn] Failed to rewrite current log: %(etype)s: %(err)s")
            % {"label": label, "etype": type(e).__name__, "err": e},
            file=sys.stderr,
        )


def _handle_cmd_shrink(
    arg: str, messages_ref: list[dict[str, Any]], *, core: Any
) -> bool:
    keep_last = 40
    if arg:
        try:
            keep_last = int(arg)
        except Exception:
            print(
                _(
                    _(
                        "[shrink error] Failed to parse as int: %(arg)r -> keep last %(keep)d"
                    )
                )
                % {"arg": arg, "keep": keep_last}
            )

    new_messages = core.shrink_messages(messages_ref, keep_last=keep_last)
    messages_ref.clear()
    messages_ref.extend(new_messages)
    _persist_messages_with_warn(messages_ref, core=core, label="shrink")
    return True


def _handle_cmd_shrink_llm(
    arg: str,
    messages_ref: list[dict[str, Any]],
    client: Any,
    depname: str,
    *,
    core: Any,
) -> bool:
    keep_last = 20
    if arg:
        try:
            keep_last = int(arg)
        except Exception:
            print(
                _(
                    "[shrink_llm error] Failed to parse as int: %(arg)r -> keep last %(keep)d"
                )
                % {"arg": arg, "keep": keep_last}
            )

    _use_responses = (env_get("UAGENT_RESPONSES", "") or "").strip().lower() in (
        "1",
        "true",
    )
    # Mirror the main-flow guard: only providers in RESPONSES_PROVIDERS
    # can actually use the Responses API.  Gemini/Claude/DeepSeek etc.
    # are routed to their own branches inside compress_history_with_llm
    # regardless, so we just need to prevent a 404 on unsupported providers.
    if _use_responses:
        from .providers.provider_caps import RESPONSES_PROVIDERS

        _provider = (env_get("UAGENT_PROVIDER", "") or "").strip().lower()
        if _provider not in RESPONSES_PROVIDERS:
            _use_responses = False

    try:
        new_messages = core.compress_history_with_llm(
            client=client,
            depname=depname,
            messages=messages_ref,
            keep_last=keep_last,
            use_responses_api=_use_responses,
        )
    except Exception as e:
        print(
            _("[shrink_llm error] %(etype)s: %(err)s")
            % {"etype": type(e).__name__, "err": e}
        )
        return True
    messages_ref.clear()
    messages_ref.extend(new_messages)
    _persist_messages_with_warn(messages_ref, core=core, label="shrink_llm")
    return True


def _handle_cmd_tokens(
    messages_ref: list[dict[str, Any]],
    *,
    core: Any,
    depname: str = "",
) -> bool:
    """Print the same token line the status bar shows."""
    try:
        from .core_impl.display import refresh_token_status, token_status_lines

        line, _narrow = token_status_lines(messages_ref, model=depname, core=core)
        refresh_token_status(messages_ref, model=depname)
    except Exception as e:
        print(
            _("[tokens error] %(etype)s: %(err)s")
            % {"etype": type(e).__name__, "err": e}
        )
        return True

    print(line)
    return True


def _handle_cmd_mem_list(*, tr: Any) -> bool:
    try:
        records = personal_long_memory.load_long_memory_records()
    except personal_long_memory.MemoryLoadError as exc:
        print(
            _("[mem error] Memory records are unavailable (%(error_type)s).")
            % {"error_type": type(exc).__name__}
        )
        return True
    if not records:
        print(_("No long-term memory entries."))
        return True

    print(_("Long-term memory entries:"))
    for idx, rec in enumerate(records):
        ts = rec.get("ts")
        if isinstance(ts, (int, float)):
            import time as _time

            dt = _time.strftime("%Y-%m-%d %H:%M:%S", _time.localtime(ts))
        else:
            dt = "(no-ts)"
        note = str(rec.get("note", ""))
        source = str(rec.get("source") or "")
        memory_id = str(rec.get("memory_id") or "")
        pin = ", pinned" if rec.get("pinned") else ""
        # Records saved before the unified secret screen can still
        # hold a credential the narrower check let through. They are
        # not removed automatically; flag them here, at display time,
        # so the user can spot and delete them.
        secret = (
            _(", may contain a secret")
            if personal_long_memory.looks_like_secret(note)
            else ""
        )
        last_used = rec.get("last_used_at")
        if isinstance(last_used, (int, float)) and last_used:
            import time as _time

            used = _time.strftime("%Y-%m-%d", _time.localtime(last_used))
        else:
            used = "-"
        print(
            _(
                "[%(idx)s] %(dt)s  %(note)s (source: %(source)s, id: %(memory_id)s%(pin)s%(secret)s, last used: %(used)s)"
            )
            % {
                "idx": idx,
                "dt": dt,
                "note": note,
                "source": source or "-",
                "memory_id": memory_id or "-",
                "pin": pin,
                "secret": secret,
                "used": used,
            }
        )
    return True


def _handle_cmd_mem_restore(arg: str, *, tr: Any) -> bool:
    """List tombstoned entries (no arg) or restore one by memory_id."""
    target = (arg or "").strip()
    if not target:
        deleted = personal_long_memory.list_deleted_long_memory_records()
        if not deleted:
            print(_("No deleted long-term memory entries."))
            return True
        print(_("Deleted long-term memory entries (restore with :mem-restore <id>):"))
        for rec in deleted:
            note = str(rec.get("note", ""))
            memory_id = str(rec.get("memory_id") or "")
            status = str(rec.get("status") or "deleted")
            print(f"- {note} (id: {memory_id}, status: {status})")
        return True
    if personal_long_memory.restore_long_memory_by_id(target):
        print(_("Restored long-term memory entry (id: %(id)s).") % {"id": target})
    else:
        print(_("[mem-restore] No deleted entry with id=%(id)s.") % {"id": target})
    return True


def _handle_cmd_mem_del(arg: str, *, tr: Any) -> bool:
    if not arg:
        print(_(":mem-del <index>"))
        return True

    try:
        idx = int(arg)
    except Exception:
        print(_("[mem-del error] Failed to parse index as int: %(arg)r") % {"arg": arg})
        return True

    if personal_long_memory.delete_long_memory_entry(idx):
        print(_("Deleted long-term memory entry [%(idx)d].") % {"idx": idx})
    else:
        print(_("[mem-del] Failed to delete index=%(idx)d.") % {"idx": idx})
    return True


def _handle_cmd_mem_pin(arg: str, *, tr: Any, pinned: bool) -> bool:
    if not arg:
        print(_(":mem-pin <index>") if pinned else _(":mem-unpin <index>"))
        return True

    try:
        idx = int(arg)
    except Exception:
        if pinned:
            print(
                _("[mem-pin error] Failed to parse index as int: %(arg)r")
                % {"arg": arg}
            )
        else:
            print(
                _("[mem-unpin error] Failed to parse index as int: %(arg)r")
                % {"arg": arg}
            )
        return True

    if personal_long_memory.set_long_memory_pinned(idx, pinned):
        if pinned:
            print(_("Pinned long-term memory entry [%(idx)d].") % {"idx": idx})
        else:
            print(_("Unpinned long-term memory entry [%(idx)d].") % {"idx": idx})
    elif pinned:
        print(_("[mem-pin] Failed to pin index=%(idx)d.") % {"idx": idx})
    else:
        print(_("[mem-unpin] Failed to unpin index=%(idx)d.") % {"idx": idx})
    return True


def _handle_cmd_mem_vacuum(arg: str, *, tr: Any) -> bool:
    if arg.strip():
        print(_(":mem-vacuum takes no arguments."))
        return True
    if not personal_long_memory.is_sqlite_backend():
        print(_("Personal memory uses JSONL; SQLite VACUUM is not applicable."))
        return True
    if personal_long_memory.vacuum_long_memory():
        print(_("Personal memory database vacuum completed."))
    else:
        print(_("[mem-vacuum] Failed to vacuum the personal memory database."))
    return True


def _handle_cmd_profile_show(arg: str = "", *, core: Any, tr: Any) -> bool:
    from .profile_manager import load_profile, profile_from_logs
    from .runtime.runtime_memory import _format_profile

    arg = (arg or "").strip().lower()
    if arg.startswith("fromlog"):
        # Parse optional max_log_files from ":profile fromlog 50"
        parts = arg.split()
        max_log_files: int | None = None
        if len(parts) > 1:
            try:
                max_log_files = max(1, int(parts[1]))
            except (ValueError, TypeError):
                pass
        if max_log_files is not None:
            print(
                tr("Analyzing the most recent %d log files to generate user profile...")
                % max_log_files
            )
        else:
            print(tr("Analyzing past logs to generate user profile..."))
        try:
            profile = profile_from_logs(core, max_log_files=max_log_files)
            if not profile:
                print(tr("No past logs found or failed to generate profile."))
                return True
            print(tr("User profile generated successfully from past logs!"))
        except Exception as e:
            print(
                _("[profile fromlog error] %(etype)s: %(err)s")
                % {"etype": type(e).__name__, "err": e}
            )
            return True
    else:
        profile = load_profile()

    if (
        not profile.get("environment")
        and not profile.get("preferences")
        and not profile.get("constraints")
    ):
        print(tr("No user profile data found."))
        return True

    print(tr("User Profile:"))
    print(_format_profile(profile))
    return True


def _handle_cmd_profile_clear(*, tr: Any) -> bool:
    from .profile_manager import get_profile_file_path

    path = get_profile_file_path()
    if os.path.exists(path):
        try:
            os.remove(path)
            print(tr("User profile cleared successfully."))
        except Exception as e:
            print(
                _("[profile-clear error] %(etype)s: %(err)s")
                % {"etype": type(e).__name__, "err": e}
            )
    else:
        print(tr("No user profile file found to clear."))
    return True
