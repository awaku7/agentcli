"""PR4 of the object-oriented skills design: composition.

Covers ``skill``-kind methods (design 8, 10 PR4): the
validation-time composition graph checks in the PR1 validator
(target resolution, public target method, cycles) and runtime
delegation in ``SkillObjectRuntime.call`` -- a fresh child
instance in the same session with its own private state,
permission non-escalation through tool intersection, the depth
and child-call bounds, runtime cycle detection across pinned
snapshots, and cancellation propagation.
"""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path

import pytest

from uagent.runtime import skill_object_runtime
from uagent.runtime.session_store import SessionStore
from uagent.runtime.skill_object_runtime import (
    ERROR_CALL_DEPTH_EXCEEDED,
    ERROR_CALL_LIMIT_EXCEEDED,
    ERROR_CANCELLED,
    ERROR_COMPOSITION_CYCLE,
    ERROR_METHOD_FAILED,
    ERROR_METHOD_NOT_FOUND,
    ERROR_OBJECT_SPEC_INVALID,
    SkillObjectError,
    SkillObjectRuntime,
)
from uagent.tools._tool_load_util import (
    _PINNED_TOOLS,
    _TOOL_LEASES,
    is_tool_pinned,
    list_tool_leases,
)
from uagent.tools.agent_skills_object import validate_object_skill
from uagent.tools.skill_history import _ACTIVE_SKILL_PINNED_TOOLS

# ------------------------------
# Fixture helpers
# ------------------------------


def _object_schema(properties: dict | None = None, **extra) -> str:
    schema: dict = {"type": "object", "properties": properties or {}}
    schema.update(extra)
    return json.dumps(schema)


def _write_skill(
    root: Path,
    name: str,
    *,
    manifest: dict,
    files: dict,
    body: str = "# Body\n",
) -> Path:
    skill_dir = root / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    fm = (
        f"---\nname: {name}\ndescription: test skill {name}\n"
        'metadata:\n  uag-object-spec: "uag-object.json"\n'
        f"---\n{body}"
    )
    (skill_dir / "SKILL.md").write_text(fm, encoding="utf-8")
    (skill_dir / "uag-object.json").write_text(json.dumps(manifest), encoding="utf-8")
    for rel, text in files.items():
        path = skill_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return skill_dir


_TEXT_FILES = {
    "references/in.schema.json": _object_schema(
        {"text": {"type": "string"}}, required=["text"], additionalProperties=False
    ),
    "references/out.schema.json": _object_schema(
        {"text": {"type": "string"}}, required=["text"], additionalProperties=False
    ),
}


def _echoer_skill(root: Path, *, tools: tuple = ("git_ops",)) -> Path:
    """A child skill with one public prompt method and its own
    private state (a call counter only the child can update)."""
    return _write_skill(
        root,
        "echoer",
        manifest={
            "schema": "uag-object-skill/v1",
            "state": {
                "schema": "references/state.schema.json",
                "initial": {"calls": 0},
            },
            "methods": {
                "echo": {
                    "kind": "prompt",
                    "source": "references/echo.md",
                    "input_schema": "references/in.schema.json",
                    "output_schema": "references/out.schema.json",
                    "state_update_schema": "references/echo.state-update.schema.json",
                    "tools": list(tools),
                },
                "hidden": {
                    "kind": "prompt",
                    "visibility": "protected",
                    "source": "references/echo.md",
                    "input_schema": "void",
                    "output_schema": "void",
                },
            },
        },
        files={
            **_TEXT_FILES,
            "references/state.schema.json": _object_schema(
                {"calls": {"type": "integer"}},
                required=["calls"],
                additionalProperties=False,
            ),
            "references/echo.md": "# Echo\nRepeat the text back.\n",
            "references/echo.state-update.schema.json": _object_schema(
                {"calls": {"type": "integer"}}, additionalProperties=False
            ),
        },
    )


