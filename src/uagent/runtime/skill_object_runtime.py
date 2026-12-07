"""SkillObjectRuntime: object-skill instances and persistent state.

PR2 of the object-oriented skills design
(docs/unimplemented/UAG_OBJECT_ORIENTED_SKILLS_DESIGN.md sections 4,
5.3, 5.4, 6, 6.1, 6.2, 10). PR1 (tools/agent_skills_object.py)
validates and resolves a skill definition; this layer creates
instances of a validated definition, pins the definition snapshot
(the transitive reference closure, section 6.1), and persists the
instance state in the Session Store's ``skill_object_instances``
table with optimistic locking.

Scope of PR2: ``create`` / ``get_state`` / ``update_state`` /
``finish`` / ``list_methods`` plus the ``verify_definition``
re-verification primitive. PR3 adds ``call`` for ``prompt``-kind
methods (design sections 5.1, 5.3, 5.4, 7.1, 10): the definition
is re-verified before execution, only the pinned snapshot bytes
are executed or validated against, inputs and outputs are checked
against the method's schemas, declared tools are held through
owner-scoped leases for the call's duration, and a validated
``state_update`` is applied as a shallow patch through the PR2
CAS primitive. The actual prompt execution is delegated to an
injected :data:`PromptExecutor`; this layer grows no LLM client
of its own. Nothing is wired into the legacy ``skills_list`` /
``skills_load`` paths.

PR4 adds composition for ``skill``-kind methods (design 8, 10):
a skill method delegates to another skill's public method by
creating a fresh child instance of the target skill in the same
session, calling it through the normal :meth:`call` path (so all
PR3 validation, logging, leases and cancellation apply
recursively), and finishing the child when the call ends. An
internal execution context threaded through the nested calls
enforces the composition bounds (depth, total child calls, the
active-path cycle check) and the tool ceiling that keeps a
child's permissions from ever exceeding its caller's.

Errors are raised as :class:`SkillObjectError` carrying the
machine-readable ``code`` from design section 5.4 (plus a small
number of stage-specific codes, named where they are defined).
"""

from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import copy
import hashlib
import json
import os
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import unquote, urlparse

from ..lazy_import import lazy_module
from ..tools._tool_load_util import (
    acquire_tool_lease,
    release_tool_lease,
    release_tool_leases_for_instance,
)
from ..tools.agent_skills_object import (
    MAX_CLOSURE_BYTES,
    MAX_CLOSURE_FILES,
    OBJECT_SKILL_SCHEMA_TAG,
    SUPER_MARKER,
    VOID_OBJECT_SCHEMA,
    VOID_OUTPUT_SCHEMA,
    ObjectSpecIssue,
    ResolvedMethod,
    # PR1's document-level state-schema helpers, reused so the
    # pinned-bytes derivation in this module cannot drift from the
    # resolution PR1 itself applies.
    _Resolver,
    _check_state_add_anchor_collisions,
    _check_state_add_defs_ref_bindings,
    _iter_skill_dirs,
    _merge_state_schemas,
    _rewrite_refs_for_validation,
    get_object_spec_ref,
    validate_object_skill,
)
from ..tools.agent_skills_shared import (
    get_default_skill_roots,
    load_skill_frontmatter_only,
    parse_frontmatter_yaml,
    safe_resolve_skill_relative_path,
    split_frontmatter,
)
from .session_store_common import (
    SessionRevisionConflict,
    SessionSkillObjectNotWritable,
    _safe_json_dumps,
    _sanitize_value,
)
from .session_store_skill_objects import (
    SKILL_OBJECT_STATE_MAX_BYTES,
    SKILL_OBJECT_TERMINAL_STATUSES,
)
from .tool_result_persistence import redact_persistent_secrets

jsonschema = lazy_module("jsonschema")

# Error codes (design section 5.4, plus stage-specific additions).
ERROR_OBJECT_SPEC_INVALID = "OBJECT_SPEC_INVALID"
ERROR_OBJECT_SPEC_NOT_DECLARED = "OBJECT_SPEC_NOT_DECLARED"
ERROR_REVISION_CONFLICT = "REVISION_CONFLICT"
ERROR_DEFINITION_CHANGED = "DEFINITION_CHANGED"
ERROR_ACCESS_DENIED = "ACCESS_DENIED"
ERROR_METHOD_NOT_FOUND = "METHOD_NOT_FOUND"
ERROR_METHOD_FAILED = "METHOD_FAILED"
ERROR_CANCELLED = "CANCELLED"
ERROR_DEPENDENCY_UNAVAILABLE = "DEPENDENCY_UNAVAILABLE"
# Stage-specific: the design's section 5.4 list is anticipatory, not
# exhaustive; these name the PR2 failure modes it does not list.
ERROR_INSTANCE_NOT_FOUND = "INSTANCE_NOT_FOUND"
ERROR_INSTANCE_NOT_WRITABLE = "INSTANCE_NOT_WRITABLE"
ERROR_STATE_TOO_LARGE = "STATE_TOO_LARGE"
ERROR_INVALID_STATE = "INVALID_STATE"
# Stage-specific PR3 codes, same reasoning: the section 5.4 list has
# no code for call arguments that fail the method's input schema
# (OBJECT_SPEC_INVALID is for problems in the skill definition
# itself), and none for a method kind this stage does not execute.
ERROR_INVALID_INPUT = "INVALID_INPUT"
ERROR_METHOD_NOT_IMPLEMENTED = "METHOD_NOT_IMPLEMENTED"
# Stage-specific PR4 codes, same reasoning: the section 5.4 list
# has no codes for the composition bounds of design 8, nor for a
# composition cycle that only appears at call time (each instance
# pins its own definition, so a cycle can form across pinned
# snapshots even when every single definition validated cleanly
# against the files of its own moment).
ERROR_COMPOSITION_CYCLE = "COMPOSITION_CYCLE"
ERROR_CALL_DEPTH_EXCEEDED = "CALL_DEPTH_EXCEEDED"
ERROR_CALL_LIMIT_EXCEEDED = "CALL_LIMIT_EXCEEDED"

# Composition bounds (design 8): the top-level call is depth 1,
# and one top-level call may start at most this many child calls
# across the whole composition tree.
MAX_COMPOSITION_DEPTH = 8
MAX_COMPOSITION_CHILD_CALLS = 64

STATUS_CREATED = "created"
STATUS_ACTIVE = "active"
STATUS_FINISHED = "finished"

_SNAPSHOT_FORMAT = 1

_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
# Inline link/image: [text](target), [text](<target>), with an
# optional title after the target.
_MD_LINK_RE = re.compile(
    r"!?\[[^\]\n]*\]\(\s*(?:<([^>\n]+)>|([^\s)]+))(?:\s+[^)\n]*)?\)"
)
# Reference-style link definition: [label]: target
_MD_REF_DEF_RE = re.compile(
    r"^\s{0,3}\[[^\]\n]+\]:\s*(?:<([^>\n]+)>|(\S+))", re.MULTILINE
)
_MD_FENCE_RE = re.compile(r"^\s{0,3}(```+|~~~+)")
_MD_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")


