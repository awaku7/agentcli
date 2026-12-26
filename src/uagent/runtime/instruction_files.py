"""Find the instruction files of a user and a project, and read them.

``AGENTS.md`` files come first: ``CLAUDE.md`` files are read only where the
project has none, unless ``UAGENT_INSTRUCTION_FILES`` says otherwise. Files
are returned from the broadest scope to the most specific, so what is
closest to the working directory is read last by the model:

1. the user's own file and rules (``~/.uag/AGENTS.md``, ``~/.uag/rules``)
2. for every folder from the top down to the working directory, its
   instruction files, its rules, and its ``*.local.md`` file

``find_instructions_for_file`` finds what a file below the working directory
adds to them once it is used.

Loading and asking the user live in ``runtime_instructions``, and adding files
while the agent works in ``nested_instructions``.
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
MAX_RULE_PATTERNS = 1000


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
    applies_to: list[str] = field(default_factory=list)  # a rule's ``paths``
    # Other imports left out, with the reason.
    skipped_includes: list[tuple[str, str]] = field(default_factory=list)


# Why a file that exists is not read; ``SkippedFile.reason``.
SKIPPED_EXCLUDED = "excluded"  # UAGENT_INSTRUCTION_EXCLUDES
SKIPPED_MODE = "mode"  # UAGENT_INSTRUCTION_FILES
SKIPPED_HAS_AGENTS = "has-agents"  # detail: the AGENTS.md read instead
SKIPPED_OUTSIDE = "outside"  # the project is not trusted
SKIPPED_PATHS = "paths"  # detail: the patterns a used file has to match
SKIPPED_UNREADABLE = "unreadable"  # empty, not text, or too large
SKIPPED_REPEAT = "repeat"  # the same text as a file beside it


@dataclass(frozen=True)
class SkippedFile:
    """An instruction file that a search came across and did not read."""

    path: str
    reason: str
    detail: str = ""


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
                candidate.skipped_includes.append((found, SKIPPED_EXCLUDED))
                continue
            seen.add(_key(found))
            if roots is not None and not any(_is_within(found, r) for r in roots):
                candidate.blocked_includes.append(found)
                continue
            content = _read_file(found)
            if content.strip():
                candidate.resolved_includes.append(found)
                visit(found, content, depth + 1)
            else:
                candidate.skipped_includes.append((found, SKIPPED_UNREADABLE))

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
            value = re.split(r",(?![^{}]*\})", value)  # not inside {a,b}
        if isinstance(value, list):
            patterns = [str(item).strip() for item in value if str(item).strip()]
    except Exception:
        pass
    return patterns, text[match.end() :]


def _expand_braces(patterns: list[str]) -> list[str]:
    """``*.{ts,tsx}`` as two patterns. A pattern that would take the list
    over ``MAX_RULE_PATTERNS`` is used as it is."""
    expanded: list[str] = []
    for pattern in patterns:
        parts = [""]
        rest = pattern
        while match := re.search(r"\{([^{}]*,[^{}]*)\}", rest):
            choices = match[1].split(",")
            if len(expanded) + len(parts) * len(choices) > MAX_RULE_PATTERNS:
                parts, rest = [""], pattern
                break
            head = rest[: match.start()]
            parts = [part + head + choice for part in parts for choice in choices]
            rest = rest[match.end() :]
        expanded.extend(part + rest for part in parts)
    return expanded


def _path_pattern(pattern: str) -> re.Pattern[str] | None:
    """A ``paths`` glob as an expression over ``/``-separated paths.

    ``*`` stays inside one folder and ``**`` does not. A pattern without a
    ``/`` matches in every folder; one that starts with ``/`` only from the
    base folder.
    """
    anchored = pattern.startswith("/")
    pattern = pattern.lstrip("/")
    if pattern.endswith("/"):
        pattern += "**"
    if "/" not in pattern and not anchored:
        pattern = "**/" + pattern
    out = ""
    i = 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif pattern[i] == "?":
            out, i = out + "[^/]", i + 1
        elif pattern[i] == "\\" and i + 1 < len(pattern):
            out, i = out + re.escape(pattern[i + 1]), i + 2
        elif pattern[i] == "[" and (end := pattern.find("]", i + 2)) > 0:
            body = pattern[i + 1 : end].replace("\\", "\\\\")
            if body[0] in "!^":
                body = "^/" + body[1:]
            out, i = out + f"[{body}]", end + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    try:
        return re.compile(out, re.IGNORECASE if os.name == "nt" else 0)
    except re.error:
        return None


def matches_paths(path: str, patterns: list[str], base: str) -> bool:
    """Whether a rule's ``paths`` name a file, relative to its base folder."""
    if not path:
        return False
    names = []
    for name, root in ((path, base), (os.path.realpath(path), os.path.realpath(base))):
        try:
            relative = os.path.relpath(name, root)
        except ValueError:  # another Windows drive
            continue
        relative = relative.replace(os.sep, "/")
        if relative != ".." and not relative.startswith("../"):
            names.append(relative)
    compiled = [_path_pattern(item) for item in _expand_braces(patterns)]
    return any(item and item.fullmatch(name) for item in compiled for name in names)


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


