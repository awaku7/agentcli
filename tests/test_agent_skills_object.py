from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest


def _schema_text(
    properties: dict | None = None, *, required: list | None = None
) -> str:
    schema: dict = {"type": "object", "properties": properties or {}}
    if required:
        schema["required"] = required
    return json.dumps(schema)


def _method_files(
    tag: str, *, input_props: dict | None = None, output_props: dict | None = None
) -> dict:
    return {
        f"references/{tag}.input.schema.json": _schema_text(
            input_props or {"arg": {"type": "string"}}
        ),
        f"references/{tag}.output.schema.json": _schema_text(
            output_props or {"result": {"type": "string"}}
        ),
        f"references/{tag}.md": f"# {tag}\n",
    }


def _method(tag: str, **extra) -> dict:
    method = {
        "source": f"references/{tag}.md",
        "input_schema": f"references/{tag}.input.schema.json",
        "output_schema": f"references/{tag}.output.schema.json",
    }
    method.update(extra)
    return method


def _manifest(methods: dict | None = None, **extra) -> dict:
    manifest: dict = {"schema": "uag-object-skill/v1"}
    if methods is not None:
        manifest["methods"] = methods
    manifest.update(extra)
    return manifest


def _write_skill(
    root: Path,
    name: str,
    *,
    manifest: dict | None = None,
    manifest_text: str | None = None,
    marker: bool = True,
    marker_value: str = "uag-object.json",
    frontmatter_extra: str = "",
    body: str = "# Body\n",
    files: dict | None = None,
) -> Path:
    skill_dir = root / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    fm = f"---\nname: {name}\ndescription: test skill {name}\n"
    if marker:
        fm += f'metadata:\n  uag-object-spec: "{marker_value}"\n'
    fm += frontmatter_extra
    fm += f"---\n{body}"
    (skill_dir / "SKILL.md").write_text(fm, encoding="utf-8")
    if manifest_text is not None:
        (skill_dir / "uag-object.json").write_text(manifest_text, encoding="utf-8")
    elif manifest is not None:
        (skill_dir / "uag-object.json").write_text(
            json.dumps(manifest), encoding="utf-8"
        )
    for rel, text in (files or {}).items():
        path = skill_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return skill_dir


def _validate(skill_dir: Path, root: Path):
    from uagent.tools.agent_skills_object import validate_object_skill

    return validate_object_skill(str(skill_dir), roots=[str(root)])


def _codes(result) -> set:
    return {issue.code for issue in result.issues}


@pytest.fixture()
def skills_root(repo_tmp_path: Path) -> Path:
    root = repo_tmp_path / "skills"
    root.mkdir(parents=True, exist_ok=True)
    return root


# ------------------------------
# Opt-in and legacy compatibility
# ------------------------------


def test_object_spec_opt_in_only(skills_root: Path) -> None:
    from uagent.tools.agent_skills_object import ERROR_OBJECT_SPEC_NOT_DECLARED

    plain = _write_skill(skills_root, "plain-skill", marker=False)
    result = _validate(plain, skills_root)
    assert result.declared is False
    assert result.ok is False
    assert result.error_code == ERROR_OBJECT_SPEC_NOT_DECLARED
    assert result.definition is None

    marked = _write_skill(skills_root, "marked-skill", manifest=_manifest())
    result = _validate(marked, skills_root)
    assert result.declared is True
    assert result.ok is True
    assert result.error_code is None
    assert result.definition is not None


def test_object_spec_invalid_does_not_break_legacy_loading(skills_root: Path) -> None:
    from uagent.tools.agent_skills_object import ERROR_OBJECT_SPEC_INVALID
    from uagent.tools.skills_list_tool import run_tool as list_run_tool
    from uagent.tools.skills_load_tool import run_tool as load_run_tool

    skill_dir = _write_skill(
        skills_root, "broken-skill", manifest_text="{ this is not json"
    )
    result = _validate(skill_dir, skills_root)
    assert result.declared is True
    assert result.ok is False
    assert result.error_code == ERROR_OBJECT_SPEC_INVALID

    listed = json.loads(list_run_tool({"root_dir": str(skills_root)}))
    assert listed["ok"] is True
    entries = [s for s in listed["d"]["skills"] if s["name"] == "broken-skill"]
    assert entries and entries[0]["ok"] is True

    loaded = json.loads(load_run_tool({"skill_dir": str(skill_dir)}))
    assert loaded["ok"] is True
    assert "body_markdown" in loaded["d"]


def test_object_path_traversal_and_symlink_escape_denied(
    skills_root: Path, repo_tmp_path: Path
) -> None:
    # Manifest reference escaping the skill root.
    escaping = _write_skill(skills_root, "escape-skill", marker_value="../outside.json")
    result = _validate(escaping, skills_root)
    assert result.ok is False
    assert "path_outside_skill_root" in _codes(result)

    # Method source escaping the skill root.
    bad_source = _write_skill(
        skills_root,
        "bad-source-skill",
        manifest=_manifest({"m": _method("m", source="../escape.md")}),
        files=_method_files("m"),
    )
    result = _validate(bad_source, skills_root)
    assert result.ok is False
    assert "path_outside_skill_root" in _codes(result)

    # Symlinked source pointing outside the skill root.
    outside = repo_tmp_path / "outside.md"
    outside.write_text("# outside\n", encoding="utf-8")
    link_skill = _write_skill(
        skills_root,
        "link-skill",
        manifest=_manifest({"m": _method("m", source="references/link.md")}),
        files=_method_files("m"),
    )
    link_path = link_skill / "references" / "link.md"
    try:
        os.symlink(outside, link_path)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not available")
    result = _validate(link_skill, skills_root)
    assert result.ok is False
    assert "path_outside_skill_root" in _codes(result)


# ------------------------------
# Manifest-level validation
# ------------------------------


def test_object_method_input_output_schema_required(skills_root: Path) -> None:
    method = _method("m")
    del method["output_schema"]
    skill_dir = _write_skill(
        skills_root,
        "no-output-schema",
        manifest=_manifest({"m": method}),
        files=_method_files("m"),
    )
    result = _validate(skill_dir, skills_root)
    assert result.ok is False
    assert "method_output_schema_required" in _codes(result)


def test_object_initial_state_mismatch_rejected(skills_root: Path) -> None:
    skill_dir = _write_skill(
        skills_root,
        "bad-initial",
        manifest=_manifest(
            state={
                "schema": "references/state.schema.json",
                "initial": {"count": "not-a-number"},
            }
        ),
        files={
            "references/state.schema.json": _schema_text(
                {"count": {"type": "integer"}}, required=["count"]
            )
        },
    )
    result = _validate(skill_dir, skills_root)
    assert result.ok is False
    assert "initial_state_invalid" in _codes(result)


def test_object_malformed_state_schema_declaration_rejected(
    skills_root: Path,
) -> None:
    # A state.schema that is present but not a nonempty string path is
    # malformed, not absent: it must not silently skip schema loading
    # and initial-state validation.
    for name, bad_schema, initial in (
        ("bad-state-schema-number", 123, {"count": "not-a-number"}),
        ("bad-state-schema-bool", False, {}),
    ):
        skill_dir = _write_skill(
            skills_root,
            name,
            manifest=_manifest(state={"schema": bad_schema, "initial": initial}),
        )
        result = _validate(skill_dir, skills_root)
        assert result.ok is False
        assert "state_schema_not_a_path" in _codes(result)


def test_object_external_or_undeclared_reference_rejected(skills_root: Path) -> None:
    external = _write_skill(
        skills_root,
        "external-ref",
        manifest=_manifest({"m": _method("m")}),
        files={
            "references/m.input.schema.json": json.dumps(
                {
                    "type": "object",
                    "properties": {"a": {"$ref": "https://example.com/schema.json"}},
                }
            ),
            "references/m.output.schema.json": _schema_text(),
            "references/m.md": "# m\n",
        },
    )
    result = _validate(external, skills_root)
    assert result.ok is False
    assert "schema_ref_external" in _codes(result)

    escaping = _write_skill(
        skills_root,
        "escaping-ref",
        manifest=_manifest({"m": _method("m")}),
        files={
            "references/m.input.schema.json": json.dumps(
                {
                    "type": "object",
                    "properties": {"a": {"$ref": "../../outside.schema.json"}},
                }
            ),
            "references/m.output.schema.json": _schema_text(),
            "references/m.md": "# m\n",
        },
    )
    result = _validate(escaping, skills_root)
    assert result.ok is False
    assert "schema_ref_external" in _codes(result)


# ------------------------------
# Inheritance
# ------------------------------


def _parent_with_state(skills_root: Path, name: str = "state-parent") -> Path:
    return _write_skill(
        skills_root,
        name,
        manifest=_manifest(
            state={
                "schema": "references/state.schema.json",
                "initial": {"count": 0},
            }
        ),
        files={
            "references/state.schema.json": _schema_text(
                {"count": {"type": "integer"}}, required=["count"]
            )
        },
    )


def test_object_inheritance_chain_cycle_rejected(skills_root: Path) -> None:
    _write_skill(
        skills_root,
        "cycle-a",
        manifest=_manifest(extends="cycle-b"),
    )
    skill_b = _write_skill(
        skills_root,
        "cycle-b",
        manifest=_manifest(extends="cycle-a"),
    )
    result = _validate(skill_b, skills_root)
    assert result.ok is False
    assert "inheritance_cycle" in _codes(result)

    selfish = _write_skill(
        skills_root,
        "cycle-self",
        manifest=_manifest(extends="cycle-self"),
    )
    result = _validate(selfish, skills_root)
    assert result.ok is False
    assert "inheritance_cycle" in _codes(result)


def test_object_override_implementation_replaced(skills_root: Path) -> None:
    _write_skill(
        skills_root,
        "base-skill",
        manifest=_manifest({"verify": _method("verify")}),
        files=_method_files("verify"),
    )
    child = _write_skill(
        skills_root,
        "child-skill",
        manifest=_manifest(
            {"verify": _method("verify", source="references/verify-strict.md")},
            extends="base-skill",
        ),
        files={
            **_method_files("verify"),
            "references/verify-strict.md": "# strict\n",
        },
    )
    result = _validate(child, skills_root)
    assert result.ok is True, result.issues
    method = result.definition.methods["verify"]
    assert method.source_path.endswith("verify-strict.md")
    assert method.defined_in == "child-skill"


def test_object_override_io_schema_mismatch_rejected(skills_root: Path) -> None:
    _write_skill(
        skills_root,
        "base-skill",
        manifest=_manifest({"verify": _method("verify")}),
        files=_method_files("verify"),
    )
    child = _write_skill(
        skills_root,
        "child-skill",
        manifest=_manifest({"verify": _method("verify")}, extends="base-skill"),
        files=_method_files("verify", output_props={"different": {"type": "integer"}}),
    )
    result = _validate(child, skills_root)
    assert result.ok is False
    assert "override_io_schema_mismatch" in _codes(result)