def _caller_skill(
    root: Path,
    *,
    name: str = "caller",
    target_skill: str = "echoer",
    target_method: str = "echo",
    tools: tuple = ("git_ops",),
    output_schema: str = "references/out.schema.json",
    state_update_schema: str | None = None,
) -> Path:
    method: dict = {
        "kind": "skill",
        "target": {"skill": target_skill, "method": target_method},
        "input_schema": "references/in.schema.json",
        "output_schema": output_schema,
        "tools": list(tools),
    }
    if state_update_schema is not None:
        method["state_update_schema"] = state_update_schema
    return _write_skill(
        root,
        name,
        manifest={
            "schema": "uag-object-skill/v1",
            "state": {
                "schema": "references/state.schema.json",
                "initial": {"delegations": 0},
            },
            "methods": {"delegate_echo": method},
        },
        files={
            **_TEXT_FILES,
            "references/state.schema.json": _object_schema(
                {"delegations": {"type": "integer"}},
                required=["delegations"],
                additionalProperties=False,
            ),
            "references/strict-out.schema.json": _object_schema(
                {"text": {"type": "string"}, "extra": {"type": "string"}},
                required=["text", "extra"],
                additionalProperties=False,
            ),
            "references/delegate.state-update.schema.json": _object_schema(
                {"delegations": {"type": "integer"}}, additionalProperties=False
            ),
        },
    )


def _runtime(
    tmp_path: Path, executor=None
) -> tuple[SessionStore, SkillObjectRuntime, str]:
    store = SessionStore(tmp_path / "sessions.sqlite3")
    session = store.create_session(project="demo", entry_point="test")
    runtime = SkillObjectRuntime(store, prompt_executor=executor)
    return store, runtime, session.session_id


def _rows_by_skill(store: SessionStore, session_id: str) -> dict:
    return {
        row["skill_name"]: row for row in store.list_skill_object_instances(session_id)
    }


@pytest.fixture(autouse=True)
def _clean_tool_pins():
    _PINNED_TOOLS.clear()
    _TOOL_LEASES.clear()
    _ACTIVE_SKILL_PINNED_TOOLS.clear()
    yield
    _PINNED_TOOLS.clear()
    _TOOL_LEASES.clear()
    _ACTIVE_SKILL_PINNED_TOOLS.clear()


def _echo_executor(request):
    assert request.skill_name == "echoer"
    return {
        "result": {"text": request.inputs["text"] + "!"},
        "state_update": {"calls": request.state["calls"] + 1},
    }


# ------------------------------
# Happy path
# ------------------------------


def test_composition_delegates_and_finishes_child(tmp_path):
    _echoer_skill(tmp_path)
    caller_dir = _caller_skill(tmp_path)
    store, runtime, session_id = _runtime(tmp_path, _echo_executor)
    parent = runtime.create(caller_dir, session_id=session_id, roots=[str(tmp_path)])

    outcome = runtime.call(parent.instance_id, "delegate_echo", {"text": "hi"})

    # The parent's result is the child's validated output.
    assert outcome["ok"] is True
    assert outcome["method"] == "delegate_echo"
    assert outcome["result"] == {"text": "hi!"}
    # The delegation wrote nothing on the parent: its state and
    # revision stand, only the activation transition happened.
    assert outcome["status"] == "active"
    assert outcome["state_revision"] == 1
    view = runtime.get_state(parent.instance_id)
    assert view.state == {"delegations": 0}

    rows = _rows_by_skill(store, session_id)
    assert set(rows) == {"caller", "echoer"}
    child = rows["echoer"]
    # The child ran with its own private state (its counter moved)
    # and was finished when the call ended: no active leftover.
    assert child["state"] == {"calls": 1}
    assert child["status"] == "finished"
    assert child["closed_at"] is not None
    # The child's tool lease was released with the call.
    assert list_tool_leases() == {}
    assert not is_tool_pinned("git_ops")
    # Both calls were recorded in the session log.
    records = [
        c
        for c in store.list_tool_calls(session_id)
        if c["tool_name"] == "skill_object.call"
    ]
    assert len(records) == 2
    assert all(r["status"] == "success" for r in records)


def test_composition_produces_no_parent_state_update(tmp_path):
    # The calling method declares a state_update_schema, but a
    # delegation still returns only a result (design 8): the
    # parent's state is not updated.
    _echoer_skill(tmp_path)
    caller_dir = _caller_skill(
        tmp_path,
        state_update_schema="references/delegate.state-update.schema.json",
    )
    _store, runtime, session_id = _runtime(tmp_path, _echo_executor)
    parent = runtime.create(caller_dir, session_id=session_id, roots=[str(tmp_path)])
    outcome = runtime.call(parent.instance_id, "delegate_echo", {"text": "hi"})
    assert outcome["result"] == {"text": "hi!"}
    assert outcome["state_revision"] == 1
    assert runtime.get_state(parent.instance_id).state == {"delegations": 0}


