"""PR3 of the object-oriented skills design: method execution.

Covers ``SkillObjectRuntime.call`` for prompt-kind methods with a
fake prompt executor (design 5.1, 5.3, 5.4, 6.1, 6.2, 10 PR3):
input/output/state-update validation, shallow-patch state updates
through the CAS primitive, visibility enforcement, definition
re-verification from the pinned snapshot, and the owner-scoped
tool leases of 7.1 alongside the legacy pin API.
"""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from uagent.runtime.session_store import SessionStore
from uagent.runtime.skill_object_runtime import (
    ERROR_ACCESS_DENIED,
    ERROR_CANCELLED,
    ERROR_DEFINITION_CHANGED,
    ERROR_DEPENDENCY_UNAVAILABLE,
    ERROR_INVALID_INPUT,
    ERROR_METHOD_FAILED,
    ERROR_METHOD_NOT_FOUND,
    ERROR_METHOD_NOT_IMPLEMENTED,
    ERROR_REVISION_CONFLICT,
    SkillObjectError,
    SkillObjectRuntime,
)
from uagent.tools._tool_load_util import (
    _PINNED_TOOLS,
    _TOOL_LEASES,
    acquire_tool_lease,
    is_tool_pinned,
    list_pinned_tools,
    list_tool_leases,
    pin_tool,
    release_tool_lease,
    unpin_tool,
)
from uagent.tools.skill_history import (
    _ACTIVE_SKILL_PINNED_TOOLS,
    make_finish_skill_handler,
    pin_skill_tools,
)

REPO_ROOT = Path(__file__).resolve().parents[1]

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


def _counter_manifest() -> dict:
    return {
        "schema": "uag-object-skill/v1",
        "state": {
            "schema": "references/state.schema.json",
            "initial": {"count": 0, "note": None, "label": "init"},
        },
        "methods": {
            "bump": {
                "kind": "prompt",
                "source": "references/bump.md",
                "input_schema": "references/bump.input.schema.json",
                "output_schema": "references/bump.output.schema.json",
                "state_update_schema": "references/bump.state-update.schema.json",
                "tools": ["git_ops"],
            },
            "peek": {
                "kind": "prompt",
                "source": "references/peek.md",
                "input_schema": "void",
                "output_schema": "references/peek.output.schema.json",
            },
            "helper": {
                "kind": "prompt",
                "visibility": "protected",
                "source": "references/helper.md",
                "input_schema": "void",
                "output_schema": "void",
            },
            "secret_step": {
                "kind": "prompt",
                "visibility": "private",
                "source": "references/secret.md",
                "input_schema": "void",
                "output_schema": "void",
            },
            "direct_tool": {
                "kind": "tool",
                "input_schema": "void",
                "output_schema": "void",
                "tools": ["git_ops"],
            },
        },
    }


def _counter_files() -> dict:
    return {
        "references/state.schema.json": _object_schema(
            {
                "count": {"type": "integer"},
                "note": {"type": ["string", "null"]},
                "label": {"type": "string"},
            },
            required=["count"],
            additionalProperties=False,
        ),
        "references/bump.md": "# Bump\nAdd to the counter.\n",
        "references/bump.input.schema.json": _object_schema(
            {"by": {"type": "integer"}},
            required=["by"],
            additionalProperties=False,
        ),
        "references/bump.output.schema.json": _object_schema(
            {"count": {"type": "integer"}}, required=["count"]
        ),
        "references/bump.state-update.schema.json": _object_schema(
            {"count": {"type": "integer"}}, additionalProperties=False
        ),
        "references/peek.md": "# Peek\nReport the counter.\n",
        "references/peek.output.schema.json": _object_schema(
            {"count": {"type": "integer"}}, required=["count"]
        ),
        "references/helper.md": "# Helper\n",
        "references/secret.md": "# Secret\n",
    }


def _runtime(
    tmp_path: Path, executor=None
) -> tuple[SessionStore, SkillObjectRuntime, str]:
    store = SessionStore(tmp_path / "sessions.sqlite3")
    session = store.create_session(project="demo", entry_point="test")
    runtime = SkillObjectRuntime(store, prompt_executor=executor)
    return store, runtime, session.session_id


def _counter_instance(
    tmp_path: Path, executor
) -> tuple[SessionStore, SkillObjectRuntime, str]:
    skill_dir = _write_skill(
        tmp_path, "counter", manifest=_counter_manifest(), files=_counter_files()
    )
    store, runtime, session_id = _runtime(tmp_path, executor)
    instance = runtime.create(skill_dir, session_id=session_id)
    return store, runtime, instance.instance_id


