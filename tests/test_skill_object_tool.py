"""PR4 of the object-oriented skills design: the ``skill_object``
tool (tools/skill_object_tool.py).

Covers the full round trip create -> list_methods -> call ->
get_state -> finish through the tool's ``run_tool`` with a stubbed
executor factory, the SkillObjectError -> envelope mapping, the
missing-store failure, and one end-to-end pass through the tool
with the REAL production executor driven by a fake LLM client.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from uagent.runtime import skill_object_executor
from uagent.runtime.session_store import SessionStore
from uagent.tools import skill_object_tool
from uagent.tools._tool_load_util import _PINNED_TOOLS, _TOOL_LEASES
from uagent.tools.context import ToolCallbacks, get_callbacks, init_callbacks
from uagent.tools.skill_history import _ACTIVE_SKILL_PINNED_TOOLS

# ------------------------------
# Fixtures
# ------------------------------


def _write_greeter(root: Path) -> Path:
    skill_dir = root / "greeter"
    (skill_dir / "references").mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: greeter\ndescription: test greeter\n"
        'metadata:\n  uag-object-spec: "uag-object.json"\n'
        "---\n# Greeter\n",
        encoding="utf-8",
    )
    manifest = {
        "schema": "uag-object-skill/v1",
        "state": {
            "schema": "references/state.schema.json",
            "initial": {"greetings": 0},
        },
        "methods": {
            "greet": {
                "kind": "prompt",
                "source": "references/greet.md",
                "input_schema": "references/in.schema.json",
                "output_schema": "references/out.schema.json",
                "state_update_schema": "references/update.schema.json",
                "tools": [],
            },
            "hidden": {
                "kind": "prompt",
                "visibility": "protected",
                "source": "references/greet.md",
                "input_schema": "void",
                "output_schema": "void",
            },
        },
    }
    (skill_dir / "uag-object.json").write_text(json.dumps(manifest), encoding="utf-8")
    docs = {
        "references/state.schema.json": {
            "type": "object",
            "properties": {"greetings": {"type": "integer"}},
            "required": ["greetings"],
            "additionalProperties": False,
        },
        "references/in.schema.json": {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
            "additionalProperties": False,
        },
        "references/out.schema.json": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
            "additionalProperties": False,
        },
        "references/update.schema.json": {
            "type": "object",
            "properties": {"greetings": {"type": "integer"}},
            "additionalProperties": False,
        },
    }
    for rel, doc in docs.items():
        (skill_dir / rel).write_text(json.dumps(doc), encoding="utf-8")
    (skill_dir / "references" / "greet.md").write_text(
        "# Greet\nGreet the named person.\n", encoding="utf-8"
    )
    return skill_dir


@pytest.fixture(autouse=True)
def _clean_tool_pins():
    _PINNED_TOOLS.clear()
    _TOOL_LEASES.clear()
    _ACTIVE_SKILL_PINNED_TOOLS.clear()
    yield
    _PINNED_TOOLS.clear()
    _TOOL_LEASES.clear()
    _ACTIVE_SKILL_PINNED_TOOLS.clear()


@pytest.fixture
def _env(tmp_path, monkeypatch):
    """A real Session Store + session, callbacks installed, and
    the fixture skill discoverable through the default roots."""
    _write_greeter(tmp_path)
    monkeypatch.setenv("UAGENT_SKILLS_DIRS", str(tmp_path))
    store = SessionStore(tmp_path / "sessions.sqlite3")
    session = store.create_session(project="demo", entry_point="test")
    previous = get_callbacks()
    init_callbacks(
        ToolCallbacks(
            session_store=store,
            session_id=session.session_id,
            is_cancelled=lambda: False,
        )
    )
    yield store, session.session_id
    init_callbacks(previous)
    store.close()


def _stub_executor_factory(monkeypatch) -> None:
    def fake_executor(request):
        return {
            "result": {"text": f"Hello, {request.inputs['name']}!"},
            "state_update": {"greetings": request.state["greetings"] + 1},
        }

    monkeypatch.setattr(
        skill_object_executor,
        "make_prompt_executor",
        lambda cb, store=None: fake_executor,
    )


def _call_tool(args: dict) -> dict:
    return json.loads(skill_object_tool.run_tool(args))


# ------------------------------
# Round trip with a stubbed executor factory
# ------------------------------


def test_tool_round_trip(_env, monkeypatch):
    _stub_executor_factory(monkeypatch)

    created = _call_tool({"action": "create", "skill": "greeter"})
    assert created["ok"] is True
    instance_id = created["d"]["instance_id"]
    assert created["d"]["skill_name"] == "greeter"
    assert created["d"]["status"] == "created"
    assert created["d"]["state"] == {"greetings": 0}

    listed = _call_tool({"action": "list_methods", "instance_id": instance_id})
    assert listed["ok"] is True
    methods = {m["name"]: m for m in listed["d"]["methods"]}
    assert set(methods) == {"greet", "hidden"}
    assert methods["greet"]["kind"] == "prompt"
    assert methods["hidden"]["visibility"] == "protected"

    called = _call_tool(
        {
            "action": "call",
            "instance_id": instance_id,
            "method": "greet",
            "inputs": {"name": "Ada"},
        }
    )
    assert called["ok"] is True
    assert called["d"]["result"] == {"text": "Hello, Ada!"}
    assert called["d"]["status"] == "active"

    state = _call_tool({"action": "get_state", "instance_id": instance_id})
    assert state["ok"] is True
    assert state["d"]["state"] == {"greetings": 1}
    assert state["d"]["state_revision"] == called["d"]["state_revision"]

    finished = _call_tool({"action": "finish", "instance_id": instance_id})
    assert finished["ok"] is True
    assert finished["d"]["status"] == "finished"
    assert finished["d"]["closed_at"] is not None


# ------------------------------
# Error mapping
# ------------------------------


def test_tool_unknown_action_is_invalid_args(_env):
    out = _call_tool({"action": "bogus"})
    assert out["ok"] is False
    assert out["st"] == "args"
    assert out["d"]["error_code"] == "INVALID_INPUT"


def test_tool_missing_params_are_invalid_args(_env):
    out = _call_tool({"action": "create"})
    assert out["ok"] is False
    assert out["st"] == "args"

    out = _call_tool({"action": "get_state"})
    assert out["ok"] is False
    assert out["st"] == "args"

    out = _call_tool({"action": "call", "instance_id": "x"})
    assert out["ok"] is False
    assert out["st"] == "args"


def test_tool_unknown_instance(_env):
    out = _call_tool({"action": "get_state", "instance_id": "no-such"})
    assert out["ok"] is False
    assert out["st"] == "err"
    assert out["d"]["error_code"] == "INSTANCE_NOT_FOUND"


def test_tool_invalid_input_and_access_denied_mapping(_env, monkeypatch):
    _stub_executor_factory(monkeypatch)
    created = _call_tool({"action": "create", "skill": "greeter"})
    instance_id = created["d"]["instance_id"]

    bad_inputs = _call_tool(
        {
            "action": "call",
            "instance_id": instance_id,
            "method": "greet",
            "inputs": {"name": 123},
        }
    )
    assert bad_inputs["ok"] is False
    assert bad_inputs["st"] == "args"
    assert bad_inputs["d"]["error_code"] == "INVALID_INPUT"

    denied = _call_tool(
        {
            "action": "call",
            "instance_id": instance_id,
            "method": "hidden",
            "inputs": {},
        }
    )
    assert denied["ok"] is False
    assert denied["st"] == "perm"
    assert denied["d"]["error_code"] == "ACCESS_DENIED"


def test_tool_rejects_other_sessions_instance(_env, monkeypatch):
    _stub_executor_factory(monkeypatch)
    store, _session_id = _env
    created = _call_tool({"action": "create", "skill": "greeter"})
    instance_id = created["d"]["instance_id"]

    # Switch the current callbacks to a different session backed by
    # the SAME store: every non-create action on the first session's
    # instance must be denied, not read / called / finished.
    other = store.create_session(project="demo", entry_point="test")
    previous = get_callbacks()
    init_callbacks(
        ToolCallbacks(
            session_store=store,
            session_id=other.session_id,
            is_cancelled=lambda: False,
        )
    )
    try:
        for args in (
            {"action": "list_methods", "instance_id": instance_id},
            {"action": "get_state", "instance_id": instance_id},
            {
                "action": "call",
                "instance_id": instance_id,
                "method": "greet",
                "inputs": {"name": "Ada"},
            },
            {"action": "finish", "instance_id": instance_id},
        ):
            out = _call_tool(args)
            assert out["ok"] is False, args
            assert out["st"] == "perm", args
            assert out["d"]["error_code"] == "ACCESS_DENIED", args
    finally:
        init_callbacks(previous)

    # The denied attempts changed nothing on the owner's side.
    state = _call_tool({"action": "get_state", "instance_id": instance_id})
    assert state["ok"] is True
    assert state["d"]["status"] == "created"
    assert state["d"]["state"] == {"greetings": 0}


def test_tool_missing_store_fails_cleanly(tmp_path):
    previous = get_callbacks()
    init_callbacks(ToolCallbacks(session_store=None, session_id=None))
    try:
        out = _call_tool({"action": "create", "skill": "greeter"})
    finally:
        init_callbacks(previous)
    assert out["ok"] is False
    assert out["st"] == "err"
    assert out["d"]["error_code"] == "DEPENDENCY_UNAVAILABLE"


# ------------------------------
# End to end: tool -> runtime -> real executor (fake LLM client)
# ------------------------------


class _FakeCompletions:
    def __init__(self, contents: list[str]):
        self._queue = list(contents)
        self.requests: list[dict] = []

    def create(self, **kwargs):
        self.requests.append(kwargs)
        content = self._queue.pop(0)
        message = SimpleNamespace(content=content, tool_calls=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=None)


def test_tool_end_to_end_with_real_executor(_env, monkeypatch):
    client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=_FakeCompletions(
                [
                    '{"result": {"text": "Hello, Ada!"},'
                    ' "state_update": {"greetings": 1}}'
                ]
            )
        )
    )
    monkeypatch.setattr(
        skill_object_executor,
        "make_client",
        lambda cb: ("openai", client, "fake-model"),
    )

    created = _call_tool({"action": "create", "skill": "greeter"})
    assert created["ok"] is True
    instance_id = created["d"]["instance_id"]

    called = _call_tool(
        {
            "action": "call",
            "instance_id": instance_id,
            "method": "greet",
            "inputs": {"name": "Ada"},
        }
    )
    assert called["ok"] is True
    assert called["d"]["result"] == {"text": "Hello, Ada!"}

    # The real executor ran the pinned method body as the system
    # prompt of a scoped conversation.
    requests = client.chat.completions.requests
    assert len(requests) == 1
    assert requests[0]["messages"][0]["content"].startswith("# Greet")

    state = _call_tool({"action": "get_state", "instance_id": instance_id})
    assert state["d"]["state"] == {"greetings": 1}
