"""What ``:instructions`` shows: the instruction files the model has.

The files are taken from the conversation itself, so one that a compaction
dropped is not listed. The files that were left out come from a new search of
the working directory.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from ..i18n import _
from . import instruction_files as found_files
from .instruction_files import RULE_DIRS, SkippedFile, _key, _user_dirs
from .nested_instructions import (
    INSTRUCTIONS_KEY,
    WORKDIR_KEY,
    _given_files,
    _told_workdir,
)
from .runtime_instructions import (
    _SCOPES,
    _is_instruction_message,
    _is_non_interactive_mode,
    _prompt_requested,
    _sandbox_workspace_root,
    instructions_enabled,
)

# A path may have parentheses of its own, so look for the texts that follow it.
_HEADER = re.compile(
    rf"Contents of (.+?) \(({'|'.join(map(re.escape, _SCOPES.values()))})[;)]"
)
_SCOPE_OF = {text: scope for scope, text in _SCOPES.items()}
_IMPORTED = re.compile(r"^Contents of (.+) \(imported with @\):$", re.M)


@dataclass(frozen=True)
class GivenFile:
    """One instruction file as it stands in the conversation."""

    path: str
    scope: str
    text: str  # what the model was given
    includes: list[str]
    moved_to: str = ""  # the working directory it came with
    used: str = ""  # the file whose use brought it


def _given(text: str, **how: str) -> GivenFile | None:
    match = _HEADER.match(text)
    if match is None:
        return None
    path, scope = match[1], _SCOPE_OF[match[2]]
    return GivenFile(path, scope, text.strip(), _IMPORTED.findall(text), **how)


def _split(text: str, starts: Iterable[str]) -> list[str]:
    """Cut a text where the lines with these beginnings are, in order."""
    text = "\n" + text
    places: list[int] = []
    at = 0
    for start in starts:
        at = text.find("\n" + start, at)
        if at < 0:
            break
        places.append(at + 1)
        at += 1
    return [text[a:b] for a, b in zip(places, [*places[1:], None])]


def given_files(messages: list[dict[str, Any]]) -> list[GivenFile]:
    """The instruction files in the conversation, in its order."""
    files: list[GivenFile | None] = []
    for message in messages:
        if _is_instruction_message(message):
            content = message["content"]
            files.append(_given(content[max(0, content.find("Contents of ")) :]))
            continue
        if not isinstance(message, dict):
            continue
        note = message.get(WORKDIR_KEY)
        if isinstance(note, dict):
            starts = [f"Contents of {path} (" for path in note["files"]]
            for block in _split(note["text"], starts):
                files.append(_given(block, moved_to=note["cwd"]))
        added = message.get(INSTRUCTIONS_KEY)
        if isinstance(added, dict):
            starts, targets = [], []
            for part in added.get("parts") or []:
                target = part["target"]
                starts.append(f"# Instruction files for {target}")
                starts += [f"Contents of {path} (" for path in part["files"]]
                targets += [target] * (1 + len(part["files"]))
            for block, target in zip(_split(added["text"], starts), targets):
                files.append(_given(block, used=target))
    return [item for item in files if item is not None]


def _is_rule(path: str) -> bool:
    folders = [os.path.join(base, "rules") for base in _user_dirs()]
    return any(path.startswith(folder + os.sep) for folder in folders) or any(
        f"{os.sep}{name}{os.sep}" in path for name in RULE_DIRS
    )


def _describe(item: GivenFile) -> str:
    kinds = {"user": _("personal"), "local": _("local")}
    facts = [kinds.get(item.scope) or _("project")]
    if _is_rule(item.path):
        facts.append(_("rule"))
    facts.append(_("%(n)s characters") % {"n": f"{len(item.text):,}"})
    if item.used:
        facts.append(_("loaded on using %(path)s") % {"path": item.used})
    elif item.moved_to:
        facts.append(_("loaded on moving to %(path)s") % {"path": item.moved_to})
    else:
        facts.append(_("loaded at the start"))
    if item.text.endswith(f"[Only the start is shown. Read {item.path} for the rest.]"):
        facts.append(_("only the beginning"))
    return ", ".join(facts)


def _reason(item: SkippedFile) -> str:
    if item.reason == found_files.SKIPPED_HAS_AGENTS:
        return _("%(path)s is used instead") % {"path": item.detail}
    if item.reason == found_files.SKIPPED_PATHS:
        return _("waits until a matching file is used: %(patterns)s") % {
            "patterns": item.detail
        }
    if item.reason == found_files.SKIPPED_OUTSIDE:
        return _("outside this project; run :skills trust, then restart")
    if item.reason == found_files.SKIPPED_REPEAT:
        return _("same text as a file beside it")
    if item.reason == found_files.SKIPPED_UNREADABLE:
        return _("empty, unreadable or larger than 4 MiB")
    names = {
        found_files.SKIPPED_EXCLUDED: "UAGENT_INSTRUCTION_EXCLUDES",
        found_files.SKIPPED_MODE: "UAGENT_INSTRUCTION_FILES",
    }
    return _("left out by %(name)s") % {"name": names[item.reason]}


def _left_out(messages: list[dict[str, Any]], workdir: str) -> list[tuple[str, str]]:
    """The files for a working directory that the model does not have."""
    root = _sandbox_workspace_root()
    where = root or workdir
    given = _given_files(messages)
    told = _told_workdir(messages)
    if told is not None and _key(told) != _key(where) and not _prompt_requested():
        why = _("comes with your next message")
    else:
        why = _("not loaded yet; run :reload")
    missing = [
        (item.path, why)
        for item in found_files.find_instruction_files(
            where, stop_at=root, confine_to=root
        )
        if item.content.strip() and _key(item.path) not in given
    ]
    skipped = [
        (item.path, _reason(item))
        for item in found_files.find_skipped_files(where, stop_at=root, confine_to=root)
        if _key(item.path) not in given
    ]
    return missing + skipped


def format_report(messages: list[dict[str, Any]], workdir: str) -> str:
    """The list for the user, with full paths."""
    lines = [_("Instruction files the model has now:")]
    files = given_files(messages)
    for number, item in enumerate(files, 1):
        name = item.path
        if item.includes:
            name += _(" (includes: %(files)s)") % {"files": ", ".join(item.includes)}
        lines += [f"  [{number}] {name}", f"      {_describe(item)}"]
    if not files:
        lines.append("  " + _("(none)"))

    if not instructions_enabled():
        name = (
            "UAGENT_NON_INTERACTIVE"
            if _is_non_interactive_mode()
            else "UAGENT_LOAD_INSTRUCTIONS"
        )
        lines += [
            "",
            _("Instruction files are turned off by %(name)s.") % {"name": name},
        ]
        return "\n".join(lines)

    left_out = _left_out(messages, workdir)
    if left_out:
        lines += ["", _("Not loaded:")]
        for path, reason in left_out:
            lines += [f"  - {path}", f"      {reason}"]
    lines.append("")
    if not _prompt_requested():
        lines.append(
            _("Files in subfolders are loaded when the agent uses a file there.")
        )
    if files:
        lines.append(
            _(":instructions show <number> shows the text the model was given.")
        )
    return "\n".join(lines).rstrip()
