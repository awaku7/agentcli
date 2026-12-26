"""``:instructions``: which instruction files the model has, and why not others."""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

from uagent.i18n import set_thread_lang
from uagent.runtime import nested_instructions as nested
from uagent.runtime import runtime_instructions as ri
from uagent.runtime.instruction_report import given_files
from uagent.util_cmd_session import bind_session_selection_context
from uagent.util_message import _format_cwd_system_content
from uagent.util_tools import handle_command


@pytest.fixture(autouse=True)
def repo(tmp_path, monkeypatch):
    set_thread_lang("en")
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path / "home"))
    for name in (
        "UAGENT_STATE_DIR",
        "UAGENT_EMBEDDED",
        "UAGENT_LOAD_INSTRUCTIONS",
        "UAGENT_INSTRUCTION_FILES",
        "UAGENT_INSTRUCTION_EXCLUDES",
        "UAGENT_INSTRUCTIONS_SKIP_PROMPT",
        "UAGENT_NON_INTERACTIVE",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(ri, "_loaded_paths", set())
    path = tmp_path / "repo"
    write(path / "AGENTS.md", "ROOT\n@notes.md")
    write(path / "notes.md", "NOTES")
    write(path / "CLAUDE.md", "OLD")
    write(path / "api" / "AGENTS.md", "API")
    write(path / "api" / "a.py", "code")
    monkeypatch.chdir(path)
    yield path
    set_thread_lang(None)


def write(path, text) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, "utf-8")


def start(path) -> list[dict]:
    """A conversation as a host starts it."""
    contents = ri._build_contents(ri._find_instruction_files(str(path)), str(path))
    cwd = _format_cwd_system_content(event="startup", path=str(path))
    return [
        {"role": "system", "content": "You are uag."},
        {"role": "system", "content": cwd},
        *({"role": "system", "content": text} for text in contents),
        {"role": "user", "content": "hi"},
    ]


def use(messages, name) -> None:
    added = nested.instructions_for_call("read_file", {"filename": name}, messages)
    messages.append({"role": "tool", "content": "x", nested.INSTRUCTIONS_KEY: added})


def run(messages, capsys, arg="") -> str:
    core = SimpleNamespace(tr=lambda text: text)
    handle_command(f":instructions {arg}", messages, None, "", core=core)
    return capsys.readouterr().out


def test_loaded_files_with_where_they_came_from(repo, capsys) -> None:
    write(repo / "AGENTS.local.md", "MINE")
    write(repo.parent / "home" / ".uag" / "rules" / "own.md", "OWN")
    messages = start(repo)
    use(messages, "api/a.py")
    out = run(messages, capsys)
    lines = [line.strip() for line in out.splitlines()]

    def about(path) -> str:
        at = next(i for i, x in enumerate(lines) if x.split(" ")[1:2] == [path])
        return lines[at + 1]

    assert f"[2] {repo / 'AGENTS.md'} (includes: {repo / 'notes.md'})" in lines
    assert about(str(repo / "AGENTS.md")).startswith("project, ")
    assert "loaded at the start" in about(str(repo / "AGENTS.md"))
    assert about(str(repo / "AGENTS.local.md")).startswith("local, ")
    own = repo.parent / "home" / ".uag" / "rules" / "own.md"
    assert about(str(own)).startswith("personal, rule, ")
    assert about(str(repo / "api" / "AGENTS.md")).endswith(
        f"loaded on using {repo / 'api' / 'a.py'}"
    )
    assert about(str(repo / "CLAUDE.md")) == f"{repo / 'AGENTS.md'} is used instead"


def test_show_gives_the_text_the_model_has(repo, capsys) -> None:
    messages = start(repo)
    use(messages, "api/a.py")
    write(repo / "AGENTS.md", "EDITED LATER")
    out = run(messages, capsys, "show 1")
    assert out.startswith(f"Contents of {repo / 'AGENTS.md'} (project instructions")
    assert "ROOT" in out and "NOTES" in out and "EDITED" not in out
    assert "# Instruction files" not in out
    out = run(messages, capsys, "show 2")
    assert "API" in out and "ROOT" not in out
    for wrong in ("show 9", "show 0", "show", "other"):
        assert ":instructions [show <n>]" in run(messages, capsys, wrong)


def test_several_files_of_one_note_are_kept_apart(repo) -> None:
    write(repo / "api" / "v1" / "AGENTS.md", "V1")
    write(repo / "api" / "v1" / "b.py", "code")
    messages = start(repo)
    use(messages, "api/v1/b.py")
    texts = [item.text for item in given_files(messages)][1:]
    assert [text.split("\n\n")[1] for text in texts] == ["API", "V1"]


