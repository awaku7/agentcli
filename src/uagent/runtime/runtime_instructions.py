"""Project instruction file loader (AGENTS.md / CLAUDE.md).

Loads the files that ``instruction_files`` finds into the system prompt.
UAGENT_INSTRUCTIONS_SKIP_PROMPT=0 makes interactive hosts ask first.
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
from typing import Any

from ..i18n import _
from .instruction_files import (
    LARGE_FILE_CHARS,
    InstructionCandidate,
)
from .workspace_context import current_workdir
from .instruction_files import find_instruction_files as _find_instruction_files

# Tracks absolute paths of instruction files already loaded in this session.
# A new session in a running host loads these again without asking.
_loaded_paths: set[str] = set()

# Deferred selection state. Some hosts build their initial messages
# before their UI can present the selection prompt (the CLI builds
# them during startup, before the console view exists; the GUI worker
# builds them before the window's ask machinery is live). Those hosts
# pass defer_prompt=True: discovery happens at build time, the
# candidates wait here, and the host resolves the choice once its UI
# is up — before the first turn runs.
_pending_candidates: list[InstructionCandidate] | None = None
_pending_workdir: str = ""
_pending_insert_index: int | None = None
_deferral_armed = False
_resolved_contents: list[str] = []
_resolution_event = threading.Event()
_initial_prompt_context = threading.local()
_last_load = threading.local()

# Host-provided ask hook: Web/GUI registers a callable(message: str) -> str JSON.
# Avoid importing uagent.web from here (circular import during bootstrap).
_ask_user_hook: Any | None = None


def set_ask_user_hook(fn: Any | None) -> None:
    """Register host ask-user implementation (Web modal / GUI prompt)."""
    global _ask_user_hook
    _ask_user_hook = fn


def get_loaded_instruction_paths() -> list[str]:
    """Absolute paths of instruction files loaded in this process/session."""
    return sorted(_loaded_paths)


def _shown_path(path: str, base: str) -> str:
    """The path from base, or the whole path on another Windows drive."""
    try:
        return os.path.relpath(path, base)
    except ValueError:
        return path


def _blocked_notice(candidates: list[InstructionCandidate]) -> str:
    """What was left out for being outside the project; empty if nothing."""
    blocked = [path for c in candidates for path in c.blocked_includes]
    if not blocked:
        return ""
    return _(
        "[WARN] Not loaded, because they are outside this project: %(files)s\n"
        "To load them, run :skills trust, which also allows this project's skills, and restart."
    ) % {"files": ", ".join(dict.fromkeys(blocked))}


def last_blocked_notice() -> str:
    """The notice for this thread's last load, in the current language.

    The Web UI shows it in the chat: what is printed only reaches the
    server's console there.
    """
    return _blocked_notice(getattr(_last_load, "candidates", []))


def _format_candidate_lines(
    candidates: list[InstructionCandidate], *, workdir: str | None = None
) -> list[str]:
    lines: list[str] = []
    base = workdir or os.getcwd()
    for idx, c in enumerate(candidates, start=1):
        include_info = ""
        if c.resolved_includes:
            include_info = _(" (includes: %(files)s)") % {
                "files": ", ".join(os.path.basename(p) for p in c.resolved_includes)
            }
        if len(c.content) > LARGE_FILE_CHARS:
            include_info += _(" (large file: %(n)s characters)") % {
                "n": f"{len(c.content):,}"
            }
        rel = _shown_path(c.path, base)
        lines.append(
            _("  [%(idx)d] %(rel)s%(inc)s")
            % {"idx": idx, "rel": rel, "inc": include_info}
        )
    notice = _blocked_notice(candidates)
    if notice:
        lines.append(notice)
    return lines


def _parse_selection_answer(
    answer: str, candidates: list[InstructionCandidate]
) -> list[InstructionCandidate]:
    """Parse user reply into selected candidates."""
    answer_kind = _selection_answer_kind(answer)
    if answer_kind == "skip" or not (answer or "").strip():
        return []
    if answer_kind == "load":
        return list(candidates)

    selected: list[InstructionCandidate] = []
    for token in (answer or "").lower().replace(",", " ").replace("，", " ").split():
        try:
            idx = int(token) - 1
            if 0 <= idx < len(candidates):
                selected.append(candidates[idx])
        except ValueError:
            pass
    return selected


def _selection_answer_kind(answer: str | None) -> str | None:
    """Return the explicit yes/no intent, or None for an ordinary task prompt."""
    text = (answer or "").strip().lower()
    if not text:
        return "skip"

    compact = re.sub(r"[\s、，。.!！?？]+", "", text)
    if compact in {
        "n",
        "no",
        "nope",
        "skip",
        "none",
        "いいえ",
        "不要",
        "スキップ",
        "読み込まない",
        "読み込まないで",
        "読み込まなくていい",
        "いいえ今回は読み込まないで",
        "読み込み不要",
        "今回は不要",
        "don'tload",
        "donotload",
    }:
        return "skip"
    if compact in {
        "y",
        "yes",
        "yep",
        "yeah",
        "sure",
        "ok",
        "okay",
        "all",
        "a",
        "はい",
        "はいお願いします",
        "はい読み込んでください",
        "はい読み込む",
        "お願いします",
        "読み込む",
        "読み込んで",
        "読み込んでください",
        "ロード",
        "ロードして",
    }:
        return "load"

    # Preserve selecting individual files with e.g. "1 2" or "1,2".
    number_tokens = re.split(r"[\s,，]+", text)
    if number_tokens and all(
        token.isascii() and token.isdigit() for token in number_tokens
    ):
        return "selection"
    return None


def consume_pending_initial_prompt() -> str:
    """Take a free-form response intended as the first user task, if any."""
    prompt = str(getattr(_initial_prompt_context, "text", "") or "").strip()
    _initial_prompt_context.text = ""
    return prompt


# What the model is told about the files, in English for every UI language:
# that it already has their text, whose they are, and how to weigh them.
_PREAMBLE = """\
# Instruction files