@pytest.fixture(autouse=True)
def _clean_tool_pins():
    _PINNED_TOOLS.clear()
    _TOOL_LEASES.clear()
    _ACTIVE_SKILL_PINNED_TOOLS.clear()
    yield
    _PINNED_TOOLS.clear()
    _TOOL_LEASES.clear()
    _ACTIVE_SKILL_PINNED_TOOLS.clear()


# ------------------------------
# Successful calls
# ------------------------------


def test_call_prompt_method_success_patches_state_and_activates(tmp_path):
    seen = {}

    def executor(request):
        seen["request"] = request
        assert is_tool_pinned("git_ops")  # lease held during the call
        return {
            "result": {"count": 5},
            "state_update": {"count": 5},
        }

    _store, runtime, instance_id = _counter_instance(tmp_path, executor)
    outcome = runtime.call(instance_id, "bump", {"by": 5})

    assert outcome["ok"] is True
    assert outcome["instance_id"] == instance_id
    assert outcome["method"] == "bump"
    assert outcome["status"] == "active"  # created -> active on first call
    assert outcome["state_revision"] == 2
    assert outcome["result"] == {"count": 5}

    request = seen["request"]
    assert request.body.startswith("# Bump")
    assert request.inputs == {"by": 5}
    assert request.state == {"count": 0, "note": None, "label": "init"}
    assert request.tools == ("git_ops",)
    assert request.method_name == "bump"

    view = runtime.get_state(instance_id)
    # Shallow patch: count replaced, unspecified keys preserved.
    assert view.state == {"count": 5, "note": None, "label": "init"}
    assert view.state_revision == 2
    assert view.status == "active"
    # The lease was released when the call ended.
    assert not is_tool_pinned("git_ops")
    assert list_tool_leases() == {}


def test_call_without_state_update_keeps_revision(tmp_path):
    def executor(request):
        return {"result": {"count": 0}}

    _store, runtime, instance_id = _counter_instance(tmp_path, executor)
    outcome = runtime.call(instance_id, "peek", {})
    assert outcome["result"] == {"count": 0}
    assert outcome["state_revision"] == 1
    assert runtime.get_state(instance_id).state_revision == 1


def test_call_accepts_json_string_output(tmp_path):
    def executor(request):
        return json.dumps({"result": {"count": 1}, "state_update": {"count": 1}})

    _store, runtime, instance_id = _counter_instance(tmp_path, executor)
    outcome = runtime.call(instance_id, "bump", {"by": 1})
    assert outcome["result"] == {"count": 1}
    assert runtime.get_state(instance_id).state["count"] == 1


def test_call_records_session_log(tmp_path):
    def executor(request):
        return {"result": {"count": 0}}

    store, runtime, instance_id = _counter_instance(tmp_path, executor)
    runtime.call(instance_id, "peek", {})
    view = runtime.get_state(instance_id)
    calls = store.list_tool_calls(view.session_id)
    records = [c for c in calls if c["tool_name"] == "skill_object.call"]
    assert len(records) == 1
    assert records[0]["status"] == "success"
    assert records[0]["args"]["method"] == "peek"


# ------------------------------
# Validation failures
# ------------------------------


def test_call_invalid_input_rejected_before_execution(tmp_path):
    calls = []

    def executor(request):
        calls.append(request)
        return {"result": {"count": 0}}

    _store, runtime, instance_id = _counter_instance(tmp_path, executor)
    with pytest.raises(SkillObjectError) as excinfo:
        runtime.call(instance_id, "bump", {"by": "five"})
    assert excinfo.value.code == ERROR_INVALID_INPUT
    with pytest.raises(SkillObjectError) as excinfo:
        runtime.call(instance_id, "bump", {"by": 1, "extra": True})
    assert excinfo.value.code == ERROR_INVALID_INPUT
    with pytest.raises(SkillObjectError) as excinfo:
        runtime.call(instance_id, "peek", {"unexpected": 1})  # void input
    assert excinfo.value.code == ERROR_INVALID_INPUT
    assert calls == []  # the executor never ran
    assert runtime.get_state(instance_id).state_revision == 1


def test_call_invalid_output_is_method_failed_and_keeps_state(tmp_path):
    def executor(request):
        return {"result": {"count": "not-an-integer"}}

    _store, runtime, instance_id = _counter_instance(tmp_path, executor)
    with pytest.raises(SkillObjectError) as excinfo:
        runtime.call(instance_id, "bump", {"by": 1})
    assert excinfo.value.code == ERROR_METHOD_FAILED
    view = runtime.get_state(instance_id)
    assert view.state == {"count": 0, "note": None, "label": "init"}
    assert view.state_revision == 1
    assert view.status == "created"  # a failed call does not activate


def test_call_unparseable_output_is_method_failed(tmp_path):
    def executor(request):
        return "this is not json"

    _store, runtime, instance_id = _counter_instance(tmp_path, executor)
    with pytest.raises(SkillObjectError) as excinfo:
        runtime.call(instance_id, "peek", {})
    assert excinfo.value.code == ERROR_METHOD_FAILED


