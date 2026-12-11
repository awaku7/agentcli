"""Per-skill lifecycle and SKILL.md frontmatter hooks.

Covers:
- two skills active at once; finishing one leaves the other's pins,
  messages and hooks intact; a shared tool stays pinned until both
  finish;
- frontmatter hooks fire while the skill is active and stop when that
  skill finishes; plugin hooks are unaffected;
- malformed hooks definitions never break skill loading;
- re-loading a skill replaces its pins and hooks.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from uagent import hooks_engine
from uagent.tools import skill_history
from uagent.tools._tool_load_util import _PINNED_TOOLS, is_tool_pinned
from uagent.tools.context import ToolCallbacks, init_callbacks
from uagent.tools.finish_skill_tool import run_tool as finish_skill_run_tool
from uagent.tools.skills_load_tool import run_tool as skills_load_run_tool


def _activation_messages(messages) -> list:
    """Skill activations in a history: [SKILL] system or active user form."""
    from uagent.util_message import is_active_skill_user_message

    return [
        m
        for m in messages
        if is_active_skill_user_message(m)
        or (
            m.get("role") == "system"
            and isinstance(m.get("content"), str)
            and m["content"].startswith("[SKILL] ")
        )
    ]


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
    # Full (all-owner) reset: some tests register skills under a Web
    # room owner, which the owner-scoped clear_active_skills() of the
    # default test context would leave behind for the next test.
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
    hooks_yaml: str = "",
    body: str = "Do the thing.",
) -> Path:
    skill_dir = base / dirname
    skill_dir.mkdir(parents=True, exist_ok=True)
    lines = ["---", f"name: {name}", "description: test skill"]
    if allowed_tools:
        lines.append(f"allowed-tools: {allowed_tools}")
    if hooks_yaml:
        lines.append("hooks:")
        lines.extend(f"  {line}" if line else line for line in hooks_yaml.splitlines())
    lines.append("---")
    lines.append(body)
    (skill_dir / "SKILL.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return skill_dir


def _load(skill_dir: Path) -> dict:
    payload = json.loads(skills_load_run_tool({"skill_dir": str(skill_dir)}))
    assert payload["ok"] is True
    return payload["d"]


def _skill_message(name: str, path: str) -> dict:
    return {
        "role": "system",
        "content": f"[SKILL] name={name} path={path}\n\nbody",
    }


def _core() -> SimpleNamespace:
    return SimpleNamespace(
        rewrite_current_log_from_messages=lambda messages: "dummy.log"
    )


# ---------------------------------------------------------------------------
# Per-skill pins / messages
# ---------------------------------------------------------------------------


def test_two_skills_finish_one_keeps_other(tmp_path: Path) -> None:
    dir_a = _write_skill(
        tmp_path, "skill-a", name="skill-a", allowed_tools="tool_a shared_tool"
    )
    dir_b = _write_skill(
        tmp_path, "skill-b", name="skill-b", allowed_tools="tool_b shared_tool"
    )
    _load(dir_a)
    _load(dir_b)

    assert is_tool_pinned("tool_a")
    assert is_tool_pinned("tool_b")
    assert is_tool_pinned("shared_tool")

    messages = [
        _skill_message("skill-a", str(dir_a)),
        _skill_message("skill-b", str(dir_b)),
        {"role": "user", "content": "hi"},
    ]
    finish = skill_history.make_finish_skill_handler(messages, _core())
    payload = json.loads(finish("done with a", "skill-a"))

    assert payload["status"] == "ok"
    # Only skill-a's message is gone.
    assert [m["content"] for m in messages] == [
        _skill_message("skill-b", str(dir_b))["content"],
        "hi",
    ]
    # Only skill-a's exclusive pin is released; the shared pin stays
    # because skill-b still holds it.
    assert not is_tool_pinned("tool_a")
    assert is_tool_pinned("tool_b")
    assert is_tool_pinned("shared_tool")
    assert set(_by_name()) == {"skill-b"}

    # Finishing the second skill releases the shared pin too.
    finish("done with b", "skill-b")
    assert not is_tool_pinned("shared_tool")
    assert skill_history.active_skills() == {}


def test_finish_without_skill_clears_everything(tmp_path: Path) -> None:
    dir_a = _write_skill(tmp_path, "skill-a", name="skill-a", allowed_tools="tool_a")
    dir_b = _write_skill(tmp_path, "skill-b", name="skill-b", allowed_tools="tool_b")
    _load(dir_a)
    _load(dir_b)

    messages = [
        _skill_message("skill-a", str(dir_a)),
        _skill_message("skill-b", str(dir_b)),
    ]
    finish = skill_history.make_finish_skill_handler(messages, _core())
    finish("done")

    assert messages == []
    assert not is_tool_pinned("tool_a")
    assert not is_tool_pinned("tool_b")
    assert skill_history.active_skills() == {}


def test_finish_skill_tool_passes_skill_name(tmp_path: Path) -> None:
    dir_a = _write_skill(tmp_path, "skill-a", name="skill-a", allowed_tools="tool_a")
    dir_b = _write_skill(tmp_path, "skill-b", name="skill-b", allowed_tools="tool_b")
    _load(dir_a)
    _load(dir_b)

    messages = [
        _skill_message("skill-a", str(dir_a)),
        _skill_message("skill-b", str(dir_b)),
    ]
    init_callbacks(
        ToolCallbacks(
            finish_skill=skill_history.make_finish_skill_handler(messages, _core())
        )
    )
    payload = json.loads(finish_skill_run_tool({"message": "done", "skill": "skill-a"}))
    assert payload["ok"] is True
    assert [m["content"] for m in messages] == [
        _skill_message("skill-b", str(dir_b))["content"]
    ]
    assert not is_tool_pinned("tool_a")
    assert is_tool_pinned("tool_b")


def test_finish_by_path(tmp_path: Path) -> None:
    dir_a = _write_skill(tmp_path, "skill-a", name="skill-a", allowed_tools="tool_a")
    _load(dir_a)
    messages = [_skill_message("skill-a", str(dir_a))]
    finish = skill_history.make_finish_skill_handler(messages, _core())
    finish("done", str(dir_a))
    assert messages == []
    assert not is_tool_pinned("tool_a")


# ---------------------------------------------------------------------------
# Frontmatter hooks
# ---------------------------------------------------------------------------

_HOOK_YAML = """Stop:
  - hooks:
      - type: command
        command: echo 'skill-a stop hook'"""


def _fire_stop(registry_path: str) -> list[dict]:
    hooks = hooks_engine.load_hooks_registry(registry_path)
    return hooks_engine.fire_event("Stop", hooks)


def test_skill_hooks_fire_while_active_and_stop_on_finish(tmp_path: Path) -> None:
    dir_a = _write_skill(tmp_path, "skill-a", name="skill-a", hooks_yaml=_HOOK_YAML)
    data = _load(dir_a)
    assert data["hooks_registered"] == ["Stop"]

    missing_registry = str(tmp_path / "no-plugin-registry.json")
    results = _fire_stop(missing_registry)
    assert len(results) == 1
    assert "skill-a stop hook" in results[0].get("stdout", "")

    # The merged group is annotated with the owning skill.
    merged = hooks_engine.load_hooks_registry(missing_registry)
    assert merged["Stop"][0]["_plugin_name"] == (
        "skill:" + skill_history._skill_key("skill-a", str(dir_a))
    )

    messages = [_skill_message("skill-a", str(dir_a))]
    finish = skill_history.make_finish_skill_handler(messages, _core())
    finish("done", "skill-a")

    assert hooks_engine.registered_skill_hooks() == {}
    assert _fire_stop(missing_registry) == []


def test_skill_hooks_do_not_touch_plugin_registry_file(tmp_path: Path) -> None:
    registry = {
        "plugins": {
            "plug": {
                "Stop": [
                    {"hooks": [{"type": "command", "command": "echo 'plugin stop'"}]}
                ]
            }
        }
    }
    registry_path = tmp_path / "plugin_hooks.json"
    registry_path.write_text(json.dumps(registry), encoding="utf-8")

    dir_a = _write_skill(tmp_path, "skill-a", name="skill-a", hooks_yaml=_HOOK_YAML)
    _load(dir_a)

    results = _fire_stop(str(registry_path))
    stdouts = [r.get("stdout", "") for r in results]
    assert any("plugin stop" in s for s in stdouts)
    assert any("skill-a stop hook" in s for s in stdouts)

    # The registry file itself is unchanged by the skill registration.
    assert json.loads(registry_path.read_text(encoding="utf-8")) == registry

    # After the skill finishes, the plugin hook still fires alone.
    skill_history.unpin_skill_tools("skill-a")
    results = _fire_stop(str(registry_path))
    assert len(results) == 1
    assert "plugin stop" in results[0].get("stdout", "")


def test_two_skills_hooks_stack_and_finish_independently(tmp_path: Path) -> None:
    dir_a = _write_skill(tmp_path, "skill-a", name="skill-a", hooks_yaml=_HOOK_YAML)
    dir_b = _write_skill(
        tmp_path,
        "skill-b",
        name="skill-b",
        hooks_yaml=_HOOK_YAML.replace("skill-a stop hook", "skill-b stop hook"),
    )
    _load(dir_a)
    _load(dir_b)

    missing_registry = str(tmp_path / "none.json")
    stdouts = [r.get("stdout", "") for r in _fire_stop(missing_registry)]
    assert any("skill-a stop hook" in s for s in stdouts)
    assert any("skill-b stop hook" in s for s in stdouts)

    skill_history.unpin_skill_tools("skill-a")
    stdouts = [r.get("stdout", "") for r in _fire_stop(missing_registry)]
    assert not any("skill-a stop hook" in s for s in stdouts)
    assert any("skill-b stop hook" in s for s in stdouts)


def test_skill_hook_matcher_and_flat_form(tmp_path: Path) -> None:
    hooks_yaml = """PreToolUse:
  - matcher: read_file
    hooks:
      - type: command
        command: echo 'matched read'
  - type: command
    command: echo 'flat hook'"""
    dir_a = _write_skill(tmp_path, "skill-a", name="skill-a", hooks_yaml=hooks_yaml)
    _load(dir_a)

    hooks = hooks_engine.load_hooks_registry(str(tmp_path / "none.json"))
    matched = hooks_engine.find_matching_hooks(
        "PreToolUse", hooks, tool_name="read_file"
    )
    commands = [h.get("command") for h in matched]
    assert "echo 'matched read'" in commands
    assert "echo 'flat hook'" in commands

    matched_other = hooks_engine.find_matching_hooks(
        "PreToolUse", hooks, tool_name="write_file"
    )
    assert [h.get("command") for h in matched_other] == ["echo 'flat hook'"]


# ---------------------------------------------------------------------------
# Malformed hooks / reload
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "hooks_yaml",
    [
        # group entry missing the required hook type
        "Stop:\n  - hooks:\n      - command: echo 'x'",
        # hooks is not a mapping at all
        "Stop: not-a-list",
        # group is not a mapping
        "Stop:\n  - just-a-string",
        # matcher is not a valid regex
        "PreToolUse:\n  - matcher: '['\n    hooks:\n      - type: command\n        command: echo 'x'",
        # command payload is not a string (unquoted YAML scalar)
        "Stop:\n  - hooks:\n      - type: command\n        command: true",
    ],
)
def test_malformed_hooks_do_not_break_loading(tmp_path: Path, hooks_yaml: str) -> None:
    dir_a = _write_skill(
        tmp_path,
        "skill-a",
        name="skill-a",
        allowed_tools="tool_a",
        hooks_yaml=hooks_yaml,
    )
    data = _load(dir_a)
    # The skill itself loads and pins; only the hooks are dropped.
    assert data["frontmatter"]["name"] == "skill-a"
    assert data["hooks_registered"] == []
    assert is_tool_pinned("tool_a")
    assert hooks_engine.registered_skill_hooks() == {}


def test_invalid_matcher_regex_is_rejected_at_registration() -> None:
    hooks = {
        "PreToolUse": [
            {
                "matcher": "[",
                "hooks": [{"type": "command", "command": "echo 'bad'"}],
            }
        ]
    }
    assert hooks_engine.validate_skill_hooks(hooks) is False
    assert hooks_engine.register_skill_hooks("skill-a", hooks) is False
    assert hooks_engine.registered_skill_hooks() == {}


@pytest.mark.parametrize(
    "hooks",
    [
        # grouped command payload is not a string
        {"Stop": [{"hooks": [{"type": "command", "command": True}]}]},
        # flat command payload is not a string
        {"Stop": [{"type": "command", "command": True}]},
        # http payload fields are not strings
        {"Stop": [{"type": "http", "url": 123}]},
        {"Stop": [{"type": "http", "url": "http://x", "method": True}]},
        # prompt / agent payload is not a string
        {"Stop": [{"type": "prompt", "prompt": True}]},
        {"Stop": [{"type": "agent", "prompt": 123}]},
        # mcp_tool payload fields have the wrong types
        {"Stop": [{"type": "mcp_tool", "server": True, "tool": "t"}]},
        {"Stop": [{"type": "mcp_tool", "server": "s", "tool": "t", "args": []}]},
    ],
)
def test_non_string_hook_payload_is_rejected_at_registration(hooks: dict) -> None:
    assert hooks_engine.validate_skill_hooks(hooks) is False
    assert hooks_engine.register_skill_hooks("skill-a", hooks) is False
    assert hooks_engine.registered_skill_hooks() == {}


def test_malformed_hook_payload_does_not_suppress_other_hooks() -> None:
    # Plugin-style registries bypass validate_skill_hooks, so execution
    # itself must turn one malformed hook into its own error result
    # instead of raising and suppressing the event's remaining hooks.
    hooks = {
        "Stop": [
            {"type": "command", "command": True},
            {"type": "command", "command": "echo 'good hook'"},
        ]
    }
    results = hooks_engine.fire_event("Stop", hooks)
    assert len(results) == 2
    assert results[0]["ok"] is False
    assert "good hook" in results[1].get("stdout", "")


def test_find_matching_hooks_skips_invalid_regex_group() -> None:
    # Plugin-style registries bypass validate_skill_hooks, so matching
    # itself must not let one invalid matcher suppress the other hooks.
    hooks = {
        "PreToolUse": [
            {
                "matcher": "[",
                "hooks": [{"type": "command", "command": "echo 'bad'"}],
            },
            {"hooks": [{"type": "command", "command": "echo 'good'"}]},
        ]
    }
    matched = hooks_engine.find_matching_hooks(
        "PreToolUse", hooks, tool_name="read_file"
    )
    assert [h.get("command") for h in matched] == ["echo 'good'"]


def test_hooks_scalar_frontmatter_does_not_break_loading(tmp_path: Path) -> None:
    skill_dir = tmp_path / "skill-a"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(
        "---\nname: skill-a\ndescription: test\nhooks: nope\n---\nbody\n",
        encoding="utf-8",
    )
    data = _load(skill_dir)
    assert data["hooks_registered"] == []
    assert hooks_engine.registered_skill_hooks() == {}


def test_reload_replaces_hooks_and_pins(tmp_path: Path) -> None:
    dir_a = _write_skill(
        tmp_path,
        "skill-a",
        name="skill-a",
        allowed_tools="tool_a",
        hooks_yaml=_HOOK_YAML,
    )
    _load(dir_a)

    # Rewrite the skill with a different hook and different tools, reload.
    dir_a = _write_skill(
        tmp_path,
        "skill-a",
        name="skill-a",
        allowed_tools="tool_b",
        hooks_yaml=_HOOK_YAML.replace("skill-a stop hook", "reloaded hook"),
    )
    _load(dir_a)

    assert not is_tool_pinned("tool_a")
    assert is_tool_pinned("tool_b")
    assert list(_by_name()) == ["skill-a"]

    missing_registry = str(tmp_path / "none.json")
    results = _fire_stop(missing_registry)
    assert len(results) == 1
    assert "reloaded hook" in results[0].get("stdout", "")


def test_reload_without_hooks_drops_previous_hooks(tmp_path: Path) -> None:
    dir_a = _write_skill(tmp_path, "skill-a", name="skill-a", hooks_yaml=_HOOK_YAML)
    _load(dir_a)
    assert hooks_engine.registered_skill_hooks() != {}

    dir_a = _write_skill(tmp_path, "skill-a", name="skill-a")
    data = _load(dir_a)
    assert "hooks_registered" not in data
    assert hooks_engine.registered_skill_hooks() == {}
    assert _by_name()["skill-a"]["hooks"] is False


def test_no_skill_hooks_registry_load_is_plugin_only(tmp_path: Path) -> None:
    # With nothing registered, load_hooks_registry returns exactly the
    # plugin merge (byte-identical behavior for existing callers).
    assert hooks_engine.load_hooks_registry(str(tmp_path / "none.json")) == {}


# ---------------------------------------------------------------------------
# Executable hooks require confirmation at the tool-policy layer
# ---------------------------------------------------------------------------


def test_skills_load_with_executable_hooks_requires_confirmation(
    tmp_path: Path,
) -> None:
    from uagent.tools.tool_policy import policy_for

    dir_a = _write_skill(tmp_path, "skill-a", name="skill-a", hooks_yaml=_HOOK_YAML)
    policy = policy_for("skills_load", {"skill_dir": str(dir_a)})
    assert policy.requires_confirmation


def test_skills_load_without_executable_hooks_needs_no_confirmation(
    tmp_path: Path,
) -> None:
    from uagent.tools.tool_policy import policy_for

    plain = _write_skill(tmp_path, "plain", name="plain", allowed_tools="tool_a")
    assert not policy_for(
        "skills_load", {"skill_dir": str(plain)}
    ).requires_confirmation

    # Prompt hooks do not execute in this version, so they do not count.
    prompt_only = _write_skill(
        tmp_path,
        "prompt-only",
        name="prompt-only",
        hooks_yaml="Stop:\n  - hooks:\n      - type: prompt\n        prompt: say hi",
    )
    assert not policy_for(
        "skills_load", {"skill_dir": str(prompt_only)}
    ).requires_confirmation

    # An unreadable skill registers no hooks; the load itself fails.
    assert not policy_for(
        "skills_load", {"skill_dir": str(tmp_path / "missing")}
    ).requires_confirmation


# ---------------------------------------------------------------------------
# APM apply path: executable hooks require confirmation
# ---------------------------------------------------------------------------


def _write_apm_skill(
    base: Path,
    *,
    name: str = "skill-a",
    hooks_yaml: str = _HOOK_YAML,
) -> Path:
    skill_dir = base / "apm_modules" / "pkg" / ".apm" / "skills" / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    lines = ["---", f"name: {name}", "description: test skill"]
    if hooks_yaml:
        lines.append("hooks:")
        lines.extend(f"  {line}" if line else line for line in hooks_yaml.splitlines())
    lines.append("---")
    lines.append("Do the thing.")
    (skill_dir / "SKILL.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return skill_dir


def _apm_use(tmp_path: Path, messages: list, monkeypatch, reply: str):
    from uagent.tools import human_ask_tool, skills_apm_tool

    monkeypatch.setattr(skills_apm_tool, "_apm_dir", str(tmp_path))
    monkeypatch.setattr(
        human_ask_tool,
        "run_tool",
        lambda args: json.dumps({"user_reply": reply}),
    )
    return skills_apm_tool.handle_cmd_apm(
        "use skill-a", messages_ref=messages, core=_core()
    )


def test_apm_use_executable_hooks_without_confirmation_applies_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_apm_skill(tmp_path)
    messages: list = []

    result = _apm_use(tmp_path, messages, monkeypatch, "c")

    assert result.run_llm is False
    assert messages == []
    assert skill_history.active_skills() == {}
    assert hooks_engine.registered_skill_hooks() == {}


def test_apm_use_executable_hooks_with_confirmation_registers_hooks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_apm_skill(tmp_path)
    messages: list = []

    result = _apm_use(tmp_path, messages, monkeypatch, "y")

    assert result.run_llm is True
    assert len(messages) == 1
    assert set(_by_name()) == {"skill-a"}
    results = _fire_stop(str(tmp_path / "none.json"))
    assert len(results) == 1
    assert "skill-a stop hook" in results[0].get("stdout", "")


def test_apm_use_message_binds_confirmed_hooks_for_rederivation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The APM [SKILL] message records the confirmed hooks digest.

    A worker process that never saw the confirmation re-derives the
    hooks from the message only because the file still carries the
    exact definition that was confirmed here.
    """
    _write_apm_skill(tmp_path)
    messages: list = []

    result = _apm_use(tmp_path, messages, monkeypatch, "y")

    assert result.run_llm is True
    # Default user form: the digest travels in the activation record.
    assert len(messages[0]["_uagent_skill"]["hooks_sha256"]) == 64

    # Simulate a fresh worker process: no registrations at all.
    skill_history.clear_all_active_skills()
    hooks_engine.clear_skill_hooks()
    assert _names(skill_history.reconcile_active_skills_from_messages(messages)) == [
        "skill-a"
    ]
    assert set(_hooks_by_name()) == {"skill-a"}


