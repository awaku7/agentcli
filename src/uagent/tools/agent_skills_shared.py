# tools/agent_skills_shared.py
"""Agent Skills shared helpers.

This module provides parsing/validation/utilities for the Agent Skills format
(https://agentskills.io/specification).

Design goals:
- Progressive disclosure:
  - skills_list should read only YAML frontmatter
  - skills_load reads full SKILL.md
  - references/assets are read only on demand via skills_read_file
- Security:
  - prevent directory traversal for skills_read_file
  - optional file size limits to avoid accidental huge loads

The tools implemented on top of this module live in:
- skills_list_tool.py
- skills_load_tool.py
- skills_validate_tool.py
- skills_read_file_tool.py

"""

from __future__ import annotations

import os
from ..env_utils import env_get

from .i18n_helper import make_tool_translator

_ = make_tool_translator(__file__)

import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Iterator, Optional

from ..lazy_import import lazy_module

yaml = lazy_module("pyyaml", "yaml")

# ------------------------------
# Constants
# ------------------------------

SKILL_MD_FILENAME = "SKILL.md"

# For safety: cap how much we read from SKILL.md / referenced files.
# - SKILL.md should be <500 lines recommended by spec, but we cap by bytes.
DEFAULT_MAX_SKILL_MD_BYTES = 2_000_000  # 2MB
DEFAULT_MAX_READ_FILE_BYTES = 5_000_000  # 5MB

# Agent Skills spec constraints
NAME_MAX_LEN = 64
DESCRIPTION_MAX_LEN = 1024
COMPATIBILITY_MAX_LEN = 500

_NAME_RE = re.compile(r"^[a-z0-9-]{1,64}$")


# JSON-safe conversion for YAML values (e.g., datetime.date)
def _sanitize_for_json(val: Any) -> Any:
    """Recursively convert non-JSON-serializable types to strings."""
    if isinstance(val, dict):
        return {k: _sanitize_for_json(v) for k, v in val.items()}
    if isinstance(val, list):
        return [_sanitize_for_json(v) for v in val]
    if isinstance(val, tuple):
        return tuple(_sanitize_for_json(v) for v in val)
    # datetime.date, datetime.datetime, etc.
    if hasattr(val, "isoformat") and callable(val.isoformat):
        return val.isoformat()
    return val


# ------------------------------
# Data structures
# ------------------------------


@dataclass
class SkillDoc:
    """Parsed SKILL.md."""

    path: str
    frontmatter: dict[str, Any]
    body_markdown: str


# ------------------------------
# Skills roots
# ------------------------------

# Root scopes. A skill found under a "project" root comes from the current
# working directory (a repository), so it is gated on the project being
# trusted; "configured" roots (UAGENT_SKILLS_DIRS) and "user" roots are the
# user's own and are always searched.
SCOPE_CONFIGURED = "configured"
SCOPE_PROJECT = "project"
SCOPE_USER = "user"

TRUST_STORE_FILENAME = "trusted_skill_projects.json"


@dataclass(frozen=True)
class SkillRoot:
    """A skill root directory and the scope it was found in."""

    path: str
    scope: str


def _realkey(path: str) -> str:
    return os.path.normcase(os.path.realpath(os.path.normpath(path)))


def _project_root_paths(base: str) -> list[str]:
    """Project-scope roots under ``base``, in precedence order.

    ``.agents/skills`` is the cross-client location from the Agent Skills
    client guide; the others are uag's own and other clients' locations.
    """
    import glob as _glob

    roots = [
        os.path.join(base, ".agents", "skills"),
        os.path.join(base, ".uag", "skills"),
        os.path.join(base, "skills"),
        os.path.join(base, ".claude", "skills"),
        os.path.join(base, ".cursor", "skills"),
        os.path.join(base, ".github", "skills"),
    ]
    for pattern in (
        os.path.join(base, ".uag", "plugins", "*", "skills"),
        os.path.join(base, ".claude", "plugins", "*", "skills"),
    ):
        roots.extend(sorted(_glob.glob(pattern)))
    return roots