def test_composition_result_must_match_calling_output_schema(tmp_path):
    # The child's output satisfies the target method's schema but
    # not the calling method's stricter one: the parent call fails
    # and the child is still finished.
    _echoer_skill(tmp_path)
    caller_dir = _caller_skill(
        tmp_path, output_schema="references/strict-out.schema.json"
    )
    store, runtime, session_id = _runtime(tmp_path, _echo_executor)
    parent = runtime.create(caller_dir, session_id=session_id, roots=[str(tmp_path)])
    with pytest.raises(SkillObjectError) as excinfo:
        runtime.call(parent.instance_id, "delegate_echo", {"text": "hi"})
    assert excinfo.value.code == ERROR_METHOD_FAILED
    rows = _rows_by_skill(store, session_id)
    assert rows["echoer"]["status"] == "finished"
    assert runtime.get_state(parent.instance_id).state == {"delegations": 0}


# ------------------------------
# Validation-time graph checks
# ------------------------------


def test_composition_rejects_cycle_and_permission_escalation(tmp_path):
    # Part 1 (design 11 acceptance): an A <-> B composition cycle
    # is a validation error.
    def cyclic(root: Path, name: str, other: str) -> Path:
        return _write_skill(
            root,
            name,
            manifest={
                "schema": "uag-object-skill/v1",
                "methods": {
                    "go": {
                        "kind": "skill",
                        "target": {"skill": other, "method": "go"},
                        "input_schema": "void",
                        "output_schema": "void",
                    }
                },
            },
            files={},
        )

    dir_a = cyclic(tmp_path, "cycle-a", "cycle-b")
    cyclic(tmp_path, "cycle-b", "cycle-a")
    validation = validate_object_skill(dir_a, roots=[str(tmp_path)])
    assert not validation.ok
    assert "composition_cycle" in [i.code for i in validation.issues]

    # Part 2: the child method declares a tool the calling method
    # does not. The child's execution request carries only the
    # intersection, and only the intersected tool is leased.
    _echoer_skill(tmp_path, tools=("git_ops", "run_tests"))
    caller_dir = _caller_skill(tmp_path, tools=("git_ops",))
    seen = {}

    def executor(request):
        seen["tools"] = request.tools
        assert is_tool_pinned("git_ops")
        assert not is_tool_pinned("run_tests")
        return {"result": {"text": "done"}}

    _store, runtime, session_id = _runtime(tmp_path, executor)
    parent = runtime.create(caller_dir, session_id=session_id, roots=[str(tmp_path)])
    outcome = runtime.call(parent.instance_id, "delegate_echo", {"text": "x"})
    assert outcome["result"] == {"text": "done"}
    assert seen["tools"] == ("git_ops",)


def test_composition_self_cycle_rejected(tmp_path):
    selfish = _write_skill(
        tmp_path,
        "selfish",
        manifest={
            "schema": "uag-object-skill/v1",
            "methods": {
                "go": {
                    "kind": "skill",
                    "target": {"skill": "selfish", "method": "go"},
                    "input_schema": "void",
                    "output_schema": "void",
                }
            },
        },
        files={},
    )
    validation = validate_object_skill(selfish, roots=[str(tmp_path)])
    assert not validation.ok
    assert "composition_cycle" in [i.code for i in validation.issues]


def test_composition_missing_target_rejected(tmp_path):
    caller_dir = _caller_skill(tmp_path, target_skill="ghost")
    validation = validate_object_skill(caller_dir, roots=[str(tmp_path)])
    assert not validation.ok
    assert "composition_target_not_found" in [i.code for i in validation.issues]

    # The same failure surfaces through create(): no instance.
    _store, runtime, session_id = _runtime(tmp_path)
    with pytest.raises(SkillObjectError) as excinfo:
        runtime.create(caller_dir, session_id=session_id, roots=[str(tmp_path)])
    assert excinfo.value.code == ERROR_OBJECT_SPEC_INVALID
    assert "composition_target_not_found" in [i.code for i in excinfo.value.issues]