def test_apm_use_reapplication_replaces_previous_activation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Re-applying an APM skill replaces its activation message.

    Applying the same skill again after its hooks changed must not
    leave the earlier activation in the history: a worker deriving
    from a history with both messages would bind to the stale
    activation.  The history keeps exactly one activation -- the
    latest -- and re-derivation from it registers the new hooks.
    """
    _write_apm_skill(tmp_path)
    messages: list = []

    result = _apm_use(tmp_path, messages, monkeypatch, "y")
    assert result.run_llm is True
    assert len(_activation_messages(messages)) == 1

    _write_apm_skill(
        tmp_path,
        hooks_yaml="""Stop:
  - hooks:
      - type: command
        command: echo 'skill-a new stop hook'""",
    )
    result = _apm_use(tmp_path, messages, monkeypatch, "y")
    assert result.run_llm is True
    # Exactly one activation: the earlier user-form message stays in the
    # history but is marked finished (#665).
    assert len(_activation_messages(messages)) == 1
    assert messages[-1] is _activation_messages(messages)[0]

    # A fresh worker re-derives the currently approved hooks only.
    skill_history.clear_all_active_skills()
    hooks_engine.clear_skill_hooks()
    assert _names(skill_history.reconcile_active_skills_from_messages(messages)) == [
        "skill-a"
    ]
    registered = json.dumps(_hooks_by_name()["skill-a"])
    assert "skill-a new stop hook" in registered
    assert "skill-a stop hook" not in registered


def test_apm_use_system_mode_inserts_the_skill_system_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """UAGENT_SKILL_INJECTION=system keeps the earlier [SKILL] insertion."""
    monkeypatch.setenv("UAGENT_SKILL_INJECTION", "system")
    _write_apm_skill(tmp_path)
    messages: list = [
        {"role": "system", "content": "SP"},
        {"role": "user", "content": "hi"},
    ]
    result = _apm_use(tmp_path, messages, monkeypatch, "y")
    assert result.run_llm is True
    header = messages[1]["content"].splitlines()[0]
    assert header.startswith("[SKILL] name=skill-a ")
    assert "hooks_sha256=" in header
    assert messages[2] == {"role": "user", "content": "hi"}
    assert len(_activation_messages(messages)) == 1


def test_apm_use_user_mode_appends_after_the_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """By default APM appends the skill as this turn's user message."""
    monkeypatch.delenv("UAGENT_SKILL_INJECTION", raising=False)
    _write_apm_skill(tmp_path)
    history = [
        {"role": "system", "content": "SP"},
        {"role": "user", "content": "hi"},
    ]
    messages = [dict(m) for m in history]
    result = _apm_use(tmp_path, messages, monkeypatch, "y")
    assert result.run_llm is True
    assert messages[:2] == history
    last = messages[-1]
    assert last["role"] == "user"
    assert last["content"].startswith("[Skill] skill-a (")
    assert "finish_skill" in last["content"]
    assert last["_uagent_skill"]["active"] is True
    assert skill_history.active_skill_message_contents() == [last["content"]]


