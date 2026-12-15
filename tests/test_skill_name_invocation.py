"""Running skills by name, and the invocation-control frontmatter.

``:skills <name>`` and the ``:<name>`` shortcut (commands always win), and
Claude Code's ``disable-model-invocation`` / ``user-invocable``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from uagent import hooks_engine
from uagent.runtime import skill_invocation
from uagent.tools import skill_history
from uagent.tools._tool_load_util import _PINNED_TOOLS
from uagent.tools.context import ToolCallbacks, init_callbacks
from uagent.util_message import is_active_skill_user_message


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path: Path):
    from uagent import tools as tools_pkg
    from uagent import util_cmd_session
    from uagent.tools import _dynamic_commands

    monkeypatch.delenv("UAGENT_SKILL_INJECTION", raising=False)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setenv("UAGENT_SKILLS_DIRS", str(tmp_path / "skills"))
    # Keep the global tool registry out of these command tests.
    monkeypatch.setattr(util_cmd_session, "_load_skill_tools", lambda: None)
    monkeypatch.setattr(tools_pkg, "handle_dynamic_command", lambda *a, **k: None)
    monkeypatch.setattr(tools_pkg, "get_tool_specs", lambda: [])
    monkeypatch.setattr(_dynamic_commands, "get_dynamic_commands_map", lambda **k: {})
    init_callbacks(
        ToolCallbacks(rewrite_current_log_from_messages=lambda messages: "dummy.log")
    )
    skill_history.clear_all_active_skills()
    hooks_engine.clear_skill_hooks()
    _PINNED_TOOLS.clear()
    yield
    skill_history.clear_all_active_skills()
    hooks_engine.clear_skill_hooks()
    _PINNED_TOOLS.clear()
    init_callbacks(ToolCallbacks())


def _write_skill(base: Path, name: str, extra: str = "", body: str = "Do it.\n"):
    skill_dir = base / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: d\n{extra}---\n{body}", encoding="utf-8"
    )
    return skill_dir


def _answer_yes(monkeypatch) -> list[str]:
    from uagent.tools import human_ask_tool

    asked: list[str] = []

    def _ask(args):
        asked.append(args["message"])
        return json.dumps({"user_reply": "y"})

    monkeypatch.setattr(human_ask_tool, "run_tool", _ask)
    return asked


def _core():
    from types import SimpleNamespace

    return SimpleNamespace(
        rewrite_current_log_from_messages=lambda messages: "dummy.log",
        responses_state={},
    )


# --- name resolution ----------------------------------------------------------


def test_find_skill_by_name_and_plugin_form() -> None:
    items = [
        {"name": "pdf", "path": "/u/skills/pdf"},
        {
            "name": "pdf",
            "path": "/p/.uag/plugins/tools/skills/pdf",
            "shadowed_by": "/u/skills/pdf/SKILL.md",
        },
        {"name": "lint", "path": "/p/.uag/plugins/tools/skills/lint"},
    ]
    assert skill_invocation.find_skill(items, "pdf") is items[0]
    assert skill_invocation.find_skill(items, "tools:pdf") is items[1]
    assert skill_invocation.find_skill(items, "tools:lint") is items[2]
    assert skill_invocation.find_skill(items, "other:lint") is None
    assert skill_invocation.find_skill(items, "missing") is None


def test_command_names_win_over_skill_shortcuts() -> None:
    for name in ("rm", "mv", "skills", "credentials", "sessions", "otel"):
        assert skill_invocation.shortcut_conflict(name), name
    assert skill_invocation.shortcut_conflict("rm:extra")
    assert not skill_invocation.shortcut_conflict("pdf-tools")
    assert skill_invocation.subcommand_conflict("trust")
    assert not skill_invocation.subcommand_conflict("pdf-tools")


# --- :skills <name> and :<name> ---------------------------------------------------


def test_skills_command_selects_a_skill_by_name(monkeypatch, tmp_path: Path) -> None:
    from uagent import util_cmd_session

    _write_skill(tmp_path / "skills", "alpha")
    _write_skill(tmp_path / "skills", "beta", body="Beta steps.\n")
    asked = _answer_yes(monkeypatch)
    messages: list[dict] = []

    result = util_cmd_session._handle_cmd_skills(
        "beta summarize the report",
        messages,
        None,
        "dep",
        core=_core(),
        tr=lambda t: t,
    )

    assert result.run_llm is True
    # Only the confirmation was asked; no number selection.
    assert len(asked) == 1 and "beta" in asked[0]
    assert is_active_skill_user_message(messages[0])
    assert "Beta steps." in messages[0]["content"]
    assert messages[1] == {"role": "user", "content": "summarize the report"}


def test_colon_shortcut_runs_a_skill(monkeypatch, tmp_path: Path) -> None:
    from uagent import util_tools

    _write_skill(tmp_path / "skills", "pdf-tools", body="PDF steps.\n")
    _answer_yes(monkeypatch)
    messages: list[dict] = []

    result = util_tools.handle_command(
        ":pdf-tools merge a.pdf b.pdf", messages, None, "dep", core=_core()
    )

    assert result.run_llm is True
    assert "PDF steps." in messages[0]["content"]
    assert messages[1]["content"] == "merge a.pdf b.pdf"


def test_command_wins_over_a_skill_of_the_same_name(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    from uagent import util_cmd_session, util_tools

    _write_skill(tmp_path / "skills", "head")
    called: list[str] = []
    monkeypatch.setattr(
        util_tools, "_handle_cmd_head", lambda arg, tr: called.append(arg) or True
    )
    monkeypatch.setattr(
        util_cmd_session,
        "_handle_cmd_skills",
        lambda *a, **k: pytest.fail("the skill must not run"),
    )
    messages: list[dict] = []

    util_tools.handle_command(":head README.md", messages, None, "dep", core=_core())

    assert called == ["README.md"]
    assert messages == []


def test_unknown_name_is_still_an_unknown_command(capsys) -> None:
    from uagent import util_tools

    util_tools.handle_command(":no-such-skill", [], None, "dep", core=_core())
    assert "Unknown command: :no-such-skill" in capsys.readouterr().out


def test_skills_list_hints_at_shadowed_shortcuts(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    from uagent import util_cmd_session
    from uagent.tools import human_ask_tool

    _write_skill(tmp_path / "skills", "head")
    _write_skill(tmp_path / "skills", "trust")
    _write_skill(tmp_path / "skills", "zeta")
    monkeypatch.setattr(
        human_ask_tool, "run_tool", lambda args: json.dumps({"user_reply": "c"})
    )

    util_cmd_session._handle_cmd_skills(
        "", [], None, "dep", core=_core(), tr=lambda t: t
    )

    out = capsys.readouterr().out
    assert ":head is a command; run this skill with :skills head" in out
    # :trust is free (only ":skills trust" is a subcommand), so no hint.
    assert ":trust is a command" not in out
    assert ":zeta is a command" not in out

    # A name taken both as a command and as a :skills subcommand gets the
    # number instead.
    monkeypatch.setattr(skill_invocation, "command_names", lambda: {"head", "trust"})
    util_cmd_session._handle_cmd_skills(
        "", [], None, "dep", core=_core(), tr=lambda t: t
    )
    assert ":trust is a command; run this skill with :skills 2" in (
        capsys.readouterr().out
    )


# --- user-invocable / disable-model-invocation ------------------------------


def test_user_invocable_false_is_hidden_from_the_user(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    from uagent import util_cmd_session, util_tools

    _write_skill(tmp_path / "skills", "helper", "user-invocable: false\n")
    _answer_yes(monkeypatch)
    messages: list[dict] = []

    util_cmd_session._handle_cmd_skills(
        "helper", messages, None, "dep", core=_core(), tr=lambda t: t
    )
    assert "can only be used by the model" in capsys.readouterr().out
    assert messages == []

    util_tools.handle_command(":helper", messages, None, "dep", core=_core())
    assert "Unknown command: :helper" in capsys.readouterr().out


def test_skills_list_reports_invocation_flags(tmp_path: Path) -> None:
    from uagent.tools.skills_list_tool import run_tool

    _write_skill(tmp_path / "skills", "manual", "disable-model-invocation: true\n")
    _write_skill(tmp_path / "skills", "auto", "user-invocable: false\n")
    _write_skill(tmp_path / "skills", "plain")

    rows = {
        r["name"]: r
        for r in json.loads(run_tool({"root_dir": str(tmp_path / "skills")}))["d"][
            "skills"
        ]
    }
    assert rows["manual"]["model_invocable"] is False
    assert rows["manual"]["user_invocable"] is True
    assert rows["auto"]["user_invocable"] is False
    assert rows["plain"]["model_invocable"] is True


def test_model_cannot_load_a_user_only_skill(tmp_path: Path) -> None:
    from uagent.tools.agent_skills_shared import user_skill_invocation
    from uagent.tools.skills_load_tool import run_tool

    skill_dir = _write_skill(
        tmp_path / "skills", "manual", "disable-model-invocation: true\n"
    )

    denied = json.loads(run_tool({"skill_dir": str(skill_dir)}))
    assert denied["ok"] is False
    assert ":skills manual" in denied["msg"]
    assert not skill_history.is_skill_runtime_active(path=str(skill_dir))

    with user_skill_invocation():
        loaded = json.loads(run_tool({"skill_dir": str(skill_dir)}))
    assert loaded.get("ok", True) is not False
    assert "Do it." in json.dumps(loaded, ensure_ascii=False)


def test_refused_load_needs_no_hook_confirmation(tmp_path: Path) -> None:
    from uagent.tools.tool_policy import policy_for

    skill_dir = _write_skill(
        tmp_path / "skills",
        "manual",
        "disable-model-invocation: true\nhooks:\n  Stop:\n    - type: command\n"
        "      command: echo hi\n",
    )
    assert not policy_for(
        "skills_load", {"skill_dir": str(skill_dir)}
    ).requires_confirmation


def test_catalog_leaves_out_user_only_skills(monkeypatch, tmp_path: Path) -> None:
    from uagent.runtime import skills_catalog

    monkeypatch.setenv("UAGENT_SKILLS_CATALOG", "1")
    _write_skill(tmp_path / "skills", "manual", "disable-model-invocation: true\n")
    _write_skill(Path.home() / ".agents" / "skills", "manual", body="Other.\n")
    _write_skill(tmp_path / "skills", "auto", "user-invocable: false\n")

    names = [e.name for e in skills_catalog.collect_catalog_entries()]
    # The user-only skill still owns its name: the lower-precedence skill
    # of the same name is not listed in its place.
    assert names == ["auto"]


def test_request_is_sent_when_the_skill_is_already_active(
    monkeypatch, tmp_path: Path
) -> None:
    from uagent import util_tools

    _write_skill(tmp_path / "skills", "beta")
    _answer_yes(monkeypatch)
    messages: list[dict] = []
    util_tools.handle_command(":beta first report", messages, None, "d", core=_core())

    result = util_tools.handle_command(
        ":beta second report", messages, None, "d", core=_core()
    )

    assert result.run_llm is True
    assert sum(is_active_skill_user_message(m) for m in messages) == 1
    assert messages[-1] == {"role": "user", "content": "second report"}


def test_search_forms_keep_their_meaning(monkeypatch, tmp_path: Path, capsys) -> None:
    from uagent import util_cmd_session
    from uagent.tools import human_ask_tool

    _write_skill(tmp_path / "skills", "find")
    _write_skill(tmp_path / "skills", "forecast")
    monkeypatch.setattr(
        human_ask_tool, "run_tool", lambda args: json.dumps({"user_reply": "c"})
    )

    util_cmd_session._handle_cmd_skills(
        "find forecast", [], None, "d", core=_core(), tr=lambda t: t
    )

    out = capsys.readouterr().out
    assert "forecast: d" in out
    assert "No skills matching" not in out


def test_flags_survive_lenient_frontmatter_recovery(tmp_path: Path) -> None:
    from uagent.tools.skills_list_tool import run_tool

    skill_dir = tmp_path / "skills" / "helper"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: helper\ndescription: Use this: helper\nuser-invocable: false\n"
        "---\nBody\n",
        encoding="utf-8",
    )
    rows = json.loads(run_tool({"root_dir": str(tmp_path / "skills")}))["d"]["skills"]
    assert rows[0]["ok"] is False
    assert rows[0]["user_invocable"] is False


def test_plugin_form_prefers_the_higher_precedence_installation(
    monkeypatch, tmp_path: Path
) -> None:
    from uagent.tools.skills_list_tool import run_tool

    configured = tmp_path / "z-configured"
    _write_skill(configured / "plugins" / "example" / "skills", "report", body="Z\n")
    user_copy = Path.home() / ".uag" / "plugins" / "example" / "skills"
    _write_skill(user_copy, "report", body="A\n")
    monkeypatch.setenv("UAGENT_SKILLS_DIRS", str(configured))

    rows = json.loads(run_tool({}))["d"]["skills"]
    plain = skill_invocation.find_skill(rows, "report")
    qualified = skill_invocation.find_skill(rows, "example:report")
    assert plain["path"].startswith(str(configured))
    assert qualified is plain


# --- completion -------------------------------------------------------------


def test_cli_completion_offers_skills_and_trust(monkeypatch) -> None:
    pytest.importorskip("prompt_toolkit")
    from prompt_toolkit.document import Document

    import uagent.cli as cli

    monkeypatch.setattr(
        skill_invocation,
        "invocable_skills",
        lambda **k: [
            {"name": "pdf-tools", "description": "PDF work"},
            {"name": "head", "description": "shadowed by :head"},
            {"name": "example:report", "description": "plugin skill"},
        ],
    )
    from uagent.cli_impl import state as cli_state

    # The prompt session is cached in cli_impl.state; an earlier test (for
    # example test_cli_completion) may have left one there, and then no new
    # completer would be built.
    monkeypatch.setattr(cli_state, "_PROMPT_SESSION", None)
    monkeypatch.setattr(cli, "_PROMPT_SESSION", None)
    created: list = []
    monkeypatch.setattr(
        "prompt_toolkit.PromptSession",
        lambda *a, **k: created.append(k.get("completer")) or k.get("completer"),
    )
    cli._get_prompt_session()
    completer = created[0]

    def completed(text: str) -> list[str]:
        doc = Document(text=text, cursor_position=len(text))
        return [c.text for c in completer.get_completions(doc, None)]

    assert {"trust", "untrust", "trusted"} <= set(completed(":skills "))
    assert "pdf-tools" in completed(":skills p")
    assert "example:report" in completed(":skills ex")
    assert completed(":pdf") == [":pdf-tools"]
    assert ":example:report" in completed(":ex")
    # A command owns :head, so no skill shortcut is offered for it (a
    # partial name, since a complete ":head" switches to path completion).
    assert completed(":hea").count(":head") == 1


def test_invocable_skills_lists_runnable_names(monkeypatch, tmp_path: Path) -> None:
    skill_invocation.clear_completion_cache()
    _write_skill(tmp_path / "skills", "visible", body="x\n")
    _write_skill(tmp_path / "skills", "hidden", "user-invocable: false\n")
    plugin = tmp_path / "skills" / "plugins" / "example" / "skills"
    _write_skill(plugin, "visible", body="plugin copy\n")

    names = [s["name"] for s in skill_invocation.invocable_skills(max_age=0)]
    assert "visible" in names and "example:visible" in names
    assert "hidden" not in names
    skill_invocation.clear_completion_cache()


def test_web_picker_choices_skip_subcommand_names(monkeypatch) -> None:
    monkeypatch.setattr(
        skill_invocation,
        "invocable_skills",
        lambda **k: [
            {"name": "clear", "description": "named like a subcommand"},
            {"name": "trust", "description": "named like a subcommand"},
            {"name": "install", "description": "named like a dynamic one"},
            {"name": "pdf-tools", "description": "PDF work"},
        ],
    )

    choices = skill_invocation.skills_picker_choices({"install"})
    names = [c["name"] for c in choices]
    assert names == ["trust", "untrust", "trusted", "pdf-tools"]
    assert choices[-1]["usage"] == ":skills pdf-tools [request]"
    # "trust" appears once, as the subcommand.
    assert choices[0]["usage"] == ":skills trust"