def test_call_state_update_without_declared_schema_rejected(tmp_path):
    def executor(request):
        return {"result": {"count": 0}, "state_update": {"count": 3}}

    _store, runtime, instance_id = _counter_instance(tmp_path, executor)
    with pytest.raises(SkillObjectError) as excinfo:
        runtime.call(instance_id, "peek", {})  # peek declares no update schema
    assert excinfo.value.code == ERROR_METHOD_FAILED
    assert runtime.get_state(instance_id).state["count"] == 0


def test_call_explicit_null_state_update_rejected(tmp_path):
    # An explicit ``null`` is a supplied state_update, not an omitted
    # one: it must not skip validation (design 5.1).
    def executor(request):
        return {"result": {"count": 0}, "state_update": None}

    _store, runtime, instance_id = _counter_instance(tmp_path, executor)
    with pytest.raises(SkillObjectError) as excinfo:
        runtime.call(instance_id, "bump", {"by": 1})
    assert excinfo.value.code == ERROR_METHOD_FAILED
    view = runtime.get_state(instance_id)
    assert view.state == {"count": 0, "note": None, "label": "init"}
    assert view.state_revision == 1
    assert view.status == "created"  # a failed call does not activate


def test_call_state_update_violating_state_schema_keeps_state(tmp_path):
    # The update matches the method's state_update_schema (any
    # integer count), but the merged state must ALSO satisfy
    # state.schema, which caps count at 10.
    strict_dir = _write_skill(
        tmp_path,
        "strict",
        manifest={
            "schema": "uag-object-skill/v1",
            "state": {
                "schema": "references/state.schema.json",
                "initial": {"count": 0},
            },
            "methods": {
                "set": {
                    "kind": "prompt",
                    "source": "references/set.md",
                    "input_schema": "void",
                    "output_schema": "void",
                    "state_update_schema": "references/set.state-update.schema.json",
                }
            },
        },
        files={
            "references/state.schema.json": _object_schema(
                {"count": {"type": "integer", "maximum": 10}},
                required=["count"],
                additionalProperties=False,
            ),
            "references/set.md": "# Set\n",
            "references/set.state-update.schema.json": _object_schema(
                {"count": {"type": "integer"}}, additionalProperties=False
            ),
        },
    )
    store = SessionStore(tmp_path / "sessions.sqlite3")
    session = store.create_session(project="demo", entry_point="test")

    def strict_executor(request):
        return {"result": None, "state_update": {"count": 99}}

    runtime = SkillObjectRuntime(store, prompt_executor=strict_executor)
    instance = runtime.create(strict_dir, session_id=session.session_id)
    with pytest.raises(SkillObjectError) as excinfo:
        runtime.call(instance.instance_id, "set", {})
    assert excinfo.value.code == ERROR_METHOD_FAILED
    view = runtime.get_state(instance.instance_id)
    assert view.state == {"count": 0}
    assert view.state_revision == 1


def test_call_cas_conflict_during_execution(tmp_path):
    holder = {}

    def executor(request):
        # A concurrent writer commits first, moving the revision.
        runtime = holder["runtime"]
        current = runtime.get_state(request.instance_id)
        runtime.update_state(
            request.instance_id,
            {"count": 100, "note": None, "label": "init"},
            expected_revision=current.state_revision,
        )
        return {"result": {"count": 5}, "state_update": {"count": 5}}

    _store, runtime, instance_id = _counter_instance(tmp_path, executor)
    holder["runtime"] = runtime
    with pytest.raises(SkillObjectError) as excinfo:
        runtime.call(instance_id, "bump", {"by": 5})
    assert excinfo.value.code == ERROR_REVISION_CONFLICT
    # The concurrent writer's state stands; the call wrote nothing.
    assert runtime.get_state(instance_id).state["count"] == 100


def test_call_executor_error_is_method_failed(tmp_path):
    def executor(request):
        raise RuntimeError("provider exploded")

    _store, runtime, instance_id = _counter_instance(tmp_path, executor)
    with pytest.raises(SkillObjectError) as excinfo:
        runtime.call(instance_id, "peek", {})
    assert excinfo.value.code == ERROR_METHOD_FAILED
    assert runtime.get_state(instance_id).state_revision == 1


def test_call_executor_cancellation_keeps_state(tmp_path):
    def executor(request):
        raise asyncio.CancelledError()

    _store, runtime, instance_id = _counter_instance(tmp_path, executor)
    with pytest.raises(SkillObjectError) as excinfo:
        runtime.call(instance_id, "bump", {"by": 1})
    assert excinfo.value.code == ERROR_CANCELLED
    view = runtime.get_state(instance_id)
    assert view.state == {"count": 0, "note": None, "label": "init"}
    assert view.status == "created"
    assert not is_tool_pinned("git_ops")  # lease released on cancellation


