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
"""

from __future__ import annotations

import os
import re
import shlex
from typing import Any

from .history import ResultWithInstructions
from .instruction_files import (
    LARGE_FILE_CHARS,
    InstructionCandidate,
    _key,
    find_instructions_for_file,
)

INSTRUCTIONS_KEY = "_uagent_instructions"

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
        text: Any = None
        if message.get("role") == "system":
            text = message.get("content")
        elif isinstance(message.get(INSTRUCTIONS_KEY), dict):
            text = message[INSTRUCTIONS_KEY].get("text")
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
    workdir = workspace or os.getcwd()
    if workspace is None:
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
        parts.append({"target": path, "files": [item.path for item in new]})
        texts.append(_section(path, new))
    return _added(workdir, parts, texts)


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


def refresh_added_instructions(messages: list[dict[str, Any]]) -> int | None:
    """Read again what tool calls added to the conversation, for ``:reload``.

    Changed files are replaced where they stand, and deleted ones are taken
    out. Returns how many files changed, or None when nothing did.
    """
    from .runtime_instructions import _sandbox_workspace_root

    workspace = _sandbox_workspace_root()
    count: int | None = None
    for message in messages:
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
            changed += sum(_block(item) not in old["text"] for item in files)
            if files:
                parts.append(
                    {"target": part["target"], "files": [item.path for item in files]}
                )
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


def attached_text(message: Any) -> str:
    """The instructions on a message; they are sent along with its content."""
    added = message.get(INSTRUCTIONS_KEY) if isinstance(message, dict) else None
    text = added.get("text") if isinstance(added, dict) else None
    return text if isinstance(text, str) else ""


def message_chars(message: Any) -> int:
    """How long a message is when it is sent."""
    return len(str(message.get("content") or "")) + len(attached_text(message))


def with_instructions(content: str, added: Any) -> str:
    """A tool result as the model sees it, with what came along."""
    text = added.get("text") if isinstance(added, dict) else None
    if not isinstance(text, str) or not text:
        return content
    return ResultWithInstructions(content, text)
