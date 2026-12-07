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
from pathlib import Path
from types import SimpleNamespace

import pytest

from uagent import hooks_engine
from uagent.tools import skill_history
from uagent.tools._tool_load_util import _PINNED_TOOLS, is_tool_pinned
from uagent.tools.context import ToolCallbacks, init_callbacks
from uagent.tools.finish_skill_tool import run_tool as finish_skill_run_tool
from uagent.tools.skills_load_tool import run_tool as skills_load_run_tool


@pytest.fixture(autouse=True)
def _clean_skill_state():
    skill_history.clear_active_skills()
    hooks_engine.clear_skill_hooks()
    _PINNED_TOOLS.clear()
    yield
    skill_history.clear_active_skills()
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
    assert set(skill_history.active_skills()) == {"skill-b"}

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
    assert merged["Stop"][0]["_plugin_name"] == "skill:skill-a"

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
    assert list(skill_history.active_skills()) == ["skill-a"]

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
    assert skill_history.active_skills()["skill-a"]["hooks"] is False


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
# Session switch reconciles the skill-hook overlay
# ---------------------------------------------------------------------------


def test_restore_from_messages_drops_previous_session_skills(
    tmp_path: Path,
) -> None:
    dir_a = _write_skill(tmp_path, "skill-a", name="skill-a", hooks_yaml=_HOOK_YAML)
    dir_b = _write_skill(
        tmp_path,
        "skill-b",
        name="skill-b",
        allowed_tools="tool_b",
        hooks_yaml=_HOOK_YAML.replace("skill-a stop hook", "skill-b stop hook"),
    )
    # Session A loads skill-a; session B (never loaded here) has skill-b.
    _load(dir_a)

    restored = skill_history.restore_active_skills_from_messages(
        [_skill_message("skill-b", str(dir_b)), {"role": "user", "content": "hi"}]
    )

    assert restored == ["skill-b"]
    assert set(skill_history.active_skills()) == {"skill-b"}
    assert is_tool_pinned("tool_b")
    missing_registry = str(tmp_path / "none.json")
    results = _fire_stop(missing_registry)
    assert len(results) == 1
    assert "skill-b stop hook" in results[0].get("stdout", "")


def test_restore_from_messages_without_skills_clears_overlay(
    tmp_path: Path,
) -> None:
    dir_a = _write_skill(
        tmp_path,
        "skill-a",
        name="skill-a",
        allowed_tools="tool_a",
        hooks_yaml=_HOOK_YAML,
    )
    _load(dir_a)

    restored = skill_history.restore_active_skills_from_messages(
        [{"role": "user", "content": "hello"}]
    )

    assert restored == []
    assert skill_history.active_skills() == {}
    assert hooks_engine.registered_skill_hooks() == {}
    assert not is_tool_pinned("tool_a")


def test_session_restore_wrapper_reconciles_skills(tmp_path: Path) -> None:
    from uagent.util_cmd_session import _restore_session_skills

    dir_a = _write_skill(tmp_path, "skill-a", name="skill-a", hooks_yaml=_HOOK_YAML)
    _load(dir_a)

    assert _restore_session_skills([{"role": "user", "content": "hi"}]) == []
    assert hooks_engine.registered_skill_hooks() == {}