def test_call_without_executor_is_dependency_unavailable(tmp_path):
    skill_dir = _write_skill(
        tmp_path, "counter", manifest=_counter_manifest(), files=_counter_files()
    )
    _store, runtime, session_id = _runtime(tmp_path, None)
    instance = runtime.create(skill_dir, session_id=session_id)
    with pytest.raises(SkillObjectError) as excinfo:
        runtime.call(instance.instance_id, "peek", {})
    assert excinfo.value.code == ERROR_DEPENDENCY_UNAVAILABLE


# ------------------------------
# Access, kinds, lifecycle
# ------------------------------


def test_object_protected_method_not_externally_callable(tmp_path):
    def executor(request):  # pragma: no cover - must never run
        raise AssertionError("executor must not run")

    _store, runtime, instance_id = _counter_instance(tmp_path, executor)
    with pytest.raises(SkillObjectError) as excinfo:
        runtime.call(instance_id, "helper", {})
    assert excinfo.value.code == ERROR_ACCESS_DENIED
    with pytest.raises(SkillObjectError) as excinfo:
        runtime.call(instance_id, "secret_step", {})
    assert excinfo.value.code == ERROR_ACCESS_DENIED


def test_call_unknown_method(tmp_path):
    _store, runtime, instance_id = _counter_instance(tmp_path, lambda req: {})
    with pytest.raises(SkillObjectError) as excinfo:
        runtime.call(instance_id, "nonexistent", {})
    assert excinfo.value.code == ERROR_METHOD_NOT_FOUND


def test_call_tool_kind_is_staged_error(tmp_path):
    # tool-kind methods stay staged (design 5.2); skill-kind
    # methods execute by delegation since PR4 and are covered by
    # test_agent_skills_object_composition.py.
    _store, runtime, instance_id = _counter_instance(tmp_path, lambda req: {})
    with pytest.raises(SkillObjectError) as excinfo:
        runtime.call(instance_id, "direct_tool", {})
    assert excinfo.value.code == ERROR_METHOD_NOT_IMPLEMENTED


def test_call_finish_during_execution_does_not_reactivate(tmp_path):
    holder = {}

    def executor(request):
        # finish() lands while the first call is still executing.
        holder["runtime"].finish(request.instance_id)
        return {"result": {"count": 0}}

    _store, runtime, instance_id = _counter_instance(tmp_path, executor)
    holder["runtime"] = runtime
    outcome = runtime.call(instance_id, "peek", {})
    # The call itself succeeded, but activation must not overwrite
    # the terminal transition: the instance stays finished.
    assert outcome["ok"] is True
    assert outcome["status"] == "finished"
    view = runtime.get_state(instance_id)
    assert view.status == "finished"
    assert view.closed_at is not None


def test_call_on_finished_instance_rejected(tmp_path):
    def executor(request):
        return {"result": {"count": 0}}

    _store, runtime, instance_id = _counter_instance(tmp_path, executor)
    runtime.finish(instance_id)
    with pytest.raises(SkillObjectError) as excinfo:
        runtime.call(instance_id, "peek", {})
    assert excinfo.value.code == "INSTANCE_NOT_WRITABLE"


def test_object_definition_change_in_prompt_file_rejected(tmp_path):
    def executor(request):  # pragma: no cover - must never run
        raise AssertionError("executor must not run")

    skill_dir = _write_skill(
        tmp_path, "counter", manifest=_counter_manifest(), files=_counter_files()
    )
    _store, runtime, session_id = _runtime(tmp_path, executor)
    instance = runtime.create(skill_dir, session_id=session_id)
    # Change the method's prompt file after creation.
    (skill_dir / "references" / "bump.md").write_text(
        "# Bump\nChanged instructions.\n", encoding="utf-8"
    )
    with pytest.raises(SkillObjectError) as excinfo:
        runtime.call(instance.instance_id, "bump", {"by": 1})
    assert excinfo.value.code == ERROR_DEFINITION_CHANGED


# ------------------------------
# Tool leases (design 7.1)
# ------------------------------


