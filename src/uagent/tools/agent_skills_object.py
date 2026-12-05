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
from typing import Any, Optional
from urllib.parse import unquote

from ..lazy_import import lazy_module
from .agent_skills_shared import (
    get_default_skill_roots,
    load_skill_doc,
    load_skill_frontmatter_only,
    safe_resolve_skill_relative_path,
    skill_md_path,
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


# Bounds for definition files and schema reference graphs (design 5.1/6.1:
# cycles and file sizes must be bounded).
MAX_MANIFEST_BYTES = 1_000_000
MAX_SCHEMA_BYTES = 1_000_000
MAX_CLOSURE_FILES = 512
MAX_CLOSURE_BYTES = 16_000_000

_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")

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


def _resolve_json_pointer(doc: Any, pointer: str) -> bool:
    """Return True when a JSON Pointer ('' or '/a/b') resolves in doc."""
    if pointer == "":
        return True
    cur = doc
    for raw_part in pointer.split("/")[1:]:
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return False
    return True


def _collect_anchors(doc: Any) -> set[str]:
    anchors: set[str] = set()
    stack = [doc]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            anchor = node.get("$anchor")
            if isinstance(anchor, str):
                anchors.add(anchor)
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return anchors


# ------------------------------
# Resolver
# ------------------------------


class _Resolver:
    """Stateful helper for one validate_object_skill call tree."""

    def __init__(self, roots: list[str]) -> None:
        self.roots = roots
        self.issues: list[ObjectSpecIssue] = []
        self._name_cache: dict[str, list[str]] = {}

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
        doc = self.load_json_file(
            path, max_bytes=MAX_SCHEMA_BYTES, location=location, what="schema file"
        )
        if doc is None:
            return None
        if not isinstance(doc, (dict, bool)):
            self.error(
                "schema_not_a_schema",
                f"schema file must contain a JSON object or boolean: {path}",
                location,
            )
            return None
        closure.add(os.path.abspath(path))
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
            ref = node.get("$ref")
            if isinstance(ref, str):
                self._check_one_ref(
                    ref,
                    root_doc=root_doc,
                    current_file=current_file,
                    skill_root=skill_root,
                    location=location,
                    closure=closure,
                    visited=visited,
                )
            id_value = node.get("$id")
            if isinstance(id_value, str) and (
                _SCHEME_RE.match(id_value) or id_value.startswith("/")
            ):
                self.error(
                    "schema_external_id",
                    f"$id must not be an absolute URI: {id_value}",
                    location,
                )
            for value in node.values():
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
    ) -> None:
        if ref.startswith("#"):
            fragment = unquote(ref[1:])
            if fragment == "" or fragment.startswith("/"):
                if not _resolve_json_pointer(root_doc, fragment):
                    self.error(
                        "schema_ref_unresolved",
                        f"$ref fragment does not resolve: {ref}",
                        location,
                    )
            elif fragment not in _collect_anchors(root_doc):
                self.error(
                    "schema_ref_unresolved",
                    f"$ref anchor does not resolve: {ref}",
                    location,
                )
            return
        if _SCHEME_RE.match(ref) or ref.startswith("/") or ref.startswith("\\"):
            self.error(
                "schema_ref_external",
                f"$ref must be local to the skill root: {ref}",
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
                f"$ref escapes the skill root: {ref}",
                location,
            )
            return
        closure.add(os.path.abspath(target))
        key = os.path.normcase(target)
        if key in visited:
            return
        visited.add(key)
        doc = self.load_json_file(
            target, max_bytes=MAX_SCHEMA_BYTES, location=location, what="schema file"
        )
        if doc is None:
            return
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
            fragment = unquote(fragment_raw)
            if fragment.startswith("/") and not _resolve_json_pointer(doc, fragment):
                self.error(
                    "schema_ref_unresolved",
                    f"$ref fragment does not resolve: {ref}",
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
    tools: Optional[tuple[str, ...]] = None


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
            decl.state_update_schema = doc
            decl.state_update_schema_path = path
    return decl


# ------------------------------
# State schema merging
# ------------------------------


def _merge_state_schemas(parent: Any, additions: Any) -> Any:
    """Shallow-merge an additions schema over the parent state schema."""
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
        if key not in ("properties", "required"):
            merged[key] = value
    return merged


def _validate_initial_state(
    resolver: _Resolver, schema: Any, initial: dict[str, Any], *, location: str
) -> None:
    if not isinstance(schema, dict):
        return
    try:
        validator = jsonschema.Draft202012Validator(schema)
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
) -> Any:
    schema_ref = state_block.get("schema")
    if not (isinstance(schema_ref, str) and schema_ref):
        return None
    path = resolver.resolve_in_root(
        skill_dir, schema_ref, location=f"{location}.schema", what="state schema"
    )
    if path is None:
        return None
    return resolver.load_schema_document(
        path, skill_root=skill_dir, location=f"{location}.schema", closure=closure
    )


