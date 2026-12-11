"""Skill identity by directory, and allowed-tools formats/Claude Code names (#668)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from uagent import hooks_engine
from uagent.tools import skill_history
from uagent.tools._tool_load_util import _PINNED_TOOLS, is_tool_pinned
from uagent.tools.agent_skills_shared import (
    format_allowed_tools,
    parse_allowed_tools,
    validate_skill_frontmatter,
)
from uagent.tools.context import ToolCallbacks, init_callbacks
from uagent.tools.skills_load_tool import run_tool as skills_load_run_tool


@pytest.fixture(autouse=True)
def _clean_skill_state():
    skill_history.clear_all_active_skills()
    hooks_engine.clear_skill_hooks()
    _PINNED_TOOLS.clear()
    init_callbacks(ToolCallbacks())
    yield
    skill_history.clear_all_active_skills()
    hooks_engine.clear_skill_hooks()
    _PINNED_TOOLS.clear()
    init_callbacks(ToolCallbacks())


def _write_skill(base: Path, dirname: str, *, name: str, allowed: str = "") -> Path:
    skill_dir = base / dirname
    skill_dir.mkdir(parents=True, exist_ok=True)
    lines = ["---", f"name: {name}", "description: test skill"]
    if allowed:
        lines.append(f"allowed-tools: {allowed}")
    lines += ["---", "Do the thing."]
    (skill_dir / "SKILL.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return skill_dir


def _load(skill_dir: Path) -> dict:
    payload = json.loads(skills_load_run_tool({"skill_dir": str(skill_dir)}))
    assert payload["ok"] is True
    return payload["d"]


def _message(name: str, skill_dir: Path) -> dict:
    return {"role": "system", "content": f"[SKILL] name={name} path={skill_dir}\n\nb"}


# --- parse_allowed_tools ---------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "names"),
    [
        (None, ()),
        ("", ()),
        ("read_file, file_grep", ("read_file", "file_grep")),
        ("read_file file_grep", ("read_file", "file_grep")),
        (["read_file", "file_grep"], ("read_file", "file_grep")),
        (("read_file",), ("read_file",)),
        ("Read Grep Glob LS", ("read_file", "file_grep", "search_files", "list_dir")),
        ("Write, Edit, MultiEdit", ("create_file", "replace_in_file")),
        ("WebFetch WebSearch", ("fetch_url", "search_web")),
        ("Bash(git log:*), Bash(npm test)", ("bash_exec",)),
        (["Bash(git log:*)", "Read"], ("bash_exec", "read_file")),
        ("mcp__srv__tool, read_file", ("mcp__srv__tool", "read_file")),
        ("read_file, Read", ("read_file",)),
    ],
)
def test_parse_allowed_tools_names(value, names):
    parsed = parse_allowed_tools(value)
    assert parsed.valid is True
    assert parsed.names == names


def test_parse_reports_claude_code_tools_without_a_uag_equivalent():
    parsed = parse_allowed_tools("Read, TodoWrite, Task, TodoWrite")
    assert parsed.names == ("read_file",)
    assert parsed.unmapped == ("TodoWrite", "Task")


@pytest.mark.parametrize("value", [123, {"a": 1}, ["read_file", 1], True])
def test_parse_rejects_other_types(value):
    assert parse_allowed_tools(value).valid is False


def test_format_allowed_tools_never_writes_a_python_repr():
    assert format_allowed_tools(["Read", "Bash(git:*)"]) == "Read, Bash(git:*)"
    assert format_allowed_tools("Read Grep") == "Read Grep"
    header = "[SKILL] name=x path=/p allowed-tools=" + format_allowed_tools(
        ["Read", "Bash(git log:*)"]
    )
    assert skill_history._parse_skill_allowed_tools(header + "\n\nbody") == (
        "bash_exec",
        "read_file",
    )


# --- validation --------------------------------------------------------------------


def _frontmatter(name: str, allowed) -> dict:
    return {"name": name, "description": "d", "allowed-tools": allowed}


def test_validation_accepts_a_list(tmp_path):
    skill_dir = tmp_path / "s"
    skill_dir.mkdir()
    ok, errors, warnings = validate_skill_frontmatter(
        str(skill_dir), _frontmatter("s", ["Read", "file_grep"]), strict=True
    )
    assert (ok, errors, warnings) == (True, [], [])


def test_validation_warns_about_unmapped_claude_code_tools(tmp_path):
    skill_dir = tmp_path / "s"
    skill_dir.mkdir()
    ok, errors, warnings = validate_skill_frontmatter(
        str(skill_dir), _frontmatter("s", "Read TodoWrite"), strict=False
    )
    assert ok is True and errors == []
    assert len(warnings) == 1 and "TodoWrite" in warnings[0]


def test_validation_rejects_other_types(tmp_path):
    skill_dir = tmp_path / "s"
    skill_dir.mkdir()
    ok, errors, _ = validate_skill_frontmatter(
        str(skill_dir), _frontmatter("s", 5), strict=False
    )
    assert ok is False
    assert any("list of strings" in e for e in errors)


# --- skills_load pins mapped tools --------------------------------------------------


def test_list_allowed_tools_are_pinned(tmp_path):
    skill_dir = _write_skill(tmp_path, "s", name="s", allowed="[tool_a, tool_b]")
    _load(skill_dir)
    assert is_tool_pinned("tool_a") and is_tool_pinned("tool_b")


def test_claude_code_names_pin_uag_tools(tmp_path):
    skill_dir = _write_skill(
        tmp_path, "s", name="s", allowed='"Read, Bash(git log:*), TodoWrite"'
    )
    data = _load(skill_dir)
    assert is_tool_pinned("read_file")
    assert is_tool_pinned("bash_exec")
    assert not is_tool_pinned("Read")
    assert data["allowed_tools_ignored"] == ["TodoWrite"]


def test_load_without_ignored_tools_has_no_ignored_field(tmp_path):
    data = _load(_write_skill(tmp_path, "s", name="s", allowed="tool_a"))
    assert "allowed_tools_ignored" not in data


# --- identity by directory ------------------------------------------------------------


def _two_same_named(tmp_path):
    dir_a = _write_skill(tmp_path / "home", "pdf", name="pdf", allowed="tool_a")
    dir_b = _write_skill(tmp_path / "proj", "pdf", name="pdf", allowed="tool_b")
    _load(dir_a)
    _load(dir_b)
    return dir_a, dir_b


def test_same_named_skills_from_two_directories_stay_apart(tmp_path):
    dir_a, dir_b = _two_same_named(tmp_path)
    records = skill_history.active_skills()
    assert len(records) == 2
    assert {r["name"] for r in records.values()} == {"pdf"}
    assert is_tool_pinned("tool_a") and is_tool_pinned("tool_b")
    assert skill_history.is_skill_runtime_active(path=str(dir_a))
    assert skill_history.is_skill_runtime_active(path=str(dir_b))


def test_key_is_the_directory_and_name_only_without_one(tmp_path):
    skill_dir = tmp_path / "x"
    assert skill_history._skill_key("pdf", str(skill_dir)) == (
        skill_history._canonical_skill_path(str(skill_dir))
    )
    assert skill_history._skill_key("pdf", None) == "pdf"


def test_unpin_by_path_releases_only_that_skill(tmp_path):
    dir_a, _dir_b = _two_same_named(tmp_path)
    released = skill_history.unpin_skill_tools(str(dir_a))
    assert released == ["tool_a"]
    assert is_tool_pinned("tool_b")


def test_unpin_by_an_ambiguous_name_releases_nothing(tmp_path):
    _two_same_named(tmp_path)
    assert skill_history.unpin_skill_tools("pdf") == []
    assert is_tool_pinned("tool_a") and is_tool_pinned("tool_b")


def test_unpin_by_a_unique_name_still_works(tmp_path):
    skill_dir = _write_skill(tmp_path, "solo", name="solo", allowed="tool_a")
    _load(skill_dir)
    assert skill_history.unpin_skill_tools("solo") == ["tool_a"]


def _finish(messages, skill):
    core = SimpleNamespace(rewrite_current_log_from_messages=lambda m: "x.log")
    handler = skill_history.make_finish_skill_handler(messages, core)
    return json.loads(handler("done", skill))


def test_finish_by_an_ambiguous_name_asks_for_the_path(tmp_path):
    dir_a, dir_b = _two_same_named(tmp_path)
    messages = [_message("pdf", dir_a), _message("pdf", dir_b)]
    payload = _finish(messages, "pdf")
    assert payload["status"] == "error"
    assert str(skill_history._canonical_skill_path(str(dir_a))) in payload["message"]
    assert len(messages) == 2  # nothing cleared
    assert is_tool_pinned("tool_a") and is_tool_pinned("tool_b")


def test_finish_by_path_clears_only_that_skill(tmp_path):
    dir_a, dir_b = _two_same_named(tmp_path)
    messages = [_message("pdf", dir_a), _message("pdf", dir_b)]
    payload = _finish(messages, str(dir_b))
    assert payload["status"] == "ok"
    assert messages == [_message("pdf", dir_a)]
    assert is_tool_pinned("tool_a")
    assert not is_tool_pinned("tool_b")


def test_message_match_uses_the_path_when_both_have_one(tmp_path):
    dir_a, dir_b = _two_same_named(tmp_path)
    record_a = skill_history._find_skill_record(
        str(dir_a), skill_history._current_owner()
    )
    content_b = _message("pdf", dir_b)["content"]
    content_a = _message("pdf", dir_a)["content"]
    assert skill_history._message_matches_skill(content_a, record_a, "pdf") is True
    assert skill_history._message_matches_skill(content_b, record_a, "pdf") is False


def test_reconcile_keeps_same_named_skills_apart(tmp_path):
    dir_a = _write_skill(tmp_path / "home", "pdf", name="pdf", allowed="tool_a")
    dir_b = _write_skill(tmp_path / "proj", "pdf", name="pdf", allowed="tool_b")
    active = skill_history.reconcile_active_skills_from_messages(
        [_message("pdf", dir_a), _message("pdf", dir_b)]
    )
    assert len(active) == 2
    assert is_tool_pinned("tool_a") and is_tool_pinned("tool_b")


def test_new_skill_history_and_validation_strings_are_translated():
    root = Path(__file__).resolve().parents[1] / "src" / "uagent" / "tools"
    history = json.loads((root / "skill_history.json").read_text(encoding="utf-8"))
    shared = json.loads((root / "agent_skills_shared.json").read_text(encoding="utf-8"))
    assert len(history) >= 36 and len(shared) >= 36
    for lang, entries in history.items():
        assert "{name}" in entries["skill.err.ambiguous_name"], lang
        assert "{paths}" in entries["skill.err.ambiguous_name"], lang
    for lang, entries in shared.items():
        assert "{names}" in entries["warn.fm_allowed_tools_unmapped"], lang
        assert entries["err.fm_allowed_tools_type"], lang