def test_parentheses_in_a_path(tmp_path) -> None:
    folder = tmp_path / "work (copy)"
    write(folder / "AGENTS.local.md", "MINE\n@more (1).md\n@more\\ (1).md")
    write(folder / "more (1).md", "MORE")
    write(folder / ".uag" / "rules" / "ts.md", '---\npaths: "*.ts"\n---\nTS')
    write(folder / "a.ts", "code")
    found = ri._find_instruction_files(str(folder))
    messages = [{"role": "system", "content": t} for t in ri._format_contents(found)]
    added = nested._added("", *_one_part(folder))
    messages.append({"role": "tool", "content": "x", nested.INSTRUCTIONS_KEY: added})
    local, rule = given_files(messages)
    assert (local.path, local.scope) == (str(folder / "AGENTS.local.md"), "local")
    assert local.includes == [str(folder / "more (1).md")]
    assert rule.path == str(folder / ".uag" / "rules" / "ts.md")
    assert rule.used == str(folder / "a.ts")


def _one_part(folder):
    target = str(folder / "a.ts")
    files = nested.find_instructions_for_file(target, str(folder))
    return [nested._part(target, files)], [nested._section(target, files)]


def test_reasons_for_files_left_out(repo, capsys, monkeypatch) -> None:
    write(repo.parent / "outside.md", "OUT")
    write(repo / "AGENTS.md", "ROOT\n@../outside.md")
    rules = repo / ".uag" / "rules"
    write(rules / "ts.md", '---\npaths: "*.ts"\n---\nTS')
    write(rules / "empty.md", "")
    write(rules / "off.md", "OFF")
    write(rules / "one.md", "SAME")
    write(rules / "two.md", "SAME")
    monkeypatch.setenv("UAGENT_INSTRUCTION_EXCLUDES", "*/off.md")
    messages = start(repo)
    write(rules / "new.md", "NEW")
    out = run(messages, capsys).split("Not loaded:")[1]
    lines = [line.strip() for line in out.splitlines()]
    for path, reason in {
        repo.parent / "outside.md": "outside this project; run :skills trust",
        rules / "ts.md": "waits until a matching file is used: *.ts",
        rules / "empty.md": "empty, unreadable",
        rules / "off.md": "left out by UAGENT_INSTRUCTION_EXCLUDES",
        rules / "two.md": "same text as a file beside it",
        rules / "new.md": "not loaded yet; run :reload",
    }.items():
        assert lines[lines.index(f"- {path}") + 1].startswith(reason)
    monkeypatch.setenv("UAGENT_INSTRUCTION_FILES", "claude-md")
    out = run([], capsys)
    agents = f"- {repo / 'AGENTS.md'}\n      left out by UAGENT_INSTRUCTION_FILES"
    assert agents in out
    assert "(none)" in out


def test_a_move_and_a_compaction(repo, capsys, monkeypatch) -> None:
    messages = start(repo)
    use(messages, "api/a.py")
    # What a compaction dropped is not shown as loaded.
    del messages[-1]
    monkeypatch.chdir(repo / "api")
    path = str(repo / "api" / "AGENTS.md")
    assert f"- {path}\n      comes with your next message" in run(messages, capsys)
    messages.append({"role": "user", "content": "next"})
    nested.note_workdir_change(messages)
    out = run(messages, capsys)
    assert f"[2] {path}\n" in out
    assert f"loaded on moving to {repo / 'api'}" in out
    assert "comes with" not in out


def test_turned_off(repo, capsys, monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_LOAD_INSTRUCTIONS", "0")
    assert "turned off by UAGENT_LOAD_INSTRUCTIONS" in run([], capsys)


def test_a_web_room_uses_its_own_directory(repo, tmp_path, capsys) -> None:
    room_dir = tmp_path / "room"
    write(room_dir / "AGENTS.md", "ROOM")
    room = SimpleNamespace(base_dir=str(room_dir))
    core = SimpleNamespace(tr=lambda text: text, log_message=lambda message: None)
    messages: list[dict] = []
    with bind_session_selection_context(room):
        handle_command(":instructions", messages, None, "", core=core)
        assert str(room_dir / "AGENTS.md") in capsys.readouterr().out
        handle_command(":reload", messages, None, "", core=core)
    assert [os.path.dirname(item.path) for item in given_files(messages)] == [
        str(room_dir)
    ]