def _user_root_paths() -> list[str]:
    """User-scope roots under the home directory, in precedence order."""
    import glob as _glob

    home = os.path.expanduser("~")
    roots = [
        os.path.join(home, ".agents", "skills"),
        os.path.join(home, ".uag", "skills"),
        os.path.join(home, "skills"),
        os.path.join(home, ".claude", "skills"),
    ]
    for pattern in (
        os.path.join(home, ".uag", "plugins", "*", "skills"),
        os.path.join(home, ".claude", "plugins", "*", "skills"),
    ):
        roots.extend(sorted(_glob.glob(pattern)))
    return roots


def get_skill_roots(
    cwd: Optional[str] = None, *, include_untrusted: bool = False
) -> list[SkillRoot]:
    """Return skill roots with their scopes, highest precedence first.

    Order: ``UAGENT_SKILLS_DIRS`` (configured), then project roots under
    ``cwd``, then user roots under the home directory. When two skills share
    a name, the one under the earlier root wins (project overrides user, as
    the Agent Skills client guide asks).

    Project roots are left out unless the project is trusted (see
    :func:`is_project_trusted`) or ``include_untrusted`` is set, so an
    untrusted repository cannot add skills silently. A root that is also a
    user or configured root (for example ``./skills`` when ``cwd`` is the
    home directory) keeps its first, higher-precedence entry.

    The returned paths may not exist; callers may filter.
    """

    env = env_get("UAGENT_SKILLS_DIRS")
    configured: list[str] = []
    if env:
        configured = [p.strip() for p in env.split(os.pathsep) if p.strip()]

    base = cwd or os.getcwd()
    project_allowed = include_untrusted or is_project_trusted(base)

    candidates: list[SkillRoot] = [SkillRoot(p, SCOPE_CONFIGURED) for p in configured]
    if project_allowed:
        candidates += [SkillRoot(p, SCOPE_PROJECT) for p in _project_root_paths(base)]
    candidates += [SkillRoot(p, SCOPE_USER) for p in _user_root_paths()]

    # De-duplicate while preserving order.
    # Normalize by realpath + normcase (Windows-safe).
    seen: set[str] = set()
    out: list[SkillRoot] = []
    for root in candidates:
        key = _realkey(root.path)
        if key in seen:
            continue
        seen.add(key)
        out.append(root)
    return out


def get_default_skill_roots(
    cwd: Optional[str] = None, *, include_untrusted: bool = False
) -> list[str]:
    """Return default skill root directories (paths of :func:`get_skill_roots`)."""
    return [r.path for r in get_skill_roots(cwd, include_untrusted=include_untrusted)]


def untrusted_project_skill_roots(cwd: Optional[str] = None) -> list[str]:
    """Existing project roots hidden because the project is not trusted.

    Empty when the project is trusted. Roots that are also user or
    configured roots are not counted, since they are searched anyway.
    """
    base = cwd or os.getcwd()
    if is_project_trusted(base):
        return []
    searched = {_realkey(p) for p in get_default_skill_roots(base)}
    out: list[str] = []
    for p in _project_root_paths(base):
        if os.path.isdir(p) and _realkey(p) not in searched:
            out.append(p)
    return out


# Scan bounds from the Agent Skills client guide, so a root that points at
# a large tree (a home directory, a monorepo) cannot stall discovery.
SCAN_MAX_DEPTH = 6
SCAN_MAX_DIRS = 2000
_SCAN_SKIP_DIRS = frozenset({".git", "node_modules", "__pycache__", ".venv", "venv"})