def test_lease_api_basics():
    assert acquire_tool_lease("git_ops", "inst-a") is True
    # Reference-counted per owner: a second acquisition by the same
    # instance is a second reference, not a no-op.
    assert acquire_tool_lease("git_ops", "inst-a") is True
    assert acquire_tool_lease("git_ops", "inst-b") is True
    assert is_tool_pinned("git_ops")
    assert list_pinned_tools() == {}  # legacy view unchanged by leases
    assert list_tool_leases() == {"git_ops": ["inst-a", "inst-b"]}
    assert release_tool_lease("git_ops", "inst-a") is True
    assert is_tool_pinned("git_ops")  # inst-a still holds one reference
    assert list_tool_leases() == {"git_ops": ["inst-a", "inst-b"]}
    assert release_tool_lease("git_ops", "inst-a") is True
    assert is_tool_pinned("git_ops")  # inst-b still holds it
    assert release_tool_lease("git_ops", "inst-a") is False  # already gone
    assert release_tool_lease("git_ops", "inst-b") is True
    assert not is_tool_pinned("git_ops")
    assert acquire_tool_lease("", "inst-a") is False
    assert acquire_tool_lease("git_ops", "") is False


def test_object_tool_leases_parallel_instances(tmp_path):
    entered = threading.Event()
    release_gate = threading.Event()
    outcome: dict = {}

    def blocking_executor(request):
        entered.set()
        assert release_gate.wait(timeout=30)
        return {"result": {"count": 1}, "state_update": {"count": 1}}

    def quick_executor(request):
        return {"result": {"count": 2}, "state_update": {"count": 2}}

    skill_dir = _write_skill(
        tmp_path, "counter", manifest=_counter_manifest(), files=_counter_files()
    )
    store = SessionStore(tmp_path / "sessions.sqlite3")
    session = store.create_session(project="demo", entry_point="test")
    runtime_a = SkillObjectRuntime(store, prompt_executor=blocking_executor)
    runtime_b = SkillObjectRuntime(store, prompt_executor=quick_executor)
    inst_a = runtime_a.create(skill_dir, session_id=session.session_id)
    inst_b = runtime_b.create(skill_dir, session_id=session.session_id)

    def run_a():
        try:
            outcome["a"] = runtime_a.call(inst_a.instance_id, "bump", {"by": 1})
        except BaseException as e:  # surfaced by the assertions below
            outcome["a_error"] = e

    thread = threading.Thread(target=run_a)
    thread.start()
    try:
        assert entered.wait(timeout=30)
        # Instance A's call is in flight and holds the git_ops lease.
        assert list_tool_leases() == {"git_ops": [inst_a.instance_id]}
        # Instance B calls the same tool-using method and finishes;
        # its lease is released but A's lease keeps the tool pinned.
        result_b = runtime_b.call(inst_b.instance_id, "bump", {"by": 2})
        assert result_b["ok"] is True
        assert is_tool_pinned("git_ops")
        assert list_tool_leases() == {"git_ops": [inst_a.instance_id]}
    finally:
        release_gate.set()
        thread.join(timeout=30)
    assert "a_error" not in outcome
    assert outcome["a"]["ok"] is True
    # Both calls done: no lease remains.
    assert not is_tool_pinned("git_ops")
    assert list_tool_leases() == {}


def test_overlapping_calls_same_instance_keep_lease(tmp_path):
    entered = threading.Event()
    release_gate = threading.Event()
    outcome: dict = {}

    def blocking_executor(request):
        entered.set()
        assert release_gate.wait(timeout=30)
        return {"result": {"count": 1}}

    def quick_executor(request):
        return {"result": {"count": 2}}

    skill_dir = _write_skill(
        tmp_path, "counter", manifest=_counter_manifest(), files=_counter_files()
    )
    store = SessionStore(tmp_path / "sessions.sqlite3")
    session = store.create_session(project="demo", entry_point="test")
    runtime_a = SkillObjectRuntime(store, prompt_executor=blocking_executor)
    runtime_b = SkillObjectRuntime(store, prompt_executor=quick_executor)
    instance = runtime_a.create(skill_dir, session_id=session.session_id)

    def run_a():
        try:
            outcome["a"] = runtime_a.call(instance.instance_id, "bump", {"by": 1})
        except BaseException as e:  # surfaced by the assertions below
            outcome["a_error"] = e

    thread = threading.Thread(target=run_a)
    thread.start()
    try:
        assert entered.wait(timeout=30)
        # A second call on the SAME instance runs to completion
        # while the first is still blocked inside its executor.
        result_b = runtime_b.call(instance.instance_id, "bump", {"by": 2})
        assert result_b["ok"] is True
        # The finished call released only its own reference: the
        # blocked call's lease still keeps the tool pinned.
        assert is_tool_pinned("git_ops")
        assert list_tool_leases() == {"git_ops": [instance.instance_id]}
    finally:
        release_gate.set()
        thread.join(timeout=30)
    assert "a_error" not in outcome
    assert outcome["a"]["ok"] is True
    assert not is_tool_pinned("git_ops")
    assert list_tool_leases() == {}