def test_object_override_kind_change_to_prompt_requires_source(
    skills_root: Path,
) -> None:
    _write_skill(
        skills_root,
        "tool-base",
        manifest=_manifest(
            {
                "work": {
                    "kind": "tool",
                    "input_schema": "references/work.input.schema.json",
                    "output_schema": "references/work.output.schema.json",
                }
            }
        ),
        files=_method_files("work"),
    )
    child = _write_skill(
        skills_root,
        "prompt-child",
        manifest=_manifest({"work": {"kind": "prompt"}}, extends="tool-base"),
    )
    result = _validate(child, skills_root)
    assert result.ok is False
    assert "method_source_required" in _codes(result)

    sourced_child = _write_skill(
        skills_root,
        "sourced-prompt-child",
        manifest=_manifest(
            {"work": {"kind": "prompt", "source": "references/work.md"}},
            extends="tool-base",
        ),
        files={"references/work.md": "# work\n"},
    )
    result = _validate(sourced_child, skills_root)
    assert result.ok is True, result.issues
    method = result.definition.methods["work"]
    assert method.kind == "prompt"
    assert method.source_path.endswith("work.md")


def test_object_void_schemas_accepted(skills_root: Path) -> None:
    skill = _write_skill(
        skills_root,
        "void-skill",
        manifest=_manifest(
            {
                "ping": {
                    "source": "references/ping.md",
                    "input_schema": "void",
                    "output_schema": "void",
                    "state_update_schema": "void",
                }
            }
        ),
        files={"references/ping.md": "# ping\n"},
    )
    result = _validate(skill, skills_root)
    assert result.ok is True
    assert result.definition is not None
    method = result.definition.methods["ping"]
    assert method.input_schema == {
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    }
    assert method.output_schema == {"type": "null"}
    assert method.state_update_schema == {
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    }


def test_object_void_override_identity(skills_root: Path) -> None:
    _write_skill(
        skills_root,
        "void-base",
        manifest=_manifest(
            {
                "ping": {
                    "source": "references/ping.md",
                    "input_schema": "void",
                    "output_schema": "void",
                }
            }
        ),
        files={"references/ping.md": "# ping\n"},
    )
    child_ok = _write_skill(
        skills_root,
        "void-child-ok",
        manifest=_manifest(
            {"ping": {"input_schema": "void", "output_schema": "void"}},
            extends="void-base",
        ),
    )
    assert _validate(child_ok, skills_root).ok is True
    child_bad = _write_skill(
        skills_root,
        "void-child-bad",
        manifest=_manifest({"ping": _method("ping")}, extends="void-base"),
        files=_method_files("ping"),
    )
    result = _validate(child_bad, skills_root)
    assert result.ok is False
    assert "override_io_schema_mismatch" in _codes(result)


def test_object_state_schema_addition_accepted(skills_root: Path) -> None:
    _parent_with_state(skills_root)
    child = _write_skill(
        skills_root,
        "state-child",
        manifest=_manifest(
            extends="state-parent",
            state={
                "add": {
                    "schema": "references/state-add.schema.json",
                    "initial": {"label": "x", "count": 5},
                }
            },
        ),
        files={
            "references/state-add.schema.json": _schema_text(
                {"label": {"type": "string"}}
            )
        },
    )
    result = _validate(child, skills_root)
    assert result.ok is True, result.issues
    assert result.definition.state_initial == {"count": 5, "label": "x"}
    props = result.definition.state_schema["properties"]
    assert set(props) == {"count", "label"}


def test_object_state_schema_key_removal_rejected(skills_root: Path) -> None:
    _parent_with_state(skills_root)
    child = _write_skill(
        skills_root,
        "state-remover",
        manifest=_manifest(
            extends="state-parent",
            state={
                "schema": "references/state.schema.json",
                "initial": {"other": 1},
            },
        ),
        files={
            "references/state.schema.json": _schema_text({"other": {"type": "integer"}})
        },
    )
    result = _validate(child, skills_root)
    assert result.ok is False
    assert "state_replacement_not_allowed" in _codes(result)


def test_object_state_schema_retype_rejected(skills_root: Path) -> None:
    _parent_with_state(skills_root)
    child = _write_skill(
        skills_root,
        "state-retyper",
        manifest=_manifest(
            extends="state-parent",
            state={
                "add": {
                    "schema": "references/state-add.schema.json",
                    "initial": {},
                }
            },
        ),
        files={
            "references/state-add.schema.json": _schema_text(
                {"count": {"type": "string"}}
            )
        },
    )
    result = _validate(child, skills_root)
    assert result.ok is False
    assert "state_key_redeclared" in _codes(result)


def _parent_with_fragment_ref_state(skills_root: Path) -> Path:
    return _write_skill(
        skills_root,
        "ref-fragment-parent",
        manifest=_manifest(
            state={
                "schema": "references/state.schema.json",
                "initial": {"count": 1},
            }
        ),
        files={
            # The state schema delegates to a fragment of base.json;
            # PR1 does not support fragment delegation (see the
            # rejection test below).
            "references/state.schema.json": json.dumps(
                {"$ref": "base.json#/$defs/state"}
            ),
            "references/base.json": json.dumps(
                {
                    "$defs": {
                        "state": {
                            "type": "object",
                            "properties": {"count": {"$ref": "#/$defs/value"}},
                            "required": ["count"],
                            "additionalProperties": False,
                        },
                        "value": {"type": "integer"},
                    }
                }
            ),
        },
    )


def test_object_state_fragment_ref_parent_rejected(skills_root: Path) -> None:
    # PR1 supports whole-document state schema delegation only: a
    # fragment reference is an explicit error, not a partial
    # extraction, however valid the fragment target is.
    _parent_with_fragment_ref_state(skills_root)
    child = _write_skill(
        skills_root,
        "ref-fragment-child",
        manifest=_manifest(
            extends="ref-fragment-parent",
            state={
                "add": {
                    "schema": "references/state-add.schema.json",
                    "initial": {"count": 1, "label": "x"},
                }
            },
        ),
        files={
            "references/state-add.schema.json": _schema_text(
                {"label": {"type": "string"}}
            )
        },
    )
    result = _validate(child, skills_root)
    assert result.ok is False
    assert "state_schema_ref_fragment_unsupported" in _codes(result)


def _parent_with_anchor_ref_state(skills_root: Path) -> Path:
    return _write_skill(
        skills_root,
        "ref-anchor-parent",
        manifest=_manifest(
            state={
                "schema": "references/state.schema.json",
                "initial": {"count": 1},
            }
        ),
        files={
            # The state schema delegates to a named anchor inside
            # base.json; an anchor is a fragment too.
            "references/state.schema.json": json.dumps({"$ref": "base.json#state"}),
            "references/base.json": json.dumps(
                {
                    "$defs": {
                        "state": {
                            "$anchor": "state",
                            "type": "object",
                            "properties": {"count": {"type": "integer"}},
                            "required": ["count"],
                            "additionalProperties": False,
                        }
                    }
                }
            ),
        },
    )


def test_object_state_anchor_ref_parent_rejected(skills_root: Path) -> None:
    # A named anchor delegation gets the same explicit PR1 error as
    # a JSON Pointer fragment (before the scope narrowing, the
    # pointer resolver silently returned the whole document and the
    # anchored contract vanished).
    _parent_with_anchor_ref_state(skills_root)
    child = _write_skill(
        skills_root,
        "ref-anchor-child",
        manifest=_manifest(
            extends="ref-anchor-parent",
            state={
                "add": {
                    "schema": "references/state-add.schema.json",
                    "initial": {"count": 1, "label": "x"},
                }
            },
        ),
        files={
            "references/state-add.schema.json": _schema_text(
                {"label": {"type": "string"}}
            )
        },
    )
    result = _validate(child, skills_root)
    assert result.ok is False
    assert "state_schema_ref_fragment_unsupported" in _codes(result)


def _parent_with_sibling_state(
    skills_root: Path,
    name: str,
    *,
    siblings: dict,
    base_extra: dict,
) -> Path:
    delegating = {"$ref": "base.json"}
    delegating.update(siblings)
    base = {
        "type": "object",
        "properties": {"count": {"type": "integer"}},
        "required": ["count"],
    }
    base.update(base_extra)
    return _write_skill(
        skills_root,
        name,
        manifest=_manifest(
            state={
                "schema": "references/state.schema.json",
                "initial": {"count": 1},
            }
        ),
        files={
            "references/state.schema.json": json.dumps(delegating),
            "references/base.json": json.dumps(base),
        },
    )


def _child_adding_label(skills_root: Path, name: str, parent: str, initial: dict):
    return _write_skill(
        skills_root,
        name,
        manifest=_manifest(
            extends=parent,
            state={
                "add": {
                    "schema": "references/state-add.schema.json",
                    "initial": initial,
                }
            },
        ),
        files={
            "references/state-add.schema.json": _schema_text(
                {"label": {"type": "string"}}
            )
        },
    )


def test_object_state_ref_sibling_conflict_rejected(skills_root: Path) -> None:
    # The sibling maxProperties beside the $ref and the target's own
    # maxProperties disagree: silently keeping the target's value
    # would weaken the inherited contract, so it is rejected.
    _parent_with_sibling_state(
        skills_root,
        "sibling-conflict-parent",
        siblings={"maxProperties": 1},
        base_extra={"maxProperties": 2},
    )
    child = _child_adding_label(
        skills_root,
        "sibling-conflict-child",
        "sibling-conflict-parent",
        {"count": 1, "label": "x"},
    )
    result = _validate(child, skills_root)
    assert result.ok is False
    assert "state_schema_ref_sibling_conflict" in _codes(result)


def test_object_state_ref_sibling_constraint_preserved(
    skills_root: Path,
) -> None:
    # A sibling keyword the target does not mention merges as today:
    # the parent's maxProperties: 1 still constrains the child.
    _parent_with_sibling_state(
        skills_root,
        "sibling-kept-parent",
        siblings={"maxProperties": 1},
        base_extra={},
    )
    too_many = _child_adding_label(
        skills_root,
        "sibling-kept-child-many",
        "sibling-kept-parent",
        {"count": 1, "label": "x"},
    )
    result = _validate(too_many, skills_root)
    assert result.ok is False
    assert "initial_state_invalid" in _codes(result)

    within = _child_adding_label(
        skills_root,
        "sibling-kept-child-one",
        "sibling-kept-parent",
        {"count": 1},
    )
    result = _validate(within, skills_root)
    assert result.ok is True, result.issues


def test_object_state_ref_sibling_identical_value_accepted(
    skills_root: Path,
) -> None:
    # The same value on both sides of the delegation is not a
    # conflict.
    _parent_with_sibling_state(
        skills_root,
        "sibling-same-parent",
        siblings={"maxProperties": 2},
        base_extra={"maxProperties": 2},
    )
    child = _child_adding_label(
        skills_root,
        "sibling-same-child",
        "sibling-same-parent",
        {"count": 1, "label": "x"},
    )
    result = _validate(child, skills_root)
    assert result.ok is True, result.issues