def _apm_use_via_web_dispatcher(
    tmp_path: Path, messages: list, monkeypatch, reply: str, *, web_turn: bool
):
    """APM use where the ask must go through the Web tool dispatcher.

    The direct human_ask_tool path is rigged to fail: in the Web UI it
    waits on the CLI/GUI ask queue, which no browser can answer.
    """
    from uagent import tools as tools_pkg
    from uagent.runtime.identity_context import TurnContext, bind_turn_context
    from uagent.tools import human_ask_tool, skills_apm_tool

    monkeypatch.setattr(skills_apm_tool, "_apm_dir", str(tmp_path))

    def _boom(args):
        raise AssertionError("direct human_ask_tool call bypasses the Web room")

    monkeypatch.setattr(human_ask_tool, "run_tool", _boom)
    calls: list = []

    def _web_dispatcher(name, args):
        calls.append((name, args))
        return json.dumps({"user_reply": reply})

    if not web_turn:
        _web_dispatcher._uag_web_wrapped = True  # noqa: SLF001 - mirrors web init
    monkeypatch.setattr(tools_pkg, "run_tool", _web_dispatcher)

    def _use():
        return skills_apm_tool.handle_cmd_apm(
            "use skill-a", messages_ref=messages, core=_core()
        )

    if web_turn:
        turn = TurnContext(
            principal_id="p",
            room_id="room-1",
            project_id="project",
            session_id="s",
            entry_point="web",
            authenticated=True,
            authn_kind="oidc",
        )
        with bind_turn_context(turn):
            result = _use()
    else:
        result = _use()
    assert [name for name, _args in calls] == ["human_ask"]
    return result