def test_lease_released_when_instance_finishes_while_leased(tmp_path):
    _store, runtime, instance_id = _counter_instance(tmp_path, lambda req: {})
    acquire_tool_lease("git_ops", instance_id)
    acquire_tool_lease("cmd_exec_json", instance_id)
    acquire_tool_lease("git_ops", "another-instance")
    runtime.finish(instance_id)
    # Only this instance's leases are gone.
    assert list_tool_leases() == {"git_ops": ["another-instance"]}
    assert is_tool_pinned("git_ops")


def test_object_and_legacy_tool_pins_do_not_interfere(tmp_path):
    _store, runtime, instance_id = _counter_instance(tmp_path, lambda req: {})

    # Legacy side: pin via the skill-history path, lease via objects.
    pin_skill_tools("git_ops cmd_exec_json")
    acquire_tool_lease("git_ops", instance_id)
    assert list_pinned_tools() == {
        "cmd_exec_json": "active Agent Skill",
        "git_ops": "active Agent Skill",
    }

    # finish_skill releases ONLY legacy pins; the lease survives.
    messages: list = []
    core = SimpleNamespace(rewrite_current_log_from_messages=lambda m: None)
    finish_skill = make_finish_skill_handler(messages, core=core)
    finish_skill("done")
    assert list_pinned_tools() == {}
    assert list_tool_leases() == {"git_ops": [instance_id]}
    assert is_tool_pinned("git_ops")  # still held by the lease
    assert not is_tool_pinned("cmd_exec_json")

    # The object runtime's finish releases ONLY the instance's
    # leases; a legacy pin placed afterwards survives it.
    pin_tool("git_ops", reason="legacy")
    runtime.finish(instance_id)
    assert list_tool_leases() == {}
    assert list_pinned_tools() == {"git_ops": "legacy"}
    assert is_tool_pinned("git_ops")
    unpin_tool("git_ops")
    assert not is_tool_pinned("git_ops")


# ------------------------------
# Shipped examples
# ------------------------------


@pytest.fixture()
def trusted_repo():
    """Trust this repository, so its ./skills (the shipped examples and the
    skills they compose by name) are on the default skill roots."""
    from uagent.tools.agent_skills_shared import trust_project

    trust_project(str(REPO_ROOT))


def test_pr_watch_example_call(trusted_repo, tmp_path):
    item_entry = {
        "key": "awaku7/agentcli#618",
        "label": "feat: example",
        "last_status": "ci=pending codex=unknown",
        "last_summary": "CI 実行中",
    }

    def executor(request):
        if request.method_name == "add_watch":
            assert request.inputs == {
                "key": "awaku7/agentcli#618",
                "label": "feat: example",
            }
            return {
                "result": {"key": "awaku7/agentcli#618", "added": True},
                "state_update": {"items": [item_entry]},
            }
        return {"result": {"text": "変化はありません"}}

    store = SessionStore(tmp_path / "sessions.sqlite3")
    session = store.create_session(project="demo", entry_point="test")
    runtime = SkillObjectRuntime(store, prompt_executor=executor)
    instance = runtime.create(
        REPO_ROOT / "skills" / "pr-watch", session_id=session.session_id
    )
    outcome = runtime.call(
        instance.instance_id,
        "add_watch",
        {"key": "awaku7/agentcli#618", "label": "feat: example"},
    )
    assert outcome["ok"] is True
    assert outcome["state_revision"] == 2
    assert runtime.get_state(instance.instance_id).state == {
        "items": [item_entry],
        "prs": [],
    }
    # report declares no state_update_schema and returns none: fine.
    outcome = runtime.call(instance.instance_id, "report", {"changes": []})
    assert outcome["result"] == {"text": "変化はありません"}
    assert outcome["state_revision"] == 2


def test_pr_watch_example_check_override_executes(trusted_repo, tmp_path):
    """The shipped pr-watch inherits check's contract from watch-base
    but executes its own PR-specific procedure body."""
    item_entry = {
        "key": "awaku7/agentcli#618",
        "label": "feat: example",
        "last_status": "merge_ready",
        "last_summary": "CI が全部緑で Codex がクリーン",
    }
    prs_entry = {
        "repo": "awaku7/agentcli",
        "number": 618,
        "head": "abc123",
        "ci_status": "green",
        "codex_status": "clean",
    }
    seen_bodies: dict = {}

    def executor(request):
        seen_bodies[request.method_name] = request.body
        if request.method_name == "check":
            assert request.inputs == {}
            return {
                "result": {
                    "results": [
                        {
                            "key": "awaku7/agentcli#618",
                            "changed": True,
                            "status": "merge_ready",
                            "summary": "CI が全部緑で Codex がクリーン",
                        }
                    ]
                },
                "state_update": {"items": [item_entry], "prs": [prs_entry]},
            }
        return {"result": {"text": ""}}

    store = SessionStore(tmp_path / "sessions.sqlite3")
    session = store.create_session(project="demo", entry_point="test")
    runtime = SkillObjectRuntime(store, prompt_executor=executor)
    instance = runtime.create(
        REPO_ROOT / "skills" / "pr-watch", session_id=session.session_id
    )
    # Created from the real directory, definition pinned, initial state
    # is the base's items plus pr-watch's additions-only prs key.
    assert instance.skill_name == "pr-watch"
    assert instance.definition_hash
    assert instance.state == {"items": [], "prs": []}

    methods = {m.name: m for m in runtime.list_methods(instance.instance_id)}
    assert set(methods) == {"add_watch", "check", "handle_findings", "report"}
    # check's I/O contract is watch-base's: the output schema is the
    # base's file, and the input is the base's void schema.
    assert "watch-base" in str(methods["check"].output_schema_path)
    assert methods["check"].input_schema == {
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    }

    outcome = runtime.call(instance.instance_id, "check", {})
    assert outcome["ok"] is True
    # The executor received pr-watch's own check.md (the override), not
    # the base's generic procedure.
    assert "pr-watch による差し替え" in seen_bodies["check"]
    assert "codex-review-state" in seen_bodies["check"]
    # The state update passed validation and was saved.
    assert runtime.get_state(instance.instance_id).state == {
        "items": [item_entry],
        "prs": [prs_entry],
    }


