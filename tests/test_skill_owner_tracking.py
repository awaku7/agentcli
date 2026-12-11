"""Owner tracking for active skills (pins + frontmatter hooks).

Skill runtime state is process-global in storage, but hosts such as
the Web UI run several rooms in one process.  Every active-skill
record and every skill-hooks overlay entry therefore carries an
owner key (see ``hooks_engine.current_skill_owner``):

- a Web room, resolved from the session-selection context the Web
  routes bind around command handling, from the Web room context the
  Web worker binds for the room it is running, or from the bound turn
  context's room id — all spell the same key;
- the default owner everywhere else (CLI / ownerless contexts).

Clearing one owner's skills (session switch, ``:skills clear``,
finish-all) must never release another owner's pins or hooks, and a
registry load must only merge the current owner's skill hooks.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from uagent import hooks_engine
from uagent.runtime.identity_context import TurnContext, bind_turn_context
from uagent.tools import skill_history
from uagent.tools._tool_load_util import _PINNED_TOOLS, is_tool_pinned
from uagent.tools.context import ToolCallbacks, init_callbacks
from uagent.tools.skills_load_tool import run_tool as skills_load_run_tool
from uagent.util_cmd_session import bind_session_selection_context


def _hook_names() -> set:
    """Skill names of the registered skill hooks (engine keys are paths)."""
    by_key = {rec["key"]: rec["name"] for rec in skill_history._ACTIVE_SKILLS.values()}
    return {by_key.get(k, k) for k in hooks_engine.registered_skill_hooks()}


def _by_name() -> dict:
    """Active skill records keyed by skill name (keys are paths, #668)."""
    return {rec["name"]: rec for rec in skill_history.active_skills().values()}


def _room(room_id: str) -> SimpleNamespace:
    return SimpleNamespace(room_id=room_id)


@pytest.fixture(autouse=True)
def _clean_skill_state():
    skill_history.clear_all_active_skills()
    hooks_engine.clear_skill_hooks()
    _PINNED_TOOLS.clear()
    yield
    skill_history.clear_all_active_skills()
    hooks_engine.clear_skill_hooks()
    _PINNED_TOOLS.clear()
    init_callbacks(ToolCallbacks())


def _write_skill(
    base: Path,
    dirname: str,
    *,
    name: str,
    allowed_tools: str = "",
    hook_command: str = "",
) -> Path:
    skill_dir = base / dirname
    skill_dir.mkdir(parents=True, exist_ok=True)
    lines = ["---", f"name: {name}", "description: test skill"]
    if allowed_tools:
        lines.append(f"allowed-tools: {allowed_tools}")
    if hook_command:
        lines.append("hooks:")
        lines.append("  Stop:")
        lines.append("    - hooks:")
        lines.append("        - type: command")
        lines.append(f"          command: echo '{hook_command}'")
    lines.append("---")
    lines.append("Do the thing.")
    (skill_dir / "SKILL.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return skill_dir


def _load(skill_dir: Path) -> dict:
    payload = json.loads(skills_load_run_tool({"skill_dir": str(skill_dir)}))
    assert payload["ok"] is True
    return payload["d"]


def _merged_skill_names(registry_path: str) -> set[str]:
    merged = hooks_engine.load_hooks_registry(registry_path)
    names: set[str] = set()
    for groups in merged.values():
        for group in groups:
            plugin_name = group.get("_plugin_name", "")
            if plugin_name.startswith("skill:"):
                names.add(plugin_name[len("skill:") :])
    # The engine labels hooks with the skill key (its directory, #668);
    # report the skill names the tests are written in.
    by_key = {rec["key"]: rec["name"] for rec in skill_history._ACTIVE_SKILLS.values()}
    return {by_key.get(key, key) for key in names}


def _web_turn(room_id: str) -> TurnContext:
    return TurnContext(
        principal_id="local",
        room_id=room_id,
        project_id="",
        session_id="session-1",
        entry_point="web",
        authenticated=True,
        authn_kind="browser",
    )


# ---------------------------------------------------------------------------
# Owner-scoped clearing
# ---------------------------------------------------------------------------


def test_clear_scoped_to_owner(tmp_path: Path) -> None:
    dir_a = _write_skill(
        tmp_path,
        "skill-a",
        name="skill-a",
        allowed_tools="tool_a shared_tool",
        hook_command="skill-a stop hook",
    )
    dir_b = _write_skill(
        tmp_path,
        "skill-b",
        name="skill-b",
        allowed_tools="tool_b shared_tool",
        hook_command="skill-b stop hook",
    )
    with bind_session_selection_context(_room("room-a")):
        _load(dir_a)
    with bind_session_selection_context(_room("room-b")):
        _load(dir_b)

    assert is_tool_pinned("tool_a")
    assert is_tool_pinned("tool_b")
    assert is_tool_pinned("shared_tool")
    assert set(_by_name()) == {"skill-a", "skill-b"}

    # Clearing room-a (e.g. its session switch) releases only room-a's
    # state; room-b's pins and hooks survive, including the shared pin.
    with bind_session_selection_context(_room("room-a")):
        skill_history.clear_active_skills()

    assert set(_by_name()) == {"skill-b"}
    assert not is_tool_pinned("tool_a")
    assert is_tool_pinned("tool_b")
    assert is_tool_pinned("shared_tool")
    assert set(_hook_names()) == {"skill-b"}

    # Clearing room-b then releases the shared pin as well.
    with bind_session_selection_context(_room("room-b")):
        skill_history.clear_active_skills()

    assert skill_history.active_skills() == {}
    assert not is_tool_pinned("shared_tool")
    assert hooks_engine.registered_skill_hooks() == {}


def test_session_switch_clear_keeps_other_room(tmp_path: Path) -> None:
    """The reported finding: :load in room B must not wipe room A."""
    from uagent.util_cmd_session import _clear_session_skills

    dir_a = _write_skill(
        tmp_path,
        "skill-a",
        name="skill-a",
        allowed_tools="tool_a",
        hook_command="skill-a stop hook",
    )
    dir_b = _write_skill(
        tmp_path,
        "skill-b",
        name="skill-b",
        allowed_tools="tool_b",
        hook_command="skill-b stop hook",
    )
    with bind_session_selection_context(_room("room-a")):
        _load(dir_a)
    with bind_session_selection_context(_room("room-b")):
        _load(dir_b)

    # Room B loads a session: only room B's active skills are released.
    with bind_session_selection_context(_room("room-b")):
        _clear_session_skills()

    assert set(_by_name()) == {"skill-a"}
    assert is_tool_pinned("tool_a")
    assert not is_tool_pinned("tool_b")
    assert set(_hook_names()) == {"skill-a"}


def test_default_owner_isolated_from_rooms(tmp_path: Path) -> None:
    from uagent.util_cmd_session import _clear_session_skills

    dir_a = _write_skill(tmp_path, "skill-a", name="skill-a", allowed_tools="tool_a")
    _load(dir_a)  # No binding: the default (CLI) owner.

    # A room's session switch does not touch the default owner's state.
    with bind_session_selection_context(_room("room-a")):
        _clear_session_skills()
    assert set(_by_name()) == {"skill-a"}
    assert is_tool_pinned("tool_a")

    # The default owner's own switch still clears it.
    _clear_session_skills()
    assert skill_history.active_skills() == {}
    assert not is_tool_pinned("tool_a")


# ---------------------------------------------------------------------------
# Fire-time scoping
# ---------------------------------------------------------------------------


def test_registry_merge_scoped_to_current_owner(tmp_path: Path) -> None:
    dir_a = _write_skill(
        tmp_path, "skill-a", name="skill-a", hook_command="skill-a stop hook"
    )
    dir_b = _write_skill(
        tmp_path, "skill-b", name="skill-b", hook_command="skill-b stop hook"
    )
    with bind_session_selection_context(_room("room-a")):
        _load(dir_a)
    with bind_session_selection_context(_room("room-b")):
        _load(dir_b)

    missing = str(tmp_path / "no-plugin-registry.json")

    # Each owner only sees (and fires) its own skill's hooks.
    with bind_session_selection_context(_room("room-a")):
        assert _merged_skill_names(missing) == {"skill-a"}
        hooks = hooks_engine.load_hooks_registry(missing)
        results = hooks_engine.fire_event("Stop", hooks)
    assert len(results) == 1
    assert "skill-a stop hook" in results[0].get("stdout", "")

    with bind_session_selection_context(_room("room-b")):
        assert _merged_skill_names(missing) == {"skill-b"}

    # The default owner sees neither room's hooks.
    assert _merged_skill_names(missing) == set()


def test_turn_and_command_contexts_share_owner(tmp_path: Path) -> None:
    """Turn-context and command-context bindings spell the same key."""
    from uagent.util_cmd_session import _clear_session_skills

    dir_a = _write_skill(
        tmp_path,
        "skill-a",
        name="skill-a",
        allowed_tools="tool_a",
        hook_command="skill-a stop hook",
    )
    # Registered during a Web turn (skills_load inside the round loop).
    with bind_turn_context(_web_turn("room-a")):
        _load(dir_a)
    assert set(_by_name()) == {"skill-a"}

    missing = str(tmp_path / "no-plugin-registry.json")
    # The room's turn fires the hooks; another room's turn does not.
    with bind_turn_context(_web_turn("room-a")):
        assert _merged_skill_names(missing) == {"skill-a"}
    with bind_turn_context(_web_turn("room-b")):
        assert _merged_skill_names(missing) == set()

    # The room's session-switch command (command context) clears what
    # its turns registered: the two bindings resolve to one owner.
    with bind_session_selection_context(_room("room-a")):
        _clear_session_skills()
    assert skill_history.active_skills() == {}
    assert hooks_engine.registered_skill_hooks() == {}
    assert not is_tool_pinned("tool_a")


# ---------------------------------------------------------------------------
# Same skill under two owners / owner-scoped finish
# ---------------------------------------------------------------------------


def test_same_skill_two_owners_finish_scoped(tmp_path: Path) -> None:
    dir_a = _write_skill(
        tmp_path,
        "demo-a",
        name="demo",
        allowed_tools="tool_a",
        hook_command="demo stop hook",
    )
    dir_b = _write_skill(
        tmp_path,
        "demo-b",
        name="demo",
        allowed_tools="tool_b",
        hook_command="demo stop hook",
    )
    with bind_session_selection_context(_room("room-a")):
        _load(dir_a)
    with bind_session_selection_context(_room("room-b")):
        _load(dir_b)
    assert is_tool_pinned("tool_a")
    assert is_tool_pinned("tool_b")

    messages = [
        {
            "role": "system",
            "content": f"[SKILL] name=demo path={dir_a}\n\nbody",
        }
    ]
    core = SimpleNamespace(
        rewrite_current_log_from_messages=lambda messages: "dummy.log"
    )
    finish = skill_history.make_finish_skill_handler(messages, core)
    with bind_session_selection_context(_room("room-a")):
        payload = json.loads(finish("done", "demo"))

    assert payload["status"] == "ok"
    # Room A's record is gone; room B's same-named skill is untouched.
    assert not is_tool_pinned("tool_a")
    assert is_tool_pinned("tool_b")
    remaining = _by_name()
    assert set(remaining) == {"demo"}
    assert remaining["demo"]["owner"] == "web-room:room-b"
    assert hooks_engine.registered_skill_hooks() != {}
    with bind_session_selection_context(_room("room-b")):
        assert _merged_skill_names(str(tmp_path / "none.json")) == {"demo"}


# ---------------------------------------------------------------------------
# Web worker room context (UserPromptSubmit before the turn binding)
# ---------------------------------------------------------------------------


def test_web_room_context_resolves_owner(tmp_path: Path) -> None:
    """The room context the Web worker binds resolves the room owner.

    The single-process Web worker binds its room (``set_context_web_room``)
    before dispatching ``UserPromptSubmit`` hooks, at a point where
    neither the session-selection context nor a turn context is bound
    in that thread.  The resolver must still find the room's owner.
    """
    from uagent.web_impl.rooms import (
        WebRoom,
        reset_context_web_room,
        set_context_web_room,
    )

    dir_a = _write_skill(
        tmp_path, "skill-a", name="skill-a", hook_command="skill-a stop hook"
    )
    with bind_session_selection_context(_room("room-a")):
        _load(dir_a)

    missing = str(tmp_path / "no-plugin-registry.json")

    token = set_context_web_room(WebRoom("room-a"))
    try:
        assert hooks_engine.current_skill_owner() == "web-room:room-a"
        assert _merged_skill_names(missing) == {"skill-a"}
    finally:
        reset_context_web_room(token)

    # Another room's context does not expose room-a's hooks, and no
    # binding at all falls back to the (empty) default owner.
    token = set_context_web_room(WebRoom("room-b"))
    try:
        assert hooks_engine.current_skill_owner() == "web-room:room-b"
        assert _merged_skill_names(missing) == set()
    finally:
        reset_context_web_room(token)
    assert hooks_engine.current_skill_owner() == ""


def test_web_worker_prompt_submit_hook_fires_for_room_owner(
    monkeypatch, tmp_path: Path
) -> None:
    """End to end: a room's skill UserPromptSubmit hook blocks in the worker.

    Regression test for the review finding on the single-process Web
    worker: it fired ``UserPromptSubmit`` before binding the turn
    identity, so the owner resolver returned the default owner and the
    room's skill hooks silently never ran.
    """
    import threading

    from uagent.web_impl import agent_worker
    from uagent.web_impl.rooms import WebRoom

    monkeypatch.setenv("UAGENT_PROVIDER", "offline-test")
    monkeypatch.setattr(agent_worker, "resolve_identity_mode", lambda: "local")
    monkeypatch.setattr(
        agent_worker.web_manager, "execution_profile", "local_trusted", raising=False
    )
    monkeypatch.setattr(
        agent_worker.web_manager, "sandbox_enabled", False, raising=False
    )
    core = SimpleNamespace(
        log_message=lambda message: None,
        auto_pilot_active=False,
        interrupt_lock=threading.Lock(),
        interrupt_requested=False,
        status_busy=False,
        status_label="IDLE",
        _last_round_outcome={},
    )
    monkeypatch.setattr(agent_worker, "core", core)
    monkeypatch.setattr(
        agent_worker.providers,
        "make_client",
        lambda _core: ("offline-test", object(), "test-model"),
    )
    llm_calls: list[bool] = []
    monkeypatch.setattr(
        agent_worker.llm_util,
        "run_llm_rounds",
        lambda *args, **kwargs: llm_calls.append(True),
    )

    room = WebRoom("ups-room")
    room.base_dir = str(tmp_path)
    room.history_initialized = True

    hooks = {
        "UserPromptSubmit": [
            {
                "hooks": [
                    {
                        "type": "command",
                        "command": (
                            'echo \'{"decision": "block", '
                            '"reason": "blocked by room skill"}\''
                        ),
                    }
                ]
            }
        ]
    }
    # Registered the way a :skills command in this room registers it:
    # under the room owner resolved from the session-selection context.
    with bind_session_selection_context(room):
        assert hooks_engine.register_skill_hooks("ups-skill", hooks)

    agent_worker.run_agent_worker(room, "hello")

    # The hook fired and blocked the turn: the LLM never ran and the
    # block reason is the room's assistant message.
    assert llm_calls == []
    assert any(
        message.get("role") == "assistant"
        and "blocked by room skill" in str(message.get("content"))
        for message in room.messages
    )
