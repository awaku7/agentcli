"""Find the instruction files of a user and a project, and read them.

``AGENTS.md`` files come first: ``CLAUDE.md`` files are read only where the
project has none, unless ``UAGENT_INSTRUCTION_FILES`` says otherwise. Files
are returned from the broadest scope to the most specific, so what is
closest to the working directory is read last by the model:

1. the user's own file and rules (``~/.uag/AGENTS.md``, ``~/.uag/rules``)
2. for every folder from the top down to the working directory, its
   instruction files, its rules, and its ``*.local.md`` file

Loading and asking the user live in ``runtime_instructions``.
"""

from __future__ import annotations

import fnmatch
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

AGENTS_NAMES = ("AGENTS.md", os.path.join(".uag", "AGENTS.md"))
AGENTS_LOCAL = "AGENTS.local.md"
CLAUDE_NAMES = ("CLAUDE.md", os.path.join(".claude", "CLAUDE.md"))
CLAUDE_LOCAL = "CLAUDE.local.md"
RULE_DIRS = (os.path.join(".claude", "rules"), os.path.join(".uag", "rules"))

AGENTS_OR_CLAUDE = "agents-md-or-claude-md"
AGENTS_AND_CLAUDE = "agents-md-and-claude-md"
AGENTS_ONLY = "agents-md"
CLAUDE_ONLY = "claude-md"
_MODES = (AGENTS_OR_CLAUDE, AGENTS_AND_CLAUDE, AGENTS_ONLY, CLAUDE_ONLY)

MAX_IMPORT_DEPTH = 4
MAX_FILE_BYTES = 4 * 1024 * 1024
LARGE_FILE_CHARS = 40_000


@dataclass
class InstructionCandidate:
    """One instruction file, with the files it imports."""

    path: str  # absolute file path
    basename: str  # e.g. "CLAUDE.md" or "AGENTS.md"
    content: str  # the text, followed by the text of its imports
    resolved_includes: list[str] = field(default_factory=list)
    # Imports left out because they are outside the project.
    blocked_includes: list[str] = field(default_factory=list)
    scope: str = "project"  # or "user", or "local" for a *.local.md file


def _key(path: str) -> str:
    """The same string for every spelling of, and link to, one file."""
    return os.path.normcase(os.path.realpath(path))


def _is_within(path: str, root: str) -> bool:
    """True when path's real location is root or inside it.

    Symlinks and junctions are resolved, so a link inside the root
    that points outside does not count as within.
    """
    try:
        base = _key(root)
        return os.path.commonpath([_key(path), base]) == base
    except (OSError, ValueError):
        return False


def _read_file(path: str) -> str:
    """Read a text file; empty when it is missing, binary or too large."""
    try:
        if os.path.getsize(path) > MAX_FILE_BYTES:
            return ""
        return Path(path).read_text(encoding="utf-8-sig")
    except (OSError, ValueError):
        return ""


# ---------------------------------------------------------------------------
# Markdown: comments and imports
# ---------------------------------------------------------------------------

_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
_CODE_SPAN = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)")
# A path ends at the first space that has no backslash before it.
_IMPORT = re.compile(r"(?<!\S)@((?:\\ |\S)+)")
_TRAILING_PUNCTUATION = ".,;:!?)]、。，．；：！？）」』"


def _lines_with_code(text: str) -> Iterable[tuple[str, bool]]:
    """Each line, and whether it belongs to a fenced code block."""
    fence = ""
    for line in text.splitlines(keepends=True):
        match = _FENCE.match(line)
        if fence:
            yield line, True
            if (
                match
                and match[1][0] == fence[0]
                and len(match[1]) >= len(fence)
                and not match[2].strip()
            ):
                fence = ""
        elif match and not (match[1][0] == "`" and "`" in match[2]):
            fence = match[1]
            yield line, True
        else:
            yield line, False


def _strip_comments(text: str) -> str:
    """Drop HTML comments that start a line, except in code blocks.

    A comment that is never closed is kept: dropping it would drop the
    rest of the file.
    """
    if "<!--" not in text:
        return text
    kept: list[str] = []
    held: list[str] = []  # the lines of a comment that is still open
    for line, is_code in _lines_with_code(text):
        if not held:
            if is_code or not re.match(r" {0,3}<!--", line):
                kept.append(line)
                continue
        held.append(line)
        if "-->" in line:
            rest = "".join(held).split("-->", 1)[1]
            if rest.strip():
                kept.append(rest)
            held = []
    return "".join(kept + held)


def _import_targets(text: str) -> list[str]:
    """The paths a text imports with ``@path``, in order."""
    targets: list[str] = []
    for line, is_code in _lines_with_code(text):
        if is_code or "@" not in line:
            continue
        for match in _IMPORT.finditer(_CODE_SPAN.sub(" ` ", line)):
            targets.append(match[1].replace("\\ ", " "))
    return targets


