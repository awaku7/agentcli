"""Skill supporting files: guidance, line ranges, frontmatter-only reads (#669)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from uagent.tools import agent_skills_shared as shared
from uagent.tools import skills_read_file_tool as srf


def _skill(tmp_path: Path, body: str = "# Skill\n") -> Path:
    skill_dir = tmp_path / "demo"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: demo\ndescription: d\n---\n{body}", encoding="utf-8"
    )
    return skill_dir


def _ref(skill_dir: Path, text: str) -> None:
    ref = skill_dir / "references" / "R.md"
    ref.parent.mkdir(exist_ok=True)
    ref.write_text(text, encoding="utf-8")


def _read(skill_dir: Path, **extra) -> dict:
    raw = srf.run_tool(
        {"skill_dir": str(skill_dir), "relative_path": "references/R.md", **extra}
    )
    envelope = json.loads(raw)
    data = dict(envelope.get("d") or {})
    data["ok"] = envelope["ok"]
    data["st"] = envelope.get("st")
    return data


def _lines(n: int) -> str:
    return "".join(f"line {i}\n" for i in range(1, n + 1))


# --- line ranges ---------------------------------------------------------------


def test_small_file_is_returned_whole(tmp_path):
    skill_dir = _skill(tmp_path)
    _ref(skill_dir, "hello\nworld\n")
    out = _read(skill_dir)
    assert out["ok"] is True
    assert out["content"] == "hello\nworld\n"
    assert (out["start_line"], out["end_line"], out["total_lines"]) == (1, 2, 2)
    assert out["has_more"] is False
    assert "next_start_line" not in out


def test_default_returns_the_first_500_lines(tmp_path):
    skill_dir = _skill(tmp_path)
    _ref(skill_dir, _lines(1200))
    out = _read(skill_dir)
    assert out["content"] == _lines(500)
    assert (out["end_line"], out["total_lines"]) == (500, 1200)
    assert out["has_more"] is True
    assert out["next_start_line"] == 501


def test_reading_on_with_next_start_line(tmp_path):
    skill_dir = _skill(tmp_path)
    _ref(skill_dir, _lines(1200))
    out = _read(skill_dir, start_line=1001, max_lines=500)
    assert out["content"].startswith("line 1001\n")
    assert out["content"].endswith("line 1200\n")
    assert (out["start_line"], out["end_line"]) == (1001, 1200)
    assert out["has_more"] is False


def test_start_past_the_end_returns_nothing(tmp_path):
    skill_dir = _skill(tmp_path)
    _ref(skill_dir, _lines(3))
    out = _read(skill_dir, start_line=10)
    assert out["content"] == ""
    assert (out["start_line"], out["end_line"], out["total_lines"]) == (10, 9, 3)
    assert out["has_more"] is False


@pytest.mark.parametrize(
    "extra",
    [
        {"start_line": 0},
        {"start_line": -1},
        {"start_line": "2"},
        {"start_line": True},
        {"max_lines": 0},
        {"max_lines": 5001},
        {"max_lines": 1.5},
    ],
)
def test_invalid_ranges_are_rejected(tmp_path, extra):
    skill_dir = _skill(tmp_path)
    _ref(skill_dir, _lines(3))
    out = _read(skill_dir, **extra)
    assert out["ok"] is False
    assert out["st"] == "args"


def test_character_budget_stops_at_a_line_boundary(tmp_path, monkeypatch):
    monkeypatch.setattr(srf, "_MAX_RETURN_CHARS", 25)
    skill_dir = _skill(tmp_path)
    _ref(skill_dir, "aaaaaaaaa\nbbbbbbbbb\nccccccccc\n")  # 10 chars per line
    out = _read(skill_dir)
    assert out["content"] == "aaaaaaaaa\nbbbbbbbbb\n"
    assert out["next_start_line"] == 3
    assert "line_truncated" not in out


def test_one_huge_line_is_cut_and_skipped(tmp_path, monkeypatch):
    monkeypatch.setattr(srf, "_MAX_RETURN_CHARS", 10)
    skill_dir = _skill(tmp_path)
    _ref(skill_dir, "x" * 50 + "\nnext\n")
    out = _read(skill_dir)
    assert out["content"] == "x" * 10
    assert out["line_truncated"] is True
    assert (out["end_line"], out["next_start_line"]) == (1, 2)


def test_spec_documents_the_range_parameters():
    props = srf.TOOL_SPEC["function"]["parameters"]["properties"]
    assert props["start_line"]["default"] == 1
    assert props["max_lines"]["default"] == 500


# --- frontmatter-only reads ------------------------------------------------


def test_frontmatter_read_stops_at_the_closing_delimiter(tmp_path):
    skill_dir = _skill(tmp_path, body="BODY-MARKER\n" * 1000)
    text = shared._read_frontmatter_text(
        shared.skill_md_path(str(skill_dir)), shared.DEFAULT_MAX_SKILL_MD_BYTES
    )
    assert text == "---\nname: demo\ndescription: d\n---\n"
    assert shared.load_skill_frontmatter_only(str(skill_dir)) == {
        "name": "demo",
        "description": "d",
    }


def test_frontmatter_read_keeps_the_size_limit(tmp_path, monkeypatch):
    skill_dir = _skill(tmp_path, body="x" * 200)
    monkeypatch.setattr(shared, "DEFAULT_MAX_SKILL_MD_BYTES", 100)
    with pytest.raises(ValueError, match="too large"):
        shared.load_skill_frontmatter_only(str(skill_dir))


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("# no frontmatter\n---\nname: x\n---\n", "Missing YAML frontmatter delimiter"),
        ("\n\n---\nname: x\n", "closing delimiter"),
    ],
)
def test_frontmatter_errors_are_unchanged(tmp_path, text, message):
    skill_dir = tmp_path / "bad"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        shared.load_skill_frontmatter_only(str(skill_dir))


def test_frontmatter_after_blank_lines_is_read(tmp_path):
    skill_dir = tmp_path / "blank"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(
        "\n\n---\nname: blank\n---\nbody\n", encoding="utf-8"
    )
    assert shared.load_skill_frontmatter_only(str(skill_dir)) == {"name": "blank"}


def test_missing_skill_md_still_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        shared.load_skill_frontmatter_only(str(tmp_path))


# --- guidance in the skill message -------------------------------------------


def test_skill_message_says_where_supporting_files_are(tmp_path):
    from uagent.util_message import _format_skill_system_content

    skill_dir = _skill(tmp_path)
    content = _format_skill_system_content(
        skill={"name": "demo", "path": str(skill_dir)},
        doc={"frontmatter": {}, "body_markdown": "Do it."},
    )
    assert "[Skill files]" in content
    assert f"are under {os.path.abspath(skill_dir)}" in content
    assert f"skill_dir={os.path.abspath(skill_dir)}" in content
    assert "`skills_read_file`" in content
    assert "start_line=next_start_line" in content


def test_skill_message_without_a_path_has_no_file_guidance():
    from uagent.util_message import _format_skill_system_content

    content = _format_skill_system_content(
        skill={"name": "demo"}, doc={"frontmatter": {}, "body_markdown": "Do it."}
    )
    assert "[Skill files]" not in content