def test_object_state_ref_sibling_property_redefinition_rejected(
    skills_root: Path,
) -> None:
    # A sibling property that redefines one the referenced schema
    # already defines would silently overwrite it in the merge; that
    # is the same conflict as a keyword clash and is rejected too.
    _parent_with_sibling_state(
        skills_root,
        "sibling-prop-parent",
        siblings={"properties": {"count": {"type": "string"}}},
        base_extra={},
    )
    child = _child_adding_label(
        skills_root,
        "sibling-prop-child",
        "sibling-prop-parent",
        {"count": 1, "label": "x"},
    )
    result = _validate(child, skills_root)
    assert result.ok is False
    assert "state_schema_ref_sibling_conflict" in _codes(result)


def _parent_with_ref_sibling(
    skills_root: Path, name: str, *, target_in_subdir: bool
) -> Path:
    target_ref = "sub/base.json" if target_in_subdir else "base.json"
    files = {
        # Both the delegating schema and its target declare count as
        # {"$ref": "type.json"}; whether that text binds the same
        # file on both sides depends on the directories involved.
        "references/state.schema.json": json.dumps(
            {
                "$ref": target_ref,
                "properties": {"count": {"$ref": "type.json"}},
            }
        ),
        "references/type.json": json.dumps({"type": "string"}),
    }
    base = {
        "type": "object",
        "properties": {"count": {"$ref": "type.json"}},
        "additionalProperties": False,
    }
    if target_in_subdir:
        files["references/sub/base.json"] = json.dumps(base)
        files["references/sub/type.json"] = json.dumps({"type": "integer"})
    else:
        files["references/base.json"] = json.dumps(base)
    return _write_skill(
        skills_root,
        name,
        manifest=_manifest(
            state={
                "schema": "references/state.schema.json",
                "initial": {},
            }
        ),
        files=files,
    )


def test_object_state_ref_sibling_ref_across_directories_rejected(
    skills_root: Path,
) -> None:
    # The delegating schema sits in references/ and its target in
    # references/sub/; both write count as {"$ref": "type.json"},
    # but the sibling's text binds the string schema beside it while
    # the target's binds the integer schema in sub/. String
    # comparison would call the two definitions identical and let
    # the sibling's string property overwrite the target's integer
    # one in the merged validation schema, so the comparison itself
    # is rejected as unsupported in PR1.
    _parent_with_ref_sibling(
        skills_root, "ref-sibling-xdir-parent", target_in_subdir=True
    )
    child = _child_adding_label(
        skills_root,
        "ref-sibling-xdir-child",
        "ref-sibling-xdir-parent",
        {"count": "x", "label": "y"},
    )
    result = _validate(child, skills_root)
    assert result.ok is False
    assert "state_schema_ref_sibling_ref_unsupported" in _codes(result)


def test_object_state_ref_sibling_ref_same_directory_accepted(
    skills_root: Path,
) -> None:
    # Same directory on both sides: identical reference text binds
    # identically, so the canonical comparison stands and the
    # addition is accepted.
    _parent_with_ref_sibling(
        skills_root, "ref-sibling-samedir-parent", target_in_subdir=False
    )
    child = _child_adding_label(
        skills_root,
        "ref-sibling-samedir-child",
        "ref-sibling-samedir-parent",
        {"count": "x", "label": "y"},
    )
    result = _validate(child, skills_root)
    assert result.ok is True, result.issues


def _anchor_delegation_parent(
    skills_root: Path,
    name: str,
    *,
    ref: str,
    siblings: dict,
    base: dict,
    base_file: str,
) -> Path:
    delegating = {"$ref": ref}
    delegating.update(siblings)
    return _write_skill(
        skills_root,
        name,
        manifest=_manifest(
            state={
                "schema": "references/state.schema.json",
                "initial": {"count": 1},
            }
        ),
        files={
            "references/state.schema.json": json.dumps(delegating),
            base_file: json.dumps(base),
        },
    )


def test_object_state_ref_anchor_collision_rejected(skills_root: Path) -> None:
    # The referenced schema anchors an integer definition as
    # "value"; the delegating document carries a sibling $defs entry
    # anchoring a string definition under a different entry name.
    # The per-name sibling check cannot see the collision, and the
    # delegation merge would combine both anchored entries into one
    # document, where #value binds a single definition: the child's
    # label, declared against the string contract via #value, would
    # be validated against the integer one instead. The collision is
    # a definition conflict.
    _anchor_delegation_parent(
        skills_root,
        "ref-anchor-collide-parent",
        ref="base.json",
        siblings={"$defs": {"text_value": {"type": "string", "$anchor": "value"}}},
        base={
            "type": "object",
            "properties": {"count": {"type": "integer"}},
            "required": ["count"],
            "$defs": {"int_value": {"type": "integer", "$anchor": "value"}},
        },
        base_file="references/base.json",
    )
    child = _write_skill(
        skills_root,
        "ref-anchor-collide-child",
        manifest=_manifest(
            extends="ref-anchor-collide-parent",
            state={
                "add": {
                    "schema": "references/state-add.schema.json",
                    "initial": {"count": 1, "label": 2},
                }
            },
        ),
        files={
            "references/state-add.schema.json": json.dumps(
                {
                    "type": "object",
                    "properties": {"label": {"$ref": "#value"}},
                }
            )
        },
    )
    result = _validate(child, skills_root)
    assert result.ok is False
    assert "state_schema_definition_conflict" in _codes(result)


def test_object_state_ref_anchor_identical_accepted(skills_root: Path) -> None:
    # The same anchor name on a canonically identical subschema on
    # both sides of the delegation is the same definition under
    # another entry name: it merges fine.
    _anchor_delegation_parent(
        skills_root,
        "ref-anchor-same-parent",
        ref="base.json",
        siblings={"$defs": {"other_value": {"type": "integer", "$anchor": "value"}}},
        base={
            "type": "object",
            "properties": {"count": {"type": "integer"}},
            "required": ["count"],
            "$defs": {"int_value": {"type": "integer", "$anchor": "value"}},
        },
        base_file="references/base.json",
    )
    child = _child_adding_label(
        skills_root,
        "ref-anchor-same-child",
        "ref-anchor-same-parent",
        {"count": 1, "label": "x"},
    )
    result = _validate(child, skills_root)
    assert result.ok is True, result.issues


def test_object_state_ref_anchor_ref_across_directories_rejected(
    skills_root: Path,
) -> None:
    # The delegating document anchors a $defs entry as "value" with
    # {"$ref": "type.json"} and the referenced schema in a
    # subdirectory anchors a differently named entry with the
    # canonically identical text, but type.json beside each binds a
    # different contract (integer beside the delegating document,
    # string beside the referenced one), so the text comparison
    # cannot prove the anchored definitions identical. The anchor
    # check rejects the comparison itself as a definition conflict.
    _write_skill(
        skills_root,
        "ref-anchor-bind-parent",
        manifest=_manifest(
            state={
                "schema": "references/state.schema.json",
                "initial": {"count": 1},
            }
        ),
        files={
            "references/state.schema.json": json.dumps(
                {
                    "$ref": "sub/base.json",
                    "$defs": {"text_value": {"$anchor": "value", "$ref": "type.json"}},
                }
            ),
            "references/type.json": json.dumps({"type": "integer"}),
            "references/sub/base.json": json.dumps(
                {
                    "type": "object",
                    "properties": {"count": {"type": "integer"}},
                    "required": ["count"],
                    "$defs": {"num_value": {"$anchor": "value", "$ref": "type.json"}},
                }
            ),
            "references/sub/type.json": json.dumps({"type": "string"}),
        },
    )
    child = _child_adding_label(
        skills_root,
        "ref-anchor-bind-child",
        "ref-anchor-bind-parent",
        {"count": 1, "label": "x"},
    )
    result = _validate(child, skills_root)
    assert result.ok is False
    assert "state_schema_definition_conflict" in _codes(result)


# ------------------------------
# Plain (manifest-less) base skills
# ------------------------------


def _plain_parent(skills_root: Path, name: str = "plain-base") -> Path:
    return _write_skill(
        skills_root,
        name,
        marker=False,
        frontmatter_extra='allowed-tools: "git_ops run_tests"\n',
        body="# Plain base instructions\n",
    )


def test_object_plain_skill_base_run_inherited(skills_root: Path) -> None:
    _plain_parent(skills_root)
    child = _write_skill(
        skills_root,
        "plain-child",
        manifest=_manifest({"extra": _method("extra")}, extends="plain-base"),
        files=_method_files("extra"),
    )
    result = _validate(child, skills_root)
    assert result.ok is True, result.issues
    run = result.definition.methods["run"]
    assert run.implicit is True
    assert run.visibility == "public"
    assert run.tools == ("git_ops", "run_tests")
    assert "extra" in result.definition.methods


def test_object_plain_skill_base_run_override_accepted(skills_root: Path) -> None:
    _plain_parent(skills_root)
    child = _write_skill(
        skills_root,
        "plain-child",
        manifest=_manifest(
            {"run": {"source": "references/run.md", "tools": ["git_ops"]}},
            extends="plain-base",
        ),
        files={"references/run.md": "# child run\n"},
    )
    result = _validate(child, skills_root)
    assert result.ok is True, result.issues
    run = result.definition.methods["run"]
    assert run.source_path.endswith("run.md")
    assert run.defined_in == "plain-child"


def test_object_plain_skill_base_run_schema_rejected(skills_root: Path) -> None:
    _plain_parent(skills_root)
    child = _write_skill(
        skills_root,
        "plain-child",
        manifest=_manifest({"run": _method("run")}, extends="plain-base"),
        files=_method_files("run"),
    )
    result = _validate(child, skills_root)
    assert result.ok is False
    assert "override_schema_not_in_parent" in _codes(result)


def test_object_plain_skill_base_state_addition_accepted(skills_root: Path) -> None:
    _plain_parent(skills_root)
    child = _write_skill(
        skills_root,
        "plain-child",
        manifest=_manifest(
            extends="plain-base",
            state={
                "add": {
                    "schema": "references/state-add.schema.json",
                    "initial": {"step": 0},
                }
            },
        ),
        files={
            "references/state-add.schema.json": _schema_text(
                {"step": {"type": "integer"}}, required=["step"]
            )
        },
    )
    result = _validate(child, skills_root)
    assert result.ok is True, result.issues
    assert result.definition.state_initial == {"step": 0}


# ------------------------------
# Visibility
# ------------------------------


def _visibility_parent(skills_root: Path, name: str = "vis-parent") -> Path:
    methods = {
        "open": _method("open"),
        "helper": _method("helper", visibility="protected"),
        "secret": _method("secret", visibility="private"),
    }
    files: dict = {}
    for tag in ("open", "helper", "secret"):
        files.update(_method_files(tag))
    return _write_skill(skills_root, name, manifest=_manifest(methods), files=files)


def test_object_protected_method_overridable_by_child(skills_root: Path) -> None:
    _visibility_parent(skills_root)
    child = _write_skill(
        skills_root,
        "vis-child",
        manifest=_manifest(
            {"helper": {"source": "references/helper2.md"}}, extends="vis-parent"
        ),
        files={"references/helper2.md": "# child helper\n"},
    )
    result = _validate(child, skills_root)
    assert result.ok is True, result.issues
    helper = result.definition.methods["helper"]
    assert helper.visibility == "protected"
    assert helper.source_path.endswith("helper2.md")