def iter_skill_dirs(
    root_dir: str,
    recursive: bool = True,
    *,
    max_depth: int = SCAN_MAX_DEPTH,
    max_dirs: int = SCAN_MAX_DIRS,
) -> list[str]:
    """Directories under ``root_dir`` that contain a file named ``SKILL.md``.

    ``root_dir`` itself counts when it holds a ``SKILL.md``. A recursive
    scan skips VCS, dependency and cache directories, descends at most
    ``max_depth`` levels below ``root_dir`` and visits at most ``max_dirs``
    directories. A non-recursive scan looks at ``root_dir`` and its direct
    children only.
    """
    out: list[str] = []
    root_dir = os.path.abspath(root_dir)
    if not os.path.isdir(root_dir):
        return out

    if os.path.isfile(os.path.join(root_dir, SKILL_MD_FILENAME)):
        out.append(root_dir)
        if not recursive:
            return out

    if not recursive:
        for entry in sorted(os.scandir(root_dir), key=lambda e: e.name):
            if entry.is_dir() and os.path.isfile(
                os.path.join(entry.path, SKILL_MD_FILENAME)
            ):
                out.append(entry.path)
        return out

    root_depth = root_dir.rstrip(os.sep).count(os.sep)
    visited = 0
    for dirpath, dirnames, filenames in os.walk(root_dir):
        visited += 1
        if visited > max_dirs:
            break
        dirnames[:] = sorted(d for d in dirnames if d not in _SCAN_SKIP_DIRS)
        if dirpath.rstrip(os.sep).count(os.sep) - root_depth >= max_depth:
            dirnames[:] = []
        if SKILL_MD_FILENAME in filenames and os.path.abspath(dirpath) != root_dir:
            out.append(dirpath)
    return out


SKILL_RESOURCES_MAX = 200


def list_skill_resources(
    skill_dir: str, limit: int = SKILL_RESOURCES_MAX
) -> tuple[list[str], bool]:
    """Bundled files of a skill, relative to its directory, without reading them.

    Returns (paths, truncated). ``SKILL.md`` itself and VCS/cache
    directories are left out; at most ``limit`` paths are returned and
    ``truncated`` is True when more exist.
    """
    out: list[str] = []
    truncated = False
    base = os.path.abspath(skill_dir)
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if d not in _SCAN_SKIP_DIRS)
        for fn in sorted(filenames):
            rel = os.path.relpath(os.path.join(dirpath, fn), base)
            if rel == SKILL_MD_FILENAME:
                continue
            if len(out) >= limit:
                truncated = True
                return out, truncated
            out.append(rel.replace(os.sep, "/"))
    return out, truncated


# ------------------------------
# Project trust
# ------------------------------


def trust_store_path() -> str:
    """Path of the file listing projects whose skills are trusted.

    ``<state dir>/trusted_skill_projects.json``; the state directory is
    ``~/.uag`` unless ``UAGENT_STATE_DIR`` is set.
    """
    from ..utils.paths import get_state_dir

    return os.path.join(str(get_state_dir()), TRUST_STORE_FILENAME)


def load_trusted_projects() -> list[str]:
    """Trusted project directories (absolute paths), as stored."""
    import json

    try:
        with open(trust_store_path(), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    projects = data.get("projects") if isinstance(data, dict) else None
    if not isinstance(projects, list):
        return []
    return [p for p in projects if isinstance(p, str) and p.strip()]


def _save_trusted_projects(projects: list[str]) -> None:
    import json

    path = trust_store_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"version": 1, "projects": projects}, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def _is_same_or_under(path_key: str, root_key: str) -> bool:
    if path_key == root_key:
        return True
    prefix = root_key if root_key.endswith(os.sep) else root_key + os.sep
    return path_key.startswith(prefix)