def test_pr_watch_example_add_watch_super_expands(trusted_repo, tmp_path):
    """The shipped pr-watch overrides add_watch with a {{super}} body:
    the executor receives its own gh prerequisite steps followed by
    watch-base's registration procedure, spliced in that order."""
    item_entry = {
        "key": "awaku7/agentcli#618",
        "label": "feat: example",
        "last_status": "unknown",
        "last_summary": "",
    }
    seen: dict = {}

    def executor(request):
        seen["body"] = request.body
        return {
            "result": {"key": "awaku7/agentcli#618", "added": True},
            "state_update": {"items": [item_entry]},
        }

    store = SessionStore(tmp_path / "sessions.sqlite3")
    session = store.create_session(project="demo", entry_point="test")
    runtime = SkillObjectRuntime(store, prompt_executor=executor)
    instance = runtime.create(
        REPO_ROOT / "skills" / "pr-watch", session_id=session.session_id
    )
    outcome = runtime.call(
        instance.instance_id,
        "add_watch",
        {"key": "awaku7/agentcli#618", "label": "feat: example"},
    )
    assert outcome["ok"] is True
    body = seen["body"]
    assert "{{super}}" not in body
    # pr-watch's own prerequisite text comes first, then the base's
    # registration steps spliced in by the super expansion.
    assert "gh auth login" in body
    assert "対象を items に追加する" in body
    assert body.index("gh auth login") < body.index("対象を items に追加する")
    assert runtime.get_state(instance.instance_id).state == {
        "items": [item_entry],
        "prs": [],
    }


def test_mr_watch_example_check_override_executes(trusted_repo, tmp_path):
    """The shipped mr-watch chains watch-base -> pr-watch -> mr-watch:
    check's contract still comes from watch-base, but the executed
    procedure body is mr-watch's GitLab one."""
    item_entry = {
        "key": "group/project!42",
        "label": "feat: example MR",
        "last_status": "pipeline=success discussions=0",
        "last_summary": "パイプライン成功、未解決の指摘なし",
    }
    mrs_entry = {
        "project": "group/project",
        "iid": 42,
        "head": "def456",
        "pipeline_status": "success",
        "open_discussions": 0,
    }
    seen_bodies: dict = {}

    def executor(request):
        seen_bodies[request.method_name] = request.body
        if request.method_name == "check":
            assert request.inputs == {}
            return {
                "result": {
                    "results": [
                        {
                            "key": "group/project!42",
                            "changed": True,
                            "status": "pipeline=success discussions=0",
                            "summary": "パイプライン成功、未解決の指摘なし",
                        }
                    ]
                },
                "state_update": {"items": [item_entry], "mrs": [mrs_entry]},
            }
        return {"result": {"text": ""}}

    store = SessionStore(tmp_path / "sessions.sqlite3")
    session = store.create_session(project="demo", entry_point="test")
    runtime = SkillObjectRuntime(store, prompt_executor=executor)
    instance = runtime.create(
        REPO_ROOT / "skills" / "mr-watch", session_id=session.session_id
    )
    assert instance.skill_name == "mr-watch"
    assert instance.definition_hash
    # items from watch-base, prs inherited (unused) from pr-watch, and
    # mr-watch's own additions-only mrs key.
    assert instance.state == {"items": [], "prs": [], "mrs": []}

    methods = {m.name: m for m in runtime.list_methods(instance.instance_id)}
    assert set(methods) == {"add_watch", "check", "handle_findings", "report"}
    assert "watch-base" in str(methods["check"].output_schema_path)
    assert methods["check"].input_schema == {
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    }
    # handle_findings is also overridden in mr-watch, while its I/O
    # schemas remain pr-watch's declaration.
    assert "pr-watch" in str(methods["handle_findings"].input_schema_path)
    assert "mr-watch" in str(methods["handle_findings"].source_path)

    outcome = runtime.call(instance.instance_id, "check", {})
    assert outcome["ok"] is True
    # The executor received mr-watch's own GitLab check.md.
    assert "mr-watch による差し替え" in seen_bodies["check"]
    assert "glab" in seen_bodies["check"]
    assert "codex-review-state" not in seen_bodies["check"]
    # The state update passed validation and was saved; prs stays empty.
    assert runtime.get_state(instance.instance_id).state == {
        "items": [item_entry],
        "prs": [],
        "mrs": [mrs_entry],
    }


