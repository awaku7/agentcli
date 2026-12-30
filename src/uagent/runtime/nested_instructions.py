"""Instruction files that join the conversation while the agent works.

When a tool uses a file, the instruction files of the folders below the
working directory on the way to it, and the rules whose ``paths`` name it, are
given to the model together with the tool's result.

They travel under ``INSTRUCTIONS_KEY`` on the tool message, and
``project_messages_for_provider`` puts them after the result when a request is
built. Kept apart, the result stays what the tool returned for everything that
parses or shows it. They are not system messages, because several providers
gather those at the top of the request, which would end the prompt cache.

A file is given once. What counts is whether it is still in the conversation,
so after a compaction dropped it, the next use of a file brings it back.

A change of the working directory reaches the model the same way, on the newest
user message or tool result and under ``WORKDIR_KEY``, with the instruction
files of the new directory. ``note_workdir_change`` compares where the model
was last told it is with where it is, so it does not matter what moved it.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
from typing import Any

from .workspace_context import current_workdir
from .history import ResultWithInstructions
from .time_context import time_text
from .instruction_files import (
    LARGE_FILE_CHARS,
    InstructionCandidate,
    _is_within,
    _key,
    find_instruction_files,
    find_instructions_for_file,
)

INSTRUCTIONS_KEY = "_uagent_instructions"
WORKDIR_KEY = "_uagent_workdir"
ATTACHED_KEYS = (INSTRUCTIONS_KEY, WORKDIR_KEY)

# The argument that names the file, for tools that read or change one.
_PATH_ARGUMENTS = {
    "read_file": "filename",
    "create_file": "filename",
    "replace_in_file": "path",
    "binary_edit": "path",
    "read_pptx_pdf": "path",
    "analyze_image": "img",
    "file_grep": "path",
}
_SHELLS = frozenset({"bash_exec", "cmd_exec_json", "pwsh_exec"})
_READERS = frozenset(
    {"cat", "head", "tail", "less", "nl", "sed", "grep", "type", "get-content"}
)

_INTRODUCTION = """\
# Instruction files for {target}

These were loaded because you used that file, and are not part of the tool's \
result. Follow them for work in the folders and on the files they are for. \
Where instruction files conflict, the one from the folder closest to the file \
wins, whichever was given first. What the user asks for and the safety, \
confirmation and tool rules come before all of them."""


def _shell_file(command: str, cwd: str) -> str | None:
    """The one file a plain command such as ``cat notes.txt`` reads."""
    if re.search(r"[|&;<>`$\n]", command):
        return None
    try:
        words = shlex.split(command, posix=os.name != "nt")
    except ValueError:
        return None
    if not words or words[0].lower() not in _READERS:
        return None
    if words[0] == "sed" and any(word.startswith(("-i", "--in")) for word in words):
        return None
    files = [
        path
        for path in (os.path.join(cwd, word.strip("'\"")) for word in words[1:])
        if os.path.isfile(path)
    ]
    return files[0] if len(files) == 1 else None


def _patched_files(args: dict[str, Any]) -> list[str]:
    """The files a patch changes, named the way the patch tool names them."""
    from ..tools.apply_patch_tool import _parse_patch, _strip_path

    try:
        strip = int(args.get("strip") or 0)
        patches = _parse_patch(str(args.get("patch_text") or ""))
    except (TypeError, ValueError):
        return []
    return [_strip_path(patch.target_path, strip) for patch in patches]


def used_files(name: str, args: dict[str, Any], workdir: str) -> list[str]:
    """The files a tool call reads or changes, as absolute paths."""
    names: list[str] = []
    if name in _PATH_ARGUMENTS:
        names = [str(args.get(_PATH_ARGUMENTS[name]) or "")]
    elif name == "apply_patch":
        names = _patched_files(args)
    elif name in _SHELLS:
        cwd = os.path.join(workdir, str(args.get("cwd") or ""))
        names = [_shell_file(str(args.get("command") or ""), cwd) or ""]
    paths = [
        os.path.normpath(os.path.join(workdir, os.path.expanduser(item)))
        for item in names
        if item and not item.startswith(("//", "\\\\"))
    ]
    return [path for path in dict.fromkeys(paths) if os.path.isfile(path)]


_GIVEN = re.compile(
    r"^Contents of (.+?) \((?:the user's own|the user's private"
    r"|project instructions|imported with @)",
    re.M,
)