class _Finder:
    """Collects candidates for one search."""

    def __init__(self, workdir: str, confine_to: str | None, target: str = "") -> None:
        self.workdir = workdir
        self.confine_to = confine_to
        self.target = target  # the file being used, when there is one
        self.trusted = _is_trusted(workdir)
        self.user_uag, self.user_claude = _user_dirs()
        self.candidates: list[InstructionCandidate] = []
        self.skipped: dict[str, SkippedFile] = {}
        self._seen_paths: set[str] = set()
        # Texts and imports, by the folder and scope they were read for. A
        # file is left out as a repeat only of its neighbours: elsewhere, a
        # file in between may say something else, and the later place has to
        # win.
        self._seen_near: set[tuple[str | None, str, str]] = set()

    def skip(self, path: str, reason: str, detail: str = "") -> None:
        """Remember why a file is not read; the first reason counts."""
        self.skipped.setdefault(_key(path), SkippedFile(path, reason, detail))

    def exists(self, path: str) -> bool:
        if not os.path.isfile(path) or (
            self.confine_to is not None and not _is_within(path, self.confine_to)
        ):
            return False
        if _is_excluded(path):
            self.skip(path, SKIPPED_EXCLUDED)
            return False
        return True

    def add(self, path: str, folder: str | None, *, rules: str = "") -> None:
        """Add one file. ``folder`` is the project folder it speaks for,
        None for the user's own. ``rules`` says which rules are wanted:
        "always" (those without ``paths``), "matching" (those whose
        ``paths`` name the target) or "both"; empty for other files."""
        if not self.exists(path):
            return
        if self.target and _key(path) == _key(self.target):
            return
        roots = None if folder is None or self.trusted else (self.workdir, folder)
        if folder is None:
            scope = "user"
        elif os.path.basename(path) in (AGENTS_LOCAL, CLAUDE_LOCAL):
            scope = "local"
        else:
            scope = "project"
        near = (folder, scope)
        if _key(path) in self._seen_paths or (*near, _key(path)) in self._seen_near:
            return
        text = _read_file(path)
        patterns: list[str] = []
        if rules:
            patterns, text = split_rule(text)
            if patterns:
                if rules == "always" or not matches_paths(
                    self.target, patterns, folder or self.workdir
                ):
                    self.skip(path, SKIPPED_PATHS, ", ".join(patterns))
                    return
            elif rules == "matching":
                return
            if roots is not None and not any(_is_within(path, r) for r in roots):
                # A link that leads out of the project, like an import.
                self.candidates.append(
                    InstructionCandidate(
                        path, os.path.basename(path), "", blocked_includes=[path]
                    )
                )
                return
        candidate = _read_with_imports(
            path, text, confine_to=self.confine_to, allowed_roots=roots
        )
        candidate.scope = scope
        candidate.applies_to = patterns
        self._seen_paths.add(_key(path))
        body = candidate.content.strip()
        # A CLAUDE.md that is a copy of the AGENTS.md beside it.
        if (*near, body) in self._seen_near:
            self.skip(path, SKIPPED_REPEAT)
            return
        if body:
            self._seen_near.add((*near, body))
        else:
            self.skip(path, SKIPPED_UNREADABLE)
        for item in candidate.resolved_includes:
            self._seen_near.add((*near, _key(item)))
        self.candidates.append(candidate)

    def add_rules(self, parent: str, folder: str | None, which: str) -> None:
        """Add the rules under ``parent``'s rule folders."""
        for name in RULE_DIRS:
            rules_dir = os.path.join(parent, name)
            if folder is not None and self._is_users(os.path.dirname(rules_dir)):
                continue
            for path in _rule_files(rules_dir):
                self.add(path, folder, rules=which)

    def add_user_rules(self, which: str) -> None:
        for base in (self.user_claude, self.user_uag):
            for path in _rule_files(os.path.join(base, "rules")):
                self.add(path, None, rules=which)

    def _is_users(self, directory: str) -> bool:
        """~/.uag and ~/.claude are the user's, also when the search passes
        the home folder: they do not make a project have AGENTS.md files."""
        return _key(directory) in (_key(self.user_uag), _key(self.user_claude))

    def project_files(self, folder: str, names: Iterable[str]) -> list[str]:
        paths = [os.path.join(folder, name) for name in names]
        return [
            path
            for path in paths
            if not self._is_users(os.path.dirname(path)) and self.exists(path)
        ]

    def agents_files(self, folder: str) -> list[str]:
        return self.project_files(folder, (*AGENTS_NAMES, AGENTS_LOCAL))

    def add_folder(self, folder: str, *, agents: list[str], rules: str) -> None:
        """Add a project folder's files: shared ones, rules, private ones.

        ``agents`` are the ``AGENTS.md`` files that stand in for its
        ``CLAUDE.md`` files."""
        mode = instruction_files_mode()
        shared: list[str] = []
        private: list[str] = []
        if mode in (AGENTS_AND_CLAUDE, CLAUDE_ONLY) or (
            mode == AGENTS_OR_CLAUDE and not agents
        ):
            shared += self.project_files(folder, CLAUDE_NAMES)
            private += self.project_files(folder, (CLAUDE_LOCAL,))
        else:
            for path in self.project_files(folder, (*CLAUDE_NAMES, CLAUDE_LOCAL)):
                if mode == AGENTS_OR_CLAUDE:
                    self.skip(path, SKIPPED_HAS_AGENTS, agents[0])
                else:
                    self.skip(path, SKIPPED_MODE)
        if mode != CLAUDE_ONLY:
            shared += self.project_files(folder, AGENTS_NAMES)
            private += self.project_files(folder, (AGENTS_LOCAL,))
        else:
            for path in self.agents_files(folder):
                self.skip(path, SKIPPED_MODE)
        for path in shared:
            self.add(path, folder)
        self.add_rules(folder, folder, rules)
        for path in private:
            self.add(path, folder)


