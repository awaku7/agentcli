from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest


@pytest.fixture
def project(tmp_path: Path, monkeypatch) -> Path:
    for name in list(os.environ):
        if name.startswith("UAGENT_") and "INSTRUCTION" in name:
            monkeypatch.delenv(name)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.delenv("UAGENT_EMBEDDED", raising=False)
    monkeypatch.setenv("UAGENT_NON_INTERACTIVE", "1")
    folder = tmp_path / "project"
    (folder / "web").mkdir(parents=True)
    (folder / "AGENTS.md").write_text("ROOT RULE", encoding="utf-8")
    (folder / "web" / "AGENTS.md").write_text("WEB RULE", encoding="utf-8")
    (folder / "web" / "a.ts").write_text("", encoding="utf-8")
    monkeypatch.chdir(folder)
    return folder


@pytest.mark.parametrize("skip_prompt", [None, "0"])
@pytest.mark.parametrize("terminal", [False, True])
def test_instructions_are_loaded_without_asking(
    project: Path, monkeypatch, capsys, skip_prompt, terminal
) -> None:
    from uagent.runtime import runtime_instructions as ri

    def ask(*_args, **_kwargs):
        raise AssertionError("asked in a non-interactive run")

    monkeypatch.setattr(ri, "_prompt_user", ask)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: terminal, raising=False)
    if skip_prompt is not None:
        monkeypatch.setenv("UAGENT_INSTRUCTIONS_SKIP_PROMPT", skip_prompt)

    contents = ri.load_project_instruction_files(
        workdir=str(project), defer_prompt=True
    )

    assert "ROOT RULE" in "".join(contents)
    assert not ri.has_pending_instructions()
    shown = capsys.readouterr()
    # A script reads stdout, so the list goes to stderr.
    assert shown.out == ""
    assert "AGENTS.md" in shown.err


def test_files_of_subfolders_are_loaded(project: Path) -> None:
    from uagent.runtime.nested_instructions import instructions_for_call

    added = instructions_for_call("read_file", {"filename": "web/a.ts"}, [])
    assert added is not None and "WEB RULE" in added["text"]


def test_instructions_can_be_turned_off(project: Path, monkeypatch, capsys) -> None:
    from uagent.runtime import runtime_instructions as ri
    from uagent.runtime.nested_instructions import instructions_for_call

    monkeypatch.setenv("UAGENT_LOAD_INSTRUCTIONS", "0")
    messages = [{"role": "system", "content": "base"}]

    assert ri.load_project_instruction_files(workdir=str(project)) == []
    assert instructions_for_call("read_file", {"filename": "web/a.ts"}, []) is None
    assert ri.reload_instruction_files(messages, workdir=str(project)) is None
    assert messages == [{"role": "system", "content": "base"}]
    assert "AGENTS.md" not in capsys.readouterr().err


def test_non_interactive_mode_human_ask_does_not_wait(monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_NON_INTERACTIVE", "1")

    from uagent.tools.human_ask_tool import run_tool

    result = json.loads(run_tool({"message": "continue?"}))
    # Standard envelope: the original payload lives under d.
    assert result["ok"] is False
    assert result["st"] == "pol"
    payload = result["d"]
    assert payload["non_interactive_skipped"] is True
    assert payload["cancelled"] is False
    assert payload["user_reply"] == ""


@pytest.mark.parametrize("non_interactive", ["0", "1"])
@pytest.mark.parametrize(
    ("setting", "loaded"),
    [(None, False), ("", False), ("0", False), ("1", True)],
)
def test_embedded_mode_loads_instructions_only_on_request(
    project: Path, monkeypatch, non_interactive, setting, loaded
) -> None:
    from uagent.runtime import runtime_instructions as ri
    from uagent.runtime.instruction_report import format_report
    from uagent.runtime.nested_instructions import instructions_for_call

    monkeypatch.setenv("UAGENT_EMBEDDED", "1")
    monkeypatch.setenv("UAGENT_NON_INTERACTIVE", non_interactive)
    if setting is not None:
        monkeypatch.setenv("UAGENT_LOAD_INSTRUCTIONS", setting)

    contents = ri.load_project_instruction_files(workdir=str(project), skip_prompt=True)
    added = instructions_for_call("read_file", {"filename": "web/a.ts"}, [])

    assert ("ROOT RULE" in "".join(contents)) is loaded
    assert (added is not None) is loaded
    # ``:reload`` does not get around it.
    messages = [{"role": "system", "content": "base"}]
    assert (ri.reload_instruction_files(messages) is not None) is loaded
    assert ("ROOT RULE" in str(messages)) is loaded
    reason = "UAGENT_LOAD_INSTRUCTIONS" if setting == "0" else "UAGENT_EMBEDDED"
    assert (reason in format_report([], str(project))) is not loaded