def _given_files(messages: list[dict[str, Any]]) -> set[str]:
    """The instruction files that are in the conversation now."""
    given: set[str] = set()
    for message in messages:
        if not isinstance(message, dict):
            continue
        text: Any = attached_text(message)
        if message.get("role") == "system":
            text = message.get("content")
        if isinstance(text, str):
            given.update(_key(path) for path in _GIVEN.findall(text))
    return given


def _block(candidate: InstructionCandidate) -> str:
    from .runtime_instructions import describe_file

    text = candidate.content
    if len(text) > LARGE_FILE_CHARS:
        text = (
            text[:LARGE_FILE_CHARS]
            + f"\n\n[Only the start is shown. Read {candidate.path} for the rest.]\n"
        )
    return f"{describe_file(candidate)}\n\n{text}"


def _digests(files: list[InstructionCandidate]) -> list[str]:
    """What tells whether a file reads differently from when it was given."""
    return [hashlib.sha256(_block(item).encode()).hexdigest()[:16] for item in files]


def instructions_for_call(
    name: str, args: dict[str, Any], messages: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """What a tool call adds, or None: ``files`` (paths), ``text`` and more.

    Nothing is added where instruction files are off, or where the user asked
    to choose them (``UAGENT_INSTRUCTIONS_SKIP_PROMPT=0``).
    """
    if name not in _PATH_ARGUMENTS and name not in _SHELLS and name != "apply_patch":
        return None
    from .runtime_instructions import (
        _prompt_requested,
        _sandbox_workspace_root,
        instructions_enabled,
    )

    if not instructions_enabled() or _prompt_requested():
        return None
    workspace = _sandbox_workspace_root()
    workdir = workspace or current_workdir()
    if workspace is None and args:
        from ..tools.path_alias_shared import resolve_tool_args

        args = resolve_tool_args(args)

    given: set[str] | None = None
    parts: list[dict[str, Any]] = []
    texts: list[str] = []
    for path in used_files(name, args, workdir):
        found = find_instructions_for_file(
            path, workdir, stop_at=workspace, confine_to=workspace
        )
        if found and given is None:
            given = _given_files(messages)
        new = [
            item
            for item in found
            if item.content.strip() and _key(item.path) not in (given or ())
        ]
        if not new:
            continue
        assert given is not None
        for item in new:
            given.update(map(_key, (item.path, *item.resolved_includes)))
        parts.append(_part(path, new))
        texts.append(_section(path, new))
    return _added(workdir, parts, texts)


def _part(target: str, files: list[InstructionCandidate]) -> dict[str, Any]:
    return {
        "target": target,
        "files": [item.path for item in files],
        "digests": _digests(files),
    }


def _section(target: str, files: list[InstructionCandidate]) -> str:
    return "\n".join([_INTRODUCTION.format(target=target) + "\n", *map(_block, files)])


def _added(
    workdir: str, parts: list[dict[str, Any]], texts: list[str]
) -> dict[str, Any] | None:
    if not parts:
        return None
    return {
        "files": [path for part in parts for path in part["files"]],
        "text": "\n\n".join(texts),
        # What it takes to read the same files again.
        "workdir": workdir,
        "parts": parts,
    }


def _is_system(message: Any) -> bool:
    return isinstance(message, dict) and message.get("role") == "system"


def refresh_added_instructions(messages: list[dict[str, Any]]) -> int | None:
    """Read again what tool calls added to the conversation, for ``:reload``.

    Changed files are replaced where they stand, and deleted ones are taken
    out. Returns how many files changed, or None when nothing did.
    """
    from .runtime_instructions import _sandbox_workspace_root

    workspace = _sandbox_workspace_root()
    count: int | None = None
    # ``:reload`` has just put the files of the working directory at the top.
    at_top = _given_files([m for m in messages if _is_system(m)])
    for message in messages:
        note = message.get(WORKDIR_KEY) if isinstance(message, dict) else None
        if isinstance(note, dict):
            kept = set(map(_key, note["files"])) - at_top
            known = set(map(_key, note["known"])) | at_top
            found = [
                item
                for item in _workdir_instructions(note["cwd"])
                if _key(item.path) in kept | known
            ]
            fresh = _workdir_note(note["cwd"], note["previous"], found, known)
            if fresh != note:
                changed = sum(d not in note["digests"] for d in fresh["digests"])
                count = (count or 0) + changed
                message[WORKDIR_KEY] = fresh
        old = message.get(INSTRUCTIONS_KEY) if isinstance(message, dict) else None
        if not isinstance(old, dict) or not old.get("parts"):
            continue
        workdir = str(old.get("workdir") or os.getcwd())
        parts: list[dict[str, Any]] = []
        texts: list[str] = []
        changed = 0
        for part in old["parts"]:
            wanted = set(map(_key, part["files"]))
            files = [
                item
                for item in find_instructions_for_file(
                    part["target"], workdir, stop_at=workspace, confine_to=workspace
                )
                if item.content.strip() and _key(item.path) in wanted
            ]
            given = part.get("digests") or []
            changed += sum(item not in given for item in _digests(files))
            if files:
                parts.append(_part(part["target"], files))
                texts.append(_section(part["target"], files))
        new = _added(workdir, parts, texts)
        if new == old:
            continue
        count = (count or 0) + changed
        if new is None:
            del message[INSTRUCTIONS_KEY]
        else:
            message[INSTRUCTIONS_KEY] = new
    return count


def _attached(message: Any) -> list[dict[str, Any]]:
    """What the program put on a message, with a text for the model."""
    if not isinstance(message, dict):
        return []
    return [
        added
        for key in ATTACHED_KEYS
        if isinstance(added := message.get(key), dict)
        and isinstance(added.get("text"), str)
        and added["text"]
    ]


def attached_text(message: Any) -> str:
    """What is sent along with a message's content."""
    return "\n\n".join(added["text"] for added in _attached(message))


def message_chars(message: Any) -> int:
    """How long a message is when it is sent."""
    return (
        len(str(message.get("content") or ""))
        + len(attached_text(message))
        + len(time_text(message))
    )


def with_attached_text(content: Any, message: dict[str, Any]) -> Any:
    """A message's content as the model sees it, with what came along.

    It follows a tool result, and comes before what the user wrote.
    """
    text = attached_text(message)
    if not text:
        return content
    if message.get("role") == "tool":
        return ResultWithInstructions(content or "", text)
    if isinstance(content, list):
        return [{"type": "text", "text": text}, *content]
    return f"{text}\n\n{content or ''}"


class SubAgentInstructions:
    """The instruction files of one sub-agent conversation.

    A sub-agent keeps its conversation as plain texts, so this remembers which
    files are in it.
    """

    def __init__(self, system_prompt: str) -> None:
        self._given: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt}
        ]

    def for_call(self, name: str, args: dict[str, Any]) -> str:
        """What goes after the result of a tool call; empty if nothing."""
        try:
            added = instructions_for_call(name, args, self._given)
        except Exception:
            # The tool has run; its result must reach the sub-agent regardless.
            return ""
        if not added:
            return ""
        self._given.append({"role": "tool", INSTRUCTIONS_KEY: added})
        return f"\n\n{added['text']}"