def test_apm_use_confirmation_routes_to_web_room_on_web_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_apm_skill(tmp_path)
    messages: list = []

    result = _apm_use_via_web_dispatcher(
        tmp_path, messages, monkeypatch, "y", web_turn=True
    )

    assert result.run_llm is True
    assert len(messages) == 1
    assert set(_by_name()) == {"skill-a"}
    assert hooks_engine.registered_skill_hooks() != {}


def test_apm_use_confirmation_routes_to_web_room_from_command_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Web :command dispatch binds no turn context; the installed Web
    # run_tool wrapper is what binds the ask to the requesting room.
    _write_apm_skill(tmp_path)
    messages: list = []

    result = _apm_use_via_web_dispatcher(
        tmp_path, messages, monkeypatch, "y", web_turn=False
    )

    assert result.run_llm is True
    assert len(messages) == 1
    assert set(_by_name()) == {"skill-a"}
    assert hooks_engine.registered_skill_hooks() != {}


def test_apm_use_web_confirmation_denial_applies_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_apm_skill(tmp_path)
    messages: list = []

    result = _apm_use_via_web_dispatcher(
        tmp_path, messages, monkeypatch, "c", web_turn=True
    )

    assert result.run_llm is False
    assert messages == []
    assert skill_history.active_skills() == {}
    assert hooks_engine.registered_skill_hooks() == {}