def _search(workdir: str, stop_at: str | None, confine_to: str | None) -> _Finder:
    mode = instruction_files_mode()
    finder = _Finder(workdir, confine_to)
    if confine_to is None:
        own = os.path.join(finder.user_uag, "AGENTS.md")
        claude = os.path.join(finder.user_claude, "CLAUDE.md")
        has_own = finder.exists(own)
        if mode in (AGENTS_AND_CLAUDE, CLAUDE_ONLY) or (
            mode == AGENTS_OR_CLAUDE and not has_own
        ):
            finder.add(claude, None)
        elif finder.exists(claude):
            if mode == AGENTS_OR_CLAUDE:
                finder.skip(claude, SKIPPED_HAS_AGENTS, own)
            else:
                finder.skip(claude, SKIPPED_MODE)
        if has_own and mode != CLAUDE_ONLY:
            finder.add(own, None)
        elif has_own:
            finder.skip(own, SKIPPED_MODE)
        finder.add_user_rules("always")

    folders = _folders(workdir, stop_at)
    agents = [path for folder in folders for path in finder.agents_files(folder)]
    for folder in folders:
        finder.add_folder(folder, agents=agents, rules="always")
    return finder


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
    return _search(workdir, stop_at, confine_to).candidates


def find_skipped_files(
    workdir: str, *, stop_at: str | None = None, confine_to: str | None = None
) -> list[SkippedFile]:
    """The files the same search came across and did not read, and why."""
    finder = _search(workdir, stop_at, confine_to)
    for candidate in finder.candidates:
        for path in candidate.blocked_includes:
            finder.skip(path, SKIPPED_OUTSIDE)
        for path, reason in candidate.skipped_includes:
            finder.skip(path, reason)
    read = {
        _key(path)
        for candidate in finder.candidates
        if candidate.content.strip()
        for path in (candidate.path, *candidate.resolved_includes)
    }
    return [item for key, item in finder.skipped.items() if key not in read]


def find_instructions_for_file(
    path: str,
    workdir: str,
    *,
    stop_at: str | None = None,
    confine_to: str | None = None,
) -> list[InstructionCandidate]:
    """What using one file adds to the files for the working directory.

    These are the rules whose ``paths`` name the file, and the instruction
    files and rules of every folder below the working directory on the way
    to it. A folder's ``CLAUDE.md`` files count when that folder has no
    ``AGENTS.md``. Broadest scope first.
    """
    path = os.path.abspath(path)
    if not os.path.isfile(path) or (
        confine_to is not None and not _is_within(path, confine_to)
    ):
        return []
    finder = _Finder(workdir, confine_to, target=path)
    if confine_to is None:
        finder.add_user_rules("matching")
    for folder in _folders(workdir, stop_at):
        finder.add_rules(folder, folder, "matching")

    below: list[str] = []
    if _is_within(path, workdir):
        folder = os.path.dirname(path)
        while _key(folder) != _key(workdir) and folder != os.path.dirname(folder):
            below.append(folder)
            folder = os.path.dirname(folder)
        if _key(folder) != _key(workdir):
            below = []  # reached through a link; its own place is elsewhere
    for folder in reversed(below):
        finder.add_folder(folder, agents=finder.agents_files(folder), rules="both")
    return finder.candidates