def test_object_private_method_not_inherited(skills_root: Path) -> None:
    _visibility_parent(skills_root)
    child = _write_skill(
        skills_root, "vis-child", manifest=_manifest(extends="vis-parent")
    )
    result = _validate(child, skills_root)
    assert result.ok is True, result.issues
    assert "open" in result.definition.methods
    assert "helper" in result.definition.methods
    assert "secret" not in result.definition.methods


def test_object_private_name_redeclared_by_child_is_separate(
    skills_root: Path,
) -> None:
    _visibility_parent(skills_root)
    # The child declares its own "secret" with different schemas than the
    # parent's private one. Treated as a separate method (not an
    # override), so no schema-identity check applies.
    child = _write_skill(
        skills_root,
        "vis-child",
        manifest=_manifest({"secret": _method("secret")}, extends="vis-parent"),
        files=_method_files(
            "secret",
            input_props={"own": {"type": "integer"}},
            output_props={"own": {"type": "integer"}},
        ),
    )
    result = _validate(child, skills_root)
    assert result.ok is True, result.issues
    assert result.definition.methods["secret"].defined_in == "vis-child"


def test_object_visibility_change_on_override_rejected(skills_root: Path) -> None:
    _visibility_parent(skills_root)
    child = _write_skill(
        skills_root,
        "vis-child",
        manifest=_manifest(
            {"open": {"source": "references/open2.md", "visibility": "protected"}},
            extends="vis-parent",
        ),
        files={"references/open2.md": "# child open\n"},
    )
    result = _validate(child, skills_root)
    assert result.ok is False
    assert "visibility_change_on_override" in _codes(result)


# ------------------------------
# Interfaces
# ------------------------------

_IN_SCHEMA = _schema_text({"target": {"type": "string"}})
_OUT_SCHEMA = _schema_text({"summary": {"type": "string"}})


def _contracts_skill(
    skills_root: Path,
    interface_methods: dict,
    *,
    filename: str = "review.json",
) -> Path:
    files = {
        f"interfaces/{filename}": json.dumps(
            {"schema": "uag-object-interface/v1", "methods": interface_methods}
        )
    }
    for tag in {m for m in interface_methods}:
        files[f"interfaces/{tag}.input.schema.json"] = _IN_SCHEMA
        files[f"interfaces/{tag}.output.schema.json"] = _OUT_SCHEMA
    return _write_skill(skills_root, "contracts", marker=False, files=files)


def _iface_entry() -> dict:
    return {
        "input_schema": "analyze.input.schema.json",
        "output_schema": "analyze.output.schema.json",
    }


def _implementer(
    skills_root: Path, name: str, methods: dict, implements: list, files: dict
) -> Path:
    return _write_skill(
        skills_root,
        name,
        manifest=_manifest(methods, implements=implements),
        files=files,
    )


def _iface_method_files(tag: str) -> dict:
    return {
        f"references/{tag}.input.schema.json": _IN_SCHEMA,
        f"references/{tag}.output.schema.json": _OUT_SCHEMA,
        f"references/{tag}.md": f"# {tag}\n",
    }


def test_object_interface_missing_method_rejected(skills_root: Path) -> None:
    _contracts_skill(
        skills_root,
        {
            "analyze": {
                "input_schema": "analyze.input.schema.json",
                "output_schema": "analyze.output.schema.json",
            },
            "verify": {
                "input_schema": "verify.input.schema.json",
                "output_schema": "verify.output.schema.json",
            },
        },
    )
    impl = _implementer(
        skills_root,
        "impl-skill",
        {"analyze": _method("analyze")},
        ["contracts:interfaces/review.json"],
        _iface_method_files("analyze"),
    )
    result = _validate(impl, skills_root)
    assert result.ok is False
    assert "interface_method_missing" in _codes(result)


def test_object_interface_multiple_implements_accepted(skills_root: Path) -> None:
    _contracts_skill(skills_root, {"analyze": _iface_entry()}, filename="review.json")
    _contracts_skill(
        skills_root,
        {
            "verify": {
                "input_schema": "verify.input.schema.json",
                "output_schema": "verify.output.schema.json",
            }
        },
        filename="audit.json",
    )
    files = _iface_method_files("analyze")
    files.update(_iface_method_files("verify"))
    impl = _implementer(
        skills_root,
        "impl-skill",
        {"analyze": _method("analyze"), "verify": _method("verify")},
        ["contracts:interfaces/review.json", "contracts:interfaces/audit.json"],
        files,
    )
    result = _validate(impl, skills_root)
    assert result.ok is True, result.issues


def test_object_interface_non_public_method_rejected(skills_root: Path) -> None:
    entry = _iface_entry()
    entry["visibility"] = "protected"
    _contracts_skill(skills_root, {"analyze": entry})
    impl = _implementer(
        skills_root,
        "impl-skill",
        {"analyze": _method("analyze")},
        ["contracts:interfaces/review.json"],
        _iface_method_files("analyze"),
    )
    result = _validate(impl, skills_root)
    assert result.ok is False
    assert "interface_non_public_method" in _codes(result)


# ------------------------------
# Shipped worked examples
# ------------------------------


def test_shipped_vup_example_validates() -> None:
    from uagent.tools.agent_skills_object import validate_object_skill

    repo_root = Path(__file__).resolve().parents[1]
    example = repo_root / "skills" / "vup-build-release-whl"
    result = validate_object_skill(str(example), roots=[str(repo_root / "skills")])
    assert result.ok is True, result.issues
    assert set(result.definition.methods) == {
        "prepare",
        "bump",
        "push",
        "build",
        "publish",
        "verify",
    }
    assert result.definition.state_initial["completed_steps"] == []
    assert result.definition.state_initial["status"] == "in_progress"
    # The changelog is updated unless the user asks to skip it.
    assert result.definition.state_initial["changelog_skipped"] is False


def test_shipped_pr_watch_example_validates() -> None:
    from uagent.tools.agent_skills_object import validate_object_skill

    repo_root = Path(__file__).resolve().parents[1]
    example = repo_root / "skills" / "pr-watch"
    result = validate_object_skill(str(example), roots=[str(repo_root / "skills")])
    assert result.ok is True, result.issues
    assert set(result.definition.methods) == {
        "add_watch",
        "check",
        "handle_findings",
        "report",
    }
    # State is the watch-base state plus pr-watch's additions-only key.
    assert result.definition.state_initial == {"items": [], "prs": []}
    # report declares no state_update_schema (it must not mutate state).
    assert result.definition.methods["report"].state_update_schema_path is None
    assert result.definition.methods["check"].state_update_schema_path is not None
    # Inheritance: report comes from watch-base unchanged; add_watch is
    # overridden in pr-watch (its own source, with the base body as its
    # recorded super chain), and the check override replaces only the
    # implementation (its I/O schemas are the base's files, its source
    # is pr-watch's own).
    assert result.definition.methods["report"].defined_in == "watch-base"
    add_watch = result.definition.methods["add_watch"]
    assert add_watch.defined_in == "pr-watch"
    assert "pr-watch" in str(add_watch.source_path)
    assert any("watch-base" in str(p) for p in add_watch.super_source_paths)
    check = result.definition.methods["check"]
    assert check.defined_in == "pr-watch"
    assert "watch-base" in str(check.output_schema_path)
    assert "pr-watch" in str(check.source_path)


def test_shipped_watch_base_example_validates() -> None:
    from uagent.tools.agent_skills_object import validate_object_skill

    repo_root = Path(__file__).resolve().parents[1]
    example = repo_root / "skills" / "watch-base"
    result = validate_object_skill(str(example), roots=[str(repo_root / "skills")])
    assert result.ok is True, result.issues
    assert set(result.definition.methods) == {"add_watch", "check", "report"}
    assert result.definition.state_initial == {"items": []}
    # report declares no state_update_schema (it must not mutate state).
    assert result.definition.methods["report"].state_update_schema_path is None
    assert result.definition.methods["check"].state_update_schema_path is not None


def test_shipped_release_watch_example_validates() -> None:
    from uagent.tools.agent_skills_object import validate_object_skill

    repo_root = Path(__file__).resolve().parents[1]
    example = repo_root / "skills" / "release-watch"
    result = validate_object_skill(str(example), roots=[str(repo_root / "skills")])
    assert result.ok is True, result.issues
    assert set(result.definition.methods) == {"add_watch", "check", "report"}
    # State is the watch-base state plus release-watch's additions-only key.
    assert result.definition.state_initial == {"items": [], "releases": []}
    # check and add_watch are overridden; their I/O schemas stay the
    # base's files. report is inherited unchanged.
    assert result.definition.methods["add_watch"].defined_in == "release-watch"
    # add_watch declares its own state-update schema so re-registering
    # can invalidate the stale structured releases entry as well as
    # refreshing the items baseline.
    add_watch = result.definition.methods["add_watch"]
    assert add_watch.state_update_schema_path is not None
    assert "release-watch" in str(add_watch.state_update_schema_path)
    assert result.definition.methods["report"].defined_in == "watch-base"
    check = result.definition.methods["check"]
    assert check.defined_in == "release-watch"
    assert "watch-base" in str(check.output_schema_path)
    assert "release-watch" in str(check.source_path)


def test_shipped_mr_watch_example_validates() -> None:
    from uagent.tools.agent_skills_object import validate_object_skill

    repo_root = Path(__file__).resolve().parents[1]
    example = repo_root / "skills" / "mr-watch"
    result = validate_object_skill(str(example), roots=[str(repo_root / "skills")])
    assert result.ok is True, result.issues
    assert set(result.definition.methods) == {
        "add_watch",
        "check",
        "handle_findings",
        "report",
    }
    # The full chain's state: watch-base's items, pr-watch's prs (unused
    # here, kept by the additions-only rule), and mr-watch's mrs.
    assert result.definition.state_initial == {"items": [], "prs": [], "mrs": []}
    # report comes from watch-base through pr-watch unchanged;
    # add_watch is overridden in mr-watch itself (pr-watch's version is
    # GitHub-specific, so mr-watch replaces it instead of using super).
    assert result.definition.methods["add_watch"].defined_in == "mr-watch"
    assert result.definition.methods["report"].defined_in == "watch-base"
    # check and handle_findings are overridden in mr-watch: their
    # implementations are mr-watch's own, their I/O schemas stay the
    # inherited ones (check's from watch-base, handle_findings' from
    # pr-watch).
    check = result.definition.methods["check"]
    assert check.defined_in == "mr-watch"
    assert "watch-base" in str(check.output_schema_path)
    assert "mr-watch" in str(check.source_path)
    handle = result.definition.methods["handle_findings"]
    assert handle.defined_in == "mr-watch"
    assert "pr-watch" in str(handle.input_schema_path)
    assert "pr-watch" in str(handle.output_schema_path)
    assert "mr-watch" in str(handle.source_path)


# ------------------------------
# Reference discipline (Codex review rounds 1-2)
# ------------------------------