def is_project_trusted(project_dir: Optional[str] = None) -> bool:
    """Whether skills under ``project_dir`` may be discovered.

    True in embedded mode (``--embedded`` / ``UAGENT_EMBEDDED=1``), whose
    caller chose the working directory and runs without interactive
    commands; when ``project_dir`` is the home directory (its project roots
    are the user's own directories); or when it is, or is inside, a
    directory recorded with :func:`trust_project`.
    """
    if (env_get("UAGENT_EMBEDDED") or "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    ):
        return True
    key = _realkey(project_dir or os.getcwd())
    if key == _realkey(os.path.expanduser("~")):
        return True
    return any(_is_same_or_under(key, _realkey(p)) for p in load_trusted_projects())


def trust_project(project_dir: Optional[str] = None) -> tuple[str, bool]:
    """Record ``project_dir`` as trusted. Returns (path, newly_added)."""
    path = os.path.realpath(project_dir or os.getcwd())
    projects = load_trusted_projects()
    key = _realkey(path)
    if any(_realkey(p) == key for p in projects):
        return path, False
    projects.append(path)
    _save_trusted_projects(projects)
    return path, True


def untrust_project(project_dir: Optional[str] = None) -> tuple[str, bool]:
    """Remove ``project_dir`` from the trusted list. Returns (path, removed)."""
    path = os.path.realpath(project_dir or os.getcwd())
    key = _realkey(path)
    projects = load_trusted_projects()
    kept = [p for p in projects if _realkey(p) != key]
    if len(kept) == len(projects):
        return path, False
    _save_trusted_projects(kept)
    return path, True


# ------------------------------
# File IO
# ------------------------------


def _read_text_file(path: str, max_bytes: int) -> str:
    with open(path, "rb") as f:
        data = f.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(
            _(
                "err.file_too_large",
                default="File too large to read safely: {path} (>{max_bytes} bytes)",
            ).format(path=path, max_bytes=max_bytes)
        )

    # Try utf-8 first; if it fails, fallback to 'utf-8' with replacement.
    try:
        return _sanitize_for_json(data).decode("utf-8")
    except UnicodeDecodeError:
        return _sanitize_for_json(data).decode("utf-8", errors="replace")


def skill_md_path(skill_dir: str) -> str:
    return os.path.join(skill_dir, SKILL_MD_FILENAME)


def read_skill_md(skill_dir: str, max_bytes: int = DEFAULT_MAX_SKILL_MD_BYTES) -> str:
    path = skill_md_path(skill_dir)
    if not os.path.isfile(path):
        raise FileNotFoundError(
            _("err.skill_md_not_found", default="{filename} not found: {path}").format(
                filename=SKILL_MD_FILENAME, path=path
            )
        )
    return _read_text_file(path, max_bytes=max_bytes)


# ------------------------------
# Frontmatter parsing
# ------------------------------


_FRONTMATTER_DELIM = "---"


def split_frontmatter(text: str) -> tuple[str, str]:
    """Split YAML frontmatter and body.

    Returns:
        (frontmatter_yaml, body_markdown)

    Raises:
        ValueError if frontmatter is missing or malformed.
    """

    # Must start with '---' on first non-empty line.
    lines = text.splitlines()
    i = 0
    while i < len(lines) and lines[i].strip() == "":
        i += 1

    if i >= len(lines) or lines[i].strip() != _FRONTMATTER_DELIM:
        raise ValueError(
            _(
                "err.frontmatter_missing_start",
                default="Missing YAML frontmatter delimiter '---' at start",
            )
        )

    # Find closing delimiter
    start = i + 1
    end = None
    for j in range(start, len(lines)):
        if lines[j].strip() == _FRONTMATTER_DELIM:
            end = j
            break

    if end is None:
        raise ValueError(
            _(
                "err.frontmatter_missing_end",
                default="Missing YAML frontmatter closing delimiter '---'",
            )
        )

    fm = "\n".join(lines[start:end]) + "\n"
    body = "\n".join(lines[end + 1 :])
    # Preserve trailing newline preference minimally
    if body and not body.endswith("\n"):
        body += "\n"
    return fm, body


_PLAIN_SCALAR_LINE = re.compile(r"^([A-Za-z0-9_-]+):[ \t]+(\S.*?)[ \t]*$")


def _quote_colon_scalars(frontmatter_yaml: str) -> str:
    """Quote top-level plain values that contain a colon.

    Skills written for other clients often have frontmatter such as
    ``description: Use when: the user asks`` that is not valid YAML. The
    Agent Skills client guide suggests quoting such values and retrying.
    """
    out: list[str] = []
    for line in frontmatter_yaml.splitlines():
        m = _PLAIN_SCALAR_LINE.match(line)
        if m and ":" in m.group(2) and m.group(2)[0] not in "\"'|>[{&*!#":
            value = m.group(2).replace("\\", "\\\\").replace('"', '\\"')
            line = f'{m.group(1)}: "{value}"'
        out.append(line)
    return "\n".join(out) + "\n"


def parse_frontmatter_yaml(
    frontmatter_yaml: str, *, lenient: bool = False
) -> dict[str, Any]:
    """Parse frontmatter YAML into a mapping.

    With ``lenient`` (used when loading, never when validating), a document
    that fails to parse is retried once with colon-containing plain values
    quoted; the original error is raised if the retry fails too.
    """
    try:
        data = yaml.safe_load(frontmatter_yaml) or {}
    except Exception as e:
        if lenient:
            repaired = _quote_colon_scalars(frontmatter_yaml)
            if repaired != frontmatter_yaml:
                try:
                    return parse_frontmatter_yaml(repaired)
                except ValueError:
                    pass
        raise ValueError(
            _(
                "err.frontmatter_parse_failed",
                default="Failed to parse YAML frontmatter: {err}",
            ).format(err=repr(e))
        ) from e

    if not isinstance(data, dict):
        raise ValueError(
            _(
                "err.frontmatter_not_mapping",
                default="Frontmatter must be a YAML mapping (object)",
            )
        )

    return _sanitize_for_json(data)


def load_skill_doc(skill_dir: str, *, lenient: bool = False) -> SkillDoc:
    text = read_skill_md(skill_dir)
    fm_text, body = split_frontmatter(text)
    fm = parse_frontmatter_yaml(fm_text, lenient=lenient)
    return SkillDoc(path=skill_dir, frontmatter=fm, body_markdown=body)


def _read_frontmatter_text(path: str, max_bytes: int) -> str:
    """SKILL.md up to its closing frontmatter delimiter (not the body).

    Keeps ``_read_text_file``'s size limit (checked on the file size) and
    decoding, but stops reading at the closing ``---``; when the file does
    not start with a delimiter it stops at the first non-empty line, and
    ``split_frontmatter`` then reports the missing frontmatter as before.
    """
    if os.path.getsize(path) > max_bytes:
        raise ValueError(
            _(
                "err.file_too_large",
                default="File too large to read safely: {path} (>{max_bytes} bytes)",
            ).format(path=path, max_bytes=max_bytes)
        )
    chunks: list[bytes] = []
    opened = False
    read = 0
    with open(path, "rb") as f:
        for raw in f:
            read += len(raw)
            if read > max_bytes:
                break
            chunks.append(raw)
            stripped = raw.decode("utf-8", errors="replace").strip()
            if not opened:
                if not stripped:
                    continue
                if stripped != _FRONTMATTER_DELIM:
                    break
                opened = True
            elif stripped == _FRONTMATTER_DELIM:
                break
    data = b"".join(chunks)
    try:
        return _sanitize_for_json(data).decode("utf-8")
    except UnicodeDecodeError:
        return _sanitize_for_json(data).decode("utf-8", errors="replace")


def load_skill_frontmatter_only(
    skill_dir: str, *, lenient: bool = False
) -> dict[str, Any]:
    """Load only YAML frontmatter from SKILL.md (progressive disclosure).

    Reads up to the closing ``---`` only, so listing many skills does not
    read their bodies. ``lenient`` is passed to :func:`parse_frontmatter_yaml`.
    """

    path = skill_md_path(skill_dir)
    if not os.path.isfile(path):
        raise FileNotFoundError(
            _("err.skill_md_not_found", default="{filename} not found: {path}").format(
                filename=SKILL_MD_FILENAME, path=path
            )
        )
    text = _read_frontmatter_text(path, DEFAULT_MAX_SKILL_MD_BYTES)
    fm_text, _body = split_frontmatter(text)
    return parse_frontmatter_yaml(fm_text, lenient=lenient)


# ------------------------------
# Validation
# ------------------------------


def _skill_dir_basename(skill_dir: str) -> str:
    p = os.path.normpath(skill_dir)
    return os.path.basename(p)


# ``allowed-tools`` lists tools the skill wants loaded and pinned while
# it is active (uag does not use it to restrict tool use). Skills written
# for Claude Code name Claude Code's tools; map those to uag tools. A
# pattern such as ``Bash(git log:*)`` restricts arguments in Claude Code;
# uag pins the whole tool, so the pattern is dropped. Claude Code tools
# with no uag counterpart are reported (validation warning) and ignored.
CLAUDE_CODE_TOOL_ALIASES: dict[str, str] = {
    "Read": "read_file",
    "Write": "create_file",
    "Edit": "replace_in_file",
    "MultiEdit": "replace_in_file",
    "Bash": "bash_exec",
    "Grep": "file_grep",
    "Glob": "search_files",
    "LS": "list_dir",
    "WebFetch": "fetch_url",
    "WebSearch": "search_web",
}
CLAUDE_CODE_TOOLS_WITHOUT_EQUIVALENT = frozenset(
    {
        "Agent",
        "BashOutput",
        "ExitPlanMode",
        "KillBash",
        "KillShell",
        "NotebookEdit",
        "NotebookRead",
        "SlashCommand",
        "Skill",
        "Task",
        "TodoRead",
        "TodoWrite",
    }
)
_ALLOWED_TOOL_TOKEN = re.compile(r"[^\s,()]+(?:\([^)]*\))?")


@dataclass(frozen=True)
class AllowedTools:
    """Normalized ``allowed-tools``: uag tool names, ignored names, validity."""

    names: tuple[str, ...] = ()
    unmapped: tuple[str, ...] = ()
    valid: bool = True


def parse_allowed_tools(value: object) -> AllowedTools:
    """Normalize a frontmatter ``allowed-tools`` value.

    Accepts a string (names separated by commas and/or whitespace) or a
    list of strings. Each entry may carry a Claude Code argument pattern
    (``Bash(git log:*)``), which is dropped; Claude Code tool names map
    to uag tools (``CLAUDE_CODE_TOOL_ALIASES``); other names are kept as
    uag tool names. Order is kept and duplicates removed. Anything else
    (a number, a mapping, a list with non-strings) is ``valid=False``.
    """
    if value is None:
        return AllowedTools()
    if isinstance(value, str):
        items = [value]
    elif isinstance(value, (list, tuple)) and all(isinstance(v, str) for v in value):
        items = list(value)
    else:
        return AllowedTools(valid=False)
    names: list[str] = []
    unmapped: list[str] = []
    for item in items:
        for token in _ALLOWED_TOOL_TOKEN.findall(item):
            base = token.split("(", 1)[0].strip()
            if not base:
                continue
            if base in CLAUDE_CODE_TOOLS_WITHOUT_EQUIVALENT:
                if base not in unmapped:
                    unmapped.append(base)
                continue
            name = CLAUDE_CODE_TOOL_ALIASES.get(base, base)
            if name not in names:
                names.append(name)
    return AllowedTools(tuple(names), tuple(unmapped), True)


def format_allowed_tools(value: object) -> str:
    """``allowed-tools`` as written in a ``[SKILL]`` header (declared form).

    A list is joined with ", " so the header never carries a Python
    list repr; :func:`parse_allowed_tools` reads it back the same way.
    """
    if isinstance(value, (list, tuple)):
        return ", ".join(str(v) for v in value)
    return str(value)


def validate_skill_frontmatter(
    skill_dir: str, frontmatter: dict[str, Any], strict: bool = False
) -> tuple[bool, list[str], list[str]]:
    """Validate a skill based on the Agent Skills spec.

    Returns: (ok, errors, warnings)
    """

    errors: list[str] = []
    warnings: list[str] = []

    # name
    name = frontmatter.get("name")
    if not isinstance(name, str) or not name.strip():
        errors.append(
            _(
                "err.fm_name_required",
                default="frontmatter.name is required and must be a non-empty string",
            )
        )
    else:
        name = name.strip()
        if len(name) > NAME_MAX_LEN:
            errors.append(
                _(
                    "err.fm_name_too_long",
                    default="frontmatter.name must be <= {max_len} characters",
                ).format(max_len=NAME_MAX_LEN)
            )
        if not _NAME_RE.match(name):
            errors.append(
                _(
                    "err.fm_name_re",
                    default="frontmatter.name must match ^[a-z0-9-]{1,64}$ (lowercase letters, digits, hyphen)",
                )
            )
        if name.startswith("-") or name.endswith("-"):
            errors.append(
                _(
                    "err.fm_name_edge_hyphen",
                    default="frontmatter.name must not start or end with '-'",
                )
            )
        if "--" in name:
            errors.append(
                _(
                    "err.fm_name_double_hyphen",
                    default="frontmatter.name must not contain consecutive hyphens '--'",
                )
            )

        # directory name match
        base = _skill_dir_basename(skill_dir)
        if base != name:
            errors.append(
                _(
                    "err.fm_name_dir_mismatch",
                    default="frontmatter.name must match parent directory name: dir='{dir}', name='{name}'",
                ).format(dir=base, name=name)
            )

    # description
    desc = frontmatter.get("description")
    if not isinstance(desc, str) or not desc.strip():
        errors.append(
            _(
                "err.fm_desc_required",
                default="frontmatter.description is required and must be a non-empty string",
            )
        )
    else:
        desc = desc.strip()
        if len(desc) > DESCRIPTION_MAX_LEN:
            errors.append(
                _(
                    "err.fm_desc_too_long",
                    default="frontmatter.description must be <= {max_len} characters",
                ).format(max_len=DESCRIPTION_MAX_LEN)
            )

    # license (optional)
    lic = frontmatter.get("license")
    if lic is not None and not isinstance(lic, str):
        errors.append(
            _(
                "err.fm_license_type",
                default="frontmatter.license must be a string if provided",
            )
        )

    # compatibility (optional)
    comp = frontmatter.get("compatibility")
    if comp is not None:
        if not isinstance(comp, str):
            errors.append(
                _(
                    "err.fm_compat_type",
                    default="frontmatter.compatibility must be a string if provided",
                )
            )
        else:
            comp_s = comp.strip()
            if not comp_s:
                errors.append(
                    _(
                        "err.fm_compat_empty",
                        default="frontmatter.compatibility must be non-empty if provided",
                    )
                )
            if len(comp_s) > COMPATIBILITY_MAX_LEN:
                errors.append(
                    _(
                        "err.fm_compat_too_long",
                        default="frontmatter.compatibility must be <= {max_len} characters",
                    ).format(max_len=COMPATIBILITY_MAX_LEN)
                )

    # metadata (optional)
    meta = frontmatter.get("metadata")
    if meta is not None:
        if not isinstance(meta, dict):
            errors.append(
                _(
                    "err.fm_meta_type",
                    default="frontmatter.metadata must be a mapping (object) if provided",
                )
            )
        else:
            for k, v in meta.items():
                if not isinstance(k, str):
                    errors.append(
                        _(
                            "err.fm_meta_key_type",
                            default="frontmatter.metadata keys must be strings",
                        )
                    )
                    break
                if not isinstance(v, str):
                    errors.append(
                        _(
                            "err.fm_meta_val_type",
                            default="frontmatter.metadata values must be strings",
                        )
                    )
                    break

    # allowed-tools (optional): a string or a list of strings.
    allowed = parse_allowed_tools(frontmatter.get("allowed-tools"))
    if not allowed.valid:
        errors.append(
            _(
                "err.fm_allowed_tools_type",
                default="frontmatter.allowed-tools must be a string or a list of strings if provided",
            )
        )
    elif allowed.unmapped:
        warnings.append(
            _(
                "warn.fm_allowed_tools_unmapped",
                default="frontmatter.allowed-tools: {names} have no uag equivalent and are ignored",
            ).format(names=", ".join(allowed.unmapped))
        )

    ok = len(errors) == 0 and (not strict or len(warnings) == 0)
    return ok, errors, warnings


# ------------------------------
# Invocation control (Claude Code extensions)
# ------------------------------


def _frontmatter_flag(frontmatter: dict[str, Any], key: str, default: bool) -> bool:
    value = (frontmatter or {}).get(key)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("true", "yes", "on", "1"):
            return True
        if text in ("false", "no", "off", "0"):
            return False
    return default


def skill_model_invocable(frontmatter: dict[str, Any]) -> bool:
    """False when ``disable-model-invocation: true``.

    Such a skill is left out of the skill list sent to the model and the
    model cannot load it; the user runs it with ``:skills`` (Claude Code
    frontmatter extension).
    """
    return not _frontmatter_flag(frontmatter, "disable-model-invocation", False)


_USER_INVOCATION: "ContextVar[bool]" = ContextVar(
    "uagent_skill_user_invocation", default=False
)


@contextmanager
def user_skill_invocation() -> Iterator[None]:
    """Mark ``skills_load`` calls in this context as the user's (``:skills``).

    Outside it, a load comes from the model (a tool call), which may not
    load a skill with ``disable-model-invocation: true``. A context
    variable, so a tool argument cannot claim to be the user.
    """
    token = _USER_INVOCATION.set(True)
    try:
        yield
    finally:
        _USER_INVOCATION.reset(token)


def is_user_skill_invocation() -> bool:
    return _USER_INVOCATION.get()


def skill_user_invocable(frontmatter: dict[str, Any]) -> bool:
    """False when ``user-invocable: false``.

    Such a skill is hidden from ``:skills`` and its name shortcut; the model
    can still load it (Claude Code frontmatter extension).
    """
    return _frontmatter_flag(frontmatter, "user-invocable", True)


# ------------------------------
# Safe path resolution for skill files
# ------------------------------


def safe_resolve_skill_relative_path(skill_dir: str, relative_path: str) -> str:
    """Resolve a file path under skill_dir securely.

    - Reject absolute paths
    - Reject paths containing '..'
    - Ensure resolved path stays under skill_dir (realpath check)

    Returns resolved absolute path.
    """

    if not isinstance(relative_path, str) or not relative_path:
        raise ValueError(
            _(
                "err.relpath_required",
                default="relative_path must be a non-empty string",
            )
        )

    # Normalize separators, but keep relative semantics
    rp = relative_path.replace("\\", "/")

    if os.path.isabs(rp):
        raise ValueError(
            _("err.abs_path_not_allowed", default="absolute paths are not allowed")
        )

    parts = [p for p in rp.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise ValueError(
            _("err.dotdot_not_allowed", default="'..' is not allowed in relative_path")
        )

    # Join and realpath
    skill_real = os.path.realpath(skill_dir)
    target = os.path.realpath(os.path.join(skill_real, *parts))

    # Ensure containment (case-insensitive on Windows by normcase)
    skill_cmp = os.path.normcase(skill_real)
    target_cmp = os.path.normcase(target)
    if target_cmp == skill_cmp:
        # points to dir itself
        raise ValueError(
            _(
                "err.relpath_points_to_root",
                default="relative_path must point to a file, not the skill root",
            )
        )

    if not target_cmp.startswith(skill_cmp + os.sep):
        raise ValueError(
            _(
                "err.path_traversal",
                default="path traversal detected: resolved path escapes skill_dir",
            )
        )

    return target