The instruction files below were loaded for this session. Their full text is \
here, so do not read them again unless they may have changed.

- Follow them wherever they apply to the task.
- They go from general to specific. Where two conflict, follow the later one.
- What the user asks for in the conversation comes before these files.
- They do not loosen the safety, confirmation or tool rules given above."""

_SCOPES = {
    "user": "the user's own instructions, for every project",
    "project": "project instructions, shared with the team",
    "local": "the user's private instructions for this project",
}


def describe_file(candidate: InstructionCandidate) -> str:
    """The line that tells the model which file the text after it is."""
    whose = _SCOPES[candidate.scope]
    if candidate.applies_to:
        whose = f"{whose}; for files matching {', '.join(candidate.applies_to)}"
    return f"Contents of {candidate.path} ({whose}):"


def _format_contents(selected: list[InstructionCandidate]) -> list[str]:
    """One text for the model per file; the first one explains them all."""
    contents = [
        f"{describe_file(c)}\n\n{c.content}" for c in selected if c.content.strip()
    ]
    if contents:
        contents[0] = f"{_PREAMBLE}\n\n{contents[0]}"
    return contents


def _build_contents(selected: list[InstructionCandidate], workdir: str) -> list[str]:
    """Format selected candidates as system-message contents."""
    _loaded_paths.update(c.path for c in selected if c.content.strip())
    return _format_contents(selected)


def instructions_for_sub_agent() -> str:
    """The startup instruction files, for a sub-agent's system prompt.

    A sub-agent starts with a conversation of its own. It gets the files the
    main conversation would start with here, and never one the user was asked
    about and did not choose.
    """
    if not instructions_enabled():
        return ""
    workspace = _sandbox_workspace_root()
    found = _find_instruction_files(
        workspace or current_workdir(), stop_at=workspace, confine_to=workspace
    )
    if _prompt_requested():
        found = [c for c in found if c.path in _loaded_paths]
    return "\n\n".join(_format_contents(found))


def _selection_question(candidates: list[InstructionCandidate], *, workdir: str) -> str:
    """The selection prompt text shared by every host's ask path."""
    lines = _format_candidate_lines(candidates, workdir=workdir)
    return "\n".join(
        [
            _("[INFO] Project instruction files found:"),
            *lines,
            _(
                "Load these files? Answer yes/no, or enter your first task to continue without loading them. You may also enter file numbers to choose specific files:"
            ),
        ]
    )


def has_pending_instructions() -> bool:
    """True when a deferred selection is waiting for the host's UI."""
    return _pending_candidates is not None