def test_object_dynamic_ref_follows_local_reference_policy(
    skills_root: Path,
) -> None:
    external = _write_skill(
        skills_root,
        "dyn-external",
        manifest=_manifest(
            state={
                "schema": "references/state.schema.json",
                "initial": {},
            }
        ),
        files={
            "references/state.schema.json": json.dumps(
                {
                    "type": "object",
                    "properties": {"a": {"$dynamicRef": "https://example.com/x.json"}},
                }
            )
        },
    )
    result = _validate(external, skills_root)
    assert result.ok is False
    assert "schema_ref_external" in _codes(result)

    local = _write_skill(
        skills_root,
        "dyn-local",
        manifest=_manifest(
            state={
                "schema": "references/state.schema.json",
                "initial": {"count": 3},
            }
        ),
        files={
            "references/state.schema.json": json.dumps(
                {
                    "type": "object",
                    "properties": {"count": {"$dynamicRef": "count.json"}},
                }
            ),
            "references/count.json": json.dumps({"type": "integer"}),
        },
    )
    result = _validate(local, skills_root)
    assert result.ok is True, result.issues


def test_object_empty_ref_resolves_to_current_document(
    skills_root: Path,
) -> None:
    files = _method_files("run")
    files["references/run.input.schema.json"] = json.dumps(
        {"type": "object", "properties": {"child": {"$ref": ""}}}
    )
    skill = _write_skill(
        skills_root,
        "empty-ref-skill",
        manifest=_manifest({"run": _method("run")}),
        files=files,
    )
    result = _validate(skill, skills_root)
    assert result.ok is True, result.issues


def test_object_initial_state_validated_through_local_ref(
    skills_root: Path,
) -> None:
    files = {
        "references/state.schema.json": json.dumps(
            {
                "type": "object",
                "properties": {"count": {"$ref": "count.json"}},
            }
        ),
        "references/count.json": json.dumps({"type": "integer"}),
    }
    good = _write_skill(
        skills_root,
        "ref-initial-good",
        manifest=_manifest(
            state={
                "schema": "references/state.schema.json",
                "initial": {"count": 5},
            }
        ),
        files=files,
    )
    result = _validate(good, skills_root)
    assert result.ok is True, result.issues

    bad = _write_skill(
        skills_root,
        "ref-initial-bad",
        manifest=_manifest(
            state={
                "schema": "references/state.schema.json",
                "initial": {"count": "not-a-number"},
            }
        ),
        files=files,
    )
    result = _validate(bad, skills_root)
    assert result.ok is False
    assert "initial_state_invalid" in _codes(result)
    assert "state_schema_invalid" not in _codes(result)


def test_object_ref_fragment_checked_on_every_reference(skills_root: Path) -> None:
    skill_dir = _write_skill(
        skills_root,
        "frag-second-ref",
        manifest=_manifest({"m": _method("m")}),
        files={
            "references/m.input.schema.json": json.dumps(
                {
                    "allOf": [
                        {"$ref": "target.json"},
                        {"$ref": "target.json#/$defs/missing"},
                    ]
                }
            ),
            "references/target.json": "{}",
            "references/m.output.schema.json": _schema_text(),
            "references/m.md": "# m\n",
        },
    )
    result = _validate(skill_dir, skills_root)
    assert result.ok is False
    assert "schema_ref_unresolved" in _codes(result)


def test_object_referenced_non_schema_rejected(skills_root: Path) -> None:
    skill_dir = _write_skill(
        skills_root,
        "scalar-target",
        manifest=_manifest({"m": _method("m")}),
        files={
            "references/m.input.schema.json": json.dumps({"$ref": "target.json"}),
            "references/target.json": "42",
            "references/m.output.schema.json": _schema_text(),
            "references/m.md": "# m\n",
        },
    )
    result = _validate(skill_dir, skills_root)
    assert result.ok is False
    assert "schema_not_a_schema" in _codes(result)


def test_object_boolean_state_schema_validates_initial(skills_root: Path) -> None:
    impossible = _write_skill(
        skills_root,
        "bool-false-state",
        manifest=_manifest(
            state={"schema": "references/state.schema.json", "initial": {}}
        ),
        files={"references/state.schema.json": "false"},
    )
    result = _validate(impossible, skills_root)
    assert result.ok is False
    assert "initial_state_invalid" in _codes(result)

    anything = _write_skill(
        skills_root,
        "bool-true-state",
        manifest=_manifest(
            state={
                "schema": "references/state.schema.json",
                "initial": {"free": 1},
            }
        ),
        files={"references/state.schema.json": "true"},
    )
    result = _validate(anything, skills_root)
    assert result.ok is True, result.issues


def test_object_state_add_defs_conflict_rejected(skills_root: Path) -> None:
    _write_skill(
        skills_root,
        "defs-parent",
        manifest=_manifest(
            state={
                "schema": "references/state.schema.json",
                "initial": {"count": 0},
            }
        ),
        files={
            "references/state.schema.json": json.dumps(
                {
                    "type": "object",
                    "properties": {"count": {"$ref": "#/$defs/value"}},
                    "$defs": {"value": {"type": "integer"}},
                }
            )
        },
    )
    child = _write_skill(
        skills_root,
        "defs-child",
        manifest=_manifest(
            extends="defs-parent",
            state={
                "add": {
                    "schema": "references/add.schema.json",
                    "initial": {"label": "x"},
                }
            },
        ),
        files={
            "references/add.schema.json": json.dumps(
                {
                    "type": "object",
                    "properties": {"label": {"type": "string"}},
                    "$defs": {"value": {"type": "string"}},
                }
            )
        },
    )
    result = _validate(child, skills_root)
    assert result.ok is False
    assert "state_schema_definition_conflict" in _codes(result)

    # Adding a new $defs entry the parent does not define is fine.
    ok_child = _write_skill(
        skills_root,
        "defs-ok-child",
        manifest=_manifest(
            extends="defs-parent",
            state={
                "add": {
                    "schema": "references/add.schema.json",
                    "initial": {"label": "x"},
                }
            },
        ),
        files={
            "references/add.schema.json": json.dumps(
                {
                    "type": "object",
                    "properties": {"label": {"$ref": "#/$defs/text"}},
                    "$defs": {"text": {"type": "string"}},
                }
            )
        },
    )
    result = _validate(ok_child, skills_root)
    assert result.ok is True, result.issues


def test_object_state_add_defs_ref_across_directories_rejected(
    skills_root: Path,
) -> None:
    # Both state schemas define $defs.value as {"$ref": "type.json"}
    # with identical text, but they live in different skill
    # directories, so the text binds a different file on each side
    # (integer beside the parent, string beside the child). Text
    # comparison would call the definitions identical and the merged
    # schema would silently keep the parent's binding: the child's
    # label, declared against its own string contract, would be
    # validated against the parent's integer one and an integer
    # initial would pass. The comparison itself is rejected as a
    # definition conflict instead.
    _write_skill(
        skills_root,
        "defs-ref-parent",
        manifest=_manifest(
            state={
                "schema": "references/state.schema.json",
                "initial": {"count": 0},
            }
        ),
        files={
            "references/state.schema.json": json.dumps(
                {
                    "type": "object",
                    "properties": {"count": {"$ref": "#/$defs/value"}},
                    "required": ["count"],
                    "$defs": {"value": {"$ref": "type.json"}},
                }
            ),
            "references/type.json": json.dumps({"type": "integer"}),
        },
    )
    child = _write_skill(
        skills_root,
        "defs-ref-child",
        manifest=_manifest(
            extends="defs-ref-parent",
            state={
                "add": {
                    "schema": "references/add.schema.json",
                    "initial": {"label": 5},
                }
            },
        ),
        files={
            "references/add.schema.json": json.dumps(
                {
                    "type": "object",
                    "properties": {"label": {"$ref": "#/$defs/value"}},
                    "$defs": {"value": {"$ref": "type.json"}},
                }
            ),
            "references/type.json": json.dumps({"type": "string"}),
        },
    )
    result = _validate(child, skills_root)
    assert result.ok is False
    assert "state_schema_definition_conflict" in _codes(result)


def test_object_state_add_defs_ref_same_directory_accepted(
    skills_root: Path,
) -> None:
    # Same directory on both sides: the parent state schema file
    # sits in the nested child skill's references folder, beside
    # the child's own additions schema, so identical reference
    # text binds the same type.json and the text comparison stands.
    _write_skill(
        skills_root,
        "defs-ref-samedir-parent",
        manifest=_manifest(
            state={
                "schema": "defs-ref-samedir-child/references/parent-state.schema.json",
                "initial": {"count": 0},
            }
        ),
    )
    child = _write_skill(
        skills_root / "defs-ref-samedir-parent",
        "defs-ref-samedir-child",
        manifest=_manifest(
            extends="defs-ref-samedir-parent",
            state={
                "add": {
                    "schema": "references/add.schema.json",
                    "initial": {"label": 5},
                }
            },
        ),
        files={
            "references/parent-state.schema.json": json.dumps(
                {
                    "type": "object",
                    "properties": {"count": {"$ref": "#/$defs/value"}},
                    "required": ["count"],
                    "$defs": {"value": {"$ref": "type.json"}},
                }
            ),
            "references/add.schema.json": json.dumps(
                {
                    "type": "object",
                    "properties": {"label": {"$ref": "#/$defs/value"}},
                    "$defs": {"value": {"$ref": "type.json"}},
                }
            ),
            "references/type.json": json.dumps({"type": "integer"}),
        },
    )
    result = _validate(child, skills_root)
    assert result.ok is True, result.issues
    assert result.definition.state_initial == {"count": 0, "label": 5}


def _anchor_parent(skills_root: Path, name: str = "anchor-parent") -> None:
    _write_skill(
        skills_root,
        name,
        manifest=_manifest(
            state={
                "schema": "references/state.schema.json",
                "initial": {"count": 0},
            }
        ),
        files={
            "references/state.schema.json": json.dumps(
                {
                    "type": "object",
                    "properties": {"count": {"type": "integer"}},
                    "required": ["count"],
                    "$defs": {"int_value": {"type": "integer", "$anchor": "value"}},
                }
            )
        },
    )


def test_object_state_add_anchor_collision_rejected(skills_root: Path) -> None:
    # The parent anchors an integer definition as "value"; the child
    # adds a differently named string definition carrying the same
    # anchor and a property referencing #value. Merged into one
    # document, the child's reference would bind the parent's integer
    # definition, so the integer initial 2 would pass against the
    # child's own string contract. The collision is a definition
    # conflict instead.
    _anchor_parent(skills_root)
    child = _write_skill(
        skills_root,
        "anchor-child",
        manifest=_manifest(
            extends="anchor-parent",
            state={
                "add": {
                    "schema": "references/add.schema.json",
                    "initial": {"label": 2},
                }
            },
        ),
        files={
            "references/add.schema.json": json.dumps(
                {
                    "type": "object",
                    "properties": {"label": {"$ref": "#value"}},
                    "$defs": {"text_value": {"type": "string", "$anchor": "value"}},
                }
            )
        },
    )
    result = _validate(child, skills_root)
    assert result.ok is False
    assert "state_schema_definition_conflict" in _codes(result)