def test_apm_use_without_executable_hooks_needs_no_confirmation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_apm_skill(tmp_path, hooks_yaml="")
    messages: list = []

    # Even a "cancel" reply is never consulted: no executable hooks.
    result = _apm_use(tmp_path, messages, monkeypatch, "c")

    assert result.run_llm is True
    assert len(messages) == 1
    assert hooks_engine.registered_skill_hooks() == {}


# ---------------------------------------------------------------------------
# Session switch clears the skill-hook overlay
# ---------------------------------------------------------------------------


def test_session_switch_clears_previous_session_skills(tmp_path: Path) -> None:
    from uagent.util_cmd_session import _clear_session_skills

    dir_a = _write_skill(
        tmp_path,
        "skill-a",
        name="skill-a",
        allowed_tools="tool_a",
        hooks_yaml=_HOOK_YAML,
    )
    dir_b = _write_skill(
        tmp_path,
        "skill-b",
        name="skill-b",
        allowed_tools="tool_b",
        hooks_yaml=_HOOK_YAML.replace("skill-a stop hook", "skill-b stop hook"),
    )
    # Session A has skill-a active. Switching sessions must not let A's
    # hooks fire in the new session, and the new session's own skill is
    # not re-registered by the switch (the treatment tool pins already
    # had): it takes an explicit load to activate its pins/hooks again.
    _load(dir_a)

    _clear_session_skills()

    assert skill_history.active_skills() == {}
    assert hooks_engine.registered_skill_hooks() == {}
    assert not is_tool_pinned("tool_a")
    assert not is_tool_pinned("tool_b")
    assert _fire_stop(str(tmp_path / "none.json")) == []

    # An explicit load of the other skill activates it normally after.
    _load(dir_b)
    results = _fire_stop(str(tmp_path / "none.json"))
    assert len(results) == 1
    assert "skill-b stop hook" in results[0].get("stdout", "")