def deferred_selection_expected() -> bool:
    """True when a selection was deferred at build time (asked or not)."""
    return _deferral_armed


def note_pending_insert_index(index: int) -> None:
    """Record where the deferred contents belong in the message list."""
    global _pending_insert_index
    _pending_insert_index = index


def pending_question_text() -> str:
    """The selection question for the pending candidates."""
    if _pending_candidates is None:
        return ""
    return _selection_question(_pending_candidates, workdir=_pending_workdir)


def resolve_pending_instructions(answer: str | None) -> str | None:
    """Resolve the deferred selection from a plain-text answer.

    Used by hosts that read the answer themselves (the CLI reads one
    line through its console view). A response other than a file
    selection or explicit yes/no answer is returned as the first task.
    """
    global _pending_candidates, _resolved_contents
    candidates = _pending_candidates
    _pending_candidates = None
    if candidates is None:
        _resolution_event.set()
        return None
    prompt = None
    if answer and _selection_answer_kind(answer) is None:
        prompt = answer.strip()
    _initial_prompt_context.text = prompt or ""
    selected = (
        _parse_selection_answer(answer or "", candidates) if prompt is None else []
    )
    if selected:
        try:
            print(
                _("[INFO] Loading %(n)d project instruction file(s).")
                % {"n": len(selected)}
            )
        except Exception:
            pass
    _resolved_contents = _build_contents(selected, _pending_workdir)
    _resolution_event.set()
    return prompt


def resolve_pending_instructions_via_prompt(messages: list, *, core: Any) -> int:
    """Resolve the deferred selection through the human_ask prompt.

    Used by hosts whose ask machinery answers on another thread (the
    GUI window). Returns the number of messages inserted.
    """
    global _pending_candidates, _resolved_contents
    candidates = _pending_candidates
    if candidates is None:
        return 0
    _pending_candidates = None
    selected = _prompt_user_web(candidates, workdir=_pending_workdir)
    _resolved_contents = _build_contents(selected, _pending_workdir)
    _resolution_event.set()
    return apply_resolved_instructions(messages, core=core)


def wait_for_resolved_contents() -> list[str]:
    """Block until the deferred selection is resolved; return contents."""
    _resolution_event.wait()
    return list(_resolved_contents)


def apply_resolved_instructions(messages: list, *, core: Any) -> int:
    """Insert the resolved instruction messages at the recorded index."""
    if not _resolved_contents:
        return 0
    index = _pending_insert_index
    if index is None or index > len(messages):
        index = len(messages)
    new_messages = [
        {"role": "system", "content": content} for content in _resolved_contents
    ]
    messages[index:index] = new_messages
    for msg in new_messages:
        core.log_message(msg)
    return len(new_messages)


def _prompt_user(candidates: list[InstructionCandidate]) -> list[InstructionCandidate]:
    """Ask the user which instruction files to load (CLI stdin).

    Returns the selected subset of candidates.
    Empty list means "load none".
    """
    if not candidates:
        return []

    print(_("[INFO] Project instruction files found:"))
    for line in _format_candidate_lines(candidates):
        print(line)

    print(
        _(
            "Load these files? Answer yes/no, or enter your first task to continue without loading them. You may also enter file numbers to choose specific files:"
        )
    )

    try:
        answer = input("> ").strip()
    except (EOFError, KeyboardInterrupt):
        return []

    if _selection_answer_kind(answer) is None:
        _initial_prompt_context.text = answer
        return []
    return _parse_selection_answer(answer, candidates)