def test_object_state_add_anchor_identical_accepted(skills_root: Path) -> None:
    # The same anchor name on a canonically identical subschema is
    # the same definition under another entry name: it merges fine.
    _anchor_parent(skills_root)
    child = _write_skill(
        skills_root,
        "anchor-same-child",
        manifest=_manifest(
            extends="anchor-parent",
            state={
                "add": {
                    "schema": "references/add.schema.json",
                    "initial": {"label": 3},
                }
            },
        ),
        files={
            "references/add.schema.json": json.dumps(
                {
                    "type": "object",
                    "properties": {"label": {"$ref": "#value"}},
                    "$defs": {"other_value": {"type": "integer", "$anchor": "value"}},
                }
            )
        },
    )
    result = _validate(child, skills_root)
    assert result.ok is True, result.issues
    assert result.definition.state_initial == {"count": 0, "label": 3}


def test_object_state_add_anchor_ref_across_directories_rejected(
    skills_root: Path,
) -> None:
    # The parent anchors $defs.a as "value" with {"$ref": "type.json"}
    # and the child anchors a differently named $defs.b with the
    # canonically identical text, but the two schemas live in
    # different skill directories, so the reference binds a different
    # type.json on each side (integer beside the parent, string
    # beside the child). Text comparison would call the anchored
    # definitions identical and the merged schema would keep the
    # parent's binding: the child's label, declared against its own
    # string contract via #value, would be validated against the
    # parent's integer one and an integer initial would pass. The
    # differently named entries bypass the same-name $defs binding
    # check, so the anchor check rejects the comparison itself as a
    # definition conflict.
    _write_skill(
        skills_root,
        "anchor-ref-bind-parent",
        manifest=_manifest(
            state={
                "schema": "references/state.schema.json",
                "initial": {"count": 0},
            }
        ),
        files={
            "references/state.schema.json": json.dumps(
                {
                    "type": "object",
                    "properties": {"count": {"type": "integer"}},
                    "required": ["count"],
                    "$defs": {"a": {"$anchor": "value", "$ref": "type.json"}},
                }
            ),
            "references/type.json": json.dumps({"type": "integer"}),
        },
    )
    child = _write_skill(
        skills_root,
        "anchor-ref-bind-child",
        manifest=_manifest(
            extends="anchor-ref-bind-parent",
            state={
                "add": {
                    "schema": "references/add.schema.json",
                    "initial": {"label": 5},
                }
            },
        ),
        files={
            "references/add.schema.json": json.dumps(
                {
                    "type": "object",
                    "properties": {"label": {"$ref": "#value"}},
                    "$defs": {"b": {"$anchor": "value", "$ref": "type.json"}},
                }
            ),
            "references/type.json": json.dumps({"type": "string"}),
        },
    )
    result = _validate(child, skills_root)
    assert result.ok is False
    assert "state_schema_definition_conflict" in _codes(result)


def test_object_state_add_anchor_ref_same_directory_accepted(
    skills_root: Path,
) -> None:
    # Same directory on both sides: the parent state schema file
    # sits in the nested child skill's references folder, beside
    # the child's own additions schema, so the identical anchored
    # reference text binds the same type.json and the text
    # comparison stands.
    _write_skill(
        skills_root,
        "anchor-ref-samedir-parent",
        manifest=_manifest(
            state={
                "schema": "anchor-ref-samedir-child/references/parent-state.schema.json",
                "initial": {"count": 0},
            }
        ),
    )
    child = _write_skill(
        skills_root / "anchor-ref-samedir-parent",
        "anchor-ref-samedir-child",
        manifest=_manifest(
            extends="anchor-ref-samedir-parent",
            state={
                "add": {
                    "schema": "references/add.schema.json",
                    "initial": {"label": 5},
                }
            },
        ),
        files={
            "references/parent-state.schema.json": json.dumps(
                {
                    "type": "object",
                    "properties": {"count": {"type": "integer"}},
                    "required": ["count"],
                    "$defs": {"a": {"$anchor": "value", "$ref": "type.json"}},
                }
            ),
            "references/add.schema.json": json.dumps(
                {
                    "type": "object",
                    "properties": {"label": {"$ref": "#value"}},
                    "$defs": {"b": {"$anchor": "value", "$ref": "type.json"}},
                }
            ),
            "references/type.json": json.dumps({"type": "integer"}),
        },
    )
    result = _validate(child, skills_root)
    assert result.ok is True, result.issues
    assert result.definition.state_initial == {"count": 0, "label": 5}


def test_object_state_add_anchor_distinct_names_accepted(
    skills_root: Path,
) -> None:
    # Anchors declared under different names on the two sides do
    # not collide.
    _anchor_parent(skills_root)
    child = _write_skill(
        skills_root,
        "anchor-distinct-child",
        manifest=_manifest(
            extends="anchor-parent",
            state={
                "add": {
                    "schema": "references/add.schema.json",
                    "initial": {"label": "x"},
                }
            },
        ),
        files={
            "references/add.schema.json": json.dumps(
                {
                    "type": "object",
                    "properties": {"label": {"$ref": "#text"}},
                    "$defs": {"text_value": {"type": "string", "$anchor": "text"}},
                }
            )
        },
    )
    result = _validate(child, skills_root)
    assert result.ok is True, result.issues
    assert result.definition.state_initial == {"count": 0, "label": "x"}


def test_object_void_state_update_override_honoured(skills_root: Path) -> None:
    _write_skill(
        skills_root,
        "void-update-parent",
        manifest=_manifest(
            {
                "m": _method(
                    "m",
                    state_update_schema="references/m.state-update.schema.json",
                )
            }
        ),
        files={
            **_method_files("m"),
            "references/m.state-update.schema.json": _schema_text(
                {"count": {"type": "integer"}}
            ),
        },
    )
    child = _write_skill(
        skills_root,
        "void-update-child",
        manifest=_manifest(
            extends="void-update-parent",
            methods={"m": _method("m", state_update_schema="void")},
        ),
        files=_method_files("m"),
    )
    result = _validate(child, skills_root)
    assert result.ok is True, result.issues
    assert result.definition.methods["m"].state_update_schema == {
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    }
    assert result.definition.methods["m"].state_update_schema_path is None


def _ref_binding_parent(skills_root: Path, name: str, target_type: str) -> Path:
    return _write_skill(
        skills_root,
        name,
        manifest=_manifest({"m": _method("m")}),
        files={
            "references/m.input.schema.json": json.dumps({"$ref": "type.json"}),
            "references/type.json": json.dumps({"type": target_type}),
            "references/m.output.schema.json": _schema_text(),
            "references/m.md": "# m\n",
        },
    )


def test_object_override_ref_binding_identity(skills_root: Path) -> None:
    _ref_binding_parent(skills_root, "bind-parent", "integer")
    # Same $ref string, but the child's target declares a different
    # type: the contract changed and the override must be rejected.
    child = _write_skill(
        skills_root,
        "bind-child",
        manifest=_manifest(extends="bind-parent", methods={"m": _method("m")}),
        files={
            "references/m.input.schema.json": json.dumps({"$ref": "type.json"}),
            "references/type.json": json.dumps({"type": "string"}),
            "references/m.output.schema.json": _schema_text(),
            "references/m.md": "# m\n",
        },
    )
    result = _validate(child, skills_root)
    assert result.ok is False
    assert "override_io_schema_mismatch" in _codes(result)

    # Same $ref string and an identical target in the child's own
    # directory: the contract is the same and the override is accepted.
    ok_child = _write_skill(
        skills_root,
        "bind-ok-child",
        manifest=_manifest(extends="bind-parent", methods={"m": _method("m")}),
        files={
            "references/m.input.schema.json": json.dumps({"$ref": "type.json"}),
            "references/type.json": json.dumps({"type": "integer"}),
            "references/m.output.schema.json": _schema_text(),
            "references/m.md": "# m\n",
        },
    )
    result = _validate(ok_child, skills_root)
    assert result.ok is True, result.issues


def test_object_null_schema_file_rejected(skills_root: Path) -> None:
    method_null = _write_skill(
        skills_root,
        "null-method-schema",
        manifest=_manifest({"m": _method("m")}),
        files={
            "references/m.input.schema.json": "null",
            "references/m.output.schema.json": _schema_text(),
            "references/m.md": "# m\n",
        },
    )
    result = _validate(method_null, skills_root)
    assert result.ok is False
    assert "schema_not_a_schema" in _codes(result)

    state_null = _write_skill(
        skills_root,
        "null-state-schema",
        manifest=_manifest(
            state={"schema": "references/state.schema.json", "initial": {}}
        ),
        files={"references/state.schema.json": "null"},
    )
    result = _validate(state_null, skills_root)
    assert result.ok is False
    assert "schema_not_a_schema" in _codes(result)

    _write_skill(
        skills_root, "contracts", marker=False, files={"interfaces/review.json": "null"}
    )
    impl = _implementer(
        skills_root,
        "null-interface-impl",
        {"analyze": _method("analyze")},
        ["contracts:interfaces/review.json"],
        _iface_method_files("analyze"),
    )
    result = _validate(impl, skills_root)
    assert result.ok is False
    assert "interface_not_an_object" in _codes(result)


def test_object_schema_id_rejected(skills_root: Path) -> None:
    for name, id_value in (
        ("abs-id", "https://example.com/s.json"),
        ("rel-id", "sub/"),
    ):
        skill_dir = _write_skill(
            skills_root,
            name,
            manifest=_manifest(
                state={"schema": "references/state.schema.json", "initial": {}}
            ),
            files={
                "references/state.schema.json": json.dumps(
                    {"$id": id_value, "type": "object"}
                )
            },
        )
        result = _validate(skill_dir, skills_root)
        assert result.ok is False
        assert "schema_external_id" in _codes(result)


def test_object_literal_ref_in_data_values_accepted(skills_root: Path) -> None:
    skill_dir = _write_skill(
        skills_root,
        "literal-data",
        manifest=_manifest({"m": _method("m")}),
        files={
            "references/m.input.schema.json": json.dumps(
                {
                    "type": "object",
                    "properties": {
                        "a": {
                            "type": "object",
                            "default": {"$ref": "https://example.com/item"},
                        },
                        "b": {"const": {"$id": "https://example.com/x"}},
                        "c": {"enum": [{"$ref": "other.json"}]},
                    },
                }
            ),
            "references/m.output.schema.json": _schema_text(),
            "references/m.md": "# m\n",
        },
    )
    result = _validate(skill_dir, skills_root)
    assert result.ok is True, result.issues


def test_object_property_named_like_data_keyword_still_checked(
    skills_root: Path,
) -> None:
    external = _write_skill(
        skills_root,
        "prop-name-external",
        manifest=_manifest({"m": _method("m")}),
        files={
            "references/m.input.schema.json": json.dumps(
                {
                    "type": "object",
                    "properties": {
                        "default": {"$ref": "https://example.com/x"},
                        "enum": {"$ref": "https://example.com/y"},
                    },
                }
            ),
            "references/m.output.schema.json": _schema_text(),
            "references/m.md": "# m\n",
        },
    )
    result = _validate(external, skills_root)
    assert result.ok is False
    assert "schema_ref_external" in _codes(result)

    local = _write_skill(
        skills_root,
        "prop-name-local",
        manifest=_manifest({"m": _method("m")}),
        files={
            "references/m.input.schema.json": json.dumps(
                {
                    "type": "object",
                    "properties": {"default": {"$ref": "type.json"}},
                }
            ),
            "references/type.json": json.dumps({"type": "integer"}),
            "references/m.output.schema.json": _schema_text(),
            "references/m.md": "# m\n",
        },
    )
    result = _validate(local, skills_root)
    assert result.ok is True, result.issues
    assert any(
        path.endswith("type.json") for path in result.definition.definition_files
    )


