# tools/agent_skills_object.py
"""Object-oriented Agent Skills: manifest loading and validation.

This is PR1 of the object-oriented skills design
(docs/unimplemented/UAG_OBJECT_ORIENTED_SKILLS_DESIGN.md): load and
validate only. No instances are created and nothing is executed.

Entry point: :func:`validate_object_skill`.

Design rules implemented here (design sections 3.1, 5, 5.1, 5.5, 6.1):

- Opt-in only: a skill is an object skill only when its SKILL.md
  frontmatter carries ``metadata.uag-object-spec`` pointing at a JSON
  manifest inside the skill root. Skills without the marker are
  reported as not declared and are otherwise untouched.
- The validator never raises into the legacy skill path: every outcome
  is returned as an :class:`ObjectSpecValidation`. A broken manifest
  yields ``OBJECT_SPEC_INVALID`` with structured issues; legacy
  ``skills_list`` / ``skills_load`` behaviour is unchanged.
- Inheritance (single, via ``extends``), interfaces (``implements``),
  override schema identity, additions-only state schemas, method
  visibility (public / protected / private) and the implicit
  definition of a plain (manifest-less) base skill are all resolved
  and checked at validation time.
- Composition (design 8, PR4): when a definition declares
  ``skill``-kind methods, their targets are resolved through the
  same roots and the reachable composition graph is checked --
  target skill exists and declares an object definition, target
  method exists and is public, and the graph is acyclic. Skills
  without ``skill``-kind methods never trigger these checks.
- Every file a definition depends on (the definition closure) must
  resolve inside the owning skill's root; absolute paths, ``..`` and
  symlink escapes are rejected, as are external ``$ref`` targets in
  JSON Schemas.
"""

from __future__ import annotations

import copy
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname

from ..lazy_import import lazy_module
from .agent_skills_shared import (
    get_default_skill_roots,
    load_skill_doc,
    load_skill_frontmatter_only,
    safe_resolve_skill_relative_path,
)

jsonschema = lazy_module("jsonschema")

# ------------------------------
# Constants
# ------------------------------

OBJECT_SPEC_METADATA_KEY = "uag-object-spec"
OBJECT_SKILL_SCHEMA_TAG = "uag-object-skill/v1"
OBJECT_INTERFACE_SCHEMA_TAG = "uag-object-interface/v1"

ERROR_OBJECT_SPEC_INVALID = "OBJECT_SPEC_INVALID"
ERROR_OBJECT_SPEC_NOT_DECLARED = "OBJECT_SPEC_NOT_DECLARED"

VISIBILITY_PUBLIC = "public"
VISIBILITY_PROTECTED = "protected"
VISIBILITY_PRIVATE = "private"
VISIBILITIES = (VISIBILITY_PUBLIC, VISIBILITY_PROTECTED, VISIBILITY_PRIVATE)

METHOD_KINDS = ("prompt", "tool", "skill")
INSTANCE_SCOPES = ("session",)
INSTANCE_PERSISTENCES = ("session-store",)

# A manifest may write "void" instead of a schema file path
# (design 5.1): every method still declares its schemas, and void
# states the empty contract explicitly. Input and state-update
# void mean "an empty object, no keys allowed"; output void means
# "no return value" (null).
VOID_SCHEMA_VALUE = "void"
VOID_OBJECT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {},
    "additionalProperties": False,
}
VOID_OUTPUT_SCHEMA: dict[str, Any] = {"type": "null"}


def _void_schema_for(field_name: str) -> dict[str, Any]:
    if field_name == "output_schema":
        return copy.deepcopy(VOID_OUTPUT_SCHEMA)
    return copy.deepcopy(VOID_OBJECT_SCHEMA)


# A prompt-method override may splice the parent implementation's
# body into its own with a line containing only this marker
# (design 5.6, the ``super`` mechanism).
SUPER_MARKER = "{{super}}"


# Bounds for definition files and schema reference graphs (design 5.1/6.1:
# cycles and file sizes must be bounded).
MAX_MANIFEST_BYTES = 1_000_000
MAX_SCHEMA_BYTES = 1_000_000
MAX_CLOSURE_FILES = 512
MAX_CLOSURE_BYTES = 16_000_000

_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")

# JSON Schema keywords whose values are instance data, not schemas.
# A "$ref" or "$id" key inside one of these values is ordinary data:
# schema traversal, reference rewriting and identity comparison must
# never treat it as a schema directive.
_DATA_VALUE_KEYS = frozenset({"default", "const", "enum", "examples"})

# JSON Schema keywords whose value is a map of names to schemas. The
# names are arbitrary (a property may literally be named "default"),
# so the map itself is not a schema: walkers descend into its values
# as schemas and never apply keyword treatment to the names.
_SCHEMA_MAP_KEYS = frozenset(
    {"properties", "patternProperties", "$defs", "definitions", "dependentSchemas"}
)

# Structural schema for the manifest itself. Semantic rules (schema
# identity across overrides, additions-only state, interface
# conformance, ...) are checked in code below; this schema only pins
# the shape and the fixed vocabularies.
MANIFEST_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["schema"],
    "properties": {
        "schema": {"const": OBJECT_SKILL_SCHEMA_TAG},
        "extends": {"type": "string", "minLength": 1},
        "implements": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
        },
        "instance": {
            "type": "object",
            "properties": {
                "scope": {"enum": list(INSTANCE_SCOPES)},
                "persistence": {"enum": list(INSTANCE_PERSISTENCES)},
            },
        },
        "state": {"type": "object"},
        "methods": {
            "type": "object",
            "additionalProperties": {"$ref": "#/$defs/method"},
        },
        "definition_files": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
        },
    },
    "$defs": {
        "method": {
            "type": "object",
            "properties": {
                "description": {"type": "string"},
                "kind": {"enum": list(METHOD_KINDS)},
                "visibility": {"enum": list(VISIBILITIES)},
                "source": {"type": "string", "minLength": 1},
                "input_schema": {"type": "string", "minLength": 1},
                "output_schema": {"type": "string", "minLength": 1},
                "state_update_schema": {"type": "string", "minLength": 1},
                "tools": {"type": "array", "items": {"type": "string"}},
                "target": {
                    "type": "object",
                    "required": ["skill", "method"],
                    "properties": {
                        "skill": {"type": "string", "minLength": 1},
                        "method": {"type": "string", "minLength": 1},
                    },
                },
            },
        }
    },
}


# ------------------------------
# Data structures
# ------------------------------


@dataclass
class ObjectSpecIssue:
    """One validation problem. ``code`` is machine-readable."""

    code: str
    message: str
    location: str = ""


@dataclass
class ResolvedMethod:
    """A method after inheritance resolution."""

    name: str
    description: Optional[str]
    kind: str
    visibility: str
    source_path: Optional[str]
    input_schema: Any
    input_schema_path: Optional[str]
    output_schema: Any
    output_schema_path: Optional[str]
    state_update_schema: Any
    state_update_schema_path: Optional[str]
    tools: tuple[str, ...]
    defined_in: str
    implicit: bool = False
    # Composition (design 8, PR4): for kind == "skill", the target
    # skill name and target method name the method delegates to.
    target_skill: Optional[str] = None
    target_method: Optional[str] = None
    # Super chain (design 5.6): for a prompt-method override that
    # supplies its own source, the ancestor implementation source
    # paths, nearest parent first, ending at the root implementation.
    # Empty for non-overrides; an override that keeps the parent's
    # source inherits the parent's chain unchanged (its body IS the
    # parent's body).
    super_source_paths: tuple[str, ...] = ()


@dataclass
class ResolvedObjectDefinition:
    """A skill definition with inheritance/interfaces fully resolved."""

    name: str
    skill_dir: str
    manifest_path: Optional[str]
    implicit: bool
    extends: Optional[str]
    implements: tuple[str, ...]
    methods: dict[str, ResolvedMethod]
    state_schema: Any
    state_initial: dict[str, Any]
    declared_tools: tuple[str, ...]
    definition_files: tuple[str, ...]
    # The state schema rewritten for initial-state validation: local
    # file references in this copy point at the registered schema
    # resources (file URIs), so validation never needs the raw
    # documents' locations. ``state_schema`` itself stays as written.
    state_schema_validation: Any = None
    # The file ``state_schema`` was loaded from, when it came from a
    # single schema file (None when inherited unchanged or when the
    # merged schema has no single home). A child's state.add merge
    # resolves a top-level local ``$ref`` in the parent schema
    # against this location.
    state_schema_path: Optional[str] = None


@dataclass
class ObjectSpecValidation:
    """Structured validation outcome; never raised as an exception."""

    declared: bool
    ok: bool
    error_code: Optional[str]
    issues: list[ObjectSpecIssue] = field(default_factory=list)
    definition: Optional[ResolvedObjectDefinition] = None


# ------------------------------
# Small helpers
# ------------------------------


def get_object_spec_ref(frontmatter: dict[str, Any]) -> Optional[str]:
    """Return the manifest path declared in frontmatter metadata, if any."""
    meta = frontmatter.get("metadata")
    if not isinstance(meta, dict):
        return None
    value = meta.get(OBJECT_SPEC_METADATA_KEY)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _parse_allowed_tools(frontmatter: dict[str, Any]) -> tuple[str, ...]:
    raw = frontmatter.get("allowed-tools")
    if not isinstance(raw, str):
        return ()
    return tuple(t for t in re.split(r"[\s,]+", raw.strip()) if t)


def _iter_skill_dirs(root_dir: str) -> list[str]:
    """Enumerate skill directories under a root (mirrors skills_list)."""
    out: list[str] = []
    root_dir = os.path.abspath(root_dir)
    if not os.path.isdir(root_dir):
        return out
    if os.path.isfile(os.path.join(root_dir, "SKILL.md")):
        out.append(root_dir)
    for dirpath, dirnames, filenames in os.walk(root_dir):
        base = os.path.basename(dirpath)
        if base in (".git", "node_modules", "__pycache__", ".venv", "venv"):
            dirnames[:] = []
            continue
        if "SKILL.md" in filenames and os.path.abspath(dirpath) != root_dir:
            out.append(dirpath)
    return out


def _schema_position_children(node: dict) -> list:
    """The child values of a schema object that are themselves in
    schema positions (data values and name->schema maps handled)."""
    children: list = []
    for key, value in node.items():
        if key in _DATA_VALUE_KEYS:
            continue
        if key in _SCHEMA_MAP_KEYS and isinstance(value, dict):
            children.extend(value.values())
        else:
            children.append(value)
    return children


def _resolve_json_pointer_tracked(doc: Any, pointer: str) -> tuple[bool, Any, bool]:
    """Resolve a JSON Pointer, also reporting whether the path passes
    through a data position: the value of a data keyword (``default``
    / ``const`` / ``enum`` / ``examples``) inside a schema object.
    Keys of a name->schema map are names, never keywords, so a
    property literally named ``default`` is not a data position.
    Returns (found, value, in_data_position)."""
    if pointer == "":
        return True, doc, False
    cur = doc
    in_data = False
    in_map = False
    for raw_part in pointer.split("/")[1:]:
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if isinstance(cur, dict):
            if part not in cur:
                return False, None, in_data
            child = cur[part]
            if in_data or in_map:
                in_map = False
            elif part in _DATA_VALUE_KEYS:
                in_data = True
                in_map = False
            else:
                in_map = part in _SCHEMA_MAP_KEYS and isinstance(child, dict)
            cur = child
        elif isinstance(cur, list):
            if not (part.isdigit() and int(part) < len(cur)):
                return False, None, in_data
            cur = cur[int(part)]
            in_map = False
        else:
            return False, None, in_data
    return True, cur, in_data