def _locate_import(target: str, base_dir: str) -> str | None:
    """The file an import names, or None."""
    for name in dict.fromkeys((target, target.rstrip(_TRAILING_PUNCTUATION))):
        # Looking up a network path contacts the host it names.
        if not name or name.startswith(("//", "\\\\")):
            continue
        path = os.path.normpath(os.path.join(base_dir, os.path.expanduser(name)))
        if os.path.isfile(path):
            return path
    return None


def _read_with_imports(
    path: str,
    text: str,
    *,
    confine_to: str | None,
    allowed_roots: Iterable[str] | None,
) -> InstructionCandidate:
    """A file's candidate: its text, then every file it imports.

    ``allowed_roots`` are the folders imports may be read from; None
    allows any. With ``confine_to``, nothing outside that folder is read
    or reported.
    """
    candidate = InstructionCandidate(
        path=path, basename=os.path.basename(path), content=""
    )
    blocks: list[str] = []
    seen = {_key(path)}
    roots = None if allowed_roots is None else list(allowed_roots)

    def visit(current: str, raw: str, depth: int) -> None:
        body = _strip_comments(raw)
        if depth:
            blocks.append(f"\nContents of {current} (imported with @):\n\n")
        blocks.append(body if body.endswith("\n") or not body else body + "\n")
        if depth == MAX_IMPORT_DEPTH:
            return
        for target in _import_targets(body):
            found = _locate_import(target, os.path.dirname(current))
            if found is None or _key(found) in seen:
                continue
            if confine_to is not None and not _is_within(found, confine_to):
                continue
            if _is_excluded(found):
                continue
            seen.add(_key(found))
            if roots is not None and not any(_is_within(found, r) for r in roots):
                candidate.blocked_includes.append(found)
                continue
            content = _read_file(found)
            if content.strip():
                candidate.resolved_includes.append(found)
                visit(found, content, depth + 1)

    visit(path, text, 0)
    candidate.content = "".join(blocks)
    return candidate


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------


def split_rule(text: str) -> tuple[list[str], str]:
    """A rule's ``paths`` patterns and its text without the frontmatter.

    Frontmatter that cannot be parsed is dropped, and the rule then
    applies everywhere.
    """
    match = re.match(r"---[ \t]*\r?\n(.*?)^---[ \t]*(?:\r?\n|\Z)", text, re.S | re.M)
    if match is None:
        return [], text
    patterns: list[str] = []
    try:
        import yaml

        data = yaml.safe_load(match[1])
        value = data.get("paths") if isinstance(data, dict) else None
        if isinstance(value, str):
            value = value.split(",")
        if isinstance(value, list):
            patterns = [str(item).strip() for item in value if str(item).strip()]
    except Exception:
        pass
    return patterns, text[match.end() :]


def _rule_files(rules_dir: str) -> list[str]:
    """Every ``.md`` file under a rules folder, links followed once."""
    found: list[str] = []
    seen: set[str] = set()
    for root, dirs, files in os.walk(rules_dir, followlinks=True):
        if _key(root) in seen:
            dirs[:] = []
            continue
        seen.add(_key(root))
        dirs.sort()
        found.extend(
            os.path.join(root, name)
            for name in sorted(files)
            if name.lower().endswith(".md")
        )
    return found


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


def instruction_files_mode() -> str:
    """Which files are read (``UAGENT_INSTRUCTION_FILES``)."""
    value = os.environ.get("UAGENT_INSTRUCTION_FILES", "").strip().lower()
    return value if value in _MODES else AGENTS_OR_CLAUDE


def _is_excluded(path: str) -> bool:
    """Whether ``UAGENT_INSTRUCTION_EXCLUDES`` names this file.

    Patterns are globs over absolute paths, separated like ``PATH``. The
    path is compared as found and with its links resolved.
    """
    patterns = [
        os.path.expanduser(item.strip()).replace("\\", "/")
        for item in os.environ.get("UAGENT_INSTRUCTION_EXCLUDES", "").split(os.pathsep)
        if item.strip()
    ]
    if not patterns:
        return False
    names = {
        os.path.normcase(item).replace("\\", "/")
        for item in (path, os.path.realpath(path))
    }
    return any(
        fnmatch.fnmatchcase(name, os.path.normcase(pattern).replace("\\", "/"))
        for name in names
        for pattern in patterns
    )


def _is_trusted(workdir: str) -> bool:
    try:
        from ..tools.agent_skills_shared import is_project_trusted

        return is_project_trusted(workdir)
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


def _user_dirs() -> tuple[str, str]:
    """The user's own ``.uag`` and ``.claude`` folders."""
    from ..utils.paths import get_state_dir

    return str(get_state_dir()), os.path.join(os.path.expanduser("~"), ".claude")


def _folders(workdir: str, stop_at: str | None) -> list[str]:
    """The working directory and the folders above it, top first.

    The root of the file system is left out unless it is the working
    directory. With ``stop_at`` the walk ends at that folder.
    """
    folders = [os.path.abspath(workdir)]
    last = None if stop_at is None else _key(stop_at)
    while _key(folders[-1]) != last:
        parent = os.path.dirname(folders[-1])
        if parent == folders[-1] or os.path.dirname(parent) == parent:
            break
        folders.append(parent)
    return folders[::-1]