def test_object_ref_fragment_target_must_be_a_schema(skills_root: Path) -> None:
    same_file = _write_skill(
        skills_root,
        "frag-data-target",
        manifest=_manifest({"m": _method("m")}),
        files={
            "references/m.input.schema.json": json.dumps(
                {"$defs": {"x": {"default": 42}}, "$ref": "#/$defs/x/default"}
            ),
            "references/m.output.schema.json": _schema_text(),
            "references/m.md": "# m\n",
        },
    )
    result = _validate(same_file, skills_root)
    assert result.ok is False
    assert "schema_ref_not_a_schema" in _codes(result)

    cross_file = _write_skill(
        skills_root,
        "frag-data-target-xfile",
        manifest=_manifest({"m": _method("m")}),
        files={
            "references/m.input.schema.json": json.dumps(
                {"$ref": "target.json#/properties/count/default"}
            ),
            "references/target.json": json.dumps(
                {"properties": {"count": {"type": "integer", "default": 7}}}
            ),
            "references/m.output.schema.json": _schema_text(),
            "references/m.md": "# m\n",
        },
    )
    result = _validate(cross_file, skills_root)
    assert result.ok is False
    assert "schema_ref_not_a_schema" in _codes(result)

    # A fragment pointing at a real subschema is accepted.
    good = _write_skill(
        skills_root,
        "frag-schema-target",
        manifest=_manifest({"m": _method("m")}),
        files={
            "references/m.input.schema.json": json.dumps(
                {"$ref": "target.json#/$defs/count"}
            ),
            "references/target.json": json.dumps(
                {"$defs": {"count": {"type": "integer"}}}
            ),
            "references/m.output.schema.json": _schema_text(),
            "references/m.md": "# m\n",
        },
    )
    result = _validate(good, skills_root)
    assert result.ok is True, result.issues


def test_object_override_bool_const_not_equal_to_number(skills_root: Path) -> None:
    _write_skill(
        skills_root,
        "bool-const-parent",
        manifest=_manifest({"m": _method("m")}),
        files={
            "references/m.input.schema.json": json.dumps({"const": True}),
            "references/m.output.schema.json": _schema_text(),
            "references/m.md": "# m\n",
        },
    )
    child = _write_skill(
        skills_root,
        "bool-const-child",
        manifest=_manifest(extends="bool-const-parent", methods={"m": _method("m")}),
        files={
            "references/m.input.schema.json": json.dumps({"const": 1}),
            "references/m.output.schema.json": _schema_text(),
            "references/m.md": "# m\n",
        },
    )
    result = _validate(child, skills_root)
    assert result.ok is False
    assert "override_io_schema_mismatch" in _codes(result)


def test_object_interface_ref_binding_identity(skills_root: Path) -> None:
    _write_skill(
        skills_root,
        "contracts",
        marker=False,
        files={
            "interfaces/review.json": json.dumps(
                {
                    "schema": "uag-object-interface/v1",
                    "methods": {
                        "analyze": {
                            "input_schema": "analyze.input.schema.json",
                            "output_schema": "analyze.output.schema.json",
                        }
                    },
                }
            ),
            "interfaces/analyze.input.schema.json": json.dumps({"$ref": "type.json"}),
            "interfaces/type.json": json.dumps({"type": "integer"}),
            "interfaces/analyze.output.schema.json": _OUT_SCHEMA,
        },
    )
    impl = _implementer(
        skills_root,
        "bind-impl",
        {"analyze": _method("analyze")},
        ["contracts:interfaces/review.json"],
        {
            "references/analyze.input.schema.json": json.dumps({"$ref": "type.json"}),
            "references/type.json": json.dumps({"type": "string"}),
            "references/analyze.output.schema.json": _OUT_SCHEMA,
            "references/analyze.md": "# analyze\n",
        },
    )
    result = _validate(impl, skills_root)
    assert result.ok is False
    assert "interface_io_schema_mismatch" in _codes(result)


# ------------------------------
# Round-6 review regressions
# ------------------------------


def test_object_explicit_non_object_initial_rejected(skills_root: Path) -> None:
    # Plain branch: an explicitly supplied falsy initial is validated
    # as-is, not silently replaced by {} (which would pass here,
    # because the schema has no required keys).
    for tag, bad_initial in (("list", []), ("false", False), ("zero", 0)):
        skill_dir = _write_skill(
            skills_root,
            f"falsy-initial-{tag}",
            manifest=_manifest(
                state={
                    "schema": "references/state.schema.json",
                    "initial": bad_initial,
                }
            ),
            files={
                "references/state.schema.json": _schema_text(
                    {"count": {"type": "integer"}}
                )
            },
        )
        result = _validate(skill_dir, skills_root)
        assert result.ok is False, tag
        assert "state_initial_not_an_object" in _codes(result), tag

    # Implicit-parent branch (plain form against a plain base).
    _plain_parent(skills_root)
    child = _write_skill(
        skills_root,
        "falsy-initial-plain-child",
        manifest=_manifest(
            extends="plain-base",
            state={
                "schema": "references/state.schema.json",
                "initial": [],
            },
        ),
        files={
            "references/state.schema.json": _schema_text({"step": {"type": "integer"}})
        },
    )
    result = _validate(child, skills_root)
    assert result.ok is False
    assert "state_initial_not_an_object" in _codes(result)

    # state.add branch.
    _parent_with_state(skills_root)
    add_child = _write_skill(
        skills_root,
        "falsy-initial-add-child",
        manifest=_manifest(
            extends="state-parent",
            state={
                "add": {
                    "schema": "references/state-add.schema.json",
                    "initial": 0,
                }
            },
        ),
        files={
            "references/state-add.schema.json": _schema_text(
                {"label": {"type": "string"}}
            )
        },
    )
    result = _validate(add_child, skills_root)
    assert result.ok is False
    assert "state_initial_not_an_object" in _codes(result)

    # An explicit empty object is preserved and validated: it fails
    # the required key instead of being skipped over.
    strict = _write_skill(
        skills_root,
        "empty-initial-validated",
        manifest=_manifest(
            state={
                "schema": "references/state.schema.json",
                "initial": {},
            }
        ),
        files={
            "references/state.schema.json": _schema_text(
                {"count": {"type": "integer"}}, required=["count"]
            )
        },
    )
    result = _validate(strict, skills_root)
    assert result.ok is False
    assert "initial_state_invalid" in _codes(result)


def test_object_skill_md_symlink_escape_denied(
    skills_root: Path, repo_tmp_path: Path
) -> None:
    # A marked skill whose SKILL.md is a symlink pointing outside
    # the skill directory: the escaped file must not be read into
    # the definition.
    outside = repo_tmp_path / "outside-skill.md"
    outside.write_text(
        "---\nname: linked-skill\ndescription: outside\n"
        'metadata:\n  uag-object-spec: "uag-object.json"\n---\n# Outside\n',
        encoding="utf-8",
    )
    skill_dir = skills_root / "linked-skill"
    skill_dir.mkdir(parents=True)
    (skill_dir / "uag-object.json").write_text(
        json.dumps(_manifest()), encoding="utf-8"
    )
    try:
        os.symlink(outside, skill_dir / "SKILL.md")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not available")
    result = _validate(skill_dir, skills_root)
    assert result.ok is False
    assert "path_outside_skill_root" in _codes(result)

    # The same for a plain skill used as an implicit base.
    outside_plain = repo_tmp_path / "outside-plain.md"
    outside_plain.write_text(
        "---\nname: linked-base\ndescription: outside plain\n---\n# Outside base\n",
        encoding="utf-8",
    )
    base_dir = skills_root / "linked-base"
    base_dir.mkdir(parents=True)
    try:
        os.symlink(outside_plain, base_dir / "SKILL.md")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not available")
    child = _write_skill(
        skills_root,
        "linked-base-child",
        manifest=_manifest({"extra": _method("extra")}, extends="linked-base"),
        files=_method_files("extra"),
    )
    result = _validate(child, skills_root)
    assert result.ok is False
    assert "path_outside_skill_root" in _codes(result)


_NODE_SCHEMA = json.dumps(
    {
        "type": "object",
        "properties": {
            "value": {"type": "integer"},
            "next": {"$ref": "node.json"},
        },
    }
)


def _recursive_skill_files(node_text: str) -> dict:
    return {
        "references/m.input.schema.json": json.dumps({"$ref": "node.json"}),
        "references/node.json": node_text,
        "references/m.output.schema.json": _schema_text(),
        "references/m.md": "# m\n",
    }


def test_object_recursive_schema_identity_location_independent(
    skills_root: Path,
) -> None:
    _write_skill(
        skills_root,
        "rec-parent",
        manifest=_manifest({"m": _method("m")}),
        files=_recursive_skill_files(_NODE_SCHEMA),
    )
    # Byte-identical recursive schemas stored in the child's own
    # directory: the override keeps the parent's contract, so it is
    # accepted (the cycle identity must not depend on file location).
    child = _write_skill(
        skills_root,
        "rec-child",
        manifest=_manifest(extends="rec-parent", methods={"m": _method("m")}),
        files=_recursive_skill_files(_NODE_SCHEMA),
    )
    result = _validate(child, skills_root)
    assert result.ok is True, result.issues

    # A genuinely different recursive schema is still rejected.
    different_node = json.dumps(
        {
            "type": "object",
            "properties": {
                "value": {"type": "string"},
                "next": {"$ref": "node.json"},
            },
        }
    )
    diff_child = _write_skill(
        skills_root,
        "rec-child-diff",
        manifest=_manifest(extends="rec-parent", methods={"m": _method("m")}),
        files=_recursive_skill_files(different_node),
    )
    result = _validate(diff_child, skills_root)
    assert result.ok is False
    assert "override_io_schema_mismatch" in _codes(result)


