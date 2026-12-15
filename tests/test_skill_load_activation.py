"""A model-initiated skills_load becomes a protected, deduplicated activation."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from uagent.llm_flow_helpers import _execute_tool_calls
from uagent.runtime import skill_load_activation
from uagent.runtime.skill_load_activation import SKILL_LOAD_KEY
from uagent.runtime.history import (
    history_tool_result_max_chars,
    truncate_history_tool_result,
)
from uagent.tools import skill_history
from uagent.util_message import SKILL_RECORD_KEY, is_active_skill_user_message


class _Cache:
    def record_file_access(self, filename):
        pass


@pytest.fixture(autouse=True)
def _isolated_skill_state(monkeypatch):
    monkeypatch.setattr(skill_history, "_ACTIVE_SKILLS", {})
    monkeypatch.setattr(skill_load_activation, "_finish_skill_available", lambda: False)


def _payload(skill_dir: Path, body: str = "Do the thing.\n") -> str:
    return json.dumps(
        {
            "path": str(skill_dir),
            "frontmatter": {"name": skill_dir.name, "description": "d"},
            "body_markdown": body,
            "resources": ["scripts/run.py"],
        },
        ensure_ascii=False,
        indent=2,
    )


def _run_skills_load(monkeypatch, messages, result: str, **kwargs):
    monkeypatch.setattr(
        "uagent.llm_flow_helpers.tools.is_parallel_safe", lambda *args: False
    )
    monkeypatch.setattr(
        "uagent.llm_flow_helpers.tools.run_tool", lambda name, args: result
    )
    logged: list[dict] = []
    core = SimpleNamespace(
        show_tool_output=False,
        set_status=lambda *args: None,
        log_message=logged.append,
    )
    calls = [
        {
            "id": f"call-{len(messages)}",
            "type": "function",
            "function": {
                "name": "skills_load",
                "arguments": json.dumps({"skill_dir": "x"}),
            },
        }
    ]
    _execute_tool_calls(
        tool_calls_list=calls,
        messages=messages,
        core=core,
        cache_mgr=_Cache(),
        **kwargs,
    )
    return logged


def test_model_load_becomes_a_skill_message(monkeypatch, tmp_path: Path) -> None:
    skill_dir = tmp_path / "pdf"
    body = "Step one.\n" + "x" * 20_000 + "\nLast step.\n"
    messages: list[dict] = []

    logged = _run_skills_load(monkeypatch, messages, _payload(skill_dir, body))

    assert [m["role"] for m in messages] == ["tool", "user"]
    stub = json.loads(messages[0]["content"])
    assert stub["loaded"] is True and stub["resources"] == ["scripts/run.py"]
    assert "body_markdown" not in stub
    skill_msg = messages[1]
    assert is_active_skill_user_message(skill_msg)
    assert skill_msg[SKILL_RECORD_KEY]["path"] == str(skill_dir)
    # The whole body, never truncated like a tool result.
    assert "Step one." in skill_msg["content"]
    assert "Last step." in skill_msg["content"]
    assert skill_msg in logged
    # The model chose the skill, so it is not told the user selected it.
    assert "[Skill loaded by the model]" in skill_msg["content"]
    assert "selected by the user" not in skill_msg["content"]


def test_loading_an_active_skill_again_sends_nothing(
    monkeypatch, tmp_path: Path
) -> None:
    skill_dir = tmp_path / "pdf"
    messages: list[dict] = []
    _run_skills_load(monkeypatch, messages, _payload(skill_dir))
    _run_skills_load(monkeypatch, messages, _payload(skill_dir))

    assert [m["role"] for m in messages] == ["tool", "user", "tool"]
    stub = json.loads(messages[2]["content"])
    assert stub["already_active"] is True


def test_finished_skill_can_be_loaded_again(monkeypatch, tmp_path: Path) -> None:
    skill_dir = tmp_path / "pdf"
    messages: list[dict] = []
    _run_skills_load(monkeypatch, messages, _payload(skill_dir))
    messages[1][SKILL_RECORD_KEY]["active"] = False

    _run_skills_load(monkeypatch, messages, _payload(skill_dir))
    assert [m["role"] for m in messages] == ["tool", "user", "tool", "user"]


def test_responses_continuation_keeps_the_body_in_the_tool_result(
    monkeypatch, tmp_path: Path
) -> None:
    skill_dir = tmp_path / "pdf"
    # The real skills_load registers the skill as active at runtime.
    skill_history.register_active_skill(name="pdf", path=str(skill_dir))
    result = _payload(skill_dir, "Body " + "y" * 20_000)
    monkeypatch.setenv("UAGENT_TOOL_RESULT_MAX_CHARS", "100")
    messages: list[dict] = []

    _run_skills_load(monkeypatch, messages, result, responses_api_continuation=True)

    # No user message may follow tool outputs in a continuation, and the
    # body is exempt from the tool-result size limit.
    assert [m["role"] for m in messages] == ["tool"]
    assert json.loads(messages[0]["content"])["body_markdown"].startswith("Body yyy")
    assert len(messages[0]["content"]) > 20_000
    assert messages[0][SKILL_LOAD_KEY]["path"] == str(skill_dir)

    _run_skills_load(monkeypatch, messages, result, responses_api_continuation=True)
    assert json.loads(messages[1]["content"])["already_active"] is True

    # Once history shrinking drops the tool message carrying the body, the
    # skill can be loaded again.
    messages[:] = [{"role": "user", "content": "continue"}]
    _run_skills_load(monkeypatch, messages, result, responses_api_continuation=True)
    assert "body_markdown" in json.loads(messages[-1]["content"])


def test_other_results_are_unchanged(tmp_path: Path) -> None:
    error = json.dumps({"ok": False, "msg": "SKILL.md not found"})
    assert skill_load_activation.activate_loaded_skill(error, [], inline=True) == (
        error,
        None,
        None,
    )
    assert (
        skill_load_activation.activate_loaded_skill("not json", [], inline=True)[1]
        is None
    )


def test_skills_load_results_are_not_size_limited(monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_TOOL_RESULT_MAX_CHARS", "100")
    assert history_tool_result_max_chars() == 100
    assert history_tool_result_max_chars(tool_name="skills_load") == 0
    text = "z" * 500
    assert truncate_history_tool_result(text, tool_name="skills_load") == text
    assert len(truncate_history_tool_result(text)) == 100


def test_finished_continuation_skill_can_be_loaded_again(
    monkeypatch, tmp_path: Path
) -> None:
    skill_dir = tmp_path / "pdf"
    skill_history.register_active_skill(name="pdf", path=str(skill_dir))
    result = _payload(skill_dir)
    messages: list[dict] = []
    _run_skills_load(monkeypatch, messages, result, responses_api_continuation=True)

    # finish_skill / :skills clear end the runtime activation but leave the
    # marked tool message in the history.
    skill_history.unpin_skill_tools(str(skill_dir))
    assert not skill_history.is_skill_runtime_active(path=str(skill_dir))

    _run_skills_load(monkeypatch, messages, result, responses_api_continuation=True)
    assert "body_markdown" in json.loads(messages[-1]["content"])


def test_changed_skill_is_delivered_again(monkeypatch, tmp_path: Path) -> None:
    skill_dir = tmp_path / "pdf"
    messages: list[dict] = []
    _run_skills_load(monkeypatch, messages, _payload(skill_dir, "Old steps.\n"))
    _run_skills_load(monkeypatch, messages, _payload(skill_dir, "New steps.\n"))

    assert [m["role"] for m in messages] == ["tool", "user", "tool", "user"]
    assert json.loads(messages[2]["content"])["superseded"] is True
    # The earlier activation ended; the new one carries the new body.
    assert not is_active_skill_user_message(messages[1])
    assert is_active_skill_user_message(messages[3])
    assert "New steps." in messages[3]["content"]


def test_changed_skill_supersedes_a_skills_command_activation(
    monkeypatch, tmp_path: Path
) -> None:
    from uagent.util_message import build_skill_user_message

    skill_dir = tmp_path / "pdf"
    skill = {"name": "pdf", "path": str(skill_dir)}
    selected = build_skill_user_message(
        skill=skill,
        doc={"frontmatter": {"name": "pdf"}, "body_markdown": "Same steps.\n"},
    )
    messages: list[dict] = [selected]

    # Unchanged: the :skills activation stands.
    _run_skills_load(monkeypatch, messages, _payload(skill_dir, "Same steps.\n"))
    assert json.loads(messages[-1]["content"])["already_active"] is True

    _run_skills_load(monkeypatch, messages, _payload(skill_dir, "Edited steps.\n"))
    assert not is_active_skill_user_message(selected)
    assert "Edited steps." in messages[-1]["content"]


def test_changed_continuation_skill_is_delivered_again(
    monkeypatch, tmp_path: Path
) -> None:
    skill_dir = tmp_path / "pdf"
    skill_history.register_active_skill(name="pdf", path=str(skill_dir))
    messages: list[dict] = []
    for body in ("Old steps.\n", "New steps.\n"):
        _run_skills_load(
            monkeypatch,
            messages,
            _payload(skill_dir, body),
            responses_api_continuation=True,
        )

    assert json.loads(messages[1]["content"])["body_markdown"] == "New steps.\n"


def test_superseded_continuation_markers_are_retired(
    monkeypatch, tmp_path: Path
) -> None:
    skill_dir = tmp_path / "pdf"
    skill_history.register_active_skill(name="pdf", path=str(skill_dir))
    messages: list[dict] = []
    for body in ("Old steps.\n", "New steps.\n", "New steps.\n"):
        _run_skills_load(
            monkeypatch,
            messages,
            _payload(skill_dir, body),
            responses_api_continuation=True,
        )

    assert SKILL_LOAD_KEY not in messages[0]
    assert messages[1][SKILL_LOAD_KEY]["path"] == str(skill_dir)
    # The unchanged third load is deduplicated against the latest one.
    assert json.loads(messages[2]["content"])["already_active"] is True


def test_artifact_sized_continuation_load_is_not_marked(
    monkeypatch, tmp_path: Path
) -> None:
    skill_dir = tmp_path / "pdf"
    skill_history.register_active_skill(name="pdf", path=str(skill_dir))
    monkeypatch.setenv("UAGENT_TOOL_RESULT_ARTIFACT_THRESHOLD_CHARS", "1000")
    result = _payload(skill_dir, "z" * 5000)

    tool_result, message, marker = skill_load_activation.activate_loaded_skill(
        result, [], inline=False
    )
    assert tool_result == result and message is None and marker is None