# ------------------------------
# Super expansion (design 5.6)
# ------------------------------


def _super_skill(
    root: Path,
    name: str,
    body: str,
    *,
    extends: str | None = None,
    source: str = "references/work.md",
) -> Path:
    method: dict = {
        "kind": "prompt",
        "source": source,
        "input_schema": "void",
        "output_schema": "void",
    }
    manifest: dict = {"schema": "uag-object-skill/v1", "methods": {"work": method}}
    if extends is not None:
        # An override keeps the parent's I/O schemas; only the
        # implementation source is replaced.
        manifest["extends"] = extends
        manifest["methods"] = {"work": {"source": source}}
    return _write_skill(root, name, manifest=manifest, files={source: body})


def _super_instance(tmp_path: Path, executor, leaf: Path, root: Path):
    _store, runtime, session_id = _runtime(tmp_path, executor)
    instance = runtime.create(str(leaf), session_id=session_id, roots=[str(root)])
    return _store, runtime, instance.instance_id


def test_call_super_splices_parent_body(tmp_path):
    root = tmp_path / "skills"
    _super_skill(root, "super-parent", "PARENT BODY\n")
    leaf = _super_skill(
        root,
        "super-child",
        "PRE\n{{super}}\nPOST\n",
        extends="super-parent",
        source="references/work-child.md",
    )
    seen = {}

    def executor(request):
        seen["body"] = request.body
        return {"result": None}

    _store, runtime, instance_id = _super_instance(tmp_path, executor, leaf, root)
    outcome = runtime.call(instance_id, "work", {})
    assert outcome["ok"] is True
    assert seen["body"] == "PRE\nPARENT BODY\nPOST\n"


def test_call_super_three_level_chain_expands_in_order(tmp_path):
    root = tmp_path / "skills"
    _super_skill(root, "super-root", "ROOT\n", source="references/root.md")
    _super_skill(
        root,
        "super-mid",
        "MID PRE\n{{super}}\nMID POST\n",
        extends="super-root",
        source="references/mid.md",
    )
    leaf = _super_skill(
        root,
        "super-leaf",
        "LEAF PRE\n{{super}}\nLEAF POST\n",
        extends="super-mid",
        source="references/leaf.md",
    )
    seen = {}

    def executor(request):
        seen["body"] = request.body
        return {"result": None}

    _store, runtime, instance_id = _super_instance(tmp_path, executor, leaf, root)
    outcome = runtime.call(instance_id, "work", {})
    assert outcome["ok"] is True
    assert seen["body"] == "LEAF PRE\nMID PRE\nROOT\nMID POST\nLEAF POST\n"


def test_call_super_expansion_uses_pinned_bytes(tmp_path):
    # A full call() after an on-disk edit is rejected with
    # DEFINITION_CHANGED (design 6.1), so the pinned-bytes property
    # is asserted at _method_body -- the single place the executor
    # body is produced from -- with the parent file changed on disk
    # after create().
    from uagent.runtime.skill_object_runtime import _snapshot_files_by_path

    root = tmp_path / "skills"
    parent = _super_skill(root, "super-parent", "PARENT BODY\n")
    leaf = _super_skill(
        root,
        "super-child",
        "PRE\n{{super}}\nPOST\n",
        extends="super-parent",
        source="references/work-child.md",
    )

    def executor(request):  # pragma: no cover - body built directly
        raise AssertionError("executor must not run in this test")

    store, runtime, instance_id = _super_instance(tmp_path, executor, leaf, root)
    (parent / "references" / "work.md").write_text(
        "CHANGED ON DISK\n", encoding="utf-8"
    )
    row = store.get_skill_object_instance(instance_id)
    files_by_path = _snapshot_files_by_path(row["snapshot"])
    method = next(m for m in runtime.list_methods(instance_id) if m.name == "work")
    body = SkillObjectRuntime._method_body(method, files_by_path)
    assert body == "PRE\nPARENT BODY\nPOST\n"
