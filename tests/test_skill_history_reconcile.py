"""Turn-start reconciliation of active skills from the history.

Web turns run in worker processes that never saw the parent
process's ``:skills`` activation: active-skill registrations are
process-local and do not travel with the room state.  The history is
the one activation record that does cross, so the worker re-derives
its registrations from the ``[SKILL]`` messages at turn start
(``skill_history.reconcile_active_skills_from_messages``):

- a skill whose message is in the history is registered under the
  current owner, with the pins its activation message records and
  the hooks its SKILL.md still matches to the recorded digest;
- a derived registration whose message has left the history is
  released (the skill was finished where its message was removed);
- a registration made directly in the process (an in-turn
  ``skills_load`` inserts no message) is left untouched;
- a skill whose file vanished is skipped without failing the turn.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from uagent import hooks_engine
from uagent.tools import skill_history
from uagent.tools._tool_load_util import _PINNED_TOOLS, is_tool_pinned
from uagent.tools.context import ToolCallbacks, init_callbacks
from uagent.tools.skills_load_tool import run_tool as skills_load_run_tool
from uagent.util_cmd_session import bind_session_selection_context
from uagent.util_message import _format_skill_system_content


def _by_name() -> dict:
    """Active skill records keyed by skill name (keys are paths, #668)."""
    return {rec["name"]: rec for rec in skill_history.active_skills().values()}


def _names(keys) -> list:
    """Skill names of the record keys returned by the skill_history API."""
    records = skill_history.active_skills()
    return [records[k]["name"] if k in records else k for k in keys]


def _hooks_by_name() -> dict:
    """Registered skill hooks keyed by skill name (engine keys are paths)."""
    names = {rec["key"]: rec["name"] for rec in skill_history._ACTIVE_SKILLS.values()}
    return {
        names.get(key, key): value
        for key, value in hooks_engine.registered_skill_hooks().items()
    }


@pytest.fixture(autouse=True)
def _clean_skill_state():
    skill_history.clear_all_active_skills()
    hooks_engine.clear_skill_hooks()
    skill_history._SKILL_RESET_GENERATIONS.clear()
    skill_history._ACTIVATION_SEQ = 0
    _PINNED_TOOLS.clear()
    yield
    skill_history.clear_all_active_skills()
    hooks_engine.clear_skill_hooks()
    skill_history._SKILL_RESET_GENERATIONS.clear()
    skill_history._ACTIVATION_SEQ = 0
    _PINNED_TOOLS.clear()
    init_callbacks(ToolCallbacks())


def _room(room_id: str) -> SimpleNamespace:
    return SimpleNamespace(room_id=room_id)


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


def _skill_message(name: str, skill_dir: Path) -> dict:
    """A [SKILL] system message in the production format.

    The doc is the skill's real parsed SKILL.md, as on the production
    paths: the formatter records the frontmatter's hooks digest in
    the message, binding it to the hooks definition being activated.
    """
    from uagent.tools.agent_skills_shared import load_skill_doc

    try:
        doc = load_skill_doc(str(skill_dir))
    except Exception:
        # A message for a skill whose file is already gone: production
        # formatters only run for skills that loaded, but the missing
        # file case is exercised through this helper.
        doc = SimpleNamespace(frontmatter={"name": name}, body_markdown="Do the thing.")
    content = _format_skill_system_content(
        skill={
            "name": name,
            "path": str(skill_dir),
            "skill_md": str(skill_dir / "SKILL.md"),
        },
        doc={"frontmatter": doc.frontmatter, "body_markdown": doc.body_markdown},
    )
    return {"role": "system", "content": content}


def _load(skill_dir: Path) -> dict:
    payload = json.loads(skills_load_run_tool({"skill_dir": str(skill_dir)}))
    assert payload["ok"] is True
    return payload["d"]


# ---------------------------------------------------------------------------
# Derivation from history
# ---------------------------------------------------------------------------


def test_reconcile_registers_pins_and_hooks_from_history(tmp_path: Path) -> None:
    skill_dir = _write_skill(
        tmp_path,
        "skill-a",
        name="skill-a",
        allowed_tools="tool_a",
        hook_command="skill-a stop hook",
    )
    messages = [_skill_message("skill-a", skill_dir)]

    with bind_session_selection_context(_room("room-a")):
        assert _names(
            skill_history.reconcile_active_skills_from_messages(messages)
        ) == ["skill-a"]
        assert is_tool_pinned("tool_a")
        record = _by_name()["skill-a"]
        assert record["owner"] == "web-room:room-a"
        assert record["derived"] is True
        assert set(_hooks_by_name()) == {"skill-a"}

        # The derived hooks actually fire for this owner.
        missing = str(tmp_path / "no-plugin-registry.json")
        hooks = hooks_engine.load_hooks_registry(missing)
        results = hooks_engine.fire_event("Stop", hooks)
    assert len(results) == 1
    assert "skill-a stop hook" in results[0].get("stdout", "")

    # Another room neither derives nor sees room-a's skill.
    with bind_session_selection_context(_room("room-b")):
        assert _names(skill_history.reconcile_active_skills_from_messages([])) == []
        assert _by_name()["skill-a"]["owner"] == "web-room:room-a"


def test_reconcile_releases_derived_skill_removed_from_history(
    tmp_path: Path,
) -> None:
    skill_dir = _write_skill(
        tmp_path,
        "skill-a",
        name="skill-a",
        allowed_tools="tool_a",
        hook_command="skill-a stop hook",
    )
    messages = [_skill_message("skill-a", skill_dir)]

    with bind_session_selection_context(_room("room-a")):
        skill_history.reconcile_active_skills_from_messages(messages)
        assert is_tool_pinned("tool_a")

        # The skill was finished where its message was removed; the
        # next turn's history no longer backs the registration.
        assert _names(skill_history.reconcile_active_skills_from_messages([])) == []
        assert skill_history.active_skills() == {}
        assert not is_tool_pinned("tool_a")
        assert hooks_engine.registered_skill_hooks() == {}


def test_reconcile_keeps_direct_registration_not_in_history(
    tmp_path: Path,
) -> None:
    """An in-turn skills_load inserts no message; reconcile keeps it."""
    skill_dir = _write_skill(
        tmp_path,
        "skill-a",
        name="skill-a",
        allowed_tools="tool_a",
        hook_command="skill-a stop hook",
    )
    with bind_session_selection_context(_room("room-a")):
        _load(skill_dir)
        assert _by_name()["skill-a"]["derived"] is False

        assert _names(skill_history.reconcile_active_skills_from_messages([])) == []
        assert set(_by_name()) == {"skill-a"}
        assert is_tool_pinned("tool_a")
        assert set(_hooks_by_name()) == {"skill-a"}


def test_reconcile_noop_when_derived_set_already_registered(
    tmp_path: Path,
) -> None:
    skill_dir = _write_skill(
        tmp_path,
        "skill-a",
        name="skill-a",
        allowed_tools="tool_a",
        hook_command="skill-a stop hook",
    )
    messages = [_skill_message("skill-a", skill_dir)]

    with bind_session_selection_context(_room("room-a")):
        # Registered directly in this process (e.g. an in-process Web
        # turn for a skill the parent's :skills command activated).
        _load(skill_dir)
        hooks_before = hooks_engine.registered_skill_hooks()

        assert _names(
            skill_history.reconcile_active_skills_from_messages(messages)
        ) == ["skill-a"]
        # Adopted as history-backed, but pins and hooks are untouched:
        # the overlay entry is the very same object content.
        assert hooks_engine.registered_skill_hooks() == hooks_before
        assert _by_name()["skill-a"]["derived"] is True
        assert is_tool_pinned("tool_a")

        # A second reconcile is equally inert.
        assert _names(
            skill_history.reconcile_active_skills_from_messages(messages)
        ) == ["skill-a"]
        assert hooks_engine.registered_skill_hooks() == hooks_before


def test_reconcile_rebuilds_direct_registration_when_activation_changes(
    tmp_path: Path,
) -> None:
    """A new activation replaces a direct registration of the old one.

    The worker loaded the skill in-turn (``skills_load``, a direct
    registration with the old hooks), and the user then applied an
    updated version through a confirming path (``:skills apm use``),
    which only rewrote the history in the parent process.  Adopting
    the direct registration as-is would keep the old hooks running
    while stamping them with the new activation's metadata, hiding
    the mismatch from every later reconcile: reconciliation must
    compare the direct registration itself (its hooks digest, pins
    and directory) with the incoming activation and rebuild it when
    they differ, as it does for a stale derived registration.
    """
    skill_dir = _write_skill(
        tmp_path,
        "skill-a",
        name="skill-a",
        allowed_tools="tool_a",
        hook_command="echo old",
    )
    with bind_session_selection_context(_room("room-a")):
        _load(skill_dir)
        assert _by_name()["skill-a"]["derived"] is False
        registered = _hooks_by_name()["skill-a"]
        assert "echo old" in json.dumps(registered)

        # Re-activated in the parent with changed hooks: the worker
        # receives only the replacement history.
        _write_skill(
            tmp_path,
            "skill-a",
            name="skill-a",
            allowed_tools="tool_a",
            hook_command="echo new",
        )
        second = [_skill_message("skill-a", skill_dir)]

        assert _names(skill_history.reconcile_active_skills_from_messages(second)) == [
            "skill-a"
        ]
        registered = _hooks_by_name()["skill-a"]
        assert "echo new" in json.dumps(registered)
        assert "echo old" not in json.dumps(registered)
        record = _by_name()["skill-a"]
        assert record["derived"] is True
        assert record["hooks"] is True
        assert is_tool_pinned("tool_a")

        # A further reconcile with the same activation is a no-op.
        assert _names(skill_history.reconcile_active_skills_from_messages(second)) == [
            "skill-a"
        ]
        registered = _hooks_by_name()["skill-a"]
        assert "echo new" in json.dumps(registered)


def test_reconcile_rebuilds_direct_registration_when_activation_pins_change(
    tmp_path: Path,
) -> None:
    """A direct registration's pins are compared too, not just hooks.

    Both activations are hook-free, so their hooks digests match:
    only the ``allowed-tools`` declaration differs.  Adopting the
    direct registration would keep the old tool pinned and stamp it
    with the new activation's declaration.
    """
    skill_dir = _write_skill(
        tmp_path,
        "skill-a",
        name="skill-a",
        allowed_tools="old_tool",
    )
    with bind_session_selection_context(_room("room-a")):
        _load(skill_dir)
        assert is_tool_pinned("old_tool")

        _write_skill(
            tmp_path,
            "skill-a",
            name="skill-a",
            allowed_tools="new_tool",
        )
        second = [_skill_message("skill-a", skill_dir)]

        assert _names(skill_history.reconcile_active_skills_from_messages(second)) == [
            "skill-a"
        ]
        assert is_tool_pinned("new_tool")
        assert not is_tool_pinned("old_tool")
        assert _by_name()["skill-a"]["activation_allowed_tools"] == ["new_tool"]


def test_reconcile_refreshes_hooks_when_activation_digest_changes(
    tmp_path: Path,
) -> None:
    """A re-activation with changed hooks replaces the worker's hooks.

    The skill was cleared and re-activated (through the confirming
    path) with a changed hooks definition, so the history now carries
    a freshly formatted activation message whose digest differs from
    the one the existing derived registration was built from.  The
    next reconcile must rebuild the registration from the new
    activation instead of adopting the stale one as-is: the removed
    command stops running and the newly approved hooks take effect.
    """
    skill_dir = _write_skill(
        tmp_path,
        "skill-a",
        name="skill-a",
        allowed_tools="tool_a",
        hook_command="echo old",
    )
    first = [_skill_message("skill-a", skill_dir)]

    with bind_session_selection_context(_room("room-a")):
        assert _names(skill_history.reconcile_active_skills_from_messages(first)) == [
            "skill-a"
        ]
        registered = _hooks_by_name()["skill-a"]
        assert "echo old" in json.dumps(registered)

        # Cleared and re-activated in the parent with changed hooks:
        # the worker receives only the replacement history.
        _write_skill(
            tmp_path,
            "skill-a",
            name="skill-a",
            allowed_tools="tool_a",
            hook_command="echo new",
        )
        second = [_skill_message("skill-a", skill_dir)]
        assert second != first

        assert _names(skill_history.reconcile_active_skills_from_messages(second)) == [
            "skill-a"
        ]
        registered = _hooks_by_name()["skill-a"]
        assert "echo new" in json.dumps(registered)
        assert "echo old" not in json.dumps(registered)
        assert _by_name()["skill-a"]["hooks"] is True
        assert is_tool_pinned("tool_a")

        # A further reconcile with the same activation is a no-op.
        assert _names(skill_history.reconcile_active_skills_from_messages(second)) == [
            "skill-a"
        ]
        registered = _hooks_by_name()["skill-a"]
        assert "echo new" in json.dumps(registered)


def test_reconcile_refreshes_pins_when_only_allowed_tools_change(
    tmp_path: Path,
) -> None:
    """A re-activation changing only allowed-tools replaces the pins.

    The hooks digest is identical for both activations (the skill is
    hook-free), so a digest-only freshness check adopts the stale
    registration: the worker keeps the old tool pinned and the newly
    required tool stays unpinned, free to be auto-unloaded during
    skill execution.  Reconciliation must compare the full activation
    metadata -- the ``allowed-tools`` declaration as well as the hooks
    digest -- and rebuild the registration from the new activation.
    """
    skill_dir = _write_skill(
        tmp_path,
        "skill-a",
        name="skill-a",
        allowed_tools="old_tool",
    )
    first = [_skill_message("skill-a", skill_dir)]

    with bind_session_selection_context(_room("room-a")):
        assert _names(skill_history.reconcile_active_skills_from_messages(first)) == [
            "skill-a"
        ]
        assert is_tool_pinned("old_tool")
        assert not is_tool_pinned("new_tool")
        first_fingerprint = _by_name()["skill-a"]["activation_allowed_tools"]
        assert first_fingerprint == ["old_tool"]

        # Cleared and re-activated in the parent after editing only
        # allowed-tools: the worker receives only the replacement
        # history, with a freshly formatted activation message.
        _write_skill(
            tmp_path,
            "skill-a",
            name="skill-a",
            allowed_tools="new_tool",
        )
        second = [_skill_message("skill-a", skill_dir)]
        assert second != first

        assert _names(skill_history.reconcile_active_skills_from_messages(second)) == [
            "skill-a"
        ]
        assert is_tool_pinned("new_tool")
        assert not is_tool_pinned("old_tool")
        assert _by_name()["skill-a"]["activation_allowed_tools"] == ["new_tool"]

        # A further reconcile with the same activation is a no-op.
        assert _names(skill_history.reconcile_active_skills_from_messages(second)) == [
            "skill-a"
        ]
        assert is_tool_pinned("new_tool")
        assert not is_tool_pinned("old_tool")


def test_reconcile_restores_pins_from_activation_not_edited_file(
    tmp_path: Path,
) -> None:
    """A replacement worker restores the activation's pins, not the file's.

    The activation in the history declares ``old_tool``; the
    SKILL.md on disk was edited afterwards to declare ``new_tool``
    instead, without any re-activation.  A persistent worker kept
    ``old_tool`` pinned for this history, so a replacement worker
    deriving from the same history must pin ``old_tool`` too --
    deriving the pins from the mutable file would pin the
    never-activated ``new_tool`` while the record still reports
    the activation's ``old_tool``.
    """
    skill_dir = _write_skill(
        tmp_path,
        "skill-a",
        name="skill-a",
        allowed_tools="old_tool",
    )
    messages = [_skill_message("skill-a", skill_dir)]

    # allowed-tools changes on disk while the activation remains.
    _write_skill(
        tmp_path,
        "skill-a",
        name="skill-a",
        allowed_tools="new_tool",
    )

    with bind_session_selection_context(_room("room-a")):
        assert _names(
            skill_history.reconcile_active_skills_from_messages(messages)
        ) == ["skill-a"]
        assert is_tool_pinned("old_tool")
        assert not is_tool_pinned("new_tool")
        record = _by_name()["skill-a"]
        assert record["activation_allowed_tools"] == ["old_tool"]
        assert record["pinned_tools"] == ["old_tool"]

        # A further reconcile with the same history is a no-op.
        assert _names(
            skill_history.reconcile_active_skills_from_messages(messages)
        ) == ["skill-a"]
        assert is_tool_pinned("old_tool")
        assert not is_tool_pinned("new_tool")


def test_reconcile_latest_activation_wins_over_earlier_duplicate(
    tmp_path: Path,
) -> None:
    """Two activation messages for one skill: the latest decides.

    Re-applying a skill through a path that appends a fresh
    activation instead of replacing the previous one (the APM apply
    path did this) leaves both messages in the history.  A fresh
    worker must derive from the latest activation -- the one
    approved most recently -- not the first: with first-entry-wins
    the old digest no longer matches the changed file, so the skill
    would derive with no hooks at all.
    """
    skill_dir = _write_skill(
        tmp_path,
        "skill-a",
        name="skill-a",
        allowed_tools="tool_a",
        hook_command="echo old",
    )
    first = _skill_message("skill-a", skill_dir)

    _write_skill(
        tmp_path,
        "skill-a",
        name="skill-a",
        allowed_tools="tool_a",
        hook_command="echo new",
    )
    second = _skill_message("skill-a", skill_dir)
    assert second != first

    with bind_session_selection_context(_room("room-a")):
        assert _names(
            skill_history.reconcile_active_skills_from_messages([first, second])
        ) == ["skill-a"]
        registered = _hooks_by_name()["skill-a"]
        assert "echo new" in json.dumps(registered)
        assert "echo old" not in json.dumps(registered)
        assert _by_name()["skill-a"]["hooks"] is True


def test_reconcile_refreshes_when_duplicate_activation_is_appended(
    tmp_path: Path,
) -> None:
    """A persistent worker rebuilds when a second activation appears.

    The worker already derived the old activation; the history it
    receives next carries the old message plus the appended new one.
    The latest message's digest differs from the derived record's,
    so reconciliation rebuilds the registration from the new
    activation instead of adopting the stale one.
    """
    skill_dir = _write_skill(
        tmp_path,
        "skill-a",
        name="skill-a",
        allowed_tools="tool_a",
        hook_command="echo old",
    )
    first = _skill_message("skill-a", skill_dir)

    with bind_session_selection_context(_room("room-a")):
        assert _names(skill_history.reconcile_active_skills_from_messages([first])) == [
            "skill-a"
        ]
        registered = _hooks_by_name()["skill-a"]
        assert "echo old" in json.dumps(registered)

        _write_skill(
            tmp_path,
            "skill-a",
            name="skill-a",
            allowed_tools="tool_a",
            hook_command="echo new",
        )
        second = _skill_message("skill-a", skill_dir)

        assert _names(
            skill_history.reconcile_active_skills_from_messages([first, second])
        ) == ["skill-a"]
        registered = _hooks_by_name()["skill-a"]
        assert "echo new" in json.dumps(registered)
        assert "echo old" not in json.dumps(registered)
        assert _by_name()["skill-a"]["hooks"] is True
        assert is_tool_pinned("tool_a")


def test_reconcile_skips_missing_skill_file(tmp_path: Path) -> None:
    good_dir = _write_skill(tmp_path, "skill-a", name="skill-a", allowed_tools="tool_a")
    gone_dir = tmp_path / "skill-gone"
    messages = [
        _skill_message("skill-gone", gone_dir),
        _skill_message("skill-a", good_dir),
    ]

    with bind_session_selection_context(_room("room-a")):
        # The vanished skill is skipped; the turn (and the valid
        # skill's derivation) carries on.
        assert _names(
            skill_history.reconcile_active_skills_from_messages(messages)
        ) == ["skill-a"]
        assert set(_by_name()) == {"skill-a"}
        assert is_tool_pinned("tool_a")


# ---------------------------------------------------------------------------
# Hooks are bound to the definition approved at activation time
# ---------------------------------------------------------------------------


def test_reconcile_skips_hooks_added_after_activation(tmp_path: Path) -> None:
    """A hook-free skill that later gains hooks derives without them.

    The [SKILL] message records the digest of the hooks definition at
    activation (here: none).  If the file gains an executable hook
    afterwards, derivation must not activate it on the strength of
    the earlier, hook-free activation.
    """
    skill_dir = _write_skill(
        tmp_path, "skill-a", name="skill-a", allowed_tools="tool_a"
    )
    messages = [_skill_message("skill-a", skill_dir)]

    # The skill file gains a Stop hook after activation.
    _write_skill(
        tmp_path,
        "skill-a",
        name="skill-a",
        allowed_tools="tool_a",
        hook_command="added later",
    )

    with bind_session_selection_context(_room("room-a")):
        assert _names(
            skill_history.reconcile_active_skills_from_messages(messages)
        ) == ["skill-a"]
        # The skill and its pins derive; the unapproved hook does not.
        assert is_tool_pinned("tool_a")
        record = _by_name()["skill-a"]
        assert record["hooks"] is False
        assert hooks_engine.registered_skill_hooks() == {}


def test_reconcile_skips_hooks_changed_after_activation(tmp_path: Path) -> None:
    """Changed hook commands are not the ones that were approved."""
    skill_dir = _write_skill(
        tmp_path,
        "skill-a",
        name="skill-a",
        hook_command="original command",
    )
    messages = [_skill_message("skill-a", skill_dir)]

    _write_skill(
        tmp_path,
        "skill-a",
        name="skill-a",
        hook_command="replaced command",
    )

    with bind_session_selection_context(_room("room-a")):
        assert _names(
            skill_history.reconcile_active_skills_from_messages(messages)
        ) == ["skill-a"]
        assert _by_name()["skill-a"]["hooks"] is False
        assert hooks_engine.registered_skill_hooks() == {}


def test_reconcile_skips_hooks_for_message_without_digest(tmp_path: Path) -> None:
    """A legacy [SKILL] message (no hooks digest) derives no hooks.

    Messages written before digests were recorded prove no hooks
    definition was confirmed, so derivation fails closed for hooks
    while still deriving the skill and its pins.
    """
    skill_dir = _write_skill(
        tmp_path,
        "skill-a",
        name="skill-a",
        allowed_tools="tool_a",
        hook_command="legacy hook",
    )
    legacy = {
        "role": "system",
        "content": f"[SKILL] name=skill-a path={skill_dir}\n\nDo the thing.",
    }

    with bind_session_selection_context(_room("room-a")):
        assert _names(
            skill_history.reconcile_active_skills_from_messages([legacy])
        ) == ["skill-a"]
        assert is_tool_pinned("tool_a")
        assert _by_name()["skill-a"]["hooks"] is False
        assert hooks_engine.registered_skill_hooks() == {}


# ---------------------------------------------------------------------------
# End to end: a Web worker turn derives the skill from the room history
# ---------------------------------------------------------------------------


def test_web_worker_turn_derives_skill_hooks_from_history(
    monkeypatch, tmp_path: Path
) -> None:
    """A command-activated skill's hooks fire in the worker process.

    The worker never saw the parent's ``:skills`` activation; the
    room history it receives carries only the ``[SKILL]`` message.
    Turn start must re-derive the registration (owner = the room)
    before UserPromptSubmit fires, or the hook silently never runs.
    """
    import threading

    from uagent.web_impl import agent_worker
    from uagent.web_impl.rooms import WebRoom

    skill_dir = tmp_path / "derive-skill"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(
        "---\n"
        "name: derive-skill\n"
        "description: test skill\n"
        "allowed-tools: derive_tool\n"
        "hooks:\n"
        "  UserPromptSubmit:\n"
        "    - hooks:\n"
        "        - type: command\n"
        '          command: echo \'{"decision":"block",'
        '"reason":"blocked by derived skill"}\'\n'
        "---\n"
        "Do the thing.\n",
        encoding="utf-8",
    )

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

    room = WebRoom("derive-room")
    room.base_dir = str(tmp_path)
    room.history_initialized = True
    room.history = [_skill_message("derive-skill", skill_dir)]

    agent_worker.run_agent_worker(room, "hello")

    # The derived skill's UserPromptSubmit hook fired and blocked the
    # turn before the LLM ran.
    assert llm_calls == []
    assert any(
        message.get("role") == "assistant"
        and "blocked by derived skill" in str(message.get("content"))
        for message in room.messages
    )
    # And its runtime state is registered under the room's owner.
    record = _by_name()["derive-skill"]
    assert record["owner"] == "web-room:derive-room"
    assert record["derived"] is True
    assert is_tool_pinned("derive_tool")


# ---------------------------------------------------------------------------
# Re-activation from a different directory
# ---------------------------------------------------------------------------


def test_reconcile_rebuilds_when_activation_path_changes(tmp_path: Path) -> None:
    """A same-name skill activated from another directory replaces the root.

    Both directories declare the same frontmatter name, hooks and
    allowed tools, so the hooks digest and the pin set are identical:
    only the activation path differs.  Adopting the existing derived
    registration would leave its hooks rooted at the first directory,
    so ``${CLAUDE_PLUGIN_ROOT}`` commands would keep running the old
    directory's scripts.
    """
    dir_a = _write_skill(
        tmp_path,
        "dir-a",
        name="skill-a",
        allowed_tools="tool_a",
        hook_command="${CLAUDE_PLUGIN_ROOT}",
    )
    dir_b = _write_skill(
        tmp_path,
        "dir-b",
        name="skill-a",
        allowed_tools="tool_a",
        hook_command="${CLAUDE_PLUGIN_ROOT}",
    )
    first = [_skill_message("skill-a", dir_a)]
    second = [_skill_message("skill-a", dir_b)]
    assert first != second

    def _fired_root() -> str:
        missing = str(tmp_path / "no-plugin-registry.json")
        hooks = hooks_engine.load_hooks_registry(missing)
        results = hooks_engine.fire_event("Stop", hooks)
        assert len(results) == 1
        return results[0].get("stdout", "")

    with bind_session_selection_context(_room("room-a")):
        assert _names(skill_history.reconcile_active_skills_from_messages(first)) == [
            "skill-a"
        ]
        assert skill_history._canonical_skill_path(str(dir_a)) in _fired_root()

        # Cleared in the parent and re-activated from the other
        # directory: the worker receives only the replacement history.
        assert _names(skill_history.reconcile_active_skills_from_messages(second)) == [
            "skill-a"
        ]
        record = _by_name()["skill-a"]
        assert record["path"] == skill_history._canonical_skill_path(str(dir_b))
        assert record["activation_path"] == record["path"]
        fired = _fired_root()
        assert skill_history._canonical_skill_path(str(dir_b)) in fired
        assert skill_history._canonical_skill_path(str(dir_a)) not in fired
        assert is_tool_pinned("tool_a")

        # A further reconcile with the same activation is a no-op.
        assert _names(skill_history.reconcile_active_skills_from_messages(second)) == [
            "skill-a"
        ]
        assert skill_history._canonical_skill_path(str(dir_b)) in _fired_root()


# ---------------------------------------------------------------------------
# Host-side skill resets reaching pooled workers
# ---------------------------------------------------------------------------


def test_skill_reset_generation_releases_direct_registration(
    tmp_path: Path,
) -> None:
    """A host-side clear drops a worker's direct (message-less) skill.

    An in-turn ``skills_load`` registers directly in the worker and
    inserts no ``[SKILL]`` message, so reconciliation alone cannot
    notice a later ``:skills clear`` in the parent.  The room's reset
    token is the signal: a fresh token releases even the direct
    registration, while an unchanged token leaves it untouched.
    """
    skill_dir = _write_skill(
        tmp_path,
        "skill-a",
        name="skill-a",
        allowed_tools="tool_a",
        hook_command="skill-a stop hook",
    )
    with bind_session_selection_context(_room("room-reset")):
        _load(skill_dir)
        assert _by_name()["skill-a"]["derived"] is False

        # No reset has reached this process yet.
        assert skill_history.apply_skill_reset_generation("") is False
        assert set(_by_name()) == {"skill-a"}

        # The parent cleared the room's skills: pins and hooks go too.
        assert skill_history.apply_skill_reset_generation("reset-1") is True
        assert skill_history.active_skills() == {}
        assert not is_tool_pinned("tool_a")
        assert hooks_engine.registered_skill_hooks() == {}

        # The same token again is a no-op: a skill loaded after the
        # reset survives until the next one.
        _load(skill_dir)
        assert skill_history.apply_skill_reset_generation("reset-1") is False
        assert set(_by_name()) == {"skill-a"}
        assert skill_history.apply_skill_reset_generation("reset-2") is True
        assert skill_history.active_skills() == {}


def test_skill_reset_generation_is_scoped_to_the_owner(tmp_path: Path) -> None:
    """One room's reset never releases another room's registrations."""
    dir_a = _write_skill(tmp_path, "skill-a", name="skill-a", allowed_tools="tool_a")
    dir_b = _write_skill(tmp_path, "skill-b", name="skill-b", allowed_tools="tool_b")
    with bind_session_selection_context(_room("room-a")):
        _load(dir_a)
    with bind_session_selection_context(_room("room-b")):
        _load(dir_b)

    with bind_session_selection_context(_room("room-a")):
        assert skill_history.apply_skill_reset_generation("reset-a") is True
    remaining = {
        record["name"]: record["owner"]
        for record in skill_history._ACTIVE_SKILLS.values()
    }
    assert remaining == {"skill-b": "web-room:room-b"}
    assert is_tool_pinned("tool_b")
    assert not is_tool_pinned("tool_a")


def test_note_skill_reset_replaces_the_room_token() -> None:
    """Server-side clears stamp a fresh token on the bound room."""
    from uagent.util_cmd_session import _note_skill_reset

    room = _room("room-a")
    room.skill_reset_generation = ""
    with bind_session_selection_context(room):
        _note_skill_reset()
        first = room.skill_reset_generation
        assert first
        _note_skill_reset()
        assert room.skill_reset_generation != first

    # No room bound (CLI command handling): a no-op, not an error.
    _note_skill_reset()


def test_web_worker_turn_applies_room_skill_reset(monkeypatch, tmp_path: Path) -> None:
    """A pooled-worker's direct registration dies with the room reset.

    The worker loaded the skill in an earlier turn (directly, so no
    history message backs it).  The parent then cleared the room's
    skills, which only replaced the room's reset token; the next
    turn's (cleared) history alone would leave the registration in
    place.  Turn start must apply the token before reconciling.
    """
    import threading

    from uagent.web_impl import agent_worker
    from uagent.web_impl.rooms import WebRoom

    skill_dir = _write_skill(
        tmp_path,
        "reset-skill",
        name="reset-skill",
        allowed_tools="reset_tool",
        hook_command="reset skill stop hook",
    )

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

    room = WebRoom("reset-room")
    room.base_dir = str(tmp_path)
    room.history_initialized = True
    room.history = []

    # An earlier turn in this process loaded the skill directly.
    with bind_session_selection_context(_room("reset-room")):
        _load(skill_dir)
    assert is_tool_pinned("reset_tool")

    # The parent cleared the room's skills; only the token changed.
    room.skill_reset_generation = "after-clear"
    agent_worker.run_agent_worker(room, "hello")

    assert llm_calls == [True]
    assert skill_history.active_skills() == {}
    assert not is_tool_pinned("reset_tool")
    assert hooks_engine.registered_skill_hooks() == {}


# ---------------------------------------------------------------------------
# Direct-activation snapshot (worker replacement)
# ---------------------------------------------------------------------------


def test_direct_activation_snapshot_restores_after_worker_replacement(
    tmp_path: Path,
) -> None:
    """A direct registration survives its worker via the snapshot.

    An in-turn ``skills_load`` inserts no ``[SKILL]`` message, so a
    replacement worker (warm workers off, or a pooled worker being
    recycled) has no history to reconcile the skill from.  The
    snapshot the first worker took of its direct registrations is
    the transferable record: restoring it in a fresh state rebuilds
    the pins and the hooks.
    """
    skill_dir = _write_skill(
        tmp_path,
        "skill-a",
        name="skill-a",
        allowed_tools="tool_a",
        hook_command="skill-a stop hook",
    )
    with bind_session_selection_context(_room("room-a")):
        _load(skill_dir)
        snapshot = skill_history.active_skill_snapshot()
    assert snapshot and snapshot[0]["name"] == "skill-a"
    assert snapshot[0]["pinned_tools"] == ["tool_a"]
    assert snapshot[0]["hooks_digest"]

    # The worker is replaced: every process-local registration goes.
    skill_history.clear_all_active_skills()
    hooks_engine.clear_skill_hooks()
    assert skill_history.active_skills() == {}
    assert hooks_engine.registered_skill_hooks() == {}

    with bind_session_selection_context(_room("room-a")):
        restored = skill_history.restore_active_skill_snapshot(snapshot)
        assert _names(restored) == ["skill-a"]
        assert set(_by_name()) == {"skill-a"}
        assert _by_name()["skill-a"]["derived"] is False
        assert is_tool_pinned("tool_a")
        assert set(_hooks_by_name()) == {"skill-a"}
        # Restoring again is a no-op: the registration is already live.
        assert _names(skill_history.restore_active_skill_snapshot(snapshot)) == []


def test_snapshot_excludes_history_derived_registrations(tmp_path: Path) -> None:
    """Derived registrations travel with the history, not the snapshot."""
    skill_dir = _write_skill(
        tmp_path,
        "skill-a",
        name="skill-a",
        allowed_tools="tool_a",
        hook_command="skill-a stop hook",
    )
    message = _skill_message("skill-a", skill_dir)
    with bind_session_selection_context(_room("room-a")):
        assert _names(
            skill_history.reconcile_active_skills_from_messages([message])
        ) == ["skill-a"]
        assert skill_history.active_skill_snapshot() == []


def test_restore_skips_hooks_changed_after_direct_activation(
    tmp_path: Path,
) -> None:
    """A restore never activates hooks the file no longer matches.

    The snapshot records the digest of the hooks definition the
    original load registered; a SKILL.md edited after that load
    restores the skill and its pins but not the changed hooks,
    until the skill is loaded again directly.
    """
    skill_dir = _write_skill(
        tmp_path,
        "skill-a",
        name="skill-a",
        allowed_tools="tool_a",
        hook_command="original hook",
    )
    with bind_session_selection_context(_room("room-a")):
        _load(skill_dir)
        snapshot = skill_history.active_skill_snapshot()
    skill_history.clear_all_active_skills()
    hooks_engine.clear_skill_hooks()

    _write_skill(
        tmp_path,
        "skill-a",
        name="skill-a",
        allowed_tools="tool_a",
        hook_command="changed hook",
    )
    with bind_session_selection_context(_room("room-a")):
        assert _names(skill_history.restore_active_skill_snapshot(snapshot)) == [
            "skill-a"
        ]
        assert set(_by_name()) == {"skill-a"}
        assert is_tool_pinned("tool_a")
        assert hooks_engine.registered_skill_hooks() == {}


def test_note_skill_reset_empties_the_room_snapshot() -> None:
    """A host-side reset retires the snapshot with the registrations."""
    from uagent.util_cmd_session import _note_skill_reset

    room = _room("room-a")
    room.skill_reset_generation = ""
    room.skill_activation_snapshot = [{"name": "skill-a", "path": "/x"}]
    with bind_session_selection_context(room):
        _note_skill_reset()
    assert room.skill_reset_generation
    assert room.skill_activation_snapshot == []


# ---------------------------------------------------------------------------
# Activation ordering
# ---------------------------------------------------------------------------


def _unstamped(message: dict) -> dict:
    """The same activation message with its ``seq=`` stamp removed.

    Stands in for a message written before activation sequences were
    recorded: reconciliation reads it as sequence 0, older than every
    stamped activation.
    """
    header, separator, rest = message["content"].partition("\n")
    assert separator
    return {
        "role": "system",
        "content": header.rsplit(" seq=", 1)[0] + "\n" + rest,
    }


def test_reconcile_keeps_newer_direct_registration_over_older_history(
    tmp_path: Path,
) -> None:
    """A newer in-turn reload wins over the older history activation.

    The skill was activated through a confirming path (its message is
    in the history), then edited, then explicitly reloaded in-turn
    through an approved ``skills_load`` -- a direct registration that
    inserts no message.  The next turn's reconciliation compares the
    direct registration against the older message: the metadata
    differs, but the registration's activation sequence is newer, so
    it must stand exactly as registered (the CLI keeps it too);
    rebuilding it from the older message would silently restore the
    old hooks and pins.  A still newer activation message (a
    confirming re-activation of the edited skill) then supersedes
    the direct registration again.
    """
    skill_dir = _write_skill(
        tmp_path,
        "skill-a",
        name="skill-a",
        allowed_tools="tool_old",
        hook_command="echo old",
    )
    with bind_session_selection_context(_room("room-a")):
        history = [_skill_message("skill-a", skill_dir)]
        message_seq = skill_history._parse_skill_activation_seq(history[0]["content"])
        assert message_seq > 0

        _write_skill(
            tmp_path,
            "skill-a",
            name="skill-a",
            allowed_tools="tool_new",
            hook_command="echo new",
        )
        _load(skill_dir)
        record = _by_name()["skill-a"]
        assert record["derived"] is False
        assert record["activation_seq"] > message_seq

        # The next turn reconciles against the history, which still
        # holds only the older activation message.
        assert _names(skill_history.reconcile_active_skills_from_messages(history)) == [
            "skill-a"
        ]
        record = _by_name()["skill-a"]
        assert record["derived"] is False
        assert record["activation_seq"] > message_seq
        registered = _hooks_by_name()["skill-a"]
        assert "echo new" in json.dumps(registered)
        assert "echo old" not in json.dumps(registered)
        assert is_tool_pinned("tool_new")
        assert not is_tool_pinned("tool_old")

        # A newer activation message for the edited skill supersedes
        # the direct registration: it is adopted as history-backed.
        newer = [_skill_message("skill-a", skill_dir)]
        assert _names(skill_history.reconcile_active_skills_from_messages(newer)) == [
            "skill-a"
        ]
        record = _by_name()["skill-a"]
        assert record["derived"] is True
        assert record["activation_seq"] == skill_history._parse_skill_activation_seq(
            newer[0]["content"]
        )
        registered = _hooks_by_name()["skill-a"]
        assert "echo new" in json.dumps(registered)
        assert is_tool_pinned("tool_new")


def test_reconcile_legacy_unstamped_history_loses_to_stamped_direct(
    tmp_path: Path,
) -> None:
    """An unstamped legacy activation is older than any stamped one.

    A history written before sequences were recorded carries no
    ``seq=`` stamp: it reads as sequence 0, so a stamped direct
    registration of an edited skill wins over it exactly as it wins
    over a stamped older activation.
    """
    skill_dir = _write_skill(
        tmp_path,
        "skill-a",
        name="skill-a",
        allowed_tools="tool_a",
        hook_command="echo old",
    )
    with bind_session_selection_context(_room("room-a")):
        legacy = _unstamped(_skill_message("skill-a", skill_dir))
        assert skill_history._parse_skill_activation_seq(legacy["content"]) == 0

        _write_skill(
            tmp_path,
            "skill-a",
            name="skill-a",
            allowed_tools="tool_a",
            hook_command="echo new",
        )
        _load(skill_dir)

        assert _names(
            skill_history.reconcile_active_skills_from_messages([legacy])
        ) == ["skill-a"]
        record = _by_name()["skill-a"]
        assert record["derived"] is False
        registered = _hooks_by_name()["skill-a"]
        assert "echo new" in json.dumps(registered)
        assert "echo old" not in json.dumps(registered)


def test_reconcile_derives_from_legacy_unstamped_history(tmp_path: Path) -> None:
    """An unstamped history still derives when nothing is registered.

    Legacy compatibility: the missing stamp only orders the message
    as the oldest activation; its hooks digest still binds the
    derivation exactly as before stamps existed.
    """
    skill_dir = _write_skill(
        tmp_path,
        "skill-a",
        name="skill-a",
        allowed_tools="tool_a",
        hook_command="echo legacy",
    )
    legacy = _unstamped(_skill_message("skill-a", skill_dir))
    with bind_session_selection_context(_room("room-a")):
        assert _names(
            skill_history.reconcile_active_skills_from_messages([legacy])
        ) == ["skill-a"]
        record = _by_name()["skill-a"]
        assert record["derived"] is True
        assert record["activation_seq"] == 0
        registered = _hooks_by_name()["skill-a"]
        assert "echo legacy" in json.dumps(registered)
        assert is_tool_pinned("tool_a")


def test_activation_sequence_does_not_rewind_across_reset(tmp_path: Path) -> None:
    """A reset releases registrations but never rewinds the sequence.

    A skill loaded again after a ``:skills clear`` must carry a
    higher stamp than the pre-reset load, so no stale pre-reset
    activation (a history message or snapshot from before the clear)
    can outrank the post-reset activation.
    """
    skill_dir = _write_skill(
        tmp_path,
        "skill-a",
        name="skill-a",
        allowed_tools="tool_a",
        hook_command="skill-a stop hook",
    )
    with bind_session_selection_context(_room("room-reset")):
        _load(skill_dir)
        first_seq = _by_name()["skill-a"]["activation_seq"]
        assert first_seq > 0

        assert skill_history.apply_skill_reset_generation("reset-1") is True
        assert skill_history.active_skills() == {}

        _load(skill_dir)
        second_seq = _by_name()["skill-a"]["activation_seq"]
        assert second_seq > first_seq


def test_snapshot_carries_activation_sequence_through_restore(
    tmp_path: Path,
) -> None:
    """A restored registration keeps its place in the activation order.

    The snapshot entry carries the direct registration's stamp, so a
    replacement worker (whose own counter starts over) restores the
    registration with the original stamp -- and reconciliation
    against the older history activation then keeps it, exactly as
    it kept the original registration in the first worker.
    """
    skill_dir = _write_skill(
        tmp_path,
        "skill-a",
        name="skill-a",
        allowed_tools="tool_old",
        hook_command="echo old",
    )
    with bind_session_selection_context(_room("room-a")):
        message = _skill_message("skill-a", skill_dir)
        message_seq = skill_history._parse_skill_activation_seq(message["content"])

        _write_skill(
            tmp_path,
            "skill-a",
            name="skill-a",
            allowed_tools="tool_new",
            hook_command="echo new",
        )
        _load(skill_dir)
        snapshot = skill_history.active_skill_snapshot()
    assert snapshot[0]["activation_seq"] > message_seq

    # The worker is replaced: registrations and the process counter
    # both start over.
    skill_history.clear_all_active_skills()
    hooks_engine.clear_skill_hooks()
    skill_history._ACTIVATION_SEQ = 0

    with bind_session_selection_context(_room("room-a")):
        assert _names(skill_history.restore_active_skill_snapshot(snapshot)) == [
            "skill-a"
        ]
        record = _by_name()["skill-a"]
        assert record["activation_seq"] == snapshot[0]["activation_seq"]

        assert _names(
            skill_history.reconcile_active_skills_from_messages([message])
        ) == ["skill-a"]
        record = _by_name()["skill-a"]
        assert record["derived"] is False
        registered = _hooks_by_name()["skill-a"]
        assert "echo new" in json.dumps(registered)
        assert "echo old" not in json.dumps(registered)
        assert is_tool_pinned("tool_new")
        assert not is_tool_pinned("tool_old")
