"""Project instruction file loader (CLAUDE.md / AGENTS.md).

Walks up from workdir to root, finds instruction files, resolves @-includes,
and loads them into the system prompt. UAGENT_INSTRUCTIONS_SKIP_PROMPT=0 makes
interactive hosts ask first.
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..i18n import _

# Tracks absolute paths of instruction files already loaded in this session.
# Used by reload_instruction_files() to skip duplicates after workdir changes.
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


@dataclass
class InstructionCandidate:
    """A single instruction file found in the directory hierarchy."""

    path: str  # absolute file path
    basename: str  # e.g. "CLAUDE.md" or "AGENTS.md"
    content: str  # resolved content (after @-include expansion)
    resolved_includes: list[str] = field(default_factory=list)
    # list of file paths that were inlined via @-include


def _is_within(path: str, root: str) -> bool:
    """True when path's real location is root or inside it.

    Symlinks and junctions are resolved, so a link inside the root
    that points outside does not count as within.
    """
    try:
        resolved = os.path.realpath(path)
        base = os.path.realpath(root)
        return os.path.commonpath([resolved, base]) == base
    except (OSError, ValueError):
        return False


def _find_instruction_files(
    workdir: str, *, stop_at: str | None = None, confine_to: str | None = None
) -> list[InstructionCandidate]:
    """Walk from workdir up to root, collect CLAUDE.md / AGENTS.md files.

    Priority per directory:
      - If CLAUDE.md exists and contains @AGENTS.md, load CLAUDE.md with include resolved.
      - If both exist but no @AGENTS.md in CLAUDE.md, add both as separate candidates.
      - If only one exists, add it.

    With ``stop_at``, the walk stops after that directory (inclusive)
    instead of continuing to the filesystem root. With ``confine_to``,
    instruction files and their @-includes are only read when their
    real path stays inside that directory (Sandbox mode: a workspace
    file must not pull host files into the model context).
    """
    candidates: list[InstructionCandidate] = []
    seen_dirs: set[str] = set()

    current = os.path.abspath(workdir)
    while True:
        norm = os.path.normcase(os.path.normpath(current))
        if norm in seen_dirs:
            break
        seen_dirs.add(norm)

        claude_path = os.path.join(current, "CLAUDE.md")
        agents_path = os.path.join(current, "AGENTS.md")

        has_claude = os.path.isfile(claude_path)
        has_agents = os.path.isfile(agents_path)
        if confine_to is not None:
            if has_claude and not _is_within(claude_path, confine_to):
                has_claude = False
            if has_agents and not _is_within(agents_path, confine_to):
                has_agents = False

        if has_claude:
            raw = _read_file(claude_path)
            resolved, included = _resolve_includes(
                raw, os.path.dirname(claude_path), confine_to=confine_to
            )
            has_agents_ref = any(
                os.path.basename(p).lower() == "agents.md" for p in included
            )

            if has_agents and has_agents_ref:
                # AGENTS.md is already included via @AGENTS.md in CLAUDE.md.
                candidates.append(
                    InstructionCandidate(
                        path=claude_path,
                        basename="CLAUDE.md",
                        content=resolved,
                        resolved_includes=included,
                    )
                )
            elif has_claude and has_agents:
                # Both exist but no @AGENTS.md reference: add both separately.
                claude_content, _ = _resolve_includes(
                    raw, os.path.dirname(claude_path), confine_to=confine_to
                )
                agents_content = _read_file(agents_path)
                candidates.append(
                    InstructionCandidate(
                        path=claude_path,
                        basename="CLAUDE.md",
                        content=claude_content,
                    )
                )
                candidates.append(
                    InstructionCandidate(
                        path=agents_path,
                        basename="AGENTS.md",
                        content=agents_content,
                    )
                )
            else:
                # Only CLAUDE.md
                candidates.append(
                    InstructionCandidate(
                        path=claude_path,
                        basename="CLAUDE.md",
                        content=resolved,
                        resolved_includes=included,
                    )
                )
        elif has_agents:
            agents_content = _read_file(agents_path)
            candidates.append(
                InstructionCandidate(
                    path=agents_path,
                    basename="AGENTS.md",
                    content=agents_content,
                )
            )

        # Move to parent directory, unless the walk is bounded here.
        if stop_at is not None and norm == os.path.normcase(
            os.path.normpath(os.path.abspath(stop_at))
        ):
            break
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent

    return candidates


def _read_file(path: str) -> str:
    """Read a text file, return empty string on error."""
    try:
        return Path(path).read_text(encoding="utf-8")
    except Exception:
        return ""


def _resolve_includes(
    content: str, base_dir: str, *, confine_to: str | None = None
) -> tuple[str, list[str]]:
    """Process @-include directives in instruction file content.

    Supported patterns:
      @AGENTS.md           -> include AGENTS.md from the same directory
      @agents.md           -> case-insensitive variant

    Returns (resolved_content, list_of_included_file_paths).

    With ``confine_to``, an include whose real path leaves that
    directory is not inlined (the directive line is kept as-is,
    exactly like a missing include).
    """
    lines = content.splitlines(keepends=True)
    result: list[str] = []
    included: list[str] = []

    for line in lines:
        stripped = line.strip()
        # Match @filename.md or @path/to/something
        if stripped.startswith("@"):
            include_target = stripped[1:].strip()
            # Skip empty or directory-only patterns (e.g. @agents/skills/)
            if not include_target or include_target.endswith("/"):
                result.append(line)
                continue

            # Resolve relative to the base directory
            target_path = os.path.normpath(os.path.join(base_dir, include_target))
            if confine_to is not None and not _is_within(target_path, confine_to):
                result.append(line)
                continue
            if os.path.isfile(target_path):
                included_content = _read_file(target_path)
                if included_content:
                    result.append(included_content)
                    if not included_content.endswith("\n"):
                        result.append("\n")
                    included.append(target_path)
                    continue

        result.append(line)

    return "".join(result), included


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
        try:
            rel = os.path.relpath(c.path, base)
        except Exception:
            rel = c.path
        lines.append(
            _("  [%(idx)d] %(rel)s%(inc)s")
            % {"idx": idx, "rel": rel, "inc": include_info}
        )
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


def _build_contents(selected: list[InstructionCandidate], workdir: str) -> list[str]:
    """Format selected candidates as system-message contents."""
    contents: list[str] = []
    for c in selected:
        header = _("[Project instructions from %(file)s]") % {
            "file": os.path.relpath(c.path, workdir)
        }
        content_block = f"--- {header} ---\n{c.content}"
        # Truncate to 100KB per file
        if len(content_block) > 100_000:
            content_block = content_block[:100_000] + "\n...[truncated at 100KB]"
        contents.append(content_block)
        _loaded_paths.add(c.path)
    return contents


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
    """True when the user wants to choose the files instead of loading them all."""
    value = os.environ.get("UAGENT_INSTRUCTIONS_SKIP_PROMPT", "").strip().lower()
    return value in ("0", "false", "no", "off")


def _announce_loading(candidates: list[InstructionCandidate], workdir: str) -> None:
    """Show which files were loaded, since nobody was asked."""
    try:
        print(_("[INFO] Project instruction files found:"))
        for line in _format_candidate_lines(candidates, workdir=workdir):
            print(line)
        print(
            _("[INFO] Loading %(n)d project instruction file(s).")
            % {"n": len(candidates)}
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
    # Non-interactive runs are deliberately independent of repository-local instructions.
    if _is_non_interactive_mode():
        return []

    # Check opt-out env var
    if os.environ.get("UAGENT_LOAD_INSTRUCTIONS", "1").strip() in (
        "0",
        "false",
        "no",
        "off",
    ):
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
        if is_web or is_gui or is_interactive:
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


def reload_instruction_files(
    *,
    workdir: str | None = None,
) -> list[str]:
    """Discover and load NEW instruction files after a workdir change.

    Walks up from the given workdir to root, but skips files that were
    already loaded in this session (tracked by _loaded_paths).

    Returns a list of content strings to inject as additional system messages.
    """
    if _is_non_interactive_mode():
        return []

    if workdir is None:
        workdir = os.getcwd()

    # Same Sandbox rule as the initial load: the workspace is the
    # working directory, and discovery never leaves it.
    stop_at = _sandbox_workspace_root()
    if stop_at is not None:
        workdir = stop_at

    candidates = _find_instruction_files(workdir, stop_at=stop_at, confine_to=stop_at)
    if not candidates:
        return []

    # Filter out already-loaded files
    new_candidates = [c for c in candidates if c.path not in _loaded_paths]
    if not new_candidates:
        return []

    return _build_contents(new_candidates, workdir)