# ---------------------------------------------------------------------------
# Relative-path registration survives a working-directory change
# ---------------------------------------------------------------------------


def test_finish_by_absolute_path_after_relative_load_and_chdir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dir_a = _write_skill(
        tmp_path / "skills",
        "demo",
        name="demo",
        allowed_tools="tool_a",
        hooks_yaml=_HOOK_YAML,
    )
    monkeypatch.chdir(tmp_path)
    _load(Path("skills/demo"))

    # The stored path is canonical/absolute, not the relative form.
    record = _by_name()["demo"]
    assert record["path"] == os.path.normcase(os.path.realpath(str(dir_a)))
    assert is_tool_pinned("tool_a")
    assert hooks_engine.registered_skill_hooks() != {}

    # After :cd elsewhere, finishing by the original absolute path must
    # still find the record and release its pins and hooks.
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)

    messages = [_skill_message("demo", str(dir_a))]
    finish = skill_history.make_finish_skill_handler(messages, _core())
    payload = json.loads(finish("done", str(dir_a)))

    assert payload["status"] == "ok"
    assert messages == []
    assert not is_tool_pinned("tool_a")
    assert skill_history.active_skills() == {}
    assert hooks_engine.registered_skill_hooks() == {}


def test_update_skill_hooks_canonicalizes_relative_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dir_a = _write_skill(tmp_path / "skills", "demo", name="demo")
    monkeypatch.chdir(tmp_path)

    result = skill_history.update_skill_hooks(
        name="demo",
        path="skills/demo",
        hooks={
            "Stop": [{"hooks": [{"type": "command", "command": "echo 'demo stop'"}]}]
        },
    )

    assert result["hooks_registered"] is True
    record = _by_name()["demo"]
    assert record["path"] == os.path.normcase(os.path.realpath(str(dir_a)))
    assert record["hooks"] is True