def find_instruction_files(
    workdir: str, *, stop_at: str | None = None, confine_to: str | None = None
) -> list[InstructionCandidate]:
    """The instruction files for a working directory, broadest scope first.

    With ``stop_at``, folders above that one are not searched. With
    ``confine_to``, the user's own files are left out, and files and
    imports are only read when their real path stays inside that folder
    (Sandbox mode: a workspace file must not pull host files into the
    model context).
    """
    mode = instruction_files_mode()
    folders = _folders(workdir, stop_at)
    user_uag, user_claude = _user_dirs()
    trusted = _is_trusted(workdir)
    candidates: list[InstructionCandidate] = []
    seen_paths: set[str] = set()
    # Texts and imports, by the folder and scope they were read for. A file
    # is left out as a repeat only of its neighbours: elsewhere, a file in
    # between may say something else, and the later place has to win.
    seen_near: set[tuple[str | None, str, str]] = set()

    def exists(path: str) -> bool:
        return (
            os.path.isfile(path)
            and (confine_to is None or _is_within(path, confine_to))
            and not _is_excluded(path)
        )

    def add(path: str, *, folder: str | None, is_rule: bool = False) -> bool:
        """Add one file; False when there is none. ``folder`` is the
        project folder it speaks for, None for the user's own."""
        if not exists(path):
            return False
        roots = None if folder is None or trusted else (workdir, folder)
        if folder is None:
            scope = "user"
        elif os.path.basename(path) in (AGENTS_LOCAL, CLAUDE_LOCAL):
            scope = "local"
        else:
            scope = "project"
        if _key(path) in seen_paths or (folder, scope, _key(path)) in seen_near:
            return True
        text = _read_file(path)
        if is_rule:
            patterns, text = split_rule(text)
            if patterns:
                # Applies to certain files only, not to the whole session.
                return True
            if roots is not None and not any(_is_within(path, r) for r in roots):
                # A link that leads out of the project, like an import.
                candidates.append(
                    InstructionCandidate(
                        path, os.path.basename(path), "", blocked_includes=[path]
                    )
                )
                return True
        candidate = _read_with_imports(
            path, text, confine_to=confine_to, allowed_roots=roots
        )
        candidate.scope = scope
        seen_paths.add(_key(path))
        body = candidate.content.strip()
        # A CLAUDE.md that is a copy of the AGENTS.md beside it.
        if (folder, scope, body) in seen_near:
            return True
        if body:
            seen_near.add((folder, scope, body))
        for item in candidate.resolved_includes:
            seen_near.add((folder, scope, _key(item)))
        candidates.append(candidate)
        return True

    def add_rules(rules_dir: str, folder: str | None) -> None:
        for path in _rule_files(rules_dir):
            add(path, folder=folder, is_rule=True)

    if confine_to is None:
        has_own = mode != CLAUDE_ONLY and exists(os.path.join(user_uag, "AGENTS.md"))
        if mode in (AGENTS_AND_CLAUDE, CLAUDE_ONLY) or (
            mode == AGENTS_OR_CLAUDE and not has_own
        ):
            add(os.path.join(user_claude, "CLAUDE.md"), folder=None)
        if has_own:
            add(os.path.join(user_uag, "AGENTS.md"), folder=None)
        add_rules(os.path.join(user_claude, "rules"), None)
        add_rules(os.path.join(user_uag, "rules"), None)

    # ~/.uag and ~/.claude are the user's, also when the walk passes the
    # home folder: they do not make a project have AGENTS.md files.
    own_dirs = {_key(user_uag), _key(user_claude)}

    def project_files(folder: str, names: Iterable[str]) -> list[str]:
        paths = [os.path.join(folder, name) for name in names]
        return [
            path
            for path in paths
            if _key(os.path.dirname(path)) not in own_dirs and exists(path)
        ]

    has_agents = any(
        project_files(folder, (*AGENTS_NAMES, AGENTS_LOCAL)) for folder in folders
    )
    use_agents = mode != CLAUDE_ONLY
    use_claude = mode in (AGENTS_AND_CLAUDE, CLAUDE_ONLY) or (
        mode == AGENTS_OR_CLAUDE and not has_agents
    )
    for folder in folders:
        shared: list[str] = []
        private: list[str] = []
        if use_claude:
            shared += project_files(folder, CLAUDE_NAMES)
            private += project_files(folder, (CLAUDE_LOCAL,))
        if use_agents:
            shared += project_files(folder, AGENTS_NAMES)
            private += project_files(folder, (AGENTS_LOCAL,))
        for path in shared:
            add(path, folder=folder)
        for name in RULE_DIRS:
            rules_dir = os.path.join(folder, name)
            if _key(os.path.dirname(rules_dir)) not in own_dirs:
                add_rules(rules_dir, folder)
        for path in private:
            add(path, folder=folder)

    return candidates