def test_composition_target_method_must_exist_and_be_public(tmp_path):
    _echoer_skill(tmp_path)
    missing = _caller_skill(tmp_path, name="caller-missing", target_method="nosuch")
    validation = validate_object_skill(missing, roots=[str(tmp_path)])
    assert not validation.ok
    assert "composition_target_method_invalid" in [i.code for i in validation.issues]

    non_public = _caller_skill(tmp_path, name="caller-hidden", target_method="hidden")
    validation = validate_object_skill(non_public, roots=[str(tmp_path)])
    assert not validation.ok
    assert "composition_target_method_invalid" in [i.code for i in validation.issues]


def test_composition_target_without_object_definition_rejected(tmp_path):
    # A plain (manifest-less) skill can be an inheritance base,
    # but it is not a composition target: it declares no object
    # definition to instantiate.
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "SKILL.md").write_text(
        "---\nname: plain\ndescription: plain skill\n---\n# Plain\n",
        encoding="utf-8",
    )
    caller_dir = _caller_skill(tmp_path, target_skill="plain", target_method="run")
    validation = validate_object_skill(caller_dir, roots=[str(tmp_path)])
    assert not validation.ok
    assert "composition_target_not_found" in [i.code for i in validation.issues]


def test_composition_missing_target_block_rejected(tmp_path):
    targetless = _write_skill(
        tmp_path,
        "targetless",
        manifest={
            "schema": "uag-object-skill/v1",
            "methods": {
                "go": {
                    "kind": "skill",
                    "input_schema": "void",
                    "output_schema": "void",
                }
            },
        },
        files={},
    )
    validation = validate_object_skill(targetless, roots=[str(tmp_path)])
    assert not validation.ok
    assert "composition_target_not_found" in [i.code for i in validation.issues]


# ------------------------------
# Runtime bounds and defense in depth
# ------------------------------


def _chain_skill(root: Path, index: int, *, last: int) -> Path:
    if index < last:
        method = {
            "kind": "skill",
            "target": {"skill": f"chain-{index + 1}", "method": "go"},
            "input_schema": "void",
            "output_schema": "void",
        }
        files: dict = {}
    else:
        method = {
            "kind": "prompt",
            "source": "references/go.md",
            "input_schema": "void",
            "output_schema": "void",
        }
        files = {"references/go.md": "# Go\n"}
    return _write_skill(
        root,
        f"chain-{index}",
        manifest={"schema": "uag-object-skill/v1", "methods": {"go": method}},
        files=files,
    )


def test_composition_depth_limit(tmp_path):
    # Ten skills chained by delegation; the top-level call is
    # depth 1 and depth 8 is the maximum, so the delegation out of
    # the depth-8 call fails before the depth-9 instance exists.
    for i in range(10):
        _chain_skill(tmp_path, i, last=9)
    store, runtime, session_id = _runtime(tmp_path, lambda request: {"result": None})
    parent = runtime.create(
        tmp_path / "chain-0", session_id=session_id, roots=[str(tmp_path)]
    )
    with pytest.raises(SkillObjectError) as excinfo:
        runtime.call(parent.instance_id, "go", {})
    assert excinfo.value.code == ERROR_CALL_DEPTH_EXCEEDED
    rows = store.list_skill_object_instances(session_id)
    # Parent + the children for depths 2..8; every child finished
    # during the unwind, none leaked active.
    assert len(rows) == 8
    children = [r for r in rows if r["instance_id"] != parent.instance_id]
    assert len(children) == 7
    assert all(r["status"] == "finished" for r in children)


def test_composition_child_call_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(skill_object_runtime, "MAX_COMPOSITION_CHILD_CALLS", 2)
    for i in range(5):
        _chain_skill(tmp_path, i, last=4)
    store, runtime, session_id = _runtime(tmp_path, lambda request: {"result": None})
    parent = runtime.create(
        tmp_path / "chain-0", session_id=session_id, roots=[str(tmp_path)]
    )
    with pytest.raises(SkillObjectError) as excinfo:
        runtime.call(parent.instance_id, "go", {})
    assert excinfo.value.code == ERROR_CALL_LIMIT_EXCEEDED
    rows = store.list_skill_object_instances(session_id)
    children = [r for r in rows if r["instance_id"] != parent.instance_id]
    assert len(children) == 2  # the budget stopped the third child
    assert all(r["status"] == "finished" for r in children)