# ------------------------------
# Definition resolution
# ------------------------------


def _implicit_definition(
    skill_dir: str, name: str, frontmatter: dict[str, Any]
) -> ResolvedObjectDefinition:
    """The implicit definition of a plain skill used as a base (5.5):
    one public method ``run`` (the SKILL.md body), tools from
    allowed-tools, no state, no I/O schemas."""
    tools = _parse_allowed_tools(frontmatter)
    run = ResolvedMethod(
        name="run",
        description=None,
        kind="prompt",
        visibility=VISIBILITY_PUBLIC,
        source_path=os.path.abspath(skill_md_path(skill_dir)),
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
        definition_files=(os.path.abspath(skill_md_path(skill_dir)),),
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
        return _implicit_definition(skill_dir, name, frontmatter)

    closure: set[str] = {os.path.abspath(skill_md_path(skill_dir))}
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

    state_schema, state_initial = _resolve_state(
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
    return merged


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
        elif decl.input_schema != base.input_schema:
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
        elif decl.output_schema != base.output_schema:
            resolver.error(
                "override_io_schema_mismatch",
                f"override of '{decl.name}' must keep the parent's output_schema",
                f"{location}.output_schema",
            )
        else:
            output_schema, output_path = decl.output_schema, decl.output_schema_path

    return ResolvedMethod(
        name=decl.name,
        description=(
            decl.description if decl.description is not None else base.description
        ),
        kind=decl.kind or base.kind,
        visibility=visibility,
        source_path=(
            decl.source_path if decl.source_path is not None else base.source_path
        ),
        input_schema=input_schema,
        input_schema_path=input_path,
        output_schema=output_schema,
        output_schema_path=output_path,
        state_update_schema=(
            decl.state_update_schema
            if decl.state_update_schema_path is not None
            else base.state_update_schema
        ),
        state_update_schema_path=(
            decl.state_update_schema_path
            if decl.state_update_schema_path is not None
            else base.state_update_schema_path
        ),
        tools=decl.tools if decl.tools is not None else base.tools,
        defined_in=skill_name,
        implicit=False,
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
    )


def _resolve_state(
    resolver: _Resolver,
    skill_dir: str,
    manifest: dict[str, Any],
    parent: Optional[ResolvedObjectDefinition],
    *,
    closure: set[str],
) -> tuple[Any, dict[str, Any]]:
    state_raw = manifest.get("state")
    parent_schema = parent.state_schema if parent is not None else None
    parent_initial: dict[str, Any] = dict(parent.state_initial) if parent else {}
    if state_raw is None:
        return parent_schema, parent_initial
    if not isinstance(state_raw, dict):
        resolver.error("state_not_an_object", "state must be an object", "state")
        return parent_schema, parent_initial

    has_add = isinstance(state_raw.get("add"), dict)
    if parent is None:
        if has_add:
            resolver.error(
                "state_add_without_parent",
                "state.add requires a parent definition (extends)",
                "state.add",
            )
            return None, {}
        schema = _load_state_schema(
            resolver, skill_dir, state_raw, location="state", closure=closure
        )
        initial = state_raw.get("initial") or {}
        if not isinstance(initial, dict):
            resolver.error(
                "state_initial_not_an_object",
                "state.initial must be an object",
                "state.initial",
            )
            initial = {}
        if schema is not None:
            _validate_initial_state(resolver, schema, initial, location="state.initial")
        return schema, initial

    if parent.implicit:
        # Against a plain base every child key is an addition; both the
        # plain form and the add form describe the child's own state.
        block = state_raw["add"] if has_add else state_raw
        location = "state.add" if has_add else "state"
        schema = _load_state_schema(
            resolver, skill_dir, block, location=location, closure=closure
        )
        initial = block.get("initial") or {}
        if not isinstance(initial, dict):
            resolver.error(
                "state_initial_not_an_object",
                "state initial values must be an object",
                f"{location}.initial",
            )
            initial = {}
        if schema is not None:
            _validate_initial_state(
                resolver, schema, initial, location=f"{location}.initial"
            )
        return schema, initial

    # Manifest parent: the child may only add (design 5.5).
    if not has_add:
        resolver.error(
            "state_replacement_not_allowed",
            "a child with a manifest parent must declare state additions "
            "under state.add (parent state keys cannot be removed or retyped)",
            "state",
        )
        return parent_schema, parent_initial
    add_block = state_raw["add"]
    add_schema = _load_state_schema(
        resolver, skill_dir, add_block, location="state.add", closure=closure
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
    merged_schema = _merge_state_schemas(parent_schema, add_schema)
    add_initial = add_block.get("initial") or {}
    if not isinstance(add_initial, dict):
        resolver.error(
            "state_initial_not_an_object",
            "state.add.initial must be an object",
            "state.add.initial",
        )
        add_initial = {}
    merged_initial = dict(parent_initial)
    merged_initial.update(add_initial)
    if merged_schema is not None:
        _validate_initial_state(
            resolver, merged_schema, merged_initial, location="state.add.initial"
        )
    return merged_schema, merged_initial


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
        interface_doc = resolver.load_json_file(
            interface_path,
            max_bytes=MAX_MANIFEST_BYTES,
            location=location,
            what="interface file",
        )
        if not isinstance(interface_doc, dict):
            if interface_doc is not None:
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
) -> Any:
    value = entry.get(field_name)
    if not (isinstance(value, str) and value):
        resolver.error(
            "interface_schema_missing",
            f"interface method must declare {field_name}",
            f"{location}.{field_name}",
        )
        return None
    if value == VOID_SCHEMA_VALUE:
        return _void_schema_for(field_name)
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
        return None
    if os.path.isabs(value) or ".." in value.replace("\\", "/").split("/"):
        resolver.error(
            "path_outside_skill_root",
            f"interface schema path must be relative without '..': {value}",
            f"{location}.{field_name}",
        )
        return None
    return resolver.load_schema_document(
        target,
        skill_root=owner_dir,
        location=f"{location}.{field_name}",
        closure=closure,
    )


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
    input_schema = _load_interface_schema(
        resolver,
        entry,
        "input_schema",
        owner_dir=owner_dir,
        interface_dir=interface_dir,
        location=location,
        closure=closure,
    )
    output_schema = _load_interface_schema(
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
    if input_schema is not None and input_schema != target.input_schema:
        resolver.error(
            "interface_io_schema_mismatch",
            f"method '{mname}' input_schema does not match the interface",
            f"{location}.input_schema",
        )
    if output_schema is not None and output_schema != target.output_schema:
        resolver.error(
            "interface_io_schema_mismatch",
            f"method '{mname}' output_schema does not match the interface",
            f"{location}.output_schema",
        )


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
    ok = definition is not None and not resolver.issues
    return ObjectSpecValidation(
        declared=True,
        ok=ok,
        error_code=None if ok else ERROR_OBJECT_SPEC_INVALID,
        issues=resolver.issues,
        definition=definition if ok else None,
    )