def _find_anchor_subschema(doc: Any, anchor: str) -> tuple[bool, Any]:
    """Find the subschema carrying $anchor/$dynamicAnchor ``anchor``."""
    stack = [doc]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            if anchor in (node.get("$anchor"), node.get("$dynamicAnchor")):
                return True, node
            stack.extend(_schema_position_children(node))
        elif isinstance(node, list):
            stack.extend(node)
    return False, None


def _is_schema_value(value: Any) -> bool:
    """True when a resolved fragment target is usable as a schema:
    a boolean, or an object that passes the Draft 2020-12 metaschema
    check. Anything else (a number, a string, an array, null) makes a
    validator raise instead of validating."""
    if isinstance(value, bool):
        return True
    if not isinstance(value, dict):
        return False
    try:
        jsonschema.Draft202012Validator.check_schema(value)
    except Exception:
        return False
    return True


def _file_uri(path: str) -> str:
    """The file:// URI of a local path (used as a schema resource URI)."""
    return Path(os.path.realpath(path)).as_uri()


def _file_uri_ref_target(ref: str) -> Optional[tuple[str, str]]:
    """Split a ``file://`` reference into (real path, raw fragment).

    Returns None for anything that is not a plain local file URI, so
    callers fall back to leaving the reference unresolved."""
    path_part, _, fragment_raw = ref.partition("#")
    if not path_part.startswith("file://"):
        return None
    parsed = urlparse(path_part)
    if parsed.scheme != "file" or parsed.netloc not in ("", "localhost"):
        return None
    return os.path.realpath(url2pathname(parsed.path)), fragment_raw