def test_composition_runtime_cycle_detected_across_pinned_snapshots(
    tmp_path, monkeypatch
):
    # Validation rejects cycles, so this defense-in-depth check is
    # exercised with the validation-time graph check disabled: two
    # skills delegating to each other must still fail at call time
    # instead of recursing forever.
    def cyclic(root: Path, name: str, other: str) -> Path:
        return _write_skill(
            root,
            name,
            manifest={
                "schema": "uag-object-skill/v1",
                "methods": {
                    "go": {
                        "kind": "skill",
                        "target": {"skill": other, "method": "go"},
                        "input_schema": "void",
                        "output_schema": "void",
                    }
                },
            },
            files={},
        )

    dir_a = cyclic(tmp_path, "rt-a", "rt-b")
    cyclic(tmp_path, "rt-b", "rt-a")
    monkeypatch.setattr(
        "uagent.tools.agent_skills_object._check_composition",
        lambda resolver, definition: None,
    )
    store, runtime, session_id = _runtime(tmp_path, lambda request: {"result": None})
    parent = runtime.create(dir_a, session_id=session_id, roots=[str(tmp_path)])
    with pytest.raises(SkillObjectError) as excinfo:
        runtime.call(parent.instance_id, "go", {})
    assert excinfo.value.code == ERROR_COMPOSITION_CYCLE
    rows = _rows_by_skill(store, session_id)
    assert rows["rt-b"]["status"] == "finished"  # child cleaned up
    assert runtime.get_state(parent.instance_id).status == "created"


def test_composition_runtime_target_skill_removed(tmp_path):
    echoer = _echoer_skill(tmp_path)
    caller_dir = _caller_skill(tmp_path)
    _store, runtime, session_id = _runtime(tmp_path, _echo_executor)
    parent = runtime.create(caller_dir, session_id=session_id, roots=[str(tmp_path)])
    shutil.rmtree(echoer)
    with pytest.raises(SkillObjectError) as excinfo:
        runtime.call(parent.instance_id, "delegate_echo", {"text": "hi"})
    assert excinfo.value.code == ERROR_METHOD_NOT_FOUND


def test_composition_runtime_target_method_renamed(tmp_path):
    echoer = _echoer_skill(tmp_path)
    caller_dir = _caller_skill(tmp_path)
    store, runtime, session_id = _runtime(tmp_path, _echo_executor)
    parent = runtime.create(caller_dir, session_id=session_id, roots=[str(tmp_path)])
    # Rename the target method after the parent was created: the
    # child instance is created from the current definition and
    # its call reports the missing method; the child is finished.
    manifest = json.loads((echoer / "uag-object.json").read_text(encoding="utf-8"))
    manifest["methods"]["echo2"] = manifest["methods"].pop("echo")
    (echoer / "uag-object.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(SkillObjectError) as excinfo:
        runtime.call(parent.instance_id, "delegate_echo", {"text": "hi"})
    assert excinfo.value.code == ERROR_METHOD_NOT_FOUND
    rows = _rows_by_skill(store, session_id)
    assert rows["echoer"]["status"] == "finished"


# ------------------------------
# Cancellation
# ------------------------------


def test_composition_cancellation_propagates_to_child(tmp_path):
    _echoer_skill(tmp_path)
    caller_dir = _caller_skill(tmp_path)

    def cancelling_executor(request):
        raise asyncio.CancelledError()

    store, runtime, session_id = _runtime(tmp_path, cancelling_executor)
    parent = runtime.create(caller_dir, session_id=session_id, roots=[str(tmp_path)])
    with pytest.raises(SkillObjectError) as excinfo:
        runtime.call(parent.instance_id, "delegate_echo", {"text": "hi"})
    assert excinfo.value.code == ERROR_CANCELLED
    # No state was written on either side of the delegation, the
    # parent did not activate, and the child is finished.
    view = runtime.get_state(parent.instance_id)
    assert view.state == {"delegations": 0}
    assert view.state_revision == 1
    assert view.status == "created"
    rows = _rows_by_skill(store, session_id)
    assert rows["echoer"]["status"] == "finished"
    assert rows["echoer"]["state"] == {"calls": 0}
    assert list_tool_leases() == {}