# ---------------------------------------------------------------------------
# The working directory
# ---------------------------------------------------------------------------


def _marked_workdir(message: Any) -> tuple[str, str] | None:
    """The event and path of a ``[CWD]`` record in the conversation."""
    content = message.get("content") if isinstance(message, dict) else None
    if (
        not isinstance(content, str)
        or message.get("role") != "system"
        or not content.startswith("[CWD] ")
    ):
        return None
    try:
        record = json.loads(content.removeprefix("[CWD] "))
        return str(record["event"]), str(record["path"])
    except (ValueError, TypeError, KeyError):
        return None


def _told_workdir(messages: list[dict[str, Any]]) -> str | None:
    """Where the model was last told the working directory is."""
    told: str | None = None
    for message in messages:
        marked = _marked_workdir(message)
        if marked and marked[0] == "startup":
            told = marked[1]
        elif isinstance(message, dict) and isinstance(message.get(WORKDIR_KEY), dict):
            told = str(message[WORKDIR_KEY]["cwd"])
    return told


def without_later_workdir_records(
    messages: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Leave out the ``[CWD]`` records of later moves.

    They are kept in the conversation to find a saved session's directory.
    Sent as system messages they would end the prompt cache at every move, and
    ``note_workdir_change`` tells the model already.
    """
    if _told_workdir(messages) is None:
        return messages
    return [
        message
        for message in messages
        if (marked := _marked_workdir(message)) is None or marked[0] == "startup"
    ]


def _workdir_instructions(cwd: str) -> list[InstructionCandidate]:
    from .runtime_instructions import (
        _prompt_requested,
        _sandbox_workspace_root,
        instructions_enabled,
    )

    if not instructions_enabled() or _prompt_requested():
        return []
    workspace = _sandbox_workspace_root()
    if workspace is not None and not _is_within(cwd, workspace):
        return []
    return find_instruction_files(cwd, stop_at=workspace, confine_to=workspace)


def _workdir_note(
    cwd: str, previous: str, found: list[InstructionCandidate], given: set[str]
) -> dict[str, Any]:
    new = [c for c in found if c.content.strip() and _key(c.path) not in given]
    known = [c.path for c in found if _key(c.path) in given]
    lines = [
        "# Working directory changed",
        "",
        "This note was added by the program; the user did not write it.",
        "",
        f"The working directory is now {cwd}. It was {previous}. Relative paths "
        "and commands start from the new one.",
        "",
        "Project instructions apply to work inside their own folders, so those "
        "given earlier for other folders do not apply here. Where instruction "
        "files conflict, the one from the folder closest to the file wins. What "
        "the user asks for and the safety, confirmation and tool rules come "
        "before all of them.",
    ]
    if known:
        lines += ["", "Given earlier, and in force here:"]
        lines += [f"- {path}" for path in known]
    if new:
        lines += ["", "Instruction files for the new working directory:"]
    return {
        "cwd": cwd,
        "previous": previous,
        "files": [c.path for c in new],
        "digests": _digests(new),
        "known": known,
        "text": "\n\n".join(["\n".join(lines), *map(_block, new)]),
    }


def note_workdir_change(
    messages: list[dict[str, Any]],
) -> tuple[list[str], str] | None:
    """Tell the model that the working directory is another one now.

    The note goes on the newest user message or tool result, which has not
    been sent yet. Returns the instruction files it brought and a notice about
    those left out, both for the user, or None when there was nothing to tell.
    """
    from .runtime_instructions import _blocked_notice

    previous = _told_workdir(messages)
    cwd = os.getcwd()
    if previous is None:
        return None
    given = _given_files(messages)
    if _key(previous) == _key(cwd):
        last = next(
            (m[WORKDIR_KEY] for m in reversed(messages) if m.get(WORKDIR_KEY)), None
        )
        # The last note may count on files given further up, which a
        # compaction has dropped since. Then they are given with a new note.
        if last is None or given.issuperset(map(_key, last["known"])):
            return None
        previous = last["previous"]
    for message in reversed(messages):
        role = message.get("role") if isinstance(message, dict) else None
        if role == "assistant":
            return None
        if role in ("user", "tool"):
            break
    else:
        return None
    found = _workdir_instructions(cwd)
    note = _workdir_note(cwd, previous, found, given)
    message[WORKDIR_KEY] = note
    return note["files"], _blocked_notice(found)


def _identity(message: Any) -> str:
    if not isinstance(message, dict):
        return ""
    return repr(
        (message.get("role"), message.get("tool_call_id"), message.get("content"))
    )


def follow_projection(
    messages: list[dict[str, Any]], projected: list[dict[str, Any]]
) -> tuple[list[str], str] | None:
    """Bring a shortened request and the conversation in line.

    A compaction for one request leaves the conversation as it is, and may
    rebuild the request from what was saved. Notes made after a message was
    saved are put back on it. What the request no longer has is forgotten in
    the conversation too, so that it is given again when it is needed: files at
    their next use, and the working directory at once. Returns what
    ``note_workdir_change`` does.
    """

    def copy_notes() -> None:
        # The same text may occur twice: match by its count from the end,
        # where both have the same messages.
        places: dict[str, list[dict[str, Any]]] = {}
        for message in reversed(projected):
            places.setdefault(_identity(message), []).append(message)
        for message in reversed(messages):
            same = places.get(_identity(message))
            if not same:
                continue
            other = same.pop(0)
            for key in ATTACHED_KEYS:
                if message.get(key):
                    other[key] = message[key]

    copy_notes()
    sent = {id(added) for message in projected for added in _attached(message)}
    sent_texts = {
        added["text"] for message in projected for added in _attached(message)
    }
    for message in messages:
        for key in ATTACHED_KEYS:
            added = message.get(key) if isinstance(message, dict) else None
            if (
                isinstance(added, dict)
                and id(added) not in sent
                and added.get("text") not in sent_texts
            ):
                del message[key]
    noted = note_workdir_change(messages)
    if noted is not None:
        copy_notes()
    return noted