def test_object_ref_into_data_position_rejected(skills_root: Path) -> None:
    # The default value below is a schema-shaped object, so it passes
    # the "target is a schema" check -- but it sits in a data
    # position, which schema traversal never descends into, so its
    # own $ref would go unchecked. The reference is rejected instead.
    same_file = _write_skill(
        skills_root,
        "data-position-target",
        manifest=_manifest({"m": _method("m")}),
        files={
            "references/m.input.schema.json": json.dumps(
                {
                    "$defs": {
                        "x": {
                            "default": {
                                "type": "string",
                                "$ref": "unchecked.json",
                            }
                        }
                    },
                    "$ref": "#/$defs/x/default",
                }
            ),
            "references/m.output.schema.json": _schema_text(),
            "references/m.md": "# m\n",
        },
    )
    result = _validate(same_file, skills_root)
    assert result.ok is False
    assert "schema_ref_data_position" in _codes(result)

    cross_file = _write_skill(
        skills_root,
        "data-position-target-xfile",
        manifest=_manifest({"m": _method("m")}),
        files={
            "references/m.input.schema.json": json.dumps(
                {"$ref": "target.json#/properties/count/default"}
            ),
            "references/target.json": json.dumps(
                {
                    "properties": {
                        "count": {
                            "type": "integer",
                            "default": {"type": "string"},
                        }
                    }
                }
            ),
            "references/m.output.schema.json": _schema_text(),
            "references/m.md": "# m\n",
        },
    )
    result = _validate(cross_file, skills_root)
    assert result.ok is False
    assert "schema_ref_data_position" in _codes(result)

    # A property literally named "default" is a schema position and
    # stays accepted.
    good = _write_skill(
        skills_root,
        "data-position-named-property",
        manifest=_manifest({"m": _method("m")}),
        files={
            "references/m.input.schema.json": json.dumps(
                {"$ref": "target.json#/properties/default"}
            ),
            "references/target.json": json.dumps(
                {"properties": {"default": {"type": "string"}}}
            ),
            "references/m.output.schema.json": _schema_text(),
            "references/m.md": "# m\n",
        },
    )
    result = _validate(good, skills_root)
    assert result.ok is True, result.issues


# ------------------------------
# Identity memoization and referenced state schemas
# ------------------------------


def test_object_shared_ref_chain_identity_is_memoized(skills_root: Path) -> None:
    # Every schema in the chain references the next one twice, so an
    # identity comparison that re-expands each occurrence needs
    # ~2**depth document expansions. Memoizing cycle-free expansions
    # makes the same comparison linear.
    depth = 18

    def chain_files() -> dict:
        files = {
            "references/m.input.schema.json": json.dumps({"$ref": "chain0.json"}),
            "references/m.output.schema.json": _schema_text(),
            "references/m.md": "# m\n",
        }
        for i in range(depth):
            files[f"references/chain{i}.json"] = json.dumps(
                {
                    "type": "object",
                    "properties": {
                        "a": {"$ref": f"chain{i + 1}.json"},
                        "b": {"$ref": f"chain{i + 1}.json"},
                    },
                }
            )
        files[f"references/chain{depth}.json"] = _schema_text(
            {"leaf": {"type": "string"}}
        )
        return files

    _write_skill(
        skills_root,
        "chain-parent",
        manifest=_manifest({"m": _method("m")}),
        files=chain_files(),
    )
    child = _write_skill(
        skills_root,
        "chain-child",
        manifest=_manifest(extends="chain-parent", methods={"m": _method("m")}),
        files=chain_files(),
    )
    start = time.monotonic()
    result = _validate(child, skills_root)
    elapsed = time.monotonic() - start
    # Byte-identical chains in different directories still compare
    # equal, so the override is accepted.
    assert result.ok is True, result.issues
    # Generous bound: the memoized comparison takes well under a
    # second; re-expanding every occurrence takes tens of seconds.
    assert elapsed < 20.0


def test_object_identity_cache_keeps_cyclic_identities_correct(
    repo_tmp_path: Path,
) -> None:
    from uagent.tools.agent_skills_object import _Resolver

    # c.json is self-recursive; root.json reaches it directly and
    # again under d.json, so one identity carries two different
    # cycle markers. Cyclic expansions are never cached, and a warm
    # cache (leaf.json below is shared and acyclic) must not change
    # any identity.
    def build(base: Path) -> Path:
        base.mkdir(parents=True, exist_ok=True)
        (base / "c.json").write_text(
            json.dumps(
                {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "next": {"$ref": "c.json"},
                    },
                }
            ),
            encoding="utf-8",
        )
        (base / "d.json").write_text(
            json.dumps(
                {
                    "type": "object",
                    "properties": {
                        "inner": {"$ref": "c.json"},
                        "leaf": {"$ref": "leaf.json"},
                    },
                }
            ),
            encoding="utf-8",
        )
        (base / "leaf.json").write_text(
            _schema_text({"v": {"type": "integer"}}), encoding="utf-8"
        )
        root = base / "root.json"
        root.write_text(
            json.dumps(
                {
                    "type": "object",
                    "properties": {
                        "direct": {"$ref": "c.json"},
                        "via": {"$ref": "d.json"},
                        "via_again": {"$ref": "d.json"},
                    },
                }
            ),
            encoding="utf-8",
        )
        return root

    def cycle_markers(node) -> list:
        found: list = []
        if isinstance(node, dict):
            if "$resolved_cycle" in node:
                found.append(node["$resolved_cycle"])
            for value in node.values():
                found.extend(cycle_markers(value))
        elif isinstance(node, list):
            for value in node:
                found.extend(cycle_markers(value))
        return found

    root1 = build(repo_tmp_path / "tree1")
    root2 = build(repo_tmp_path / "tree2")
    doc1 = json.loads(root1.read_text(encoding="utf-8"))
    doc2 = json.loads(root2.read_text(encoding="utf-8"))

    resolver = _Resolver([str(repo_tmp_path)])
    first = resolver.schema_identity(doc1, str(root1))
    # A second computation on the same resolver reuses the identity
    # cache for the acyclic parts; the result must not change.
    second = resolver.schema_identity(doc1, str(root1))
    assert first == second
    # Identical trees in different directories: identical identities.
    other = _Resolver([str(repo_tmp_path)]).schema_identity(doc2, str(root2))
    assert first == other
    # The direct expansion marks the cycle at stack position 0; both
    # expansions under d.json mark it at position 1.
    assert sorted(cycle_markers(first)) == [0, 1, 1]


def _parent_with_ref_state(skills_root: Path, name: str = "ref-state-parent") -> Path:
    return _write_skill(
        skills_root,
        name,
        manifest=_manifest(
            state={
                "schema": "references/state.schema.json",
                "initial": {"count": 1},
            }
        ),
        files={
            # The state schema delegates wholesale to base.json,
            # which closes the object.
            "references/state.schema.json": json.dumps({"$ref": "base.json"}),
            "references/base.json": json.dumps(
                {
                    "type": "object",
                    "properties": {"count": {"type": "integer"}},
                    "required": ["count"],
                    "additionalProperties": False,
                }
            ),
        },
    )


def test_object_state_addition_through_ref_parent_accepted(
    skills_root: Path,
) -> None:
    _parent_with_ref_state(skills_root)
    child = _write_skill(
        skills_root,
        "ref-state-child",
        manifest=_manifest(
            extends="ref-state-parent",
            state={
                "add": {
                    "schema": "references/state-add.schema.json",
                    "initial": {"count": 1, "label": "x"},
                }
            },
        ),
        files={
            "references/state-add.schema.json": _schema_text(
                {"label": {"type": "string"}}
            )
        },
    )
    result = _validate(child, skills_root)
    assert result.ok is True, result.issues
    assert result.definition.state_initial == {"count": 1, "label": "x"}
    props = result.definition.state_schema["properties"]
    assert set(props) == {"count", "label"}


def test_object_state_redeclare_through_ref_parent_rejected(
    skills_root: Path,
) -> None:
    _parent_with_ref_state(skills_root)
    child = _write_skill(
        skills_root,
        "ref-state-retyper",
        manifest=_manifest(
            extends="ref-state-parent",
            state={
                "add": {
                    "schema": "references/state-add.schema.json",
                    "initial": {},
                }
            },
        ),
        files={
            "references/state-add.schema.json": _schema_text(
                {"count": {"type": "string"}}
            )
        },
    )
    result = _validate(child, skills_root)
    assert result.ok is False
    assert "state_key_redeclared" in _codes(result)


# ------------------------------
# Super markers (design 5.6)
# ------------------------------


def _super_base(skills_root: Path, body: str = "# base work\n") -> None:
    _write_skill(
        skills_root,
        "super-base",
        manifest=_manifest({"work": _method("work")}),
        files={**_method_files("work"), "references/work.md": body},
    )


def _super_child(
    skills_root: Path,
    name: str,
    extends: str,
    body: str,
    *,
    source: str = "references/work-child.md",
) -> Path:
    return _write_skill(
        skills_root,
        name,
        manifest=_manifest({"work": _method("work", source=source)}, extends=extends),
        files={**_method_files("work"), source: body},
    )


def test_object_super_chain_recorded_on_override(skills_root: Path) -> None:
    _super_base(skills_root)
    child = _super_child(
        skills_root,
        "super-child",
        "super-base",
        "CHILD PRE\n{{super}}\nCHILD POST\n",
    )
    result = _validate(child, skills_root)
    assert result.ok is True, result.issues
    method = result.definition.methods["work"]
    assert method.source_path.endswith("work-child.md")
    assert len(method.super_source_paths) == 1
    assert method.super_source_paths[0].endswith(
        os.path.join("super-base", "references", "work.md")
    )


def test_object_super_marker_without_parent_rejected(skills_root: Path) -> None:
    skill = _write_skill(
        skills_root,
        "super-lonely",
        manifest=_manifest({"work": _method("work")}),
        files={
            **_method_files("work"),
            "references/work.md": "PRE\n{{super}}\nPOST\n",
        },
    )
    result = _validate(skill, skills_root)
    assert result.ok is False
    assert "super_without_parent" in _codes(result)


def test_object_super_marker_duplicate_rejected(skills_root: Path) -> None:
    _super_base(skills_root)
    child = _super_child(
        skills_root,
        "super-dup",
        "super-base",
        "{{super}}\nMIDDLE\n{{super}}\n",
    )
    result = _validate(child, skills_root)
    assert result.ok is False
    assert "super_marker_duplicate" in _codes(result)
    assert "super_without_parent" not in _codes(result)


def test_object_super_three_level_chain_order(skills_root: Path) -> None:
    _write_skill(
        skills_root,
        "super-root",
        manifest=_manifest({"work": _method("work", source="references/root.md")}),
        files={**_method_files("work"), "references/root.md": "ROOT\n"},
    )
    _super_child(
        skills_root,
        "super-mid",
        "super-root",
        "MID\n{{super}}\n",
        source="references/mid.md",
    )
    leaf = _super_child(
        skills_root,
        "super-leaf",
        "super-mid",
        "LEAF\n{{super}}\n",
        source="references/leaf.md",
    )
    result = _validate(leaf, skills_root)
    assert result.ok is True, result.issues
    method = result.definition.methods["work"]
    names = [os.path.basename(p) for p in method.super_source_paths]
    assert names == ["mid.md", "root.md"]


def test_object_super_marker_in_middle_without_parent_rejected(
    skills_root: Path,
) -> None:
    # The middle skill is the root of its own chain: its body uses
    # {{super}} with nothing above it. Validating the leaf must
    # surface the problem (the check walks the whole chain).
    _write_skill(
        skills_root,
        "super-mid-root",
        manifest=_manifest({"work": _method("work")}),
        files={
            **_method_files("work"),
            "references/work.md": "MID\n{{super}}\n",
        },
    )
    leaf = _super_child(skills_root, "super-leaf2", "super-mid-root", "LEAF\n")
    result = _validate(leaf, skills_root)
    assert result.ok is False
    assert "super_without_parent" in _codes(result)