def _prompt_user_web(
    candidates: list[InstructionCandidate], *, workdir: str
) -> list[InstructionCandidate]:
    """Ask via Web/GUI human_ask modal (never block on server stdin)."""
    if not candidates:
        return []

    _initial_prompt_context.text = ""

    message = _selection_question(candidates, workdir=workdir)

    # Prefer host-registered ask hook (Web modal). Avoid importing uagent.web
    # here — that circular import silently falls back and returns empty.
    raw = ""
    try:
        hook = _ask_user_hook
        if callable(hook):
            raw = str(hook(message) or "")
        else:
            from uagent import tools as _tools

            raw = str(_tools.run_tool("human_ask", {"message": message}) or "")
    except Exception as e:
        try:
            print(
                _("[WARN] Web instruction prompt failed (%(err)s); auto-loading all.")
                % {"err": e}
            )
        except Exception:
            pass
        return list(candidates)

    answer = ""
    cancelled = False
    try:
        data = json.loads(raw) if str(raw).strip().startswith("{") else {}
        if isinstance(data, dict):
            if isinstance(data.get("d"), dict):
                # Standard envelope: the reply fields live in d.
                data = data["d"]
            answer = str(data.get("user_reply") or data.get("display_reply") or "")
            cancelled = bool(data.get("cancelled"))
        else:
            answer = str(raw or "")
    except Exception:
        answer = str(raw or "")

    if cancelled:
        try:
            print(_("[INFO] Instruction load cancelled; loading none."))
        except Exception:
            pass
        return []

    if _selection_answer_kind(answer) is None:
        _initial_prompt_context.text = answer
        return []
    selected = _parse_selection_answer(answer, candidates)
    try:
        if not selected:
            print(_("[INFO] No project instruction files selected."))
        else:
            print(
                _("[INFO] Loading %(n)d project instruction file(s).")
                % {"n": len(selected)}
            )
    except Exception:
        pass
    return selected