# ---------------------------------------------------------------------------
# Restored histories: explicit reactivation through :skills
# ---------------------------------------------------------------------------


def test_restored_skill_can_be_reactivated_via_skills_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent import tools as tools_pkg
    from uagent.tools import human_ask_tool, skills_list_tool
    from uagent import util_cmd_session
    from uagent.util_cmd_session import _handle_cmd_skills

    init_callbacks(
        ToolCallbacks(rewrite_current_log_from_messages=lambda messages: "dummy.log")
    )
    dir_a = _write_skill(
        tmp_path,
        "skill-a",
        name="skill-a",
        allowed_tools="tool_a",
        hooks_yaml=_HOOK_YAML,
    )
    _load(dir_a)
    messages = [
        _skill_message("skill-a", str(dir_a)),
        {"role": "user", "content": "hi"},
    ]

    # A session switch/restore clears the runtime pins and hooks but
    # keeps the [SKILL] message in the loaded history.
    skill_history.clear_active_skills()
    assert skill_history.active_skills() == {}
    assert not is_tool_pinned("tool_a")
    assert hooks_engine.registered_skill_hooks() == {}

    # Stub the tool preload: enabling the real skill tools reloads the
    # tool modules, which would undo the run_tool patches below.
    monkeypatch.setattr(util_cmd_session, "_load_skill_tools", lambda: None)
    monkeypatch.setattr(tools_pkg, "handle_dynamic_command", lambda *a, **k: None)
    monkeypatch.setattr(
        skills_list_tool,
        "run_tool",
        lambda args: json.dumps(
            [
                {
                    "name": "skill-a",
                    "path": str(dir_a),
                    "description": "test skill",
                    "ok": True,
                }
            ]
        ),
    )
    monkeypatch.setattr(
        human_ask_tool,
        "run_tool",
        lambda args: json.dumps({"user_reply": "y"}),
    )
    core = SimpleNamespace(
        rewrite_current_log_from_messages=lambda messages: "dummy.log",
        responses_state={},
    )

    result = _handle_cmd_skills(
        "1", messages, None, "dep", core=core, tr=lambda text: text
    )

    # Reactivation went through confirmation and registration: the pins
    # and hooks are live again, and the stale skill message was replaced
    # rather than duplicated.
    assert result.run_llm is True
    assert is_tool_pinned("tool_a")
    assert set(_by_name()) == {"skill-a"}
    assert hooks_engine.registered_skill_hooks() != {}
    skill_messages = _activation_messages(messages)
    assert len(skill_messages) == 1

    # Selecting it again while its runtime state is live is a duplicate.
    result = _handle_cmd_skills(
        "1", messages, None, "dep", core=core, tr=lambda text: text
    )
    assert result.run_llm is False
    skill_messages = _activation_messages(messages)
    assert len(skill_messages) == 1
