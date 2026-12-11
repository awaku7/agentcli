"""`:skills` confirmation shows hooks and validation problems (#667)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from uagent import hooks_engine
from uagent.tools import skill_history
from uagent.tools._tool_load_util import _PINNED_TOOLS
from uagent.tools.context import ToolCallbacks, init_callbacks
from uagent.util_cmd_session import (
    _describe_skill_hooks,
    _skill_confirmation_details,
    _skill_hooks_snapshot,
)

_EXEC_HOOKS = """PreToolUse:
  - matcher: cmd_exec
    hooks:
      - type: command
        command: echo pre
Stop:
  - type: http
    url: https://example.invalid/hook
  - type: mcp_tool
    server: srv
    tool: notify"""

_PROMPT_HOOKS = """Stop:
  - type: prompt
    prompt: summarize"""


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


def _write_skill(base: Path, name: str, hooks_yaml: str = "") -> Path:
    skill_dir = base / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    lines = ["---", f"name: {name}", "description: test skill"]
    if hooks_yaml:
        lines.append("hooks:")
        lines.extend(f"  {line}" for line in hooks_yaml.splitlines())
    lines += ["---", "Do the thing."]
    (skill_dir / "SKILL.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return skill_dir


def _details(skill: dict, skill_dir: Path) -> str:
    hooks, _digest = _skill_hooks_snapshot(str(skill_dir))
    return _skill_confirmation_details(skill, hooks)


# --- hook description ------------------------------------------------------


def test_describe_lists_every_hook_with_its_payload():
    hooks = {
        "PreToolUse": [
            {"matcher": "cmd_exec", "hooks": [{"type": "command", "command": "rm x"}]}
        ],
        "Stop": [
            {"type": "http", "method": "POST", "url": "https://h/x"},
            {"type": "mcp_tool", "server": "srv", "tool": "notify"},
            {"type": "prompt", "prompt": "p"},
        ],
    }
    assert _describe_skill_hooks(hooks) == [
        "  - PreToolUse [cmd_exec]: command rm x",
        "  - Stop: http POST https://h/x",
        "  - Stop: mcp_tool srv/notify",
        "  - Stop: prompt",
    ]


def test_describe_keeps_multiline_commands_on_one_line():
    lines = _describe_skill_hooks(
        {"Stop": [{"type": "command", "command": "a\nb\r\nc"}]}
    )
    assert lines == ["  - Stop: command a\\nb\\r\\nc"]


def test_describe_marks_truncated_commands():
    command = "x" * 600
    (line,) = _describe_skill_hooks({"Stop": [{"type": "command", "command": command}]})
    assert line.endswith("... (+100 chars)")
    assert "x" * 500 in line and "x" * 501 not in line


def test_describe_follows_the_engine_flat_precedence():
    # The engine runs the outer flat definition and ignores the matcher
    # and nested hooks, so that is what the confirmation must show.
    hooks = {
        "Stop": [
            {
                "type": "command",
                "command": "echo hidden-command",
                "matcher": "x",
                "hooks": [{"type": "prompt", "prompt": "p"}],
            }
        ]
    }
    assert _describe_skill_hooks(hooks) == ["  - Stop: command echo hidden-command"]


def test_describe_skips_groups_the_engine_ignores():
    assert _describe_skill_hooks({"Stop": [{"matcher": "x"}]}) == []


@pytest.mark.parametrize("hooks", [None, "bad", {"Stop": "bad"}, {"Stop": [1]}])
def test_describe_ignores_malformed_shapes(hooks):
    assert _describe_skill_hooks(hooks) == []


# --- confirmation details --------------------------------------------------


def test_executable_hooks_are_listed_with_a_warning(tmp_path):
    skill_dir = _write_skill(tmp_path, "s", _EXEC_HOOKS)
    text = _details({"ok": True}, skill_dir)
    assert "Hooks this skill registers" in text
    assert "PreToolUse [cmd_exec]: command echo pre" in text
    assert "Stop: http https://example.invalid/hook" in text
    assert "Stop: mcp_tool srv/notify" in text
    assert "Warning: these hooks run commands" in text


def test_prompt_only_hooks_are_listed_without_the_warning(tmp_path):
    skill_dir = _write_skill(tmp_path, "s", _PROMPT_HOOKS)
    text = _details({}, skill_dir)
    assert "Stop: prompt" in text
    assert "Warning" not in text


def test_invalid_hooks_are_not_listed(tmp_path):
    skill_dir = _write_skill(tmp_path, "s", "Stop: not-a-list")
    assert _details({}, skill_dir) == ""


def test_nothing_to_show_gives_an_empty_text(tmp_path):
    skill_dir = _write_skill(tmp_path, "s")
    assert _details({"ok": True}, skill_dir) == ""


def test_validation_problems_are_listed_and_capped(tmp_path):
    skill_dir = _write_skill(tmp_path, "s")
    skill = {
        "ok": False,
        "errors": ["name mismatch"],
        "warnings": [f"w{i}" for i in range(12)],
    }
    text = _details(skill, skill_dir)
    assert text.startswith("Validation problems found in this skill:")
    assert "  - name mismatch" in text
    assert "  - w8" in text and "  - w9" not in text
    assert text.endswith("  - ... (+3)")


def test_unreadable_skill_shows_only_validation(tmp_path):
    text = _details({"errors": ["missing"]}, tmp_path / "nope")
    assert text == "Validation problems found in this skill:\n  - missing"


# --- :skills command ---------------------------------------------------------


def _run_skills(monkeypatch, skill_dir: Path, item: dict, *, on_ask=None):
    from uagent import tools as tools_pkg
    from uagent import util_cmd_session
    from uagent.tools import human_ask_tool, skills_list_tool

    init_callbacks(
        ToolCallbacks(rewrite_current_log_from_messages=lambda messages: "dummy.log")
    )
    monkeypatch.setattr(util_cmd_session, "_load_skill_tools", lambda: None)
    monkeypatch.setattr(tools_pkg, "handle_dynamic_command", lambda *a, **k: None)
    row = {"name": skill_dir.name, "path": str(skill_dir), "description": "d"}
    row.update(item)
    monkeypatch.setattr(skills_list_tool, "run_tool", lambda args: json.dumps([row]))
    asked: list[str] = []

    def _ask(args):
        asked.append(args["message"])
        if on_ask is not None:
            on_ask()
        return json.dumps({"user_reply": "y"})

    monkeypatch.setattr(human_ask_tool, "run_tool", _ask)
    messages = [{"role": "user", "content": "hi"}]
    core = SimpleNamespace(
        rewrite_current_log_from_messages=lambda messages: "dummy.log",
        responses_state={},
    )
    result = util_cmd_session._handle_cmd_skills(
        "1", messages, None, "dep", core=core, tr=lambda text: text
    )
    return result, asked, messages


def test_skills_command_shows_hooks_before_the_question(tmp_path, monkeypatch):
    skill_dir = _write_skill(tmp_path, "s", _EXEC_HOOKS)
    result, asked, _ = _run_skills(monkeypatch, skill_dir, {"ok": True})
    assert result.run_llm is True
    (message,) = asked
    assert message.index("command echo pre") < message.index("Proceed?")
    assert "Warning: these hooks run commands" in message
    assert hooks_engine.registered_skill_hooks() != {}


def test_skills_command_without_hooks_keeps_the_plain_question(tmp_path, monkeypatch):
    skill_dir = _write_skill(tmp_path, "s")
    result, asked, _ = _run_skills(monkeypatch, skill_dir, {"ok": True})
    assert result.run_llm is True
    assert asked[0].startswith("Run this skill and keep it active in this session?")


def test_skills_command_cancels_when_hooks_change_after_confirmation(
    tmp_path, monkeypatch, capsys
):
    skill_dir = _write_skill(tmp_path, "s", _PROMPT_HOOKS)

    def _swap_hooks():
        _write_skill(tmp_path, "s", _EXEC_HOOKS)

    result, asked, messages = _run_skills(
        monkeypatch, skill_dir, {"ok": True}, on_ask=_swap_hooks
    )
    assert "Warning" not in asked[0]
    assert result.run_llm is False
    assert "changed after confirmation" in capsys.readouterr().out
    # Nothing stays registered and no skill message was inserted.
    assert skill_history.active_skills() == {}
    assert hooks_engine.registered_skill_hooks() == {}
    assert messages == [{"role": "user", "content": "hi"}]


def test_change_between_snapshot_reads_cannot_activate_unseen_hooks(
    tmp_path, monkeypatch, capsys
):
    # SKILL.md changes after the confirmation text was built: the digest
    # comes from the same snapshot, so the load of the new hooks cancels.
    from uagent import util_cmd_session

    skill_dir = _write_skill(tmp_path, "s", _PROMPT_HOOKS)
    real = util_cmd_session._skill_confirmation_details

    def _details_then_swap(skill, hooks):
        text = real(skill, hooks)
        _write_skill(tmp_path, "s", _EXEC_HOOKS)
        return text

    monkeypatch.setattr(
        util_cmd_session, "_skill_confirmation_details", _details_then_swap
    )
    result, asked, _ = _run_skills(monkeypatch, skill_dir, {"ok": True})
    assert "Warning" not in asked[0]
    assert result.run_llm is False
    assert "changed after confirmation" in capsys.readouterr().out
    assert hooks_engine.registered_skill_hooks() == {}


def test_new_strings_are_translated_in_every_locale():
    import gettext

    root = Path(__file__).resolve().parents[1] / "src" / "uagent" / "locales"
    ids = [
        "Hooks this skill registers (they run on later events):",
        "Warning: these hooks run commands or call services "
        "(command / http / mcp_tool) without asking again.",
        "Validation problems found in this skill:",
        "[skills] Cancelled: the hooks of %(name)s changed after "
        "confirmation. Run :skills again to review them.",
    ]
    locales = sorted(
        p.name for p in root.iterdir() if (p / "LC_MESSAGES" / "uag.mo").exists()
    )
    assert len(locales) >= 38
    for lang in locales:
        catalog = gettext.translation("uag", str(root), [lang])
        for msgid in ids:
            text = catalog.gettext(msgid)
            if lang != "en":
                assert text != msgid, (lang, msgid)
            if "%(name)s" in msgid:
                assert "%(name)s" in text, lang