def _canonical_json(value: Any) -> Any:
    """A comparison form for JSON values that keeps booleans distinct
    from numbers: Python's ``True == 1`` must not make a boolean
    ``const``/``enum`` entry compare equal to a numeric one, because
    JSON Schema treats them as different values."""
    if isinstance(value, dict):
        return {k: _canonical_json(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_canonical_json(v) for v in value]
    if isinstance(value, bool):
        return ("$bool", value)
    return value


def _value_contains_ref(node: Any) -> bool:
    """Whether a schema value contains a ``$ref`` / ``$dynamicRef``
    anywhere in a schema position. Data values are data, not
    references, so subtrees under data keywords are not searched;
    the traversal mirrors :func:`_rewrite_refs_for_validation`."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key in _DATA_VALUE_KEYS:
                continue
            if key in ("$ref", "$dynamicRef") and isinstance(value, str):
                return True
            if key in _SCHEMA_MAP_KEYS and isinstance(value, dict):
                if any(_value_contains_ref(sub) for sub in value.values()):
                    return True
            elif _value_contains_ref(value):
                return True
        return False
    if isinstance(node, list):
        return any(_value_contains_ref(v) for v in node)
    return False


# Cache marker for a schema file that could not be loaded as a schema.
_SCHEMA_LOAD_FAILED = object()


# ------------------------------
# Resolver
# ------------------------------


class _Resolver:
    """Stateful helper for one validate_object_skill call tree."""

    def __init__(self, roots: list[str]) -> None:
        self.roots = roots
        self.issues: list[ObjectSpecIssue] = []
        self._name_cache: dict[str, list[str]] = {}
        # Method source bodies read for the ``{{super}}`` marker
        # checks (design 5.6), keyed by normalised real path; a body
        # shared by several chain levels is read once.
        self._body_text_cache: dict[str, Optional[str]] = {}
        # Schema documents loaded during this validation, keyed by
        # normalised real path, plus the same documents registered
        # under their file URIs for initial-state validation.
        self._schema_doc_cache: dict[str, Any] = {}
        self._schema_resources: dict[str, Any] = {}
        # Expanded schema identities cached per referenced document,
        # keyed by cycle key (normalised target path + fragment) and
        # holding (identity, frozenset of the cycle keys expanded
        # inside it). Only cycle-free expansions are cached, and a
        # cached entry is reused only when none of its subtree keys
        # is on the current traversal stack; see _ref_identity.
        self._identity_cache: dict[tuple, tuple[Any, frozenset]] = {}

    def error(self, code: str, message: str, location: str = "") -> None:
        self.issues.append(
            ObjectSpecIssue(code=code, message=message, location=location)
        )

    # -- skill name resolution --

    def resolve_skill_dir(self, name: str, *, location: str) -> Optional[str]:
        """Resolve a skill name to its directory via the normal roots.

        Ambiguous names (the same frontmatter name in more than one
        distinct directory) are an explicit error, per design section 9.
        """
        if name not in self._name_cache:
            matches: list[str] = []
            seen: set[str] = set()
            for root in self.roots:
                for skill_dir in _iter_skill_dirs(root):
                    try:
                        fm = load_skill_frontmatter_only(skill_dir)
                    except Exception:
                        continue
                    if fm.get("name") != name:
                        continue
                    key = os.path.normcase(os.path.realpath(skill_dir))
                    if key in seen:
                        continue
                    seen.add(key)
                    matches.append(os.path.abspath(skill_dir))
            self._name_cache[name] = matches
        matches = self._name_cache[name]
        if not matches:
            self.error(
                "skill_not_found",
                f"no skill named '{name}' was found in the skill roots",
                location,
            )
            return None
        if len(matches) > 1:
            self.error(
                "skill_name_ambiguous",
                f"skill name '{name}' matches multiple directories: "
                + ", ".join(matches),
                location,
            )
            return None
        return matches[0]

    # -- file loading --

    def load_json_file(
        self, path: str, *, max_bytes: int, location: str, what: str
    ) -> Any:
        """Load a JSON file, recording an issue instead of raising."""
        if not os.path.isfile(path):
            self.error("file_not_found", f"{what} not found: {path}", location)
            return None
        try:
            with open(path, "rb") as f:
                data = f.read(max_bytes + 1)
        except OSError as e:
            self.error("file_unreadable", f"{what} unreadable: {path}: {e}", location)
            return None
        if len(data) > max_bytes:
            self.error(
                "file_too_large",
                f"{what} exceeds {max_bytes} bytes: {path}",
                location,
            )
            return None
        try:
            return json.loads(data.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as e:
            self.error(
                "invalid_json", f"{what} is not valid JSON: {path}: {e}", location
            )
            return None

    def load_body_text(self, path: str) -> Optional[str]:
        """Read a method source body for the ``{{super}}`` marker
        checks (design 5.6), decoded exactly as the runtime decodes
        pinned bodies (UTF-8, replacement on error) so validation
        scans the same text execution would expand. Returns None when
        the file cannot be read; existence problems are reported by
        the declaration loading that produced the path, so a failed
        read here simply skips the marker check for that body."""
        key = os.path.normcase(os.path.realpath(path))
        if key in self._body_text_cache:
            return self._body_text_cache[key]
        text: Optional[str] = None
        try:
            with open(path, "rb") as f:
                data = f.read(MAX_CLOSURE_BYTES + 1)
            if len(data) <= MAX_CLOSURE_BYTES:
                text = data.decode("utf-8", errors="replace")
        except OSError:
            text = None
        self._body_text_cache[key] = text
        return text

    def resolve_in_root(
        self, skill_dir: str, relative_path: str, *, location: str, what: str
    ) -> Optional[str]:
        """Resolve a declared file inside a skill root, safely."""
        try:
            return safe_resolve_skill_relative_path(skill_dir, relative_path)
        except ValueError as e:
            self.error(
                "path_outside_skill_root",
                f"{what} escapes the skill root: {relative_path}: {e}",
                location,
            )
            return None

    # -- JSON Schema documents --

    def _register_schema_document(self, path: str, doc: Any) -> None:
        key = os.path.normcase(os.path.realpath(path))
        self._schema_doc_cache[key] = doc
        self._schema_resources[_file_uri(path)] = doc

    def _load_schema_doc_cached(self, path: str, *, location: str) -> Any:
        """Load a referenced schema file once, enforcing that the
        document is a schema (a JSON object or boolean). Returns the
        document, or None after recording an issue."""
        key = os.path.normcase(os.path.realpath(path))
        if key in self._schema_doc_cache:
            cached = self._schema_doc_cache[key]
            return None if cached is _SCHEMA_LOAD_FAILED else cached
        issue_count = len(self.issues)
        doc = self.load_json_file(
            path, max_bytes=MAX_SCHEMA_BYTES, location=location, what="schema file"
        )
        if doc is None:
            if len(self.issues) == issue_count:
                # A JSON ``null`` document loads without an error but
                # is not a schema either.
                self.error(
                    "schema_not_a_schema",
                    f"schema file must contain a JSON object or boolean: {path}",
                    location,
                )
            self._schema_doc_cache[key] = _SCHEMA_LOAD_FAILED
            return None
        if not isinstance(doc, (dict, bool)):
            self.error(
                "schema_not_a_schema",
                f"schema file must contain a JSON object or boolean: {path}",
                location,
            )
            self._schema_doc_cache[key] = _SCHEMA_LOAD_FAILED
            return None
        self._register_schema_document(path, doc)
        return doc

    def schema_identity(self, doc: Any, base_path: Optional[str]) -> Any:
        """A canonical form of a schema for identity comparisons.

        Local file references are replaced by the identity of the
        document they resolve to (relative to ``base_path``), so two
        schemas whose ``$ref`` strings match but whose targets differ
        do not compare equal. Fragment-only references stay as written:
        their targets are part of the enclosing document, which is
        itself part of the identity.
        """
        identity, _keys, _cyclic = self._schema_identity(doc, base_path, ())
        return identity

    def _schema_identity(
        self, node: Any, base_path: Optional[str], stack: tuple
    ) -> tuple[Any, set, bool]:
        """The identity of a schema node, as a triple of (identity,
        expanded keys, contains cycle marker). The expanded keys are
        the cycle keys of every document expanded inside this subtree
        (used by the identity cache's reuse guard); the flag reports
        whether the identity contains a ``$resolved_cycle`` marker
        (such identities depend on the traversal stack and are never
        cached)."""
        if isinstance(node, dict):
            out: dict[str, Any] = {}
            keys: set = set()
            cyclic = False
            for key, value in node.items():
                if key in _DATA_VALUE_KEYS:
                    out[key] = _canonical_json(value)
                elif key in _SCHEMA_MAP_KEYS and isinstance(value, dict):
                    sub_out: dict[str, Any] = {}
                    for name, sub in value.items():
                        sub_id, sub_keys, sub_cyclic = self._schema_identity(
                            sub, base_path, stack
                        )
                        sub_out[name] = sub_id
                        keys |= sub_keys
                        cyclic = cyclic or sub_cyclic
                    out[key] = sub_out
                elif key in ("$ref", "$dynamicRef") and isinstance(value, str):
                    ref_id, ref_keys, ref_cyclic = self._ref_identity(
                        value, base_path, stack
                    )
                    out[key] = ref_id
                    keys |= ref_keys
                    cyclic = cyclic or ref_cyclic
                else:
                    sub_id, sub_keys, sub_cyclic = self._schema_identity(
                        value, base_path, stack
                    )
                    out[key] = sub_id
                    keys |= sub_keys
                    cyclic = cyclic or sub_cyclic
            return out, keys, cyclic
        if isinstance(node, list):
            items: list = []
            keys = set()
            cyclic = False
            for value in node:
                sub_id, sub_keys, sub_cyclic = self._schema_identity(
                    value, base_path, stack
                )
                items.append(sub_id)
                keys |= sub_keys
                cyclic = cyclic or sub_cyclic
            return items, keys, cyclic
        return _canonical_json(node), set(), False

    def _ref_identity(
        self, ref: str, base_path: Optional[str], stack: tuple
    ) -> tuple[Any, set, bool]:
        """The identity of one reference, as the same triple as
        :meth:`_schema_identity`."""
        if (
            base_path is None
            or ref.startswith("#")
            or _SCHEME_RE.match(ref)
            or ref.startswith("/")
            or ref.startswith("\\")
        ):
            return ref, set(), False
        path_part, _, fragment_raw = ref.partition("#")
        if not path_part:
            return ref, set(), False
        target = os.path.realpath(
            os.path.join(os.path.dirname(base_path), unquote(path_part))
        )
        cycle_key = (os.path.normcase(target), fragment_raw)
        if cycle_key in stack:
            # The cycle marker names the expansion it points back to
            # by its position in the current traversal stack, never by
            # a filesystem path: identical documents stored in
            # different skill directories must produce identical
            # identities.
            return (
                {
                    "$resolved_cycle": stack.index(cycle_key),
                    "$fragment": fragment_raw,
                },
                set(),
                True,
            )
        cached = self._identity_cache.get(cycle_key)
        if cached is not None:
            cached_identity, cached_keys = cached
            if not cached_keys.intersection(stack):
                # Reuse is sound only while no document inside the
                # cached expansion is an ancestor of this reference:
                # such a document would have to resolve as a cycle
                # here instead of expanding again.
                return (
                    {
                        "$resolved_doc": cached_identity,
                        "$fragment": fragment_raw,
                    },
                    set(cached_keys),
                    False,
                )
        doc = self._load_schema_doc_cached(target, location="schema")
        if doc is None:
            # The reference as written (not the resolved path) keeps
            # this marker location-independent too; the failed load
            # has already recorded an issue for this validation run.
            return (
                {"$resolved_unresolved": ref, "$fragment": fragment_raw},
                {cycle_key},
                False,
            )
        sub_identity, sub_keys, sub_cyclic = self._schema_identity(
            doc, target, stack + (cycle_key,)
        )
        keys = sub_keys | {cycle_key}
        if not sub_cyclic:
            # A cycle-free expansion never took a stack-dependent
            # branch (every reference inside it expanded fully), so
            # its identity is a pure function of the documents and is
            # safe to memoize. Cyclic expansions are recomputed per
            # occurrence, as before.
            self._identity_cache[cycle_key] = (sub_identity, frozenset(keys))
        return (
            {"$resolved_doc": sub_identity, "$fragment": fragment_raw},
            keys,
            sub_cyclic,
        )

    def resolve_state_schema_ref(
        self,
        doc: Any,
        base_path: Optional[str],
        *,
        validation: bool,
        location: str,
    ) -> tuple[Any, Optional[str]]:
        """Resolve a state schema that delegates wholesale to a local
        ``$ref``, following the chain to the referenced object schema.

        Returns (document, document_path). Merging state additions
        beside an unresolved ``$ref`` would hide the child's added
        properties from the referenced schema's
        ``additionalProperties`` (which only sees the properties of
        its own schema object), so a delegating parent must be
        resolved before the additions merge runs. Sibling keywords
        written next to the ``$ref`` are merged over the target with
        the usual additions rules, except that a sibling keyword the
        target also specifies with a different value is rejected
        (``state_schema_ref_sibling_conflict``): silently keeping the
        target's value would weaken the inherited contract.
        ``$anchor`` name collisions between the two documents are
        likewise rejected (``state_schema_definition_conflict``),
        since the merged document binds an anchor name to a single
        subschema. PR1
        supports whole-document references only: a reference carrying
        a fragment (a JSON Pointer or a named anchor) is rejected
        with ``state_schema_ref_fragment_unsupported`` and the
        document is returned unresolved, rather than partially
        extracting the referenced subschema. ``validation`` selects
        the form:
        the as-written document (relative references, resolved
        against ``base_path``) or the validation copy (references
        already rewritten to file URIs). A reference that cannot be
        followed (a cycle, an unloadable target, a fragment target
        that is not a schema) leaves the document unchanged;
        reference checking has already recorded the underlying
        problem when the document was loaded.
        """
        entry_doc, entry_path = doc, base_path
        seen: set[tuple[str, str]] = set()
        while isinstance(doc, dict) and base_path is not None:
            ref = doc.get("$ref")
            if not (isinstance(ref, str) and ref):
                break
            fragment_raw: str
            if ref.startswith("#"):
                # A fragment-only reference resolves inside the
                # document itself.
                target = os.path.realpath(base_path)
                fragment_raw = ref[1:]
                target_doc: Any = doc
            elif validation:
                parsed = _file_uri_ref_target(ref)
                if parsed is None:
                    break
                target, fragment_raw = parsed
                raw = self._load_schema_doc_cached(target, location=location)
                if raw is None:
                    break
                target_doc = _rewrite_refs_for_validation(raw, target)
            elif _SCHEME_RE.match(ref) or ref.startswith("/") or ref.startswith("\\"):
                break
            else:
                path_part, _, fragment_raw = ref.partition("#")
                if not path_part:
                    break
                target = os.path.realpath(
                    os.path.join(os.path.dirname(base_path), unquote(path_part))
                )
                target_doc = self._load_schema_doc_cached(target, location=location)
                if target_doc is None:
                    break
            if fragment_raw:
                # PR1 scope: delegation supports whole-document
                # references only. A fragment (JSON Pointer or named
                # anchor) is an explicit error, never a partial
                # extraction; the document is returned unresolved so
                # the recorded issue decides the validation. Only the
                # as-written pass reports, mirroring the sibling
                # check; the validation pass would record it twice.
                if not validation:
                    self.error(
                        "state_schema_ref_fragment_unsupported",
                        "state schema delegation does not support fragment "
                        "references (JSON Pointer or anchor) in PR1; "
                        f"reference the whole document instead: {ref!r}",
                        location,
                    )
                return entry_doc, entry_path
            cycle_key = (os.path.normcase(target), fragment_raw)
            if cycle_key in seen:
                break
            seen.add(cycle_key)
            siblings = {k: v for k, v in doc.items() if k != "$ref"}
            if siblings and not validation:
                delegating_dir = os.path.dirname(os.path.realpath(base_path))
                target_dir = os.path.dirname(target)
                self._check_state_ref_siblings(
                    target_doc,
                    siblings,
                    location=location,
                    delegating_dir=delegating_dir,
                    target_dir=target_dir,
                )
                self._check_state_ref_anchor_collisions(
                    target_doc,
                    siblings,
                    location=location,
                    delegating_dir=delegating_dir,
                    target_dir=target_dir,
                )
            doc = _merge_state_schemas(target_doc, siblings) if siblings else target_doc
            base_path = target
        return doc, base_path

    def _check_state_ref_siblings(
        self,
        target_doc: Any,
        siblings: dict,
        *,
        location: str,
        delegating_dir: str,
        target_dir: str,
    ) -> None:
        """Reject sibling keywords that conflict with the referenced
        state schema.

        ``required`` is combined by the merge (a union cannot weaken
        the contract) and new ``properties`` / ``$defs`` entries are
        combined per name, so what is checked here is everything the
        merge would otherwise resolve silently: a sibling keyword the
        target also specifies with a different value, including a
        same-named ``properties`` or ``$defs`` entry (the merge would
        keep the target's keyword value, or overwrite the target's
        property with the sibling's). Identical values are not a
        conflict -- with one exception: when the two documents live
        in different directories, identical reference *text* in a
        compared value can bind different files on each side, so a
        canonically identical value containing a ``$ref`` cannot be
        proven equal by string comparison and is rejected as
        ``state_schema_ref_sibling_ref_unsupported`` instead. Only
        the as-written pass reports, mirroring the additions merge
        in ``_resolve_state``; the validation pass would record the
        same issues a second time.
        """
        if not isinstance(target_doc, dict):
            return
        cross_directory = os.path.normcase(delegating_dir) != os.path.normcase(
            target_dir
        )

        def ref_unsupported(what: str) -> None:
            self.error(
                "state_schema_ref_sibling_ref_unsupported",
                f"state schema {what} written beside the $ref contains a "
                "reference, and the referenced schema lives in a different "
                "directory: identical reference text can bind different "
                "files in the two directories, so the definitions cannot "
                "be compared in PR1",
                location,
            )

        for key, value in siblings.items():
            if key == "required":
                continue
            if (
                key in ("properties", "$defs", "definitions")
                and isinstance(value, dict)
                and isinstance(target_doc.get(key), dict)
            ):
                for def_name, def_value in value.items():
                    if def_name not in target_doc[key]:
                        continue
                    target_value = target_doc[key][def_name]
                    if _canonical_json(target_value) != _canonical_json(def_value):
                        self.error(
                            "state_schema_ref_sibling_conflict",
                            f"state schema definition '{key}.{def_name}' written "
                            "beside the $ref conflicts with the referenced "
                            "schema's definition (a sibling cannot redefine "
                            "the referenced schema)",
                            location,
                        )
                    elif cross_directory and (
                        _value_contains_ref(target_value)
                        or _value_contains_ref(def_value)
                    ):
                        ref_unsupported(f"definition '{key}.{def_name}'")
                continue
            if key in target_doc:
                if _canonical_json(target_doc[key]) != _canonical_json(value):
                    self.error(
                        "state_schema_ref_sibling_conflict",
                        f"state schema keyword '{key}' written beside the $ref "
                        "conflicts with the referenced schema's value "
                        "(a sibling cannot weaken or redefine the referenced "
                        "schema)",
                        location,
                    )
                elif cross_directory and (
                    _value_contains_ref(target_doc[key]) or _value_contains_ref(value)
                ):
                    ref_unsupported(f"keyword '{key}'")

    def _check_state_ref_anchor_collisions(
        self,
        target_doc: Any,
        siblings: dict,
        *,
        location: str,
        delegating_dir: str,
        target_dir: str,
    ) -> None:
        """Reject ``$anchor`` name collisions across the delegation
        merge.

        The merge combines the referenced schema and the siblings
        written beside the ``$ref`` into one document, where an
        anchor name binds a single subschema. If both sides declare
        the same anchor name -- under any entry names, not only
        ``$defs``, so the per-name sibling check above cannot see
        it -- fragment-only references would silently bind one
        side's definition. That is a definition conflict, mirroring
        the additions merge's anchor check in
        :func:`_check_state_add_anchor_collisions`: canonically
        different subschemas always conflict, and canonically
        identical ones conflict too when they contain a reference
        and the two documents live in different directories (the
        reference text then binds a different file on each side).
        Anchors declared on only one side merge as before. Only the
        as-written pass reports, mirroring
        :meth:`_check_state_ref_siblings`.
        """
        cross_directory = os.path.normcase(delegating_dir) != os.path.normcase(
            target_dir
        )
        for name, reason in _anchor_collisions(
            target_doc, siblings, cross_directory=cross_directory
        ):
            if reason == "different":
                self.error(
                    "state_schema_definition_conflict",
                    f"state schema $anchor '{name}' written beside the $ref "
                    "conflicts with the referenced schema's anchor of the "
                    "same name; merged into one document, references to "
                    "that anchor would bind the referenced schema's "
                    "definition (a sibling cannot redefine the referenced "
                    "schema)",
                    location,
                )
            else:
                self.error(
                    "state_schema_definition_conflict",
                    f"state schema $anchor '{name}' written beside the $ref "
                    "has a definition containing a reference, and the "
                    "delegating and referenced schemas live in different "
                    "directories, so the same reference text binds a "
                    "different definition on each side",
                    location,
                )

    def load_schema_document(
        self,
        path: str,
        *,
        skill_root: str,
        location: str,
        closure: set[str],
    ) -> Any:
        """Load a schema file, check it is a valid Draft 2020-12 schema,
        and enforce the local-$ref discipline (design 5.1)."""
        issue_count = len(self.issues)
        doc = self.load_json_file(
            path, max_bytes=MAX_SCHEMA_BYTES, location=location, what="schema file"
        )
        if doc is None:
            if len(self.issues) == issue_count:
                # A JSON ``null`` document loads without an error but
                # is not a schema either.
                self.error(
                    "schema_not_a_schema",
                    f"schema file must contain a JSON object or boolean: {path}",
                    location,
                )
            return None
        if not isinstance(doc, (dict, bool)):
            self.error(
                "schema_not_a_schema",
                f"schema file must contain a JSON object or boolean: {path}",
                location,
            )
            return None
        closure.add(os.path.abspath(path))
        if isinstance(doc, bool):
            self._register_schema_document(path, doc)
        if isinstance(doc, dict):
            try:
                jsonschema.Draft202012Validator.check_schema(doc)
            except Exception as e:
                self.error(
                    "schema_invalid",
                    f"schema file is not a valid JSON Schema (Draft 2020-12): "
                    f"{path}: {e}",
                    location,
                )
                return None
            self._register_schema_document(path, doc)
            visited = {os.path.normcase(os.path.realpath(path))}
            self._check_schema_refs(
                doc,
                root_doc=doc,
                current_file=path,
                skill_root=skill_root,
                location=location,
                closure=closure,
                visited=visited,
            )
        return doc

    def _check_schema_refs(
        self,
        node: Any,
        *,
        root_doc: Any,
        current_file: str,
        skill_root: str,
        location: str,
        closure: set[str],
        visited: set[str],
    ) -> None:
        if isinstance(node, dict):
            for keyword in ("$ref", "$dynamicRef"):
                ref = node.get(keyword)
                if isinstance(ref, str):
                    self._check_one_ref(
                        ref,
                        root_doc=root_doc,
                        current_file=current_file,
                        skill_root=skill_root,
                        location=location,
                        closure=closure,
                        visited=visited,
                        keyword=keyword,
                    )
            id_value = node.get("$id")
            if isinstance(id_value, str) and id_value:
                # A $id (absolute or relative) would rebase every
                # reference in its scope away from the containing
                # file, which the local-reference discipline does not
                # track. Object-skill schemas are identified by their
                # file path instead, so $id is not supported.
                self.error(
                    "schema_external_id",
                    f"$id is not supported in object-skill schemas: {id_value}",
                    location,
                )
            # Instance data (default/const/enum/examples values) is
            # never traversed: a "$ref" key inside it is data, not a
            # reference. Name->schema maps are descended by value, so
            # a property literally named "default" is still checked.
            for value in _schema_position_children(node):
                self._check_schema_refs(
                    value,
                    root_doc=root_doc,
                    current_file=current_file,
                    skill_root=skill_root,
                    location=location,
                    closure=closure,
                    visited=visited,
                )
        elif isinstance(node, list):
            for value in node:
                self._check_schema_refs(
                    value,
                    root_doc=root_doc,
                    current_file=current_file,
                    skill_root=skill_root,
                    location=location,
                    closure=closure,
                    visited=visited,
                )

    def _check_ref_fragment(
        self,
        doc: Any,
        fragment: str,
        ref: str,
        keyword: str,
        location: str,
    ) -> None:
        """Check one reference fragment against its document: it must
        resolve, and the value it targets must itself be a schema in
        a schema position (a pointer into instance data, e.g. a
        ``default`` value, is not a usable schema contract)."""
        if fragment == "":
            return
        in_data = False
        if fragment.startswith("/"):
            found, value, in_data = _resolve_json_pointer_tracked(doc, fragment)
            if not found:
                self.error(
                    "schema_ref_unresolved",
                    f"{keyword} fragment does not resolve: {ref}",
                    location,
                )
                return
        else:
            found, value = _find_anchor_subschema(doc, fragment)
            if not found:
                self.error(
                    "schema_ref_unresolved",
                    f"{keyword} anchor does not resolve: {ref}",
                    location,
                )
                return
        if not _is_schema_value(value):
            self.error(
                "schema_ref_not_a_schema",
                f"{keyword} fragment target is not a schema: {ref}",
                location,
            )
        elif in_data:
            # A schema-shaped object sitting in a data position is
            # still instance data: references into it are rejected
            # rather than followed, because schema traversal never
            # descends into data subtrees, so its own references
            # would go unchecked.
            self.error(
                "schema_ref_data_position",
                f"{keyword} fragment target is in a data position, "
                f"not a schema position: {ref}",
                location,
            )

    def _check_one_ref(
        self,
        ref: str,
        *,
        root_doc: Any,
        current_file: str,
        skill_root: str,
        location: str,
        closure: set[str],
        visited: set[str],
        keyword: str = "$ref",
    ) -> None:
        if ref == "":
            # An empty reference denotes the current document itself
            # (RFC 3986), like a bare "#": it is not a file path, so
            # joining it with the containing directory would try to
            # load that directory as a schema file.
            self._check_ref_fragment(root_doc, "", ref, keyword, location)
            return
        if ref.startswith("#"):
            self._check_ref_fragment(root_doc, unquote(ref[1:]), ref, keyword, location)
            return
        if _SCHEME_RE.match(ref) or ref.startswith("/") or ref.startswith("\\"):
            self.error(
                "schema_ref_external",
                f"{keyword} must be local to the skill root: {ref}",
                location,
            )
            return
        path_part, _, fragment_raw = ref.partition("#")
        target = os.path.realpath(
            os.path.join(os.path.dirname(current_file), unquote(path_part))
        )
        root_real = os.path.normcase(os.path.realpath(skill_root))
        target_cmp = os.path.normcase(target)
        if target_cmp != root_real and not target_cmp.startswith(root_real + os.sep):
            self.error(
                "schema_ref_external",
                f"{keyword} escapes the skill root: {ref}",
                location,
            )
            return
        closure.add(os.path.abspath(target))
        doc = self._load_schema_doc_cached(target, location=location)
        if doc is None:
            return
        # The fragment is checked for every reference, even when the
        # target file was already visited through another reference.
        self._check_ref_fragment(doc, unquote(fragment_raw), ref, keyword, location)
        key = os.path.normcase(target)
        if key in visited:
            return
        visited.add(key)
        if isinstance(doc, dict):
            try:
                jsonschema.Draft202012Validator.check_schema(doc)
            except Exception as e:
                self.error(
                    "schema_invalid",
                    f"referenced schema is not a valid JSON Schema "
                    f"(Draft 2020-12): {target}: {e}",
                    location,
                )
                return
            self._check_schema_refs(
                doc,
                root_doc=doc,
                current_file=target,
                skill_root=skill_root,
                location=location,
                closure=closure,
                visited=visited,
            )


# ------------------------------
# Declared methods
# ------------------------------


@dataclass
class _DeclaredMethod:
    name: str
    description: Optional[str] = None
    kind: Optional[str] = None
    visibility: Optional[str] = None
    source_path: Optional[str] = None
    input_schema: Any = None
    input_schema_path: Optional[str] = None
    input_schema_given: bool = False
    output_schema: Any = None
    output_schema_path: Optional[str] = None
    output_schema_given: bool = False
    state_update_schema: Any = None
    state_update_schema_path: Optional[str] = None
    # Tracked separately from the path: "void" supplies a schema with
    # no backing file, and an override must still honour it.
    state_update_schema_given: bool = False
    tools: Optional[tuple[str, ...]] = None
    target_skill: Optional[str] = None
    target_method: Optional[str] = None


def _load_declared_method(
    resolver: _Resolver,
    skill_dir: str,
    name: str,
    raw: Any,
    *,
    closure: set[str],
) -> Optional[_DeclaredMethod]:
    location = f"methods.{name}"
    if not isinstance(raw, dict):
        resolver.error(
            "method_not_an_object", "method declaration must be an object", location
        )
        return None
    decl = _DeclaredMethod(name=name)
    if isinstance(raw.get("description"), str):
        decl.description = raw["description"]
    if isinstance(raw.get("kind"), str):
        decl.kind = raw["kind"]
    if isinstance(raw.get("visibility"), str):
        decl.visibility = raw["visibility"]
    if isinstance(raw.get("tools"), list):
        decl.tools = tuple(t for t in raw["tools"] if isinstance(t, str))

    target = raw.get("target")
    if isinstance(target, dict):
        # The manifest structure schema has already enforced the
        # shape (an object with string skill/method); anything else
        # leaves the target unset and composition validation
        # reports the method as target-less.
        skill = target.get("skill")
        method = target.get("method")
        if isinstance(skill, str) and skill:
            decl.target_skill = skill
        if isinstance(method, str) and method:
            decl.target_method = method

    source = raw.get("source")
    if isinstance(source, str) and source:
        path = resolver.resolve_in_root(
            skill_dir, source, location=f"{location}.source", what="method source"
        )
        if path is not None:
            if not os.path.isfile(path):
                resolver.error(
                    "file_not_found",
                    f"method source not found: {path}",
                    f"{location}.source",
                )
            else:
                decl.source_path = path
                closure.add(os.path.abspath(path))

    for field_name in ("input_schema", "output_schema", "state_update_schema"):
        value = raw.get(field_name)
        if not (isinstance(value, str) and value):
            continue
        if value == VOID_SCHEMA_VALUE:
            doc = _void_schema_for(field_name)
            if field_name == "input_schema":
                decl.input_schema_given = True
                decl.input_schema = doc
            elif field_name == "output_schema":
                decl.output_schema_given = True
                decl.output_schema = doc
            else:
                decl.state_update_schema_given = True
                decl.state_update_schema = doc
            continue
        path = resolver.resolve_in_root(
            skill_dir, value, location=f"{location}.{field_name}", what="schema file"
        )
        if path is None:
            if field_name == "input_schema":
                decl.input_schema_given = True
            elif field_name == "output_schema":
                decl.output_schema_given = True
            else:
                decl.state_update_schema_given = True
            continue
        doc = resolver.load_schema_document(
            path,
            skill_root=skill_dir,
            location=f"{location}.{field_name}",
            closure=closure,
        )
        if field_name == "input_schema":
            decl.input_schema_given = True
            decl.input_schema = doc
            decl.input_schema_path = path
        elif field_name == "output_schema":
            decl.output_schema_given = True
            decl.output_schema = doc
            decl.output_schema_path = path
        else:
            decl.state_update_schema_given = True
            decl.state_update_schema = doc
            decl.state_update_schema_path = path
    return decl


# ------------------------------
# State schema merging
# ------------------------------


def _check_state_add_defs_ref_bindings(
    resolver: _Resolver,
    parent_schema: Any,
    parent_path: Optional[str],
    add_schema: Any,
    add_path: Optional[str],
    *,
    location: str,
) -> None:
    """Reject ``$defs`` entries the additions merge cannot compare.

    :func:`_merge_state_schemas` accepts a same-named ``$defs`` /
    ``definitions`` entry as identical when the two values are
    canonically equal, but that is a text comparison: when the
    parent and additions schemas live in different directories, a
    ``$ref`` inside the entry binds a different file on each side,
    so identical text is not the same definition and the merged
    schema would silently keep one side's binding. Such entries
    are reported as definition conflicts instead, mirroring the
    cross-directory rule for delegation siblings in
    :meth:`_Resolver._check_state_ref_siblings`. Same-directory
    schema pairs keep the text comparison (identical reference
    text binds identically), and entries that genuinely differ
    are left to the merge's own conflict report.
    """
    if not isinstance(parent_schema, dict) or not isinstance(add_schema, dict):
        return
    if parent_path is None or add_path is None:
        return
    parent_dir = os.path.dirname(os.path.realpath(parent_path))
    add_dir = os.path.dirname(os.path.realpath(add_path))
    if os.path.normcase(parent_dir) == os.path.normcase(add_dir):
        return
    for key in ("$defs", "definitions"):
        parent_defs = parent_schema.get(key)
        add_defs = add_schema.get(key)
        if not isinstance(parent_defs, dict) or not isinstance(add_defs, dict):
            continue
        for def_name, def_value in add_defs.items():
            if def_name not in parent_defs:
                continue
            parent_value = parent_defs[def_name]
            if _canonical_json(parent_value) != _canonical_json(def_value):
                # Genuinely different: the merge reports the
                # conflict itself.
                continue
            if _value_contains_ref(parent_value) or _value_contains_ref(def_value):
                resolver.error(
                    "state_schema_definition_conflict",
                    f"state additions must not redefine '{key}.{def_name}'; "
                    "the definition contains a reference, and the parent "
                    "and additions state schemas live in different "
                    "directories, so the same reference text binds a "
                    "different definition on each side (additions may "
                    "only add)",
                    location,
                )


def _schema_anchors(doc: Any) -> dict[str, tuple[Any, Any]]:
    """Anchor name -> (canonical form, subschema) for the subschema
    carrying it, for every ``$anchor`` / ``$dynamicAnchor`` declared
    anywhere in the document. The first declaration of a name wins,
    mirroring :func:`_find_anchor_subschema`; anchors inside data
    values are data, not declarations, and are not collected."""
    anchors: dict[str, tuple[Any, Any]] = {}
    stack = [doc]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            for key in ("$anchor", "$dynamicAnchor"):
                name = node.get(key)
                if isinstance(name, str) and name and name not in anchors:
                    anchors[name] = (_canonical_json(node), node)
            stack.extend(_schema_position_children(node))
        elif isinstance(node, list):
            stack.extend(node)
    return anchors


def _anchor_collisions(
    doc_a: Any, doc_b: Any, *, cross_directory: bool
) -> list[tuple[str, str]]:
    """``$anchor`` name collisions between two state schemas about
    to be merged into one document.

    Returns (anchor name, reason) pairs: ``"different"`` when both
    documents declare the name on canonically different subschemas,
    ``"ref_binding"`` when the declarations are canonically
    identical but either contains a reference while the documents
    live in different directories (the same reference text then
    binds a different file on each side, so textual identity does
    not prove the definitions are the same). Anchors declared in
    only one document are not collisions.
    """
    collisions: list[tuple[str, str]] = []
    if not isinstance(doc_a, dict) or not isinstance(doc_b, dict):
        return collisions
    anchors_a = _schema_anchors(doc_a)
    if not anchors_a:
        return collisions
    for name, (form_b, node_b) in _schema_anchors(doc_b).items():
        if name not in anchors_a:
            continue
        form_a, node_a = anchors_a[name]
        if form_a != form_b:
            collisions.append((name, "different"))
        elif cross_directory and (
            _value_contains_ref(node_a) or _value_contains_ref(node_b)
        ):
            collisions.append((name, "ref_binding"))
    return collisions


def _check_state_add_anchor_collisions(
    resolver: _Resolver,
    parent_schema: Any,
    parent_path: Optional[str],
    add_schema: Any,
    add_path: Optional[str],
    *,
    location: str,
) -> None:
    """Reject ``$anchor`` name collisions across the additions merge.

    The additions merge combines the parent and additions state
    schemas into one document, where an anchor name binds a single
    subschema. If both documents declare the same anchor name on
    canonically different subschemas -- under any entry names, not
    only ``$defs`` -- fragment-only references written against the
    additions document would silently bind the parent's definition
    instead (and vice versa). That is a definition conflict, like a
    redefined ``$defs`` entry; the same anchor on canonically
    identical subschemas is the same definition and merges fine.
    One exception mirrors :func:`_check_state_add_defs_ref_bindings`:
    canonically identical anchored subschemas that contain a
    reference are only textually identical -- when the two schemas
    live in different directories, the reference binds a different
    file on each side, so the comparison itself is a conflict.
    Same-directory pairs keep the text comparison. Only the
    as-written pass reports: a recorded issue already fails the
    validation, so the resolver-less validation-form merge cannot
    undo the rejection.
    """
    cross_directory = False
    if parent_path is not None and add_path is not None:
        parent_dir = os.path.dirname(os.path.realpath(parent_path))
        add_dir = os.path.dirname(os.path.realpath(add_path))
        cross_directory = os.path.normcase(parent_dir) != os.path.normcase(add_dir)
    for name, reason in _anchor_collisions(
        parent_schema, add_schema, cross_directory=cross_directory
    ):
        if reason == "different":
            resolver.error(
                "state_schema_definition_conflict",
                f"state additions must not declare $anchor '{name}' "
                "with a different definition than the parent state "
                "schema; merged into one document, references to "
                "that anchor would bind the parent's definition "
                "(additions may only add)",
                location,
            )
        else:
            resolver.error(
                "state_schema_definition_conflict",
                f"state additions must not declare $anchor '{name}' "
                "with a definition containing a reference; the parent "
                "and additions state schemas live in different "
                "directories, so the same reference text binds a "
                "different definition on each side (additions may "
                "only add)",
                location,
            )


def _merge_state_schemas(
    parent: Any,
    additions: Any,
    *,
    resolver: Optional[_Resolver] = None,
    location: str = "state.add.schema",
) -> Any:
    """Shallow-merge an additions schema over the parent state schema.

    Only ``properties`` and ``required`` are combined. Any other
    top-level keyword the additions redefine with a different value
    (including a ``$defs`` entry the parent's properties reference)
    would silently change the inherited contract, so it is rejected
    instead of overwritten; identical values and new ``$defs`` entries
    are accepted.
    """
    if isinstance(parent, bool) or isinstance(additions, bool):
        if parent is False or additions is False:
            return False
        if parent is True:
            return additions
        return parent
    if not isinstance(parent, dict):
        return additions
    if not isinstance(additions, dict):
        return parent
    merged = dict(parent)
    props = dict(parent.get("properties") or {})
    props.update(additions.get("properties") or {})
    merged["properties"] = props
    required = list(
        dict.fromkeys(
            [*(parent.get("required") or []), *(additions.get("required") or [])]
        )
    )
    if required:
        merged["required"] = required
    for key, value in additions.items():
        if key in ("properties", "required"):
            continue
        if (
            key in ("$defs", "definitions")
            and isinstance(value, dict)
            and isinstance(merged.get(key), dict)
        ):
            merged_defs = dict(merged[key])
            for def_name, def_value in value.items():
                if def_name in merged_defs and _canonical_json(
                    merged_defs[def_name]
                ) != _canonical_json(def_value):
                    if resolver is not None:
                        resolver.error(
                            "state_schema_definition_conflict",
                            f"state additions must not redefine '{key}.{def_name}'; "
                            "the parent state schema already defines it "
                            "differently (additions may only add)",
                            location,
                        )
                    continue
                merged_defs[def_name] = def_value
            merged[key] = merged_defs
        elif key in merged and _canonical_json(merged[key]) != _canonical_json(value):
            if resolver is not None:
                resolver.error(
                    "state_schema_definition_conflict",
                    f"state additions must not redefine '{key}'; the parent "
                    "state schema already defines it differently "
                    "(additions may only add)",
                    location,
                )
            # Keep the parent's value: its bindings win.
        else:
            merged[key] = value
    return merged


def _rewrite_refs_for_validation(node: Any, base_file: str) -> Any:
    """Deep-copy a schema document, rewriting local file references
    (``$ref`` / ``$dynamicRef``) to the file URI of their target, so a
    validator can resolve them from the registered schema resources
    regardless of where the document sits. Fragment-only and external
    references are left as written (external ones are rejected during
    reference checking, before validation runs)."""
    if isinstance(node, dict):
        out: dict[str, Any] = {}
        for key, value in node.items():
            if key in _DATA_VALUE_KEYS:
                out[key] = copy.deepcopy(value)
            elif key in _SCHEMA_MAP_KEYS and isinstance(value, dict):
                out[key] = {
                    name: _rewrite_refs_for_validation(sub, base_file)
                    for name, sub in value.items()
                }
            elif key in ("$ref", "$dynamicRef") and isinstance(value, str):
                out[key] = _rewrite_one_ref_for_validation(value, base_file)
            else:
                out[key] = _rewrite_refs_for_validation(value, base_file)
        return out
    if isinstance(node, list):
        return [_rewrite_refs_for_validation(v, base_file) for v in node]
    return node


def _rewrite_one_ref_for_validation(ref: str, base_file: str) -> str:
    if (
        ref.startswith("#")
        or _SCHEME_RE.match(ref)
        or ref.startswith("/")
        or ref.startswith("\\")
    ):
        return ref
    path_part, sep, fragment_raw = ref.partition("#")
    if not path_part:
        return ref
    target = os.path.realpath(
        os.path.join(os.path.dirname(base_file), unquote(path_part))
    )
    rewritten = _file_uri(target)
    if sep:
        rewritten += "#" + fragment_raw
    return rewritten


def _schema_registry(resolver: _Resolver) -> Any:
    """A referencing registry holding every schema document loaded
    during this validation, keyed by file URI. The registry has no
    remote retrieval, so validation can never fetch a URL."""
    from referencing import Registry, Resource
    from referencing.jsonschema import DRAFT202012

    resources = [
        (uri, Resource.from_contents(doc, default_specification=DRAFT202012))
        for uri, doc in resolver._schema_resources.items()
    ]
    return Registry().with_resources(resources)


def _validate_initial_state(
    resolver: _Resolver, schema: Any, initial: dict[str, Any], *, location: str
) -> None:
    if schema is None:
        return
    if not isinstance(schema, (dict, bool)):
        return
    try:
        validator = jsonschema.Draft202012Validator(
            schema, registry=_schema_registry(resolver)
        )
        errors = sorted(validator.iter_errors(initial), key=lambda e: list(e.path))
    except Exception as e:
        resolver.error(
            "state_schema_invalid", f"state schema could not be applied: {e}", location
        )
        return
    for err in errors:
        resolver.error(
            "initial_state_invalid",
            f"state.initial does not match state.schema: {err.message}",
            location,
        )


def _load_state_schema(
    resolver: _Resolver,
    skill_dir: str,
    state_block: dict[str, Any],
    *,
    location: str,
    closure: set[str],
) -> tuple[Any, Optional[str], Any]:
    """Load a state schema file.

    Returns (schema, schema_path, validation_schema): the document as
    written, its path, and a copy rewritten for initial-state
    validation (see _rewrite_refs_for_validation)."""
    if "schema" not in state_block:
        return None, None, None
    schema_ref = state_block.get("schema")
    if not (isinstance(schema_ref, str) and schema_ref):
        # An explicitly declared schema that is not a nonempty path
        # string is malformed, not absent: accepting it silently
        # would skip both schema loading and initial validation.
        resolver.error(
            "state_schema_not_a_path",
            f"state schema must be a nonempty string path: {schema_ref!r}",
            f"{location}.schema",
        )
        return None, None, None
    path = resolver.resolve_in_root(
        skill_dir, schema_ref, location=f"{location}.schema", what="state schema"
    )
    if path is None:
        return None, None, None
    doc = resolver.load_schema_document(
        path, skill_root=skill_dir, location=f"{location}.schema", closure=closure
    )
    if doc is None:
        return None, path, None
    return doc, path, _rewrite_refs_for_validation(doc, path)


# ------------------------------
# Definition resolution
# ------------------------------


def _implicit_definition(
    skill_dir: str, name: str, frontmatter: dict[str, Any], md_path: str
) -> ResolvedObjectDefinition:
    """The implicit definition of a plain skill used as a base (5.5):
    one public method ``run`` (the SKILL.md body), tools from
    allowed-tools, no state, no I/O schemas. ``md_path`` is the
    SKILL.md path after the containment check in
    :func:`_resolve_definition`."""
    tools = _parse_allowed_tools(frontmatter)
    run = ResolvedMethod(
        name="run",
        description=None,
        kind="prompt",
        visibility=VISIBILITY_PUBLIC,
        source_path=md_path,
        input_schema=None,
        input_schema_path=None,
        output_schema=None,
        output_schema_path=None,
        state_update_schema=None,
        state_update_schema_path=None,
        tools=tools,
        defined_in=name,
        implicit=True,
    )
    return ResolvedObjectDefinition(
        name=name,
        skill_dir=os.path.abspath(skill_dir),
        manifest_path=None,
        implicit=True,
        extends=None,
        implements=(),
        methods={"run": run},
        state_schema=None,
        state_initial={},
        declared_tools=tools,
        definition_files=(md_path,),
    )


def _resolve_definition(
    resolver: _Resolver, skill_dir: str, chain: tuple[str, ...]
) -> Optional[ResolvedObjectDefinition]:
    real = os.path.normcase(os.path.realpath(skill_dir))
    if real in chain:
        resolver.error(
            "inheritance_cycle",
            f"inheritance cycle detected at skill directory: {skill_dir}",
            "extends",
        )
        return None
    chain = chain + (real,)

    # SKILL.md goes through the same containment discipline as every
    # other definition file before it is loaded: a SKILL.md symlink
    # escaping the skill directory must not be read into the
    # definition (or its closure).
    md_path = resolver.resolve_in_root(
        skill_dir, "SKILL.md", location="SKILL.md", what="SKILL.md"
    )
    if md_path is None:
        return None

    try:
        doc = load_skill_doc(skill_dir)
    except Exception as e:
        resolver.error(
            "skill_md_unreadable", f"SKILL.md could not be loaded: {skill_dir}: {e}"
        )
        return None
    frontmatter = doc.frontmatter
    raw_name = frontmatter.get("name")
    name = (
        raw_name.strip()
        if isinstance(raw_name, str) and raw_name.strip()
        else os.path.basename(os.path.normpath(skill_dir))
    )

    marker = get_object_spec_ref(frontmatter)
    if marker is None:
        return _implicit_definition(skill_dir, name, frontmatter, md_path)

    closure: set[str] = {os.path.abspath(md_path)}
    manifest_path = resolver.resolve_in_root(
        skill_dir, marker, location="metadata.uag-object-spec", what="object manifest"
    )
    if manifest_path is None:
        return None
    closure.add(os.path.abspath(manifest_path))
    manifest = resolver.load_json_file(
        manifest_path,
        max_bytes=MAX_MANIFEST_BYTES,
        location="uag-object-spec",
        what="object manifest",
    )
    if manifest is None:
        return None
    if not isinstance(manifest, dict):
        resolver.error(
            "manifest_not_an_object", "object manifest must be a JSON object"
        )
        return None

    # Structural validation of the manifest itself.
    structural_errors = sorted(
        jsonschema.Draft202012Validator(MANIFEST_SCHEMA).iter_errors(manifest),
        key=lambda e: list(e.path),
    )
    for err in structural_errors:
        loc = ".".join(str(p) for p in err.absolute_path) or "manifest"
        resolver.error("manifest_structure_invalid", err.message, loc)
    if structural_errors:
        return None

    # -- parent definition --
    parent: Optional[ResolvedObjectDefinition] = None
    extends = manifest.get("extends")
    if isinstance(extends, str) and extends:
        parent_dir = resolver.resolve_skill_dir(extends, location="extends")
        if parent_dir is None:
            return None
        parent = _resolve_definition(resolver, parent_dir, chain)
        if parent is None:
            return None
        closure.update(parent.definition_files)

    methods = _resolve_methods(
        resolver, skill_dir, name, manifest, parent, closure=closure
    )
    if methods is None:
        return None

    state_schema, state_initial, state_validation, state_path = _resolve_state(
        resolver, skill_dir, manifest, parent, closure=closure
    )

    implements = tuple(manifest.get("implements") or ())
    _check_interfaces(resolver, implements, methods, closure=closure)

    for rel in manifest.get("definition_files") or ():
        path = resolver.resolve_in_root(
            skill_dir, rel, location="definition_files", what="definition file"
        )
        if path is not None:
            if not os.path.isfile(path):
                resolver.error(
                    "file_not_found",
                    f"definition file not found: {path}",
                    "definition_files",
                )
            else:
                closure.add(os.path.abspath(path))

    if len(closure) > MAX_CLOSURE_FILES:
        resolver.error(
            "definition_closure_too_large",
            f"definition closure exceeds {MAX_CLOSURE_FILES} files",
        )
    total_bytes = 0
    for path in closure:
        try:
            total_bytes += os.path.getsize(path)
        except OSError:
            continue
    if total_bytes > MAX_CLOSURE_BYTES:
        resolver.error(
            "definition_closure_too_large",
            f"definition closure exceeds {MAX_CLOSURE_BYTES} bytes",
        )

    declared_tools = set(parent.declared_tools) if parent else set()
    for method in methods.values():
        declared_tools.update(method.tools)

    return ResolvedObjectDefinition(
        name=name,
        skill_dir=os.path.abspath(skill_dir),
        manifest_path=manifest_path,
        implicit=False,
        extends=extends if isinstance(extends, str) else None,
        implements=implements,
        methods=methods,
        state_schema=state_schema,
        state_initial=state_initial,
        declared_tools=tuple(sorted(declared_tools)),
        definition_files=tuple(sorted(closure)),
        state_schema_validation=state_validation,
        state_schema_path=state_path,
    )


def _resolve_methods(
    resolver: _Resolver,
    skill_dir: str,
    skill_name: str,
    manifest: dict[str, Any],
    parent: Optional[ResolvedObjectDefinition],
    *,
    closure: set[str],
) -> Optional[dict[str, ResolvedMethod]]:
    inherited: dict[str, ResolvedMethod] = {}
    parent_private: set[str] = set()
    if parent is not None:
        for mname, method in parent.methods.items():
            if method.visibility == VISIBILITY_PRIVATE:
                # Private methods are not inherited (design 5.5).
                parent_private.add(mname)
            else:
                inherited[mname] = method
    merged: dict[str, ResolvedMethod] = dict(inherited)

    declared = manifest.get("methods") or {}
    for mname, raw in declared.items():
        decl = _load_declared_method(resolver, skill_dir, mname, raw, closure=closure)
        if decl is None:
            continue
        if mname in inherited:
            base = inherited[mname]
            merged[mname] = _apply_override(resolver, decl, base, skill_name)
        else:
            # Fresh method. A name matching a parent private method is a
            # separate method, not an override (design 5.5).
            merged[mname] = _fresh_method(resolver, decl, skill_name)
    _check_super_markers(resolver, merged)
    return merged


def _super_marker_count(text: str) -> int:
    """How many lines of a method body are exactly the ``{{super}}``
    marker (surrounding whitespace ignored)."""
    return sum(1 for line in text.splitlines() if line.strip() == SUPER_MARKER)


def _check_super_markers(
    resolver: _Resolver, methods: dict[str, ResolvedMethod]
) -> None:
    """Validate ``{{super}}`` markers along each prompt method's
    implementation chain (design 5.6): at most one marker per body,
    and a body may carry a marker only when a further ancestor
    implementation exists to splice in. The check walks the whole
    chain, so a marker in a middle ancestor with nothing above it is
    rejected even when validating a descendant."""
    for method in methods.values():
        if method.kind != "prompt" or method.source_path is None:
            continue
        chain = (method.source_path, *method.super_source_paths)
        location = f"methods.{method.name}.source"
        for depth, path in enumerate(chain):
            text = resolver.load_body_text(path)
            if text is None:
                continue
            count = _super_marker_count(text)
            if count > 1:
                resolver.error(
                    "super_marker_duplicate",
                    f"body of method '{method.name}' has {count} "
                    f"'{SUPER_MARKER}' lines; at most one is allowed: {path}",
                    location,
                )
            elif count == 1 and depth == len(chain) - 1:
                resolver.error(
                    "super_without_parent",
                    f"body of method '{method.name}' uses '{SUPER_MARKER}' "
                    f"but no parent implementation remains to splice in: "
                    f"{path}",
                    location,
                )


def _apply_override(
    resolver: _Resolver, decl: _DeclaredMethod, base: ResolvedMethod, skill_name: str
) -> ResolvedMethod:
    location = f"methods.{decl.name}"
    visibility = decl.visibility or base.visibility
    if decl.visibility is not None and decl.visibility != base.visibility:
        resolver.error(
            "visibility_change_on_override",
            f"override of '{decl.name}' must not change visibility "
            f"({base.visibility} -> {decl.visibility})",
            f"{location}.visibility",
        )

    input_schema, input_path = base.input_schema, base.input_schema_path
    if decl.input_schema_given:
        if base.input_schema is None:
            resolver.error(
                "override_schema_not_in_parent",
                f"override of '{decl.name}' declares an input_schema but the "
                "parent method has none (schemas cannot be attached here)",
                f"{location}.input_schema",
            )
        elif resolver.schema_identity(
            decl.input_schema, decl.input_schema_path
        ) != resolver.schema_identity(base.input_schema, base.input_schema_path):
            resolver.error(
                "override_io_schema_mismatch",
                f"override of '{decl.name}' must keep the parent's input_schema",
                f"{location}.input_schema",
            )
        else:
            input_schema, input_path = decl.input_schema, decl.input_schema_path

    output_schema, output_path = base.output_schema, base.output_schema_path
    if decl.output_schema_given:
        if base.output_schema is None:
            resolver.error(
                "override_schema_not_in_parent",
                f"override of '{decl.name}' declares an output_schema but the "
                "parent method has none (schemas cannot be attached here)",
                f"{location}.output_schema",
            )
        elif resolver.schema_identity(
            decl.output_schema, decl.output_schema_path
        ) != resolver.schema_identity(base.output_schema, base.output_schema_path):
            resolver.error(
                "override_io_schema_mismatch",
                f"override of '{decl.name}' must keep the parent's output_schema",
                f"{location}.output_schema",
            )
        else:
            output_schema, output_path = decl.output_schema, decl.output_schema_path

    resolved_kind = decl.kind or base.kind
    resolved_source_path = (
        decl.source_path if decl.source_path is not None else base.source_path
    )
    # Super chain (design 5.6): an override supplying its own source
    # chains to the base implementation first, then to the base's own
    # ancestors. An override without a source keeps the base body, so
    # it keeps the base's chain unchanged.
    super_source_paths: tuple[str, ...] = ()
    if resolved_kind == "prompt":
        if decl.source_path is not None:
            super_source_paths = tuple(
                path
                for path in (base.source_path, *base.super_source_paths)
                if path is not None
            )
        else:
            super_source_paths = tuple(base.super_source_paths)
    if resolved_kind == "prompt" and resolved_source_path is None:
        # The source requirement applies to the resolved method, not
        # only to the declaration that first introduced it: changing
        # a source-less method (e.g. a tool method) into a prompt
        # method must not produce a prompt method with no source,
        # which _fresh_method rejects for fresh declarations.
        resolver.error(
            "method_source_required",
            f"prompt method '{decl.name}' must declare source",
            f"{location}.source",
        )

    return ResolvedMethod(
        name=decl.name,
        description=(
            decl.description if decl.description is not None else base.description
        ),
        kind=resolved_kind,
        visibility=visibility,
        source_path=resolved_source_path,
        input_schema=input_schema,
        input_schema_path=input_path,
        output_schema=output_schema,
        output_schema_path=output_path,
        state_update_schema=(
            decl.state_update_schema
            if decl.state_update_schema_given
            else base.state_update_schema
        ),
        state_update_schema_path=(
            decl.state_update_schema_path
            if decl.state_update_schema_given
            else base.state_update_schema_path
        ),
        tools=decl.tools if decl.tools is not None else base.tools,
        defined_in=skill_name,
        implicit=False,
        target_skill=(
            decl.target_skill if decl.target_skill is not None else base.target_skill
        ),
        target_method=(
            decl.target_method if decl.target_method is not None else base.target_method
        ),
        super_source_paths=super_source_paths,
    )


def _fresh_method(
    resolver: _Resolver, decl: _DeclaredMethod, skill_name: str
) -> ResolvedMethod:
    location = f"methods.{decl.name}"
    kind = decl.kind or "prompt"
    # Design 5.1: input_schema / output_schema are mandatory for v1
    # methods (an override may omit them; a fresh declaration may not).
    if not decl.input_schema_given:
        resolver.error(
            "method_input_schema_required",
            f"method '{decl.name}' must declare input_schema",
            f"{location}.input_schema",
        )
    if not decl.output_schema_given:
        resolver.error(
            "method_output_schema_required",
            f"method '{decl.name}' must declare output_schema",
            f"{location}.output_schema",
        )
    if kind == "prompt" and decl.source_path is None:
        resolver.error(
            "method_source_required",
            f"prompt method '{decl.name}' must declare source",
            f"{location}.source",
        )
    return ResolvedMethod(
        name=decl.name,
        description=decl.description,
        kind=kind,
        visibility=decl.visibility or VISIBILITY_PUBLIC,
        source_path=decl.source_path,
        input_schema=decl.input_schema,
        input_schema_path=decl.input_schema_path,
        output_schema=decl.output_schema,
        output_schema_path=decl.output_schema_path,
        state_update_schema=decl.state_update_schema,
        state_update_schema_path=decl.state_update_schema_path,
        tools=decl.tools or (),
        defined_in=skill_name,
        implicit=False,
        target_skill=decl.target_skill,
        target_method=decl.target_method,
    )


def _declared_initial(block: dict[str, Any]) -> Any:
    """A state block's ``initial`` value: the empty object only when
    the key is absent. An explicitly supplied value is returned
    as-is, so a falsy non-object (``[]``, ``false``, ``0``) is
    checked and rejected instead of being silently replaced by
    ``{}`` and passing validation with different state."""
    return block["initial"] if "initial" in block else {}


def _resolve_state(
    resolver: _Resolver,
    skill_dir: str,
    manifest: dict[str, Any],
    parent: Optional[ResolvedObjectDefinition],
    *,
    closure: set[str],
) -> tuple[Any, dict[str, Any], Any, Optional[str]]:
    state_raw = manifest.get("state")
    parent_schema = parent.state_schema if parent is not None else None
    parent_validation = parent.state_schema_validation if parent is not None else None
    if parent_validation is None:
        parent_validation = parent_schema
    parent_path = parent.state_schema_path if parent is not None else None
    parent_initial: dict[str, Any] = dict(parent.state_initial) if parent else {}
    if state_raw is None:
        return parent_schema, parent_initial, parent_validation, parent_path
    if not isinstance(state_raw, dict):
        resolver.error("state_not_an_object", "state must be an object", "state")
        return parent_schema, parent_initial, parent_validation, parent_path

    has_add = isinstance(state_raw.get("add"), dict)
    if parent is None:
        if has_add:
            resolver.error(
                "state_add_without_parent",
                "state.add requires a parent definition (extends)",
                "state.add",
            )
            return None, {}, None, None
        schema, path, validation_schema = _load_state_schema(
            resolver, skill_dir, state_raw, location="state", closure=closure
        )
        initial = _declared_initial(state_raw)
        if not isinstance(initial, dict):
            resolver.error(
                "state_initial_not_an_object",
                "state.initial must be an object",
                "state.initial",
            )
            initial = {}
        if validation_schema is not None:
            _validate_initial_state(
                resolver, validation_schema, initial, location="state.initial"
            )
        return schema, initial, validation_schema, path

    if parent.implicit:
        # Against a plain base every child key is an addition; both the
        # plain form and the add form describe the child's own state.
        block = state_raw["add"] if has_add else state_raw
        location = "state.add" if has_add else "state"
        schema, path, validation_schema = _load_state_schema(
            resolver, skill_dir, block, location=location, closure=closure
        )
        initial = _declared_initial(block)
        if not isinstance(initial, dict):
            resolver.error(
                "state_initial_not_an_object",
                "state initial values must be an object",
                f"{location}.initial",
            )
            initial = {}
        if validation_schema is not None:
            _validate_initial_state(
                resolver, validation_schema, initial, location=f"{location}.initial"
            )
        return schema, initial, validation_schema, path

    # Manifest parent: the child may only add (design 5.5).
    if not has_add:
        resolver.error(
            "state_replacement_not_allowed",
            "a child with a manifest parent must declare state additions "
            "under state.add (parent state keys cannot be removed or retyped)",
            "state",
        )
        return parent_schema, parent_initial, parent_validation, parent_path
    add_block = state_raw["add"]
    add_schema, add_path, add_validation = _load_state_schema(
        resolver, skill_dir, add_block, location="state.add", closure=closure
    )
    # A parent schema that delegates to a local $ref must be resolved
    # to the referenced object schema before merging: additions
    # merged beside the reference would stay invisible to the
    # referenced schema's additionalProperties, so a valid addition
    # would fail initial-state validation (an inline parent accepts
    # the same addition).
    parent_schema, parent_path = resolver.resolve_state_schema_ref(
        parent_schema,
        parent_path,
        validation=False,
        location="state.add.schema",
    )
    # The validation copy sits in the same file as the as-written
    # parent schema, so its references resolve from the same base.
    parent_validation, _path = resolver.resolve_state_schema_ref(
        parent_validation,
        parent.state_schema_path if parent is not None else None,
        validation=True,
        location="state.add.schema",
    )
    parent_props = (
        set((parent_schema or {}).get("properties") or {})
        if isinstance(parent_schema, dict)
        else set()
    )
    add_props = (
        set((add_schema or {}).get("properties") or {})
        if isinstance(add_schema, dict)
        else set()
    )
    for key in sorted(add_props & parent_props):
        resolver.error(
            "state_key_redeclared",
            f"state key '{key}' already exists in the parent state schema; "
            "children may only add new keys (no removal or retype)",
            "state.add.schema",
        )
    _check_state_add_defs_ref_bindings(
        resolver,
        parent_schema,
        parent_path,
        add_schema,
        add_path,
        location="state.add.schema",
    )
    _check_state_add_anchor_collisions(
        resolver,
        parent_schema,
        parent_path,
        add_schema,
        add_path,
        location="state.add.schema",
    )
    merged_schema = _merge_state_schemas(
        parent_schema, add_schema, resolver=resolver, location="state.add.schema"
    )
    merged_validation = _merge_state_schemas(parent_validation, add_validation)
    # The merged schema's own home: a top-level $ref in the merged
    # document can only have come from the additions, so it resolves
    # against the additions file; anything else belongs to the
    # (resolved) parent schema.
    merged_path = (
        add_path
        if isinstance(merged_schema, dict) and "$ref" in merged_schema
        else parent_path
    )
    add_initial = _declared_initial(add_block)
    if not isinstance(add_initial, dict):
        resolver.error(
            "state_initial_not_an_object",
            "state.add.initial must be an object",
            "state.add.initial",
        )
        add_initial = {}
    merged_initial = dict(parent_initial)
    merged_initial.update(add_initial)
    if merged_validation is not None:
        _validate_initial_state(
            resolver, merged_validation, merged_initial, location="state.add.initial"
        )
    return merged_schema, merged_initial, merged_validation, merged_path


# ------------------------------
# Interfaces
# ------------------------------


def _check_interfaces(
    resolver: _Resolver,
    implements: tuple[str, ...],
    methods: dict[str, ResolvedMethod],
    *,
    closure: set[str],
) -> None:
    for ref in implements:
        location = f"implements[{ref}]"
        if ":" not in ref:
            resolver.error(
                "interface_ref_malformed",
                "interface reference must have the form <skill>:<relative path>",
                location,
            )
            continue
        skill_name, rel_path = ref.split(":", 1)
        owner_dir = resolver.resolve_skill_dir(skill_name, location=location)
        if owner_dir is None:
            continue
        interface_path = resolver.resolve_in_root(
            owner_dir, rel_path, location=location, what="interface file"
        )
        if interface_path is None:
            continue
        if not os.path.isfile(interface_path):
            resolver.error(
                "file_not_found",
                f"interface file not found: {interface_path}",
                location,
            )
            continue
        closure.add(os.path.abspath(interface_path))
        issue_count = len(resolver.issues)
        interface_doc = resolver.load_json_file(
            interface_path,
            max_bytes=MAX_MANIFEST_BYTES,
            location=location,
            what="interface file",
        )
        if not isinstance(interface_doc, dict):
            if interface_doc is not None or len(resolver.issues) == issue_count:
                # Also covers a JSON ``null`` interface file, which
                # loads without an error but declares nothing.
                resolver.error(
                    "interface_not_an_object",
                    "interface file must be a JSON object",
                    location,
                )
            continue
        if interface_doc.get("schema") != OBJECT_INTERFACE_SCHEMA_TAG:
            resolver.error(
                "interface_schema_tag_invalid",
                f"interface file must declare schema '{OBJECT_INTERFACE_SCHEMA_TAG}'",
                location,
            )
            continue
        interface_methods = interface_doc.get("methods")
        if not isinstance(interface_methods, dict):
            resolver.error(
                "interface_methods_missing",
                "interface file must declare methods",
                location,
            )
            continue
        interface_dir = os.path.dirname(interface_path)
        for mname, entry in interface_methods.items():
            _check_interface_method(
                resolver,
                entry,
                mname,
                methods,
                owner_dir=owner_dir,
                interface_dir=interface_dir,
                location=f"{location}.methods.{mname}",
                closure=closure,
            )


def _load_interface_schema(
    resolver: _Resolver,
    entry: dict[str, Any],
    field_name: str,
    *,
    owner_dir: str,
    interface_dir: str,
    location: str,
    closure: set[str],
) -> tuple[Any, Optional[str]]:
    value = entry.get(field_name)
    if not (isinstance(value, str) and value):
        resolver.error(
            "interface_schema_missing",
            f"interface method must declare {field_name}",
            f"{location}.{field_name}",
        )
        return None, None
    if value == VOID_SCHEMA_VALUE:
        return _void_schema_for(field_name), None
    # Interface schema paths are relative to the interface file's own
    # directory and must stay inside the owning skill's root.
    target = os.path.realpath(os.path.join(interface_dir, value))
    root_real = os.path.normcase(os.path.realpath(owner_dir))
    target_cmp = os.path.normcase(target)
    if target_cmp != root_real and not target_cmp.startswith(root_real + os.sep):
        resolver.error(
            "path_outside_skill_root",
            f"interface schema escapes the skill root: {value}",
            f"{location}.{field_name}",
        )
        return None, None
    if os.path.isabs(value) or ".." in value.replace("\\", "/").split("/"):
        resolver.error(
            "path_outside_skill_root",
            f"interface schema path must be relative without '..': {value}",
            f"{location}.{field_name}",
        )
        return None, None
    doc = resolver.load_schema_document(
        target,
        skill_root=owner_dir,
        location=f"{location}.{field_name}",
        closure=closure,
    )
    return doc, target


def _check_interface_method(
    resolver: _Resolver,
    entry: Any,
    mname: str,
    methods: dict[str, ResolvedMethod],
    *,
    owner_dir: str,
    interface_dir: str,
    location: str,
    closure: set[str],
) -> None:
    if not isinstance(entry, dict):
        resolver.error(
            "interface_method_not_an_object",
            "interface method must be an object",
            location,
        )
        return
    visibility = entry.get("visibility", VISIBILITY_PUBLIC)
    if visibility != VISIBILITY_PUBLIC:
        resolver.error(
            "interface_non_public_method",
            "interfaces may declare public methods only",
            f"{location}.visibility",
        )
        return
    input_schema, input_path = _load_interface_schema(
        resolver,
        entry,
        "input_schema",
        owner_dir=owner_dir,
        interface_dir=interface_dir,
        location=location,
        closure=closure,
    )
    output_schema, output_path = _load_interface_schema(
        resolver,
        entry,
        "output_schema",
        owner_dir=owner_dir,
        interface_dir=interface_dir,
        location=location,
        closure=closure,
    )
    target = methods.get(mname)
    if target is None or target.visibility != VISIBILITY_PUBLIC:
        resolver.error(
            "interface_method_missing",
            f"interface method '{mname}' is not provided as a public method",
            location,
        )
        return
    if input_schema is not None and resolver.schema_identity(
        input_schema, input_path
    ) != resolver.schema_identity(target.input_schema, target.input_schema_path):
        resolver.error(
            "interface_io_schema_mismatch",
            f"method '{mname}' input_schema does not match the interface",
            f"{location}.input_schema",
        )
    if output_schema is not None and resolver.schema_identity(
        output_schema, output_path
    ) != resolver.schema_identity(target.output_schema, target.output_schema_path):
        resolver.error(
            "interface_io_schema_mismatch",
            f"method '{mname}' output_schema does not match the interface",
            f"{location}.output_schema",
        )


# ------------------------------
# Composition checks (design 8, PR4)
# ------------------------------


def _composition_target_dir(
    resolver: _Resolver, name: str, *, location: str
) -> Optional[str]:
    """Resolve a composition target skill name to its directory.

    Mirrors :meth:`_Resolver.resolve_skill_dir`'s matching (the
    frontmatter ``name`` over the resolver's roots, duplicates by
    real path removed), but reports a missing target with the
    composition-specific code: a target that cannot be found makes
    the composing definition invalid (design 8)."""
    matches: list[str] = []
    seen: set[str] = set()
    for root in resolver.roots:
        for skill_dir in _iter_skill_dirs(root):
            try:
                fm = load_skill_frontmatter_only(skill_dir)
            except Exception:
                continue
            if fm.get("name") != name:
                continue
            key = os.path.normcase(os.path.realpath(skill_dir))
            if key in seen:
                continue
            seen.add(key)
            matches.append(os.path.abspath(skill_dir))
    if not matches:
        resolver.error(
            "composition_target_not_found",
            f"composition target skill '{name}' was not found in the " "skill roots",
            location,
        )
        return None
    if len(matches) > 1:
        resolver.error(
            "skill_name_ambiguous",
            f"skill name '{name}' matches multiple directories: " + ", ".join(matches),
            location,
        )
        return None
    return matches[0]


def _check_composition(resolver: _Resolver, root: ResolvedObjectDefinition) -> None:
    """Check the composition graph reachable from one definition
    (design 8, PR4).

    Every ``skill``-kind method's target must resolve to a skill
    that declares an object definition and has a ``public`` method
    of that name, and the graph must be acyclic (a skill targeting
    itself counts as a cycle). The walk runs only when the
    definition declares or inherits at least one ``skill``-kind
    method, so skills without composition validate exactly as
    before and unrelated skills are never resolved on their
    behalf."""
    if not any(m.kind == "skill" for m in root.methods.values()):
        return
    root_key = os.path.normcase(os.path.realpath(root.skill_dir))
    # Target definitions resolved during the walk, keyed by
    # directory: each is resolved at most once, so its own issues
    # are recorded at most once too.
    definitions: dict[str, Optional[ResolvedObjectDefinition]] = {root_key: root}
    visiting: list[str] = []
    done: set[str] = set()

    def visit(definition: ResolvedObjectDefinition, dir_key: str) -> None:
        visiting.append(dir_key)
        for method in definition.methods.values():
            if method.kind != "skill":
                continue
            location = f"methods.{method.name}.target"
            if method.target_skill is None or method.target_method is None:
                resolver.error(
                    "composition_target_not_found",
                    f"skill method '{method.name}' of skill "
                    f"'{definition.name}' declares no composition target",
                    location,
                )
                continue
            target_dir = _composition_target_dir(
                resolver, method.target_skill, location=location
            )
            if target_dir is None:
                continue
            target_key = os.path.normcase(os.path.realpath(target_dir))
            if target_key in visiting:
                resolver.error(
                    "composition_cycle",
                    f"composition cycle: method '{method.name}' of skill "
                    f"'{definition.name}' targets skill "
                    f"'{method.target_skill}', which is already on the "
                    "composition path",
                    location,
                )
                continue
            if target_key not in definitions:
                definitions[target_key] = _resolve_definition(resolver, target_dir, ())
            target_def = definitions[target_key]
            if target_def is None:
                # The target's own resolution already recorded why.
                continue
            if target_def.implicit:
                resolver.error(
                    "composition_target_not_found",
                    f"composition target skill '{method.target_skill}' "
                    "does not declare an object definition",
                    location,
                )
                continue
            target_method = target_def.methods.get(method.target_method)
            if target_method is None or target_method.visibility != VISIBILITY_PUBLIC:
                resolver.error(
                    "composition_target_method_invalid",
                    f"composition target method '{method.target_method}' "
                    f"of skill '{method.target_skill}' does not exist or "
                    "is not public",
                    location,
                )
                continue
            if target_key not in done:
                visit(target_def, target_key)
        visiting.pop()
        done.add(dir_key)

    visit(root, root_key)


# ------------------------------
# Public entry point
# ------------------------------


def validate_object_skill(
    skill_dir: str, *, roots: Optional[list[str]] = None
) -> ObjectSpecValidation:
    """Validate the object definition of one skill directory.

    Returns a structured result and never raises: skills without the
    ``metadata.uag-object-spec`` marker are reported with
    ``OBJECT_SPEC_NOT_DECLARED``; a declared but invalid definition is
    reported with ``OBJECT_SPEC_INVALID`` and per-issue details.
    """
    resolver = _Resolver(roots if roots is not None else get_default_skill_roots())
    try:
        return _validate_object_skill(skill_dir, resolver)
    except Exception as e:  # never leak into the legacy skill path
        return ObjectSpecValidation(
            declared=True,
            ok=False,
            error_code=ERROR_OBJECT_SPEC_INVALID,
            issues=[
                ObjectSpecIssue(
                    code="internal_error",
                    message=f"unexpected validation error: {e!r}",
                )
            ],
            definition=None,
        )


def _validate_object_skill(skill_dir: str, resolver: _Resolver) -> ObjectSpecValidation:
    skill_dir = os.path.abspath(skill_dir)
    try:
        frontmatter = load_skill_frontmatter_only(skill_dir)
    except Exception as e:
        return ObjectSpecValidation(
            declared=False,
            ok=False,
            error_code=None,
            issues=[
                ObjectSpecIssue(
                    code="skill_md_unreadable",
                    message=f"SKILL.md could not be loaded: {skill_dir}: {e}",
                )
            ],
            definition=None,
        )
    if get_object_spec_ref(frontmatter) is None:
        return ObjectSpecValidation(
            declared=False,
            ok=False,
            error_code=ERROR_OBJECT_SPEC_NOT_DECLARED,
            issues=[],
            definition=None,
        )
    definition = _resolve_definition(resolver, skill_dir, ())
    if definition is not None:
        _check_composition(resolver, definition)
    ok = definition is not None and not resolver.issues
    return ObjectSpecValidation(
        declared=True,
        ok=ok,
        error_code=None if ok else ERROR_OBJECT_SPEC_INVALID,
        issues=resolver.issues,
        definition=definition if ok else None,
    )