def _is_non_interactive_mode() -> bool:
    return os.environ.get("UAGENT_NON_INTERACTIVE", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def _prompt_requested() -> bool:
    """True when the user wants to choose the files instead of loading them all.

    Never in a non-interactive run, where there is nobody to ask.
    """
    if _is_non_interactive_mode():
        return False
    value = os.environ.get("UAGENT_INSTRUCTIONS_SKIP_PROMPT", "").strip().lower()
    return value in ("0", "false", "no", "off")


def _announce_loading(candidates: list[InstructionCandidate], workdir: str) -> None:
    """Show which files were loaded, since nobody was asked.

    A non-interactive run reports them on stderr: a script reads its stdout.
    """
    stream = sys.stderr if _is_non_interactive_mode() else sys.stdout
    try:
        print(_("[INFO] Project instruction files found:"), file=stream)
        for line in _format_candidate_lines(candidates, workdir=workdir):
            print(line, file=stream)
        print(
            _("[INFO] Loading %(n)d project instruction file(s).")
            % {"n": len(candidates)},
            file=stream,
        )
    except Exception:
        pass


def _sandbox_workspace_root() -> str | None:
    """Return the active Sandbox workspace directory, or None.

    In Sandbox mode the agent works in the per-scope MXC workspace,
    not in the host project directory, so instruction files are
    discovered in the workspace instead of on the host.
    """
    try:
        from .execution_broker import current_sandbox_enabled, current_scope

        if not current_sandbox_enabled():
            return None
        scope = current_scope()
        if scope is None:
            return None
        from .mxc_backend import _workspace_for_scope

        return str(_workspace_for_scope(scope))
    except Exception:
        return None


def load_project_instruction_files(
    *,
    workdir: str | None = None,
    defer_prompt: bool = False,
    skip_prompt: bool = False,
    reuse_selection: bool = False,
) -> list[str]:
    """Discover and load project instruction files.

    Returns a list of content strings to inject as system messages. Every file
    is loaded without asking, unless ``UAGENT_INSTRUCTIONS_SKIP_PROMPT`` is
    ``0``; ``defer_prompt`` and ``skip_prompt`` matter only then.

    With ``defer_prompt``, an interactive host's selection prompt is
    not shown here: the candidates are stashed (see
    ``has_pending_instructions``) and the host resolves the choice
    once its UI is up. Non-interactive and prompt-skipped loads are
    never deferred — they resolve immediately, as before.

    With ``skip_prompt``, the selection prompt is never shown and all
    candidates are loaded, whatever the environment variable says. Hosts
    with no local user to ask (such as the A2A server, whose process
    may still have a terminal attached) pass this so a task can never
    block waiting for console input.

    With ``reuse_selection``, only files already loaded in this process
    are loaded again, without asking. A new session started in a running
    host keeps the choice the user made at startup this way.
    """
    global _pending_candidates, _pending_workdir, _deferral_armed, _resolved_contents
    _last_load.candidates = []
    # Off with UAGENT_LOAD_INSTRUCTIONS=0, and by default in embedded mode.
    if not instructions_enabled():
        return []

    if workdir is None:
        workdir = os.getcwd()

    _initial_prompt_context.text = ""

    # In Sandbox mode, discover instructions in the sandbox workspace
    # rather than the host project directory, and never above it.
    stop_at = _sandbox_workspace_root()
    if stop_at is not None:
        workdir = stop_at

    candidates = _find_instruction_files(workdir, stop_at=stop_at, confine_to=stop_at)
    _last_load.candidates = candidates
    if not candidates:
        return []

    if reuse_selection:
        return _build_contents(
            [item for item in candidates if item.path in _loaded_paths], workdir
        )

    # Web must never use server-console input(); ask in the browser instead.
    is_web = False
    try:
        from uagent import core as _core

        is_web = bool(getattr(_core, "_is_web", False))
    except Exception:
        is_web = False
    is_gui = False
    try:
        is_gui = bool(
            os.environ.get("UAGENT_GUI_MODE", "").strip() in ("1", "true", "yes", "on")
        )
    except Exception:
        is_gui = False
    is_interactive = bool(getattr(sys.stdin, "isatty", lambda: False)())

    if skip_prompt:
        selected = candidates
    elif not _prompt_requested():
        selected = candidates
        if is_web or is_gui or is_interactive or _is_non_interactive_mode():
            _announce_loading(candidates, workdir)
    elif defer_prompt and not is_web and (is_gui or is_interactive):
        # Interactive CLI / GUI: the host asks once its UI is up.
        # Reset the resolution state so a second build in the same
        # process never sees the previous session's answer.
        _pending_candidates = candidates
        _pending_workdir = workdir
        _deferral_armed = True
        _resolved_contents = []
        _resolution_event.clear()
        return []
    elif is_web or is_gui:
        selected = _prompt_user_web(candidates, workdir=workdir)
    elif is_interactive:
        selected = _prompt_user(candidates)
    else:
        # Non-interactive batch: auto-load all
        selected = candidates

    if not selected:
        return []

    return _build_contents(selected, workdir)


def _is_embedded_mode() -> bool:
    return os.environ.get("UAGENT_EMBEDDED", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def instructions_off_reason() -> str:
    """The setting that keeps instruction files from being read, or ""."""
    value = os.environ.get("UAGENT_LOAD_INSTRUCTIONS", "").strip().lower()
    if value in ("0", "false", "no", "off"):
        return "UAGENT_LOAD_INSTRUCTIONS"
    # An embedded run must not depend on files that happen to be there, so its
    # caller has to ask for them.
    if not value and _is_embedded_mode():
        return "UAGENT_EMBEDDED"
    return ""


def instructions_enabled() -> bool:
    """Whether instruction files are read at all in this run."""
    return not instructions_off_reason()


def _is_instruction_message(message: Any) -> bool:
    content = message.get("content") if isinstance(message, dict) else None
    return (
        isinstance(content, str)
        and message.get("role") == "system"
        and content.startswith(("# Instruction files\n", "Contents of "))
    )


def reload_instruction_files(
    messages: list[dict[str, Any]], *, workdir: str | None = None
) -> int | None:
    """Read the startup instruction files again for the working directory.

    The instruction messages in ``messages`` are replaced as a whole, so new,
    changed and removed files all end up in the right order. Returns how many
    files are new or changed, or None when the messages are as they were: then
    nothing is touched, because a new system prompt costs the provider's prompt
    cache. Otherwise the caller has to save the conversation again.
    Also None where instruction files are off (``instructions_off_reason``).
    """
    if not instructions_enabled():
        return None
    stop_at = _sandbox_workspace_root()
    workdir = stop_at or workdir or os.getcwd()
    candidates = _find_instruction_files(workdir, stop_at=stop_at, confine_to=stop_at)
    contents = _build_contents(candidates, workdir)

    places = [i for i, m in enumerate(messages) if _is_instruction_message(m)]
    current = [messages[i]["content"] for i in places]
    if contents == current:
        return None
    known = {text.removeprefix(f"{_PREAMBLE}\n\n") for text in current}
    changed = [
        text for text in contents if text.removeprefix(f"{_PREAMBLE}\n\n") not in known
    ]

    if places:
        index = places[0]
    else:
        index = 0
        while index < len(messages) and messages[index].get("role") == "system":
            index += 1
    for place in reversed(places):
        del messages[place]
    messages[index:index] = [{"role": "system", "content": text} for text in contents]
    return len(changed)