class SkillObjectError(RuntimeError):
    """A structured object-skill failure (design section 5.4)."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        issues: Optional[list[ObjectSpecIssue]] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.issues: list[ObjectSpecIssue] = list(issues or [])


@dataclass
class SkillInstance:
    """The public view of one stored SkillInstance row."""

    instance_id: str
    session_id: str
    skill_name: str
    skill_dir: str
    definition_hash: str
    definition_version: Optional[str]
    status: str
    state_revision: int
    state: dict[str, Any]
    principal_id: Optional[str]
    room_id: Optional[str]
    created_at: str
    updated_at: str
    closed_at: Optional[str]


@dataclass(frozen=True)
class MethodExecutionRequest:
    """One prompt-method execution handed to a :data:`PromptExecutor`.

    Everything in this request comes from the pinned definition
    snapshot: ``body`` is the method's source text as pinned at
    ``create()`` time, with any ``{{super}}`` markers already
    expanded against the pinned ancestor bodies (design 5.6),
    ``inputs`` are the call arguments
    after input-schema validation, and ``state`` is a deep copy of
    the instance state at the revision the call started from (the
    executor may read it freely; it can never write stored state
    directly -- state changes come back as ``state_update`` in the
    returned output and are validated and applied by the runtime).
    ``tools`` are the method's declared tools; the runtime holds
    owner-scoped leases on them for the duration of the call.
    """

    instance_id: str
    session_id: str
    skill_name: str
    method_name: str
    body: str
    inputs: dict[str, Any]
    state: dict[str, Any]
    tools: tuple[str, ...]
    principal_id: Optional[str]
    room_id: Optional[str]


# The prompt-execution seam (design 5, 10 PR3). An executor runs
# one method body as an LLM prompt turn and returns the raw
# structured output: a mapping ``{"result": ..., "state_update":
# ...}`` (``state_update`` optional) or a JSON string of one.
# Implementations MUST route any tool use through the existing
# tool-execution path (the LLM flow's tool-call executor /
# ``uagent.tools.run_tool``), so UnifiedPolicy, Enterprise Policy,
# ``human_ask`` and the Sandbox checks apply unchanged; calling
# tool implementations directly would bypass those checks and is
# not permitted. Raising ``asyncio.CancelledError`` /
# ``concurrent.futures.CancelledError`` signals cancellation.
PromptExecutor = Callable[[MethodExecutionRequest], Any]


@dataclass
class _SharedCallState:
    """Mutable state shared by every nested call of one top-level
    :meth:`SkillObjectRuntime.call`: the child-call budget and the
    cancellation flag. A single object is threaded through the
    whole composition tree, so a budget spent or a cancellation
    observed at any depth is in force at every level."""

    child_calls: int = 0
    cancelled: bool = False


@dataclass(frozen=True)
class _CallContext:
    """The internal execution context of one call (design 8, PR4).

    ``depth`` is this call's composition depth (the top-level call
    is 1). ``chain`` holds the (skill, method) pairs of the calls
    on the active path, this call included, for the runtime cycle
    check. ``tool_ceiling`` caps the tools this call may use:
    ``None`` at the top level (the method's own declared tools);
    below that, the calling method's effective tools, so a child
    never exceeds its caller -- and the ceiling only ever narrows
    as delegation deepens, because each level's effective tools are
    the intersection of its declared tools with its own ceiling.
    """

    depth: int
    chain: tuple[tuple[str, str], ...]
    tool_ceiling: Optional[frozenset]
    shared: _SharedCallState


# ------------------------------
# Definition snapshot (design 6.1)
# ------------------------------


def _file_uri(path: str) -> str:
    """The file:// URI of a local path (mirrors the PR1 validator's
    schema resource URIs, so validation refs resolve identically)."""
    return Path(os.path.realpath(path)).as_uri()


def _owning_skill_dir(abs_path: str) -> Optional[str]:
    """The nearest ancestor directory holding a SKILL.md: the skill
    root that owns ``abs_path`` for snapshot-key purposes."""
    current = os.path.dirname(abs_path)
    while True:
        if os.path.isfile(os.path.join(current, "SKILL.md")):
            return current
        parent = os.path.dirname(current)
        if parent == current:
            return None
        current = parent


def _skill_display_name(skill_dir: str, cache: dict[str, str]) -> str:
    key = os.path.normcase(os.path.realpath(skill_dir))
    if key not in cache:
        name = ""
        try:
            frontmatter = load_skill_frontmatter_only(skill_dir)
            raw = frontmatter.get("name")
            if isinstance(raw, str) and raw.strip():
                name = raw.strip()
        except Exception:
            name = ""
        cache[key] = name or os.path.basename(os.path.normpath(skill_dir))
    return cache[key]


def _snapshot_key(
    abs_path: str, primary_skill_dir: str, name_cache: dict[str, str]
) -> str:
    """The normalized snapshot key for one closure file: the
    skill-relative POSIX path for files of the primary skill, and
    ``<skill-name>:<relative path>`` (the design's own cross-skill
    reference shape, section 5.5) for files of a parent or interface
    host skill."""
    owner = _owning_skill_dir(abs_path)
    if owner is None:
        raise SkillObjectError(
            ERROR_OBJECT_SPEC_INVALID,
            f"definition file is not inside any skill root: {abs_path}",
            issues=[
                ObjectSpecIssue(
                    code="path_outside_skill_root",
                    message=f"definition file is not inside any skill root: {abs_path}",
                )
            ],
        )
    rel = os.path.relpath(abs_path, owner).replace(os.sep, "/")
    if os.path.normcase(os.path.realpath(owner)) == os.path.normcase(
        os.path.realpath(primary_skill_dir)
    ):
        return rel
    return f"{_skill_display_name(owner, name_cache)}:{rel}"


def _strip_markdown_code(text: str) -> str:
    """Remove fenced code blocks and inline code spans, so example
    links inside code are not mistaken for definition references."""
    kept: list[str] = []
    in_fence = False
    fence_marker = ""
    for line in text.splitlines():
        match = _MD_FENCE_RE.match(line)
        if match:
            marker = match.group(1)
            if not in_fence:
                in_fence = True
                fence_marker = marker[:3]
            elif marker[:3] == fence_marker:
                in_fence = False
            continue
        if not in_fence:
            kept.append(line)
    return _MD_INLINE_CODE_RE.sub("", "\n".join(kept))


def _markdown_link_targets(text: str) -> list[str]:
    """Raw targets of inline links/images and reference-style link
    definitions in one Markdown document (code excluded)."""
    cleaned = _strip_markdown_code(text)
    targets: list[str] = []
    for match in _MD_LINK_RE.finditer(cleaned):
        targets.append(match.group(1) or match.group(2) or "")
    for match in _MD_REF_DEF_RE.finditer(cleaned):
        targets.append(match.group(1) or match.group(2) or "")
    return targets


def _local_link_path(raw_target: str) -> Optional[str]:
    """Classify one Markdown link target.

    Returns the decoded local path part for a local relative file
    reference, or None for targets that are not local files
    (external URLs, protocol-relative URLs, fragment-only or empty
    targets). Raises ValueError for absolute paths, which cannot be
    resolved inside a skill root."""
    target = raw_target.strip()
    if not target or target.startswith("#"):
        return None
    if target.startswith("//") or _SCHEME_RE.match(target):
        return None
    path_part = target.split("#", 1)[0].split("?", 1)[0]
    if not path_part:
        return None
    path_part = unquote(path_part)
    if path_part.startswith("/") or path_part.startswith("\\"):
        raise ValueError(f"absolute link target cannot be pinned: {raw_target}")
    return path_part


def _read_closure_file(path: str, *, location: str) -> bytes:
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError as e:
        raise SkillObjectError(
            ERROR_OBJECT_SPEC_INVALID,
            f"definition file unreadable: {path}: {e}",
            issues=[
                ObjectSpecIssue(
                    code="file_unreadable",
                    message=f"definition file unreadable: {path}: {e}",
                    location=location,
                )
            ],
        ) from e


def _snapshot_stored_bytes(data: bytes) -> tuple[bytes, bool]:
    """The bytes to persist for one closure file, and whether they
    were redacted.

    A manifest's ``state.initial`` (or a child's ``state.add.initial``)
    becomes instance state, which design section 6 keeps out of
    durable storage unredacted: ``create()`` already persists only
    the redacted state, so the pinned manifest copy must carry the
    same redacted initial values -- otherwise a credential in
    ``state.initial`` stays recoverable by decoding the snapshot's
    ``uag-object.json`` entry. Only that initial-state subtree is
    rewritten; the entry's ``sha256``/``size`` and the
    ``definition_hash`` keep describing the original on-disk bytes,
    so definition-change detection is unchanged.
    """
    try:
        doc = json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return data, False
    if not isinstance(doc, dict) or doc.get("schema") != OBJECT_SKILL_SCHEMA_TAG:
        return data, False
    state = doc.get("state")
    if not isinstance(state, dict):
        return data, False
    blocks = [state]
    add = state.get("add")
    if isinstance(add, dict):
        blocks.append(add)
    changed = False
    for block in blocks:
        initial = block.get("initial")
        if isinstance(initial, dict) and initial:
            redacted = redact_persistent_secrets(
                _sanitize_value(copy.deepcopy(initial))
            )
            if redacted != initial:
                block["initial"] = redacted
                changed = True
    if not changed:
        return data, False
    return (
        json.dumps(doc, ensure_ascii=False, sort_keys=True).encode("utf-8"),
        True,
    )


def _build_definition_snapshot(definition: Any) -> dict[str, Any]:
    """Pin the full definition closure of a resolved definition.

    Starts from the PR1 validator's closure (SKILL.md, manifest,
    declared method/state/interface files, transitive local schema
    ``$ref`` targets, manifest ``definition_files``, and the parent
    chain's closures) and extends it with local Markdown links
    reachable from the Markdown files in the closure (design 6.1;
    this link closure is the part PR1 deferred to PR2). Every file's
    exact bytes are pinned; the ``definition_hash`` is computed over
    the key-sorted (normalized path, bytes) list. The entry that is
    a skill's resolved SKILL.md is marked as such (``skill_md``,
    with the skill's name and root directory): a SKILL.md symlink
    pins its target path, so the literal name is not a reliable key.
    """
    files: dict[str, bytes] = {}
    total_bytes = 0

    def add_file(path: str, *, location: str) -> bytes:
        nonlocal total_bytes
        data = _read_closure_file(path, location=location)
        files[path] = data
        total_bytes += len(data)
        if len(files) > MAX_CLOSURE_FILES or total_bytes > MAX_CLOSURE_BYTES:
            raise SkillObjectError(
                ERROR_OBJECT_SPEC_INVALID,
                "definition closure exceeds the size bounds",
                issues=[
                    ObjectSpecIssue(
                        code="definition_closure_too_large",
                        message=(
                            f"definition closure exceeds {MAX_CLOSURE_FILES} "
                            f"files or {MAX_CLOSURE_BYTES} bytes"
                        ),
                        location=location,
                    )
                ],
            )
        return data

    for path in definition.definition_files:
        add_file(os.path.abspath(path), location="definition closure")

    # Markdown-link expansion: scan every Markdown file in the
    # closure (including ones the expansion itself adds).
    scanned: set[str] = set()
    worklist = [p for p in files if p.lower().endswith(".md")]
    while worklist:
        md_path = worklist.pop()
        if md_path in scanned:
            continue
        scanned.add(md_path)
        owner = _owning_skill_dir(md_path)
        if owner is None:
            raise SkillObjectError(
                ERROR_OBJECT_SPEC_INVALID,
                f"definition file is not inside any skill root: {md_path}",
                issues=[
                    ObjectSpecIssue(
                        code="path_outside_skill_root",
                        message=(
                            f"definition file is not inside any skill root: {md_path}"
                        ),
                    )
                ],
            )
        root_real = os.path.normcase(os.path.realpath(owner))
        text = files[md_path].decode("utf-8", errors="replace")
        for raw_target in _markdown_link_targets(text):
            try:
                rel = _local_link_path(raw_target)
            except ValueError as e:
                raise SkillObjectError(
                    ERROR_OBJECT_SPEC_INVALID,
                    str(e),
                    issues=[
                        ObjectSpecIssue(
                            code="path_outside_skill_root",
                            message=str(e),
                            location=md_path,
                        )
                    ],
                ) from e
            if rel is None:
                continue
            target = os.path.realpath(os.path.join(os.path.dirname(md_path), rel))
            target_cmp = os.path.normcase(target)
            if target_cmp != root_real and not target_cmp.startswith(
                root_real + os.sep
            ):
                raise SkillObjectError(
                    ERROR_OBJECT_SPEC_INVALID,
                    f"Markdown link escapes the skill root: {raw_target}",
                    issues=[
                        ObjectSpecIssue(
                            code="path_outside_skill_root",
                            message=(
                                f"Markdown link escapes the skill root: {raw_target}"
                            ),
                            location=md_path,
                        )
                    ],
                )
            if not os.path.isfile(target):
                raise SkillObjectError(
                    ERROR_OBJECT_SPEC_INVALID,
                    f"Markdown link target not found: {raw_target}",
                    issues=[
                        ObjectSpecIssue(
                            code="file_not_found",
                            message=(
                                f"Markdown link target not found: {raw_target} "
                                f"(referenced from {md_path})"
                            ),
                            location=md_path,
                        )
                    ],
                )
            if target not in files:
                add_file(target, location="Markdown link")
                if target.lower().endswith(".md"):
                    worklist.append(target)

    # The resolved SKILL.md path of every skill owning a closure
    # file. A SKILL.md may be an in-root symlink, in which case the
    # closure pins the target path, not the literal name; the chain
    # derivation in ``_pinned_state_chain`` must find the parent's
    # main document by this resolved identity, so it is recorded on
    # the entry itself (``skill_md`` / ``skill_name`` / ``skill_dir``).
    skill_md_paths: dict[str, str] = {}
    for path in files:
        owner = _owning_skill_dir(path)
        if owner is None:
            continue
        owner_key = os.path.normcase(os.path.realpath(owner))
        if owner_key in skill_md_paths:
            continue
        try:
            resolved_md = safe_resolve_skill_relative_path(owner, "SKILL.md")
        except ValueError:
            continue
        skill_md_paths[owner_key] = os.path.normcase(os.path.realpath(resolved_md))

    name_cache: dict[str, str] = {}
    entries: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for path, data in files.items():
        key = _snapshot_key(path, definition.skill_dir, name_cache)
        if key in seen_keys:
            raise SkillObjectError(
                ERROR_OBJECT_SPEC_INVALID,
                f"definition closure maps two files to one snapshot path: {key}",
                issues=[
                    ObjectSpecIssue(
                        code="definition_closure_ambiguous",
                        message=(
                            f"definition closure maps two files to one "
                            f"snapshot path: {key}"
                        ),
                    )
                ],
            )
        seen_keys.add(key)
        stored, redacted = _snapshot_stored_bytes(data)
        entry = {
            "key": key,
            "path": path,
            "sha256": hashlib.sha256(data).hexdigest(),
            "size": len(data),
            "content_b64": base64.b64encode(stored).decode("ascii"),
        }
        owner = _owning_skill_dir(path)
        if owner is not None and skill_md_paths.get(
            os.path.normcase(os.path.realpath(owner))
        ) == os.path.normcase(os.path.realpath(path)):
            entry["skill_md"] = True
            entry["skill_name"] = _skill_display_name(owner, name_cache)
            entry["skill_dir"] = owner
        if redacted:
            # sha256/size above describe the original on-disk file
            # (what verify_definition checks); the persisted bytes
            # differ only by the redacted initial state.
            entry["content_redacted"] = True
        entries.append(entry)
    entries.sort(key=lambda e: e["key"])

    digest = hashlib.sha256()
    for entry in entries:
        digest.update(entry["key"].encode("utf-8"))
        digest.update(b"\0")
        digest.update(files[entry["path"]])
        digest.update(b"\0")

    return {
        "format": _SNAPSHOT_FORMAT,
        "definition_hash": digest.hexdigest(),
        "files": entries,
        "methods": [_method_descriptor(m) for m in definition.methods.values()],
        # The resolved state schema, pinned as data: with state.add
        # merges it is a synthesized document that exists in no
        # single file, so PR3's post-update state validation cannot
        # re-derive it from the file bytes alone. Both the as-written
        # document and its validation form (references rewritten to
        # file URIs) are recorded; the referenced documents
        # themselves stay pinned as closure files above. The
        # validation form written here is provisional: create()
        # replaces it with the form derived from the pinned snapshot
        # bytes (see _pinned_state_validation_schema) before the
        # snapshot is persisted, so the recorded form is always the
        # pinned one, never the validation-time read.
        "state": {
            "schema": definition.state_schema,
            "schema_validation": definition.state_schema_validation,
            "schema_path": definition.state_schema_path,
        },
    }


def _method_descriptor(method: ResolvedMethod) -> dict[str, Any]:
    """Serialize one resolved method for the snapshot. Schemas are
    carried by their pinned files; a schema with no backing file is
    a ``void`` schema (design 5.1) and is flagged as such."""
    return {
        "name": method.name,
        "description": method.description,
        "kind": method.kind,
        "visibility": method.visibility,
        "source_path": method.source_path,
        "input_schema_path": method.input_schema_path,
        "input_schema_void": method.input_schema is not None
        and method.input_schema_path is None,
        "output_schema_path": method.output_schema_path,
        "output_schema_void": method.output_schema is not None
        and method.output_schema_path is None,
        "state_update_schema_path": method.state_update_schema_path,
        "state_update_schema_void": method.state_update_schema is not None
        and method.state_update_schema_path is None,
        "tools": list(method.tools),
        "defined_in": method.defined_in,
        "implicit": method.implicit,
        "target_skill": method.target_skill,
        "target_method": method.target_method,
        "super_source_paths": list(method.super_source_paths),
    }


def _snapshot_files_by_path(snapshot: dict[str, Any]) -> dict[str, bytes]:
    """Map normalized absolute path -> pinned bytes for a snapshot."""
    out: dict[str, bytes] = {}
    for entry in snapshot.get("files") or []:
        key = os.path.normcase(os.path.realpath(entry["path"]))
        try:
            out[key] = base64.b64decode(entry["content_b64"])
        except (ValueError, KeyError):
            continue
    return out


def _method_from_descriptor(
    descriptor: dict[str, Any], files_by_path: dict[str, bytes]
) -> ResolvedMethod:
    """Rebuild a ResolvedMethod from its snapshot descriptor, parsing
    schemas out of the pinned file bytes (never re-reading disk)."""

    def schema_for(path: Optional[str], is_void: bool, field_name: str) -> Any:
        if path is not None:
            data = files_by_path.get(os.path.normcase(os.path.realpath(path)))
            if data is None:
                return None
            try:
                return json.loads(data.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return None
        if is_void:
            if field_name == "output_schema":
                return copy.deepcopy(VOID_OUTPUT_SCHEMA)
            return copy.deepcopy(VOID_OBJECT_SCHEMA)
        return None

    return ResolvedMethod(
        name=descriptor["name"],
        description=descriptor.get("description"),
        kind=descriptor["kind"],
        visibility=descriptor["visibility"],
        source_path=descriptor.get("source_path"),
        input_schema=schema_for(
            descriptor.get("input_schema_path"),
            bool(descriptor.get("input_schema_void")),
            "input_schema",
        ),
        input_schema_path=descriptor.get("input_schema_path"),
        output_schema=schema_for(
            descriptor.get("output_schema_path"),
            bool(descriptor.get("output_schema_void")),
            "output_schema",
        ),
        output_schema_path=descriptor.get("output_schema_path"),
        state_update_schema=schema_for(
            descriptor.get("state_update_schema_path"),
            bool(descriptor.get("state_update_schema_void")),
            "state_update_schema",
        ),
        state_update_schema_path=descriptor.get("state_update_schema_path"),
        tools=tuple(descriptor.get("tools") or ()),
        defined_in=descriptor.get("defined_in") or "",
        implicit=bool(descriptor.get("implicit")),
        target_skill=descriptor.get("target_skill"),
        target_method=descriptor.get("target_method"),
        super_source_paths=tuple(descriptor.get("super_source_paths") or ()),
    )


def _schema_ref_strings(node: Any) -> list[str]:
    """Every ``$ref`` / ``$dynamicRef`` string in a schema tree."""
    refs: list[str] = []
    stack = [node]
    while stack:
        current = stack.pop()
        if isinstance(current, dict):
            for key, value in current.items():
                if key in ("$ref", "$dynamicRef") and isinstance(value, str):
                    refs.append(value)
                else:
                    stack.append(value)
        elif isinstance(current, list):
            stack.extend(current)
    return refs


def _file_uri_path(uri: str) -> Optional[str]:
    """The normalized local path of a ``file://`` URI, or None for
    any other reference shape."""
    parsed = urlparse(uri)
    if parsed.scheme != "file":
        return None
    path = unquote(parsed.path)
    if parsed.netloc and parsed.netloc not in ("", "localhost"):
        path = f"//{parsed.netloc}{path}"
    elif re.match(r"^/[A-Za-z]:(?:/|$)", path):
        # A Windows drive path in URI form (``file:///C:/...``)
        # parses to ``/C:/...``: the leading slash is URI syntax,
        # not part of the native path, so keeping it makes
        # realpath() miss the snapshot's key for the same file.
        # Strip it explicitly (as url2pathname does on Windows)
        # rather than depending on the host OS.
        path = path[1:]
    return os.path.normcase(os.path.realpath(path))


def _ref_target_path(ref: str, *, base_path: Optional[str]) -> Optional[str]:
    """The normalized snapshot path a schema reference points at.

    File-URI references (the validation schema's rewritten form)
    resolve directly; relative references resolve against the
    directory of the document that contains them (the raw form a
    pinned schema document is stored in). Fragment-only and
    non-file references have no local target."""
    if ref.startswith("file://"):
        return _file_uri_path(ref)
    if ref.startswith("#") or _SCHEME_RE.match(ref) or base_path is None:
        return None
    path_part = unquote(ref.split("#", 1)[0])
    if not path_part or path_part.startswith(("/", "\\")):
        return None
    target = os.path.join(os.path.dirname(base_path), path_part)
    return os.path.normcase(os.path.realpath(target))


def _snapshot_schema_registry(
    files_by_path: dict[str, bytes],
    validation_schema: Any,
    *,
    base_path: Optional[str],
    seed_paths: tuple[str, ...] = (),
) -> Any:
    """A referencing registry holding the schema documents one
    validation schema actually references, built from the pinned
    snapshot bytes only.

    The resources follow the resolved reference closure -- the
    seed files themselves, the targets of the validation schema's
    rewritten references, and transitively the targets of
    references inside those documents -- rather than a filename
    extension: the PR1 validator accepts a schema file under any
    name (``count.schema``, say), so registration must not filter
    such a target out for lacking a ``.json`` suffix. The registry
    has no remote retrieval, so validation can never fetch a URL."""
    from referencing import Registry, Resource
    from referencing.jsonschema import DRAFT202012

    def parse_pinned(path_key: str) -> Any:
        data = files_by_path.get(path_key)
        if data is None:
            return None
        try:
            doc = json.loads(data.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None
        return doc if isinstance(doc, (dict, bool)) else None

    base_key: Optional[str] = None
    if isinstance(base_path, str) and base_path:
        base_key = os.path.normcase(os.path.realpath(base_path))
    pending: list[str] = []
    for seed in seed_paths:
        pending.append(os.path.normcase(os.path.realpath(seed)))
    if base_key is not None:
        pending.append(base_key)
    for ref in _schema_ref_strings(validation_schema):
        target = _ref_target_path(ref, base_path=base_key)
        if target is not None:
            pending.append(target)

    resources = []
    seen: set[str] = set()
    while pending:
        path_key = pending.pop()
        if path_key in seen:
            continue
        seen.add(path_key)
        doc = parse_pinned(path_key)
        if doc is None:
            continue
        resources.append(
            (
                _file_uri(path_key),
                Resource.from_contents(doc, default_specification=DRAFT202012),
            )
        )
        for ref in _schema_ref_strings(doc):
            target = _ref_target_path(ref, base_path=path_key)
            if target is not None and target not in seen:
                pending.append(target)
    return Registry().with_resources(resources)


def _pinned_schema_doc(files_by_path: dict[str, bytes], path_key: str) -> Any:
    """Parse one pinned schema document (a JSON object or boolean).

    Returns None when the pinned bytes are missing or are not a
    schema document -- the same outcomes PR1's cached schema loader
    reports as unloadable."""
    data = files_by_path.get(path_key)
    if data is None:
        return None
    try:
        doc = json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    return doc if isinstance(doc, (dict, bool)) else None


def _pinned_manifest_doc(
    files_by_path: dict[str, bytes], path: Optional[str]
) -> Optional[dict[str, Any]]:
    """Parse one pinned manifest document, or None when the pinned
    bytes are missing or are not a JSON object."""
    if not path:
        return None
    data = files_by_path.get(os.path.normcase(os.path.realpath(path)))
    if data is None:
        return None
    try:
        doc = json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    return doc if isinstance(doc, dict) else None


def _resolve_state_ref_pinned(
    doc: Any,
    base_path: Optional[str],
    *,
    validation: bool,
    files_by_path: dict[str, bytes],
    location: str = "state.add.schema",
) -> tuple[Any, Optional[str], list[ObjectSpecIssue]]:
    """PR1's whole-document ``$ref`` delegation resolution
    (``_Resolver.resolve_state_schema_ref``), reading every document
    from the pinned snapshot bytes instead of from disk.

    The merge outcomes mirror PR1 exactly (PR1's own helpers do the
    merging and the validation-form rewriting), and PR1's checks on
    this path run against the pinned documents too -- fragment
    delegation, sibling conflicts and anchor collisions -- reported
    through a throwaway resolver used purely as the issue collector,
    so the pinned derivation rejects exactly what a fresh PR1
    validation of the pinned content would reject. That matters
    when a document changed after PR1 validation (the case the
    pinned derivation exists for): the validation-time checks saw
    different bytes. As in PR1, only the as-written pass reports;
    the validation pass would record the same issues twice. A
    pinned document that cannot be loaded leaves the reference
    unresolved, exactly as in PR1, and the registry built from the
    same pinned bytes then decides the validation outcome."""
    collector = _Resolver(roots=[])
    entry_doc, entry_path = doc, base_path
    seen: set[tuple[str, str]] = set()
    while isinstance(doc, dict) and base_path is not None:
        ref = doc.get("$ref")
        if not (isinstance(ref, str) and ref):
            break
        target_path: str
        target_doc: Any
        if ref.startswith("#"):
            target_path = os.path.realpath(base_path)
            fragment_raw = ref[1:]
            target_doc = doc
        elif validation:
            target_key = _ref_target_path(ref, base_path=None)
            if target_key is None:
                break
            fragment_raw = ref.partition("#")[2]
            raw = _pinned_schema_doc(files_by_path, target_key)
            if raw is None:
                break
            target_path = target_key
            target_doc = _rewrite_refs_for_validation(raw, target_key)
        elif _SCHEME_RE.match(ref) or ref.startswith("/") or ref.startswith("\\"):
            break
        else:
            path_part, _, fragment_raw = ref.partition("#")
            if not path_part:
                break
            target_path = os.path.realpath(
                os.path.join(os.path.dirname(base_path), unquote(path_part))
            )
            target_doc = _pinned_schema_doc(
                files_by_path, os.path.normcase(target_path)
            )
            if target_doc is None:
                break
        if fragment_raw:
            # PR1 scope: delegation supports whole-document
            # references only. A fragment (JSON Pointer or named
            # anchor) is an explicit error, never a partial
            # extraction; the document is returned unresolved so
            # the recorded issue decides the outcome. Only the
            # as-written pass reports, mirroring PR1.
            if not validation:
                collector.error(
                    "state_schema_ref_fragment_unsupported",
                    "state schema delegation does not support fragment "
                    "references (JSON Pointer or anchor) in PR1; "
                    f"reference the whole document instead: {ref!r}",
                    location,
                )
            return entry_doc, entry_path, collector.issues
        cycle_key = (os.path.normcase(target_path), fragment_raw)
        if cycle_key in seen:
            break
        seen.add(cycle_key)
        siblings = {k: v for k, v in doc.items() if k != "$ref"}
        if siblings and not validation:
            delegating_dir = os.path.dirname(os.path.realpath(base_path))
            target_dir = os.path.dirname(target_path)
            collector._check_state_ref_siblings(
                target_doc,
                siblings,
                location=location,
                delegating_dir=delegating_dir,
                target_dir=target_dir,
            )
            collector._check_state_ref_anchor_collisions(
                target_doc,
                siblings,
                location=location,
                delegating_dir=delegating_dir,
                target_dir=target_dir,
            )
        doc = _merge_state_schemas(target_doc, siblings) if siblings else target_doc
        base_path = target_path
    return doc, base_path, collector.issues


def _pinned_state_chain(
    definition: Any, snapshot: dict[str, Any], files_by_path: dict[str, bytes]
) -> tuple[list[tuple[Optional[dict[str, Any]], str]], list[ObjectSpecIssue]]:
    """The ``extends`` chain of a resolved definition, child first,
    as (manifest, skill_dir) pairs read from the pinned snapshot.

    The child's manifest is the one PR1 resolved
    (``definition.manifest_path``). Each parent is located through
    the snapshot entry the builder marked as that skill's resolved
    SKILL.md (``skill_md``): a SKILL.md symlink pins its target
    path, so the entry's key is not reliably
    ``<skill-name>:SKILL.md``. The parent's manifest is located
    through the frontmatter marker in the pinned SKILL.md bytes. A
    parent without a marker is a plain skill (the implicit
    definition: no state) and ends the chain. Any link that cannot
    be identified from the pinned bytes is a structured failure:
    deriving the validation schema from anything else would
    reintroduce the validation-time read this derivation replaces.
    """
    issues: list[ObjectSpecIssue] = []

    def fail(message: str) -> None:
        issues.append(
            ObjectSpecIssue(
                code="state_schema_invalid", message=message, location="state"
            )
        )

    key_to_path = {entry["key"]: entry["path"] for entry in snapshot.get("files") or []}
    skill_md_entries = {
        entry["skill_name"]: entry
        for entry in snapshot.get("files") or []
        if entry.get("skill_md") and entry.get("skill_name")
    }
    levels: list[tuple[Optional[dict[str, Any]], str]] = []
    child_manifest = _pinned_manifest_doc(files_by_path, definition.manifest_path)
    if child_manifest is None:
        fail("the pinned object manifest could not be read from the snapshot")
        return levels, issues
    levels.append((child_manifest, definition.skill_dir))
    seen_dirs = {os.path.normcase(os.path.realpath(definition.skill_dir))}
    while True:
        manifest = levels[-1][0]
        if manifest is None:
            break
        extends = manifest.get("extends")
        if not (isinstance(extends, str) and extends):
            break
        md_entry = skill_md_entries.get(extends)
        if md_entry is not None:
            md_path = md_entry["path"]
            # The resolved SKILL.md may live below the skill root
            # (a symlink target), so the root is the recorded one,
            # not the document's directory.
            parent_dir = md_entry.get("skill_dir") or os.path.dirname(md_path)
        else:
            md_path = key_to_path.get(f"{extends}:SKILL.md")
            parent_dir = os.path.dirname(md_path) if md_path is not None else ""
        if md_path is None:
            fail(
                "the pinned snapshot has no SKILL.md for the parent "
                f"skill: {extends}"
            )
            break
        parent_key = os.path.normcase(os.path.realpath(parent_dir))
        if parent_key in seen_dirs:
            fail(f"inheritance cycle in the pinned snapshot at: {extends}")
            break
        seen_dirs.add(parent_key)
        md_bytes = files_by_path.get(os.path.normcase(os.path.realpath(md_path)))
        marker: Optional[str] = None
        if md_bytes is not None:
            try:
                # Decode with the skill loader's replacement policy
                # (_read_text_file): a non-UTF-8 byte anywhere in the
                # Markdown must not make the pinned derivation
                # stricter than the validation that accepted it.
                fm_text, _body = split_frontmatter(
                    md_bytes.decode("utf-8", errors="replace")
                )
                marker = get_object_spec_ref(parse_frontmatter_yaml(fm_text))
            except (ValueError, UnicodeDecodeError):
                fail(
                    "the pinned SKILL.md of the parent skill could not "
                    f"be parsed: {extends}"
                )
                break
        if marker is None:
            # A plain skill: the implicit definition ends the chain.
            levels.append((None, parent_dir))
            break
        try:
            parent_manifest_path = safe_resolve_skill_relative_path(parent_dir, marker)
        except ValueError:
            fail(
                "the pinned object manifest of the parent skill "
                f"escapes its skill root: {extends}"
            )
            break
        parent_manifest = _pinned_manifest_doc(files_by_path, parent_manifest_path)
        if parent_manifest is None:
            fail(
                "the pinned object manifest of the parent skill could "
                f"not be read from the snapshot: {extends}"
            )
            break
        levels.append((parent_manifest, parent_dir))
    return levels, issues


def _pinned_state_level_schema(
    block: dict[str, Any], skill_dir: str, files_by_path: dict[str, bytes]
) -> tuple[Any, Optional[str], list[ObjectSpecIssue]]:
    """One chain level's state schema document and its path, from
    the pinned snapshot bytes (PR1's ``_load_state_schema`` without
    the disk read). A level without a ``schema`` key has no schema;
    anything else that cannot be reproduced from the pinned bytes
    is a structured failure."""
    if "schema" not in block:
        return None, None, []
    schema_ref = block.get("schema")
    if not (isinstance(schema_ref, str) and schema_ref):
        return (
            None,
            None,
            [
                ObjectSpecIssue(
                    code="state_schema_invalid",
                    message=f"state schema must be a nonempty string path: {schema_ref!r}",
                    location="state.schema",
                )
            ],
        )
    try:
        path = safe_resolve_skill_relative_path(skill_dir, schema_ref)
    except ValueError as e:
        return (
            None,
            None,
            [
                ObjectSpecIssue(
                    code="state_schema_invalid",
                    message=f"state schema escapes the skill root: {schema_ref}: {e}",
                    location="state.schema",
                )
            ],
        )
    doc = _pinned_schema_doc(files_by_path, os.path.normcase(os.path.realpath(path)))
    if doc is None:
        return (
            None,
            None,
            [
                ObjectSpecIssue(
                    code="state_schema_invalid",
                    message=(
                        "the pinned state schema could not be read from "
                        f"the snapshot: {schema_ref}"
                    ),
                    location="state.schema",
                )
            ],
        )
    return doc, path, []


def _pinned_state_validation_schema(
    definition: Any, snapshot: dict[str, Any], files_by_path: dict[str, bytes]
) -> tuple[Any, list[ObjectSpecIssue]]:
    """The state validation schema derived entirely from the pinned
    snapshot bytes.

    Mirrors PR1's ``_resolve_state`` level by level over the
    ``extends`` chain: each level's state schema is loaded from the
    pinned bytes and rewritten for validation with PR1's helper;
    a manifest parent's schema is delegation-resolved from the
    pinned bytes before the child's ``state.add`` additions are
    merged over it with PR1's merge. PR1's inheritance-conflict
    checks (redeclared keys, ``$defs`` reference bindings, anchor
    collisions, delegation siblings) are reapplied to the pinned
    documents at both merge sites, and its root-level check (a
    bare ``state.add`` with no parent) at the chain root, so a
    file that changed after PR1 validation is held to the same
    rules as the bytes PR1 saw.
    Returns (validation_schema,
    issues); the schema is None when no level declares a state
    schema. This replaces the validation-time form PR1 computed
    (``definition.state_schema_validation``): if a state schema
    file changed between PR1's read and the snapshot pinning read,
    the pinned bytes govern, as design 6/6.1 require.
    """
    levels, issues = _pinned_state_chain(definition, snapshot, files_by_path)
    if issues:
        return None, issues
    fold: Optional[tuple[Any, Any, Optional[str]]] = None
    parent_kind = "none"
    for manifest, skill_dir in reversed(levels):
        if manifest is None:
            parent_kind = "implicit"
            continue
        block = manifest.get("state")
        if block is not None:
            if not isinstance(block, dict):
                return None, [
                    ObjectSpecIssue(
                        code="state_schema_invalid",
                        message="state must be an object",
                        location="state",
                    )
                ]
            has_add = isinstance(block.get("add"), dict)
            if parent_kind == "none" and has_add:
                # PR1's root-level check (_resolve_state with no
                # parent): a bare state.add has no parent state to
                # add to. Without it the pinned derivation read the
                # block as "no state schema" and creation proceeded,
                # where PR1 rejects the same pinned manifest.
                return None, [
                    ObjectSpecIssue(
                        code="state_add_without_parent",
                        message="state.add requires a parent definition (extends)",
                        location="state.add",
                    )
                ]
            if parent_kind == "manifest":
                add_block = block.get("add")
                if not isinstance(add_block, dict):
                    return None, [
                        ObjectSpecIssue(
                            code="state_schema_invalid",
                            message=(
                                "a child with a manifest parent must "
                                "declare state additions under state.add"
                            ),
                            location="state",
                        )
                    ]
                add_doc, add_path, load_issues = _pinned_state_level_schema(
                    add_block, skill_dir, files_by_path
                )
                if load_issues:
                    return None, load_issues
                base_schema, base_validation, base_path = (
                    fold if fold is not None else (None, None, None)
                )
                parent_schema, parent_path, ref_issues = _resolve_state_ref_pinned(
                    base_schema,
                    base_path,
                    validation=False,
                    files_by_path=files_by_path,
                )
                parent_validation, _resolved_path, ref_val_issues = (
                    _resolve_state_ref_pinned(
                        base_validation,
                        base_path,
                        validation=True,
                        files_by_path=files_by_path,
                    )
                )
                # PR1's inheritance-conflict checks for the
                # additions merge (in _resolve_state) run here too,
                # against the pinned documents: a schema file that
                # changed after PR1 validation was never checked in
                # this form, and the unchecked merge would silently
                # let the additions weaken the parent's contract
                # (a redeclared property overwrites the parent's
                # definition). The checks are PR1's own, reporting
                # through a throwaway resolver used purely as the
                # issue collector.
                check_issues: list[ObjectSpecIssue] = [
                    *ref_issues,
                    *ref_val_issues,
                ]
                collector = _Resolver(roots=[])
                parent_props = (
                    set((parent_schema or {}).get("properties") or {})
                    if isinstance(parent_schema, dict)
                    else set()
                )
                add_props = (
                    set((add_doc or {}).get("properties") or {})
                    if isinstance(add_doc, dict)
                    else set()
                )
                for key in sorted(add_props & parent_props):
                    collector.error(
                        "state_key_redeclared",
                        f"state key '{key}' already exists in the parent "
                        "state schema; children may only add new keys "
                        "(no removal or retype)",
                        "state.add.schema",
                    )
                _check_state_add_defs_ref_bindings(
                    collector,
                    parent_schema,
                    parent_path,
                    add_doc,
                    add_path,
                    location="state.add.schema",
                )
                _check_state_add_anchor_collisions(
                    collector,
                    parent_schema,
                    parent_path,
                    add_doc,
                    add_path,
                    location="state.add.schema",
                )
                merged_schema = _merge_state_schemas(
                    parent_schema,
                    add_doc,
                    resolver=collector,
                    location="state.add.schema",
                )
                add_validation = (
                    _rewrite_refs_for_validation(add_doc, add_path)
                    if add_doc is not None
                    else None
                )
                merged_validation = _merge_state_schemas(
                    parent_validation, add_validation
                )
                check_issues.extend(collector.issues)
                if check_issues:
                    return None, check_issues
                merged_path = (
                    add_path
                    if isinstance(merged_schema, dict) and "$ref" in merged_schema
                    else parent_path
                )
                fold = (merged_schema, merged_validation, merged_path)
            else:
                use_block = (
                    block.get("add")
                    if (parent_kind == "implicit" and has_add)
                    else block
                )
                doc, path, load_issues = _pinned_state_level_schema(
                    use_block, skill_dir, files_by_path
                )
                if load_issues:
                    return None, load_issues
                validation = (
                    _rewrite_refs_for_validation(doc, path) if doc is not None else None
                )
                fold = (doc, validation, path)
        parent_kind = "manifest"
    if fold is None:
        return None, []
    return fold[1], []


def _state_schema_registry(
    definition: Any, validation_schema: Any, files_by_path: dict[str, bytes]
) -> Any:
    """The registry for the state schema: the generic snapshot
    registry seeded with the state schema file itself."""
    state_path = getattr(definition, "state_schema_path", None)
    seeds: tuple[str, ...] = ()
    if isinstance(state_path, str) and state_path:
        seeds = (state_path,)
    return _snapshot_schema_registry(
        files_by_path,
        validation_schema,
        base_path=state_path if isinstance(state_path, str) else None,
        seed_paths=seeds,
    )


def _validate_value_against_schema(
    schema: Any,
    schema_path: Optional[str],
    value: Any,
    files_by_path: dict[str, bytes],
    *,
    validation_schema: Any = None,
) -> list[str]:
    """Validate ``value`` against one schema document taken from
    the pinned snapshot bytes. Returns a list of error messages
    (empty when valid). References are rewritten to file URIs and
    resolved from the snapshot registry, never from disk or the
    network. A ``None`` schema means the definition declares no
    schema for this slot (only possible for the implicit ``run``
    method) and validates nothing."""
    if schema is None:
        return []
    if not isinstance(schema, (dict, bool)):
        return ["schema is not a JSON Schema document"]
    if validation_schema is None:
        if schema_path is not None:
            validation_schema = _rewrite_refs_for_validation(schema, schema_path)
        else:
            validation_schema = schema
    if not isinstance(validation_schema, (dict, bool)):
        validation_schema = schema
    registry = _snapshot_schema_registry(
        files_by_path, validation_schema, base_path=schema_path
    )
    try:
        validator = jsonschema.Draft202012Validator(
            validation_schema, registry=registry
        )
        errors = sorted(validator.iter_errors(value), key=lambda e: list(e.path))
    except Exception as e:
        return [f"schema could not be applied: {e}"]
    return [err.message for err in errors]


def _validate_initial_state(
    definition: Any, snapshot: dict[str, Any], files_by_path: dict[str, bytes]
) -> list[ObjectSpecIssue]:
    """Validate ``state.initial`` against the snapshot-resolved
    ``state.schema`` (design 6), deriving the validation schema and
    resolving schema references from the pinned snapshot bytes
    only."""
    schema = definition.state_schema
    if schema is None:
        return []
    validation_schema, issues = _pinned_state_validation_schema(
        definition, snapshot, files_by_path
    )
    if issues:
        return issues
    if validation_schema is None:
        return []
    if not isinstance(validation_schema, (dict, bool)):
        return []
    registry = _state_schema_registry(definition, validation_schema, files_by_path)
    try:
        validator = jsonschema.Draft202012Validator(
            validation_schema, registry=registry
        )
        errors = sorted(
            validator.iter_errors(definition.state_initial),
            key=lambda e: list(e.path),
        )
    except Exception as e:
        return [
            ObjectSpecIssue(
                code="state_schema_invalid",
                message=f"state schema could not be applied: {e}",
                location="state",
            )
        ]
    return [
        ObjectSpecIssue(
            code="initial_state_invalid",
            message=f"state.initial does not match state.schema: {err.message}",
            location="state.initial",
        )
        for err in errors
    ]


def _prepare_state_for_save(state: Any) -> dict[str, Any]:
    """Sanitize + redact a state value for persistence (design 6:
    JSON-serializable values only, passed through the existing
    redaction before save), enforcing the serialized size cap."""
    if not isinstance(state, dict):
        raise SkillObjectError(
            ERROR_INVALID_STATE, "skill object state must be a JSON object"
        )
    prepared = redact_persistent_secrets(_sanitize_value(copy.deepcopy(state)))
    if not isinstance(prepared, dict):
        raise SkillObjectError(
            ERROR_INVALID_STATE, "skill object state must be a JSON object"
        )
    try:
        serialized = _safe_json_dumps(prepared, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError) as e:
        raise SkillObjectError(
            ERROR_INVALID_STATE, "skill object state is not JSON serializable"
        ) from e
    if len(serialized.encode("utf-8")) > SKILL_OBJECT_STATE_MAX_BYTES:
        raise SkillObjectError(
            ERROR_STATE_TOO_LARGE,
            f"skill object state exceeds {SKILL_OBJECT_STATE_MAX_BYTES} "
            "bytes when serialized",
        )
    return prepared


def _resolve_target_skill_dir(name: str, roots: Optional[list[str]]) -> str:
    """Resolve a composition target skill name to its directory
    through ``roots`` (the roots the calling instance was created
    with, or the default roots), mirroring the validator's name
    matching (the frontmatter ``name`` over the roots, duplicates
    by real path removed).

    Raises ``METHOD_NOT_FOUND`` when the name matches no skill or
    several: validation is the real gate for composition targets
    (design 8); this is the runtime's defense in depth for
    definitions that changed after validation."""
    search_roots = roots if roots is not None else get_default_skill_roots()
    matches: list[str] = []
    seen: set[str] = set()
    for root in search_roots:
        for skill_dir in _iter_skill_dirs(root):
            try:
                frontmatter = load_skill_frontmatter_only(skill_dir)
            except Exception:
                continue
            if frontmatter.get("name") != name:
                continue
            key = os.path.normcase(os.path.realpath(skill_dir))
            if key in seen:
                continue
            seen.add(key)
            matches.append(os.path.abspath(skill_dir))
    if not matches:
        raise SkillObjectError(
            ERROR_METHOD_NOT_FOUND,
            f"composition target skill {name!r} was not found in the " "skill roots",
        )
    if len(matches) > 1:
        raise SkillObjectError(
            ERROR_METHOD_NOT_FOUND,
            f"composition target skill {name!r} is ambiguous in the "
            "skill roots: " + ", ".join(matches),
        )
    return matches[0]


# ------------------------------
# Runtime
# ------------------------------


class SkillObjectRuntime:
    """Creates and manages SkillInstances in a Session Store.

    One runtime wraps one store. All lifecycle policy lives here:
    the store layer only persists rows (see
    session_store_skill_objects.py).

    ``prompt_executor`` is the injected prompt-execution seam used
    by :meth:`call` for ``prompt``-kind methods (see
    :data:`PromptExecutor`). There is deliberately no built-in
    default: the existing full-turn runners (the CLI/Web round
    loop, the A2A ``run_once``) are bound to a process-global
    conversation and cannot be scoped to one method, one instance
    and a structured-output contract without building a parallel
    execution stack, so until a production caller wires a real
    executor, prompt calls fail cleanly with
    ``DEPENDENCY_UNAVAILABLE`` instead of improvising one."""

    def __init__(
        self, store: Any, *, prompt_executor: Optional[PromptExecutor] = None
    ) -> None:
        self._store = store
        self._prompt_executor = prompt_executor
        # The skill roots each live instance was created with, so a
        # delegating call (design 8) resolves its composition
        # target through the same roots. Process-local bookkeeping
        # only: an instance this runtime did not create (for
        # example after a restart) falls back to the default roots.
        self._instance_roots: dict[str, Optional[list[str]]] = {}

    # -- internal helpers --

    def _require_row(self, instance_id: str) -> dict[str, Any]:
        row = self._store.get_skill_object_instance(instance_id)
        if row is None:
            raise SkillObjectError(
                ERROR_INSTANCE_NOT_FOUND,
                f"unknown skill object instance: {instance_id}",
            )
        return row

    @staticmethod
    def _view(row: dict[str, Any]) -> SkillInstance:
        return SkillInstance(
            instance_id=row["instance_id"],
            session_id=row["session_id"],
            skill_name=row["skill_name"],
            skill_dir=row["skill_dir"],
            definition_hash=row["definition_hash"],
            definition_version=row["definition_version"],
            status=row["status"],
            state_revision=row["state_revision"],
            state=row["state"],
            principal_id=row["principal_id"],
            room_id=row["room_id"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            closed_at=row["closed_at"],
        )

    # -- public API (design 10, PR2) --

    def create(
        self,
        skill_dir: str,
        *,
        session_id: str,
        roots: Optional[list[str]] = None,
    ) -> SkillInstance:
        """Create an instance of an object skill in a session.

        Validates the definition (PR1), pins the definition snapshot
        (section 6.1), validates ``state.initial`` against the
        snapshot-resolved ``state.schema`` and only then inserts the
        instance row. Any failure raises :class:`SkillObjectError`
        and creates no record at all.
        """
        # Unknown sessions are the store's own error (SessionStoreError).
        session = self._store.get_session(session_id)
        validation = validate_object_skill(skill_dir, roots=roots)
        if not validation.declared:
            raise SkillObjectError(
                ERROR_OBJECT_SPEC_NOT_DECLARED,
                f"skill does not declare an object definition: {skill_dir}",
                issues=validation.issues,
            )
        if not validation.ok or validation.definition is None:
            raise SkillObjectError(
                ERROR_OBJECT_SPEC_INVALID,
                f"object definition is invalid: {skill_dir}",
                issues=validation.issues,
            )
        definition = validation.definition

        snapshot = _build_definition_snapshot(definition)
        files_by_path = _snapshot_files_by_path(snapshot)
        issues = _validate_initial_state(definition, snapshot, files_by_path)
        if issues:
            raise SkillObjectError(
                ERROR_OBJECT_SPEC_INVALID,
                "state.initial does not match state.schema",
                issues=issues,
            )
        # The snapshot's recorded validation form must be the one
        # derived from the pinned bytes -- the same derivation the
        # initial-state validation above used -- not the form PR1
        # resolved at validation time, so the persisted snapshot
        # cannot describe a different schema than the pinned one.
        # A derivation failure is the initial-validation failure
        # outcome: raise and create no record.
        pinned_validation, derivation_issues = _pinned_state_validation_schema(
            definition, snapshot, files_by_path
        )
        if derivation_issues:
            raise SkillObjectError(
                ERROR_OBJECT_SPEC_INVALID,
                "state.initial does not match state.schema",
                issues=derivation_issues,
            )
        if pinned_validation is not None:
            snapshot["state"]["schema_validation"] = pinned_validation
        state = _prepare_state_for_save(definition.state_initial)

        version = None
        try:
            frontmatter = load_skill_frontmatter_only(definition.skill_dir)
        except Exception:
            frontmatter = {}
        raw_version = frontmatter.get("version")
        if isinstance(raw_version, str) and raw_version.strip():
            version = raw_version.strip()
        if version is None:
            version = OBJECT_SKILL_SCHEMA_TAG

        row = self._store.insert_skill_object_instance(
            instance_id=str(uuid.uuid4()),
            session_id=session_id,
            skill_name=definition.name,
            skill_dir=definition.skill_dir,
            definition_hash=snapshot["definition_hash"],
            definition_version=version,
            snapshot=snapshot,
            state=state,
            principal_id=session.get("principal_id"),
            room_id=session.get("room_id"),
        )
        self._instance_roots[row["instance_id"]] = roots
        return self._view(row)

    def get_state(self, instance_id: str) -> SkillInstance:
        """Return the instance view, including its current state.

        Reads are always allowed, including for finished instances
        (design 6: finished instances stay readable)."""
        return self._view(self._require_row(instance_id))

    def update_state(
        self,
        instance_id: str,
        new_state: dict[str, Any],
        *,
        expected_revision: int,
    ) -> SkillInstance:
        """Replace the instance state under optimistic locking.

        This is the persistence primitive PR3's method calls build
        on: the definition is re-verified before the write (section
        6.1), terminal instances reject writes, and a stale
        ``expected_revision`` fails with ``REVISION_CONFLICT``
        instead of overwriting. Validating the update against the
        method's ``state_update_schema`` is PR3's job, not this
        layer's."""
        row = self._require_row(instance_id)
        if row["status"] in SKILL_OBJECT_TERMINAL_STATUSES:
            raise SkillObjectError(
                ERROR_INSTANCE_NOT_WRITABLE,
                f"skill object instance is {row['status']} and read-only: "
                f"{instance_id}",
            )
        self.verify_definition(instance_id)
        if expected_revision != row["state_revision"]:
            raise SkillObjectError(
                ERROR_REVISION_CONFLICT,
                f"expected state revision {expected_revision}, "
                f"found {row['state_revision']}",
            )
        prepared = _prepare_state_for_save(new_state)
        try:
            self._store.save_skill_object_instance_state(
                instance_id, prepared, expected_revision=expected_revision
            )
        except SessionRevisionConflict as e:
            raise SkillObjectError(ERROR_REVISION_CONFLICT, str(e)) from e
        except SessionSkillObjectNotWritable as e:
            # The instance reached a terminal status after the check
            # above (a concurrent finish()); the store re-checks the
            # status inside its save transaction and rejected the
            # write there.
            raise SkillObjectError(ERROR_INSTANCE_NOT_WRITABLE, str(e)) from e
        return self.get_state(instance_id)

    def finish(self, instance_id: str) -> SkillInstance:
        """Finish an instance (design 6.2).

        Idempotent: finishing an instance that is already in a
        terminal status is a no-op success. Otherwise the definition
        is re-verified before the transition is recorded (section
        6.1: a definition change blocks state finalization).

        Finishing releases this instance's tool leases (design
        7.1) -- only its own; legacy pins and other instances'
        leases are untouched. The release also runs on the
        idempotent path, so a lease somehow left behind by an
        interrupted call is still collected."""
        row = self._require_row(instance_id)
        if row["status"] in SKILL_OBJECT_TERMINAL_STATUSES:
            release_tool_leases_for_instance(instance_id)
            self._instance_roots.pop(instance_id, None)
            return self._view(row)
        self.verify_definition(instance_id)
        row = self._store.set_skill_object_instance_status(instance_id, STATUS_FINISHED)
        release_tool_leases_for_instance(instance_id)
        self._instance_roots.pop(instance_id, None)
        return self._view(row)

    def list_methods(self, instance_id: str) -> list[ResolvedMethod]:
        """Return the resolved method list from the pinned snapshot
        (no execution, no disk access)."""
        row = self._require_row(instance_id)
        snapshot = row["snapshot"]
        files_by_path = _snapshot_files_by_path(snapshot)
        return [
            _method_from_descriptor(descriptor, files_by_path)
            for descriptor in snapshot.get("methods") or []
        ]

    def verify_definition(self, instance_id: str) -> None:
        """Re-read the pinned closure from disk and compare it with
        the snapshot (design 6.1). Raises ``DEFINITION_CHANGED``
        when any closure file is missing or its bytes differ. PR3
        calls this before every method call; PR2 already calls it
        before every state write."""
        row = self._require_row(instance_id)
        snapshot = row["snapshot"]
        digest = hashlib.sha256()
        for entry in snapshot.get("files") or []:
            try:
                with open(entry["path"], "rb") as f:
                    data = f.read()
            except OSError as e:
                raise SkillObjectError(
                    ERROR_DEFINITION_CHANGED,
                    f"definition file is missing or unreadable: {entry['path']}",
                ) from e
            if (
                len(data) != entry["size"]
                or hashlib.sha256(data).hexdigest() != entry["sha256"]
            ):
                raise SkillObjectError(
                    ERROR_DEFINITION_CHANGED,
                    f"definition file changed since instance creation: "
                    f"{entry['key']}",
                )
            digest.update(entry["key"].encode("utf-8"))
            digest.update(b"\0")
            digest.update(data)
            digest.update(b"\0")
        if digest.hexdigest() != row["definition_hash"]:
            raise SkillObjectError(
                ERROR_DEFINITION_CHANGED,
                "definition hash no longer matches the pinned snapshot",
            )

    # -- method execution (design 10, PR3) --

    # Session-log status vocabulary (the store's tool-call log) for
    # each call outcome code; anything unlisted logs as "failed".
    _CALL_LOG_STATUSES = {
        ERROR_ACCESS_DENIED: "denied",
        ERROR_INVALID_INPUT: "invalid_args",
        ERROR_CANCELLED: "cancelled",
    }

    def _record_call(
        self,
        row: dict[str, Any],
        method_name: str,
        inputs: Any,
        *,
        status: str,
        payload: dict[str, Any],
    ) -> None:
        """Record one method call in the session's tool-call log
        (design 10 PR3: session-log integration), through the same
        store mechanism ordinary tool calls use. Logging is
        observational: a logging failure never fails the call."""
        try:
            self._store.record_tool_call(
                row["session_id"],
                tool_name="skill_object.call",
                args={
                    "instance_id": row["instance_id"],
                    "skill": row["skill_name"],
                    "method": method_name,
                    "inputs": inputs if isinstance(inputs, dict) else {},
                },
                result=_safe_json_dumps(payload, ensure_ascii=False, sort_keys=True),
                status=status,
            )
        except Exception:
            pass

    def call(
        self,
        instance_id: str,
        method_name: str,
        inputs: Optional[dict[str, Any]] = None,
        *,
        _context: Optional[_CallContext] = None,
    ) -> dict[str, Any]:
        """Call a method on an instance (design 5.3, 5.4).

        Only ``public`` methods are callable from outside; the
        definition is re-verified before execution and only the
        pinned snapshot bytes are executed or validated against.
        Returns the section 5.4 success shape ``{ok, instance_id,
        method, status, state_revision, result}``; failures raise
        :class:`SkillObjectError` with a structured ``code``.

        ``prompt``-kind methods run through the injected executor
        (PR3). ``skill``-kind methods delegate to another skill's
        public method through a fresh child instance (design 8,
        PR4). ``tool``-kind methods are a later stage; calling one
        raises ``METHOD_NOT_IMPLEMENTED``.

        ``_context`` is the internal composition context: external
        callers omit it (a fresh top-level context is created);
        the delegation path passes the shared context of the
        enclosing call so the design 8 bounds apply across the
        whole composition tree.
        """
        row = self._require_row(instance_id)
        try:
            outcome = self._execute_call(row, method_name, inputs, _context)
        except SkillObjectError as e:
            if e.code == ERROR_CANCELLED and _context is not None:
                # One shared state object serves the whole tree:
                # mark the cancellation so every level of the
                # composition observes the same one (design 8).
                _context.shared.cancelled = True
            self._record_call(
                row,
                method_name,
                inputs,
                status=self._CALL_LOG_STATUSES.get(e.code, "failed"),
                payload={"ok": False, "error_code": e.code},
            )
            raise
        self._record_call(
            row,
            method_name,
            inputs,
            status="success",
            payload={
                "ok": True,
                "method": outcome["method"],
                "state_revision": outcome["state_revision"],
            },
        )
        return outcome

    def _execute_call(
        self,
        row: dict[str, Any],
        method_name: str,
        inputs: Optional[dict[str, Any]],
        context: Optional[_CallContext],
    ) -> dict[str, Any]:
        instance_id = row["instance_id"]
        if row["status"] in SKILL_OBJECT_TERMINAL_STATUSES:
            raise SkillObjectError(
                ERROR_INSTANCE_NOT_WRITABLE,
                f"skill object instance is {row['status']} and read-only: "
                f"{instance_id}",
            )
        snapshot = row["snapshot"]
        files_by_path = _snapshot_files_by_path(snapshot)
        methods = {
            descriptor["name"]: _method_from_descriptor(descriptor, files_by_path)
            for descriptor in snapshot.get("methods") or []
        }
        method = methods.get(method_name)
        if method is None:
            raise SkillObjectError(
                ERROR_METHOD_NOT_FOUND,
                f"unknown method {method_name!r} on skill object instance: "
                f"{instance_id}",
            )
        if method.visibility != "public":
            raise SkillObjectError(
                ERROR_ACCESS_DENIED,
                f"method {method_name!r} is {method.visibility} and cannot "
                "be called externally",
            )
        if method.kind == "tool":
            raise SkillObjectError(
                ERROR_METHOD_NOT_IMPLEMENTED,
                f"method {method_name!r} has kind 'tool'; tool methods "
                "are a later stage",
            )
        if context is None:
            context = _CallContext(
                depth=1,
                chain=((row["skill_name"], method.name),),
                tool_ceiling=None,
                shared=_SharedCallState(),
            )
        # Permission non-escalation (design 8): below the top level
        # a call may use only the tools its caller could use, so
        # the effective tool set is the method's declared tools
        # intersected with the context's ceiling. At the top level
        # there is no ceiling and the declared tools apply as-is.
        effective_tools = tuple(
            tool
            for tool in method.tools
            if context.tool_ceiling is None or tool in context.tool_ceiling
        )
        # Section 6.1: re-read the closure and compare hashes
        # before executing. From here on, only the pinned snapshot
        # bytes are used for the method body and every schema.
        self.verify_definition(instance_id)
        call_inputs = self._validated_inputs(method, inputs, files_by_path)
        start_revision = int(row["state_revision"])
        if method.kind == "skill":
            result = self._execute_skill_call(
                row,
                method,
                call_inputs,
                files_by_path,
                context,
                effective_tools,
            )
            # A delegation never writes the calling instance's
            # state (design 8): the revision stands.
            new_revision = start_revision
        else:
            result, new_revision = self._execute_prompt_call(
                row,
                method,
                call_inputs,
                files_by_path,
                effective_tools,
                start_revision,
            )
        status = row["status"]
        if status == STATUS_CREATED:
            # Section 6.2: the first successful call activates the
            # instance. The transition is conditional on the stored
            # status still being ``created``: a finish() that landed
            # while this call was executing must not be overwritten
            # back to ``active``, so report the status that stands.
            status = self._store.activate_skill_object_instance(instance_id)["status"]
        return {
            "ok": True,
            "instance_id": instance_id,
            "method": method.name,
            "status": status,
            "state_revision": new_revision,
            "result": result,
        }

    def _execute_prompt_call(
        self,
        row: dict[str, Any],
        method: ResolvedMethod,
        call_inputs: dict[str, Any],
        files_by_path: dict[str, bytes],
        effective_tools: tuple[str, ...],
        start_revision: int,
    ) -> tuple[Any, int]:
        """Run one ``prompt``-kind method through the injected
        executor (design 5.1, 10 PR3) and return ``(result, state
        revision after the call)``.

        ``effective_tools`` are the method's declared tools after
        the composition ceiling (design 8): the execution request
        carries exactly them and owner-scoped leases are held on
        exactly them for the call's duration (design 7.1)."""
        instance_id = row["instance_id"]
        if self._prompt_executor is None:
            raise SkillObjectError(
                ERROR_DEPENDENCY_UNAVAILABLE,
                "no prompt executor is configured for skill object method calls",
            )
        body = self._method_body(method, files_by_path)
        current_state = copy.deepcopy(row["state"])
        request = MethodExecutionRequest(
            instance_id=instance_id,
            session_id=row["session_id"],
            skill_name=row["skill_name"],
            method_name=method.name,
            body=body,
            inputs=call_inputs,
            state=copy.deepcopy(current_state),
            tools=effective_tools,
            principal_id=row["principal_id"],
            room_id=row["room_id"],
        )
        acquired: list[str] = []
        try:
            # Design 7.1: hold owner-scoped leases on the method's
            # effective tools for the duration of the call.
            for tool in effective_tools:
                if acquire_tool_lease(tool, instance_id):
                    acquired.append(tool)
            raw_output = self._run_executor(request)
            result, state_update = self._parse_executor_output(raw_output)
            result_errors = _validate_value_against_schema(
                method.output_schema,
                method.output_schema_path,
                result,
                files_by_path,
            )
            if result_errors:
                raise SkillObjectError(
                    ERROR_METHOD_FAILED,
                    f"result of method {method.name!r} does not match its "
                    f"output schema: {'; '.join(result_errors)}",
                )
            new_revision = start_revision
            if state_update is not None:
                new_state = self._apply_state_update(
                    row, method, state_update, current_state, files_by_path
                )
                # PR2's CAS primitive: it re-verifies the definition
                # before the write (section 6.1) and fails with
                # REVISION_CONFLICT when the revision read at call
                # start no longer matches -- no partial write.
                updated = self.update_state(
                    instance_id, new_state, expected_revision=start_revision
                )
                new_revision = updated.state_revision
        finally:
            for tool in acquired:
                release_tool_lease(tool, instance_id)
        return result, new_revision

    def _execute_skill_call(
        self,
        row: dict[str, Any],
        method: ResolvedMethod,
        call_inputs: dict[str, Any],
        files_by_path: dict[str, bytes],
        context: _CallContext,
        effective_tools: tuple[str, ...],
    ) -> Any:
        """Run one ``skill``-kind method by delegation (design 8).

        A fresh child instance of the target skill is created in
        the caller's session -- always fresh, so no other session's
        instance is ever referenced -- the target's public method
        is called on it through the normal :meth:`call` path (all
        PR3 validation, logging, leases and cancellation apply
        recursively), and the child is finished when the call ends,
        whatever the outcome. The child has its own private state;
        the parent never reads or writes it.

        The delegation returns only a result. It produces no
        ``state_update`` for the calling instance, even when the
        method declares a ``state_update_schema``: an omitted
        update means no change (design 5.1).
        """
        instance_id = row["instance_id"]
        if method.target_skill is None or method.target_method is None:
            raise SkillObjectError(
                ERROR_METHOD_NOT_FOUND,
                f"method {method.name!r} declares no composition target",
            )
        target_pair = (method.target_skill, method.target_method)
        # Defense in depth (design 8): validation rejects cycles,
        # but each instance pins its own definition, so a cycle can
        # still form across snapshots taken at different moments.
        # The active (skill, method) chain is the ground truth for
        # the calls actually in flight.
        if target_pair in context.chain:
            chain_text = " -> ".join(
                f"{skill}.{name}" for skill, name in context.chain + (target_pair,)
            )
            raise SkillObjectError(
                ERROR_COMPOSITION_CYCLE,
                f"composition cycle detected at call time: {chain_text}",
            )
        if context.depth >= MAX_COMPOSITION_DEPTH:
            raise SkillObjectError(
                ERROR_CALL_DEPTH_EXCEEDED,
                f"composition depth would exceed {MAX_COMPOSITION_DEPTH} "
                f"at method {method.name!r}",
            )
        shared = context.shared
        if shared.child_calls >= MAX_COMPOSITION_CHILD_CALLS:
            raise SkillObjectError(
                ERROR_CALL_LIMIT_EXCEEDED,
                f"one top-level call may start at most "
                f"{MAX_COMPOSITION_CHILD_CALLS} child calls",
            )
        roots = self._instance_roots.get(instance_id)
        target_dir = _resolve_target_skill_dir(method.target_skill, roots)
        shared.child_calls += 1
        # A target skill that declares no object definition, or
        # whose definition no longer validates, fails here with
        # create()'s own codes (OBJECT_SPEC_NOT_DECLARED /
        # OBJECT_SPEC_INVALID); no instance exists yet, so there
        # is nothing to clean up.
        child = self.create(target_dir, session_id=row["session_id"], roots=roots)
        child_context = _CallContext(
            depth=context.depth + 1,
            chain=context.chain + (target_pair,),
            tool_ceiling=frozenset(effective_tools),
            shared=shared,
        )
        try:
            # A missing target method fails with METHOD_NOT_FOUND
            # and a non-public one with ACCESS_DENIED, from the
            # child call itself. A cancellation observed by the
            # child propagates as CANCELLED through this call.
            outcome = self.call(
                child.instance_id,
                method.target_method,
                call_inputs,
                _context=child_context,
            )
        except BaseException:
            self._finish_child_instance(child.instance_id)
            raise
        self._finish_child_instance(child.instance_id)
        result = outcome["result"]
        # The child call already validated the result against the
        # target method's output schema; the calling method's own
        # output contract must hold as well (design 5.1: a skill
        # method's inputs and outputs are validated on both sides).
        errors = _validate_value_against_schema(
            method.output_schema, method.output_schema_path, result, files_by_path
        )
        if errors:
            raise SkillObjectError(
                ERROR_METHOD_FAILED,
                f"result of delegated method {method.name!r} does not "
                f"match its output schema: {'; '.join(errors)}",
            )
        return result

    def _finish_child_instance(self, instance_id: str) -> None:
        """Finish a delegation child instance (design 8).

        The child exists only for the duration of one delegated
        call, so it is finished on every outcome, and cleanup never
        masks the call's own result or failure. :meth:`finish`
        re-verifies the definition before closing; if the target's
        files changed mid-call it refuses, and the child is then
        closed directly so neither an active instance nor its tool
        leases leak."""
        try:
            self.finish(instance_id)
        except SkillObjectError:
            try:
                self._store.set_skill_object_instance_status(
                    instance_id, STATUS_FINISHED
                )
            except Exception:
                pass
            release_tool_leases_for_instance(instance_id)
            self._instance_roots.pop(instance_id, None)

    @staticmethod
    def _validated_inputs(
        method: ResolvedMethod,
        inputs: Optional[dict[str, Any]],
        files_by_path: dict[str, bytes],
    ) -> dict[str, Any]:
        if inputs is None:
            inputs = {}
        if not isinstance(inputs, dict):
            raise SkillObjectError(
                ERROR_INVALID_INPUT, "method inputs must be a JSON object"
            )
        errors = _validate_value_against_schema(
            method.input_schema, method.input_schema_path, inputs, files_by_path
        )
        if errors:
            raise SkillObjectError(
                ERROR_INVALID_INPUT,
                f"inputs do not match the input schema of method "
                f"{method.name!r}: {'; '.join(errors)}",
                issues=[
                    ObjectSpecIssue(
                        code="method_input_invalid",
                        message=message,
                        location=f"methods.{method.name}.input",
                    )
                    for message in errors
                ],
            )
        return copy.deepcopy(inputs)

    @staticmethod
    def _method_body(method: ResolvedMethod, files_by_path: dict[str, bytes]) -> str:
        if method.source_path is None:
            raise SkillObjectError(
                ERROR_METHOD_FAILED,
                f"prompt method {method.name!r} has no source in the "
                "pinned snapshot",
            )
        data = files_by_path.get(os.path.normcase(os.path.realpath(method.source_path)))
        if data is None:
            raise SkillObjectError(
                ERROR_METHOD_FAILED,
                f"prompt method {method.name!r} source is missing from "
                "the pinned snapshot",
            )
        body = data.decode("utf-8", errors="replace")
        return SkillObjectRuntime._expand_super_markers(method, body, files_by_path)

    @staticmethod
    def _expand_super_markers(
        method: ResolvedMethod, body: str, files_by_path: dict[str, bytes]
    ) -> str:
        """Splice ancestor bodies into ``{{super}}`` marker lines
        (design 5.6), consuming the method's pinned super chain in
        order: each marker line is replaced by the next ancestor
        body, and a marker inside the spliced body is expanded the
        same way until the root implementation is reached. Only
        pinned snapshot bytes are used. Validation guarantees the
        chain satisfies every marker, so a marker the chain cannot
        satisfy means the pinned definition is inconsistent and
        fails closed with ``OBJECT_SPEC_INVALID``."""
        chain = list(method.super_source_paths)
        index = 0
        while True:
            lines = body.split("\n")
            marker_at = next(
                (i for i, line in enumerate(lines) if line.strip() == SUPER_MARKER),
                None,
            )
            if marker_at is None:
                return body
            if index >= len(chain):
                raise SkillObjectError(
                    ERROR_OBJECT_SPEC_INVALID,
                    f"prompt method {method.name!r} body uses "
                    f"{SUPER_MARKER!r} but the pinned definition has "
                    "no further parent implementation to splice in",
                )
            path = chain[index]
            index += 1
            data = files_by_path.get(os.path.normcase(os.path.realpath(path)))
            if data is None:
                raise SkillObjectError(
                    ERROR_OBJECT_SPEC_INVALID,
                    f"parent implementation of prompt method "
                    f"{method.name!r} is missing from the pinned "
                    f"snapshot: {path}",
                )
            parent_body = data.decode("utf-8", errors="replace")
            if parent_body.endswith("\n"):
                parent_body = parent_body[:-1]
            lines[marker_at] = parent_body
            body = "\n".join(lines)

    def _run_executor(self, request: MethodExecutionRequest) -> Any:
        assert self._prompt_executor is not None  # checked by the caller
        try:
            return self._prompt_executor(request)
        except (asyncio.CancelledError, concurrent.futures.CancelledError) as e:
            raise SkillObjectError(
                ERROR_CANCELLED,
                f"method call was cancelled: {request.method_name}",
            ) from e
        except SkillObjectError:
            raise
        except Exception as e:
            raise SkillObjectError(
                ERROR_METHOD_FAILED,
                f"prompt executor failed for method "
                f"{request.method_name!r}: {type(e).__name__}: {e}",
            ) from e

    @staticmethod
    def _parse_executor_output(raw: Any) -> tuple[Any, Optional[dict[str, Any]]]:
        """Split the executor's raw output into (result,
        state_update). Accepts the structured mapping or a JSON
        string of one; anything else, undefined fields, or a
        missing ``result`` is a method failure (design 5.1)."""
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except ValueError as e:
                raise SkillObjectError(
                    ERROR_METHOD_FAILED,
                    "executor output is not parseable JSON",
                ) from e
        if not isinstance(raw, dict):
            raise SkillObjectError(
                ERROR_METHOD_FAILED,
                "executor output is not a structured object",
            )
        unknown = sorted(set(raw) - {"result", "state_update"})
        if unknown:
            raise SkillObjectError(
                ERROR_METHOD_FAILED,
                f"executor output has undefined fields: {', '.join(unknown)}",
            )
        if "result" not in raw:
            raise SkillObjectError(
                ERROR_METHOD_FAILED, "executor output is missing 'result'"
            )
        # An omitted ``state_update`` means "no state change"; an
        # explicitly present one (including ``null``) is a supplied
        # update and must be a JSON object, so it can be validated
        # against the method's state_update_schema (design 5.1).
        if "state_update" not in raw:
            return raw["result"], None
        state_update = raw["state_update"]
        if not isinstance(state_update, dict):
            raise SkillObjectError(
                ERROR_METHOD_FAILED, "'state_update' is not a JSON object"
            )
        return raw["result"], state_update

    def _apply_state_update(
        self,
        row: dict[str, Any],
        method: ResolvedMethod,
        state_update: dict[str, Any],
        current_state: dict[str, Any],
        files_by_path: dict[str, bytes],
    ) -> dict[str, Any]:
        """Validate one ``state_update`` and compute the post-update
        state (design 5.1). The update itself must match the
        method's ``state_update_schema`` (a method that declares
        none may not update state at all), and the merged state
        must match ``state.schema``. The merge is a shallow patch:
        top-level key replacement only, unspecified keys preserved,
        keys never deleted."""
        if method.state_update_schema is None:
            raise SkillObjectError(
                ERROR_METHOD_FAILED,
                f"method {method.name!r} does not declare a "
                "state_update_schema but returned a state_update",
            )
        errors = _validate_value_against_schema(
            method.state_update_schema,
            method.state_update_schema_path,
            state_update,
            files_by_path,
        )
        if errors:
            raise SkillObjectError(
                ERROR_METHOD_FAILED,
                f"state_update of method {method.name!r} does not match "
                f"its state_update_schema: {'; '.join(errors)}",
            )
        new_state = dict(current_state)
        new_state.update(copy.deepcopy(state_update))
        state_schema, state_validation, state_path = self._snapshot_state_schema(row)
        errors = _validate_value_against_schema(
            state_schema,
            state_path,
            new_state,
            files_by_path,
            validation_schema=state_validation,
        )
        if errors:
            raise SkillObjectError(
                ERROR_METHOD_FAILED,
                f"state after method {method.name!r} does not match "
                f"state.schema: {'; '.join(errors)}",
            )
        return new_state

    @staticmethod
    def _snapshot_state_schema(
        row: dict[str, Any],
    ) -> tuple[Any, Any, Optional[str]]:
        """The resolved state schema recorded in the snapshot at
        create() time: (schema, validation form, source path)."""
        section = row["snapshot"].get("state")
        if not isinstance(section, dict):
            raise SkillObjectError(
                ERROR_OBJECT_SPEC_INVALID,
                "instance snapshot does not record the resolved state "
                "schema (it predates method execution support)",
            )
        return (
            section.get("schema"),
            section.get("schema_validation"),
            section.get("schema_path"),
        )
