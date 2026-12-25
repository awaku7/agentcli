"""Deferred instruction-file selection (issue #529).

Hosts whose UI is not up when the initial messages are built (CLI
startup, GUI worker init) discover the candidates at build time and
resolve the choice later. These tests pin the stash / resolve /
insert contract and that non-interactive loads never defer.
"""

from __future__ import annotations

import sys

import pytest

from uagent.runtime import runtime_instructions as ri


class _Tty:
    def isatty(self) -> bool:
        return True


class _NoTty:
    def isatty(self) -> bool:
        return False


class _FakeCore:
    SYSTEM_PROMPT = "SYS"

    def __init__(self) -> None:
        self.logged: list = []

    def log_message(self, msg) -> None:
        self.logged.append(msg)


@pytest.fixture(autouse=True)
def _reset_state(monkeypatch, tmp_path_factory):
    # The user's own instruction files must not reach the tests, and the
    # selection needs a project that offers more than one file.
    monkeypatch.setenv("HOME", str(tmp_path_factory.mktemp("home")))
    monkeypatch.setenv("USERPROFILE", str(tmp_path_factory.mktemp("home")))
    monkeypatch.delenv("UAGENT_STATE_DIR", raising=False)
    monkeypatch.setenv("UAGENT_INSTRUCTION_FILES", "agents-md-and-claude-md")
    saved = (
        ri._pending_candidates,
        ri._pending_workdir,
        ri._pending_insert_index,
        ri._deferral_armed,
        list(ri._resolved_contents),
        set(ri._loaded_paths),
    )
    ri._pending_candidates = None
    ri._pending_workdir = ""
    ri._pending_insert_index = None
    ri._deferral_armed = False
    ri._resolved_contents = []
    ri._resolution_event.clear()
    ri._loaded_paths = set()
    for name in (
        "UAGENT_LOAD_INSTRUCTIONS",
        "UAGENT_INSTRUCTIONS_SKIP_PROMPT",
        "UAGENT_NON_INTERACTIVE",
        "UAGENT_GUI_MODE",
    ):
        monkeypatch.delenv(name, raising=False)
    # These tests are about the prompt, which is off by default.
    monkeypatch.setenv("UAGENT_INSTRUCTIONS_SKIP_PROMPT", "0")
    from uagent import core as _core

    monkeypatch.setattr(_core, "_is_web", False, raising=False)
    yield
    (
        ri._pending_candidates,
        ri._pending_workdir,
        ri._pending_insert_index,
        ri._deferral_armed,
        ri._resolved_contents,
        ri._loaded_paths,
    ) = saved
    ri._resolution_event.clear()


@pytest.fixture()
def workdir(tmp_path):
    (tmp_path / "AGENTS.md").write_text("agents body\n", encoding="utf-8")
    (tmp_path / "CLAUDE.md").write_text("claude body\n", encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize("host", ["cli", "gui", "web"])
@pytest.mark.parametrize("setting", [None, "", "1"])
def test_files_are_loaded_without_asking_by_default(
    monkeypatch, workdir, capsys, host, setting
):
    from uagent import core as _core

    if setting is None:
        monkeypatch.delenv("UAGENT_INSTRUCTIONS_SKIP_PROMPT")
    else:
        monkeypatch.setenv("UAGENT_INSTRUCTIONS_SKIP_PROMPT", setting)
    monkeypatch.setattr(sys, "stdin", _Tty())
    monkeypatch.setattr(_core, "_is_web", host == "web", raising=False)
    if host == "gui":
        monkeypatch.setenv("UAGENT_GUI_MODE", "1")

    def _fail(*_args, **_kwargs):  # pragma: no cover - must not be called
        raise AssertionError("must not ask")

    monkeypatch.setattr(ri, "_prompt_user", _fail)
    monkeypatch.setattr(ri, "_prompt_user_web", _fail)
    contents = ri.load_project_instruction_files(
        workdir=str(workdir), defer_prompt=host != "web"
    )
    assert len(contents) == 2
    assert not ri.has_pending_instructions()
    assert not ri.deferred_selection_expected()
    # The user sees which files went into the prompt.
    shown = capsys.readouterr().out
    assert "AGENTS.md" in shown and "CLAUDE.md" in shown


def test_defer_stashes_candidates_and_returns_nothing(monkeypatch, workdir):
    monkeypatch.setattr(sys, "stdin", _Tty())
    assert (
        ri.load_project_instruction_files(workdir=str(workdir), defer_prompt=True) == []
    )
    assert ri.has_pending_instructions()
    assert ri.deferred_selection_expected()
    question = ri.pending_question_text()
    assert "AGENTS.md" in question
    assert "CLAUDE.md" in question
    # The shared question must advertise the file-number selection that
    # _selection_answer_kind accepts, not only the yes/no answers.
    assert "file numbers" in question


def test_resolve_with_numbers_inserts_at_recorded_index(monkeypatch, workdir):
    monkeypatch.setattr(sys, "stdin", _Tty())
    ri.load_project_instruction_files(workdir=str(workdir), defer_prompt=True)
    ri.note_pending_insert_index(1)
    ri.resolve_pending_instructions("1")
    contents = ri.wait_for_resolved_contents()
    assert len(contents) == 1
    core = _FakeCore()
    messages = [{"role": "system", "content": "SYS"}, {"role": "user", "content": "hi"}]
    assert ri.apply_resolved_instructions(messages, core=core) == 1
    assert messages[1]["content"] == contents[0]
    assert messages[2]["content"] == "hi"
    assert core.logged == [messages[1]]


def test_resolve_all_and_skip(monkeypatch, workdir):
    monkeypatch.setattr(sys, "stdin", _Tty())
    ri.load_project_instruction_files(workdir=str(workdir), defer_prompt=True)
    ri.resolve_pending_instructions("all")
    contents = ri.wait_for_resolved_contents()
    assert len(contents) == 2
    assert any("agents body" in c for c in contents)
    assert any("claude body" in c for c in contents)


def test_free_form_reply_becomes_first_task_without_loading_files(monkeypatch, workdir):
    monkeypatch.setattr(sys, "stdin", _Tty())
    ri.load_project_instruction_files(workdir=str(workdir), defer_prompt=True)

    prompt = ri.resolve_pending_instructions("Summarize the project structure")

    assert prompt == "Summarize the project structure"
    assert ri.wait_for_resolved_contents() == []


def test_cli_queues_free_form_reply_as_first_user_turn(monkeypatch, workdir):
    import queue

    from uagent import core
    from uagent.cli_impl import stdin_loop

    monkeypatch.setattr(sys, "stdin", _Tty())
    ri.load_project_instruction_files(workdir=str(workdir), defer_prompt=True)
    events: queue.Queue = queue.Queue()
    monkeypatch.setattr(core, "event_queue", events)
    monkeypatch.setattr(stdin_loop, "_get_console_view", lambda: None)
    monkeypatch.setattr(
        "builtins.input", lambda _prompt: "Summarize the project structure"
    )

    stdin_loop._resolve_deferred_instruction_prompt()

    event = events.get_nowait()
    assert event == {
        "kind": "user",
        "text": "Summarize the project structure",
    }
    assert ri.wait_for_resolved_contents() == []


def test_cli_dispatches_command_line_instead_of_first_task(monkeypatch, workdir):
    import queue

    from uagent import core
    from uagent.cli_impl import stdin_loop

    monkeypatch.setattr(sys, "stdin", _Tty())
    ri.load_project_instruction_files(workdir=str(workdir), defer_prompt=True)
    events: queue.Queue = queue.Queue()
    monkeypatch.setattr(core, "event_queue", events)
    monkeypatch.setattr(stdin_loop, "_get_console_view", lambda: None)
    monkeypatch.setattr("builtins.input", lambda _prompt: ":help")

    stdin_loop._resolve_deferred_instruction_prompt()

    event = events.get_nowait()
    assert event == {"kind": "command", "text": ":help"}
    assert ri.wait_for_resolved_contents() == []
    assert ri.consume_pending_initial_prompt() == ""


def test_plain_language_answers_and_free_text_prompt(monkeypatch, workdir):
    monkeypatch.setattr(sys, "stdin", _Tty())
    ri.load_project_instruction_files(workdir=str(workdir), defer_prompt=True)
    ri.resolve_pending_instructions("はい、読み込んでください")
    assert len(ri.wait_for_resolved_contents()) == 2

    seen_message = ""

    def ask(message):
        nonlocal seen_message
        seen_message = message
        return '{"d":{"user_reply":"いいえ、今回は読み込まないで"}}'

    monkeypatch.setattr(ri, "_ask_user_hook", ask)
    selected = ri._prompt_user_web(
        ri._find_instruction_files(str(workdir)), workdir=str(workdir)
    )
    assert selected == []
    assert "enter your first task" in seen_message
    assert ri.consume_pending_initial_prompt() == ""


def test_resolve_without_answer_loads_nothing(monkeypatch, workdir):
    monkeypatch.setattr(sys, "stdin", _Tty())
    ri.load_project_instruction_files(workdir=str(workdir), defer_prompt=True)
    ri.resolve_pending_instructions(None)
    assert ri.wait_for_resolved_contents() == []
    assert not ri.has_pending_instructions()


def test_non_interactive_load_never_defers(monkeypatch, workdir):
    monkeypatch.setattr(sys, "stdin", _NoTty())
    contents = ri.load_project_instruction_files(
        workdir=str(workdir), defer_prompt=True
    )
    assert len(contents) == 2
    assert not ri.has_pending_instructions()
    assert not ri.deferred_selection_expected()


def test_gui_defers_and_resolves_via_prompt(monkeypatch, workdir):
    monkeypatch.setenv("UAGENT_GUI_MODE", "1")
    assert (
        ri.load_project_instruction_files(workdir=str(workdir), defer_prompt=True) == []
    )
    assert ri.has_pending_instructions()
    ri.note_pending_insert_index(0)
    monkeypatch.setattr(
        ri,
        "_prompt_user_web",
        lambda candidates, workdir: [candidates[0]],
    )
    core = _FakeCore()
    messages = [{"role": "system", "content": "SYS"}]
    assert ri.resolve_pending_instructions_via_prompt(messages, core=core) == 1
    assert len(messages) == 2
    assert messages[0]["role"] == "system"
    assert "body" in messages[0]["content"]


def test_second_build_does_not_reuse_first_answer(monkeypatch, workdir):
    monkeypatch.setattr(sys, "stdin", _Tty())
    ri.load_project_instruction_files(workdir=str(workdir), defer_prompt=True)
    ri.resolve_pending_instructions("all")
    assert len(ri.wait_for_resolved_contents()) == 2
    # A second build in the same process stashes a fresh selection;
    # the resolved contents must reset instead of replaying.
    ri.load_project_instruction_files(workdir=str(workdir), defer_prompt=True)
    assert ri.has_pending_instructions()
    ri.resolve_pending_instructions("n")
    assert ri.wait_for_resolved_contents() == []


def test_build_initial_messages_defers_and_keeps_position(monkeypatch, workdir):
    from uagent.util_message import build_initial_messages

    monkeypatch.setattr(sys, "stdin", _Tty())
    monkeypatch.chdir(workdir)
    core = _FakeCore()
    messages = build_initial_messages(core=core, defer_instruction_prompt=True)
    assert ri.has_pending_instructions()
    # Nothing loaded yet: only the base system prompt (+ cwd note).
    assert all("agents body" not in str(m.get("content")) for m in messages)
    ri.resolve_pending_instructions("all")
    inserted = ri.apply_resolved_instructions(messages, core=core)
    assert inserted == 2
    contents = [str(m.get("content")) for m in messages]
    agents_at = next(i for i, c in enumerate(contents) if "agents body" in c)
    # The instructions sit right after the base system prompt,
    # before anything appended later (cwd note, memory, ...).
    assert contents[0] == "SYS"
    assert agents_at in (1, 2)


def test_skip_prompt_loads_all_without_asking_on_tty(monkeypatch, workdir):
    # A host with no local user to ask (the A2A server) passes
    # skip_prompt: even with a terminal attached, the console prompt
    # must never run and every candidate is loaded.
    monkeypatch.setattr(sys, "stdin", _Tty())

    def _fail_prompt(candidates):  # pragma: no cover - must not be called
        raise AssertionError("console prompt must not run when skip_prompt")

    monkeypatch.setattr(ri, "_prompt_user", _fail_prompt)
    contents = ri.load_project_instruction_files(workdir=str(workdir), skip_prompt=True)
    assert len(contents) == 2
    assert any("agents body" in c for c in contents)
    assert any("claude body" in c for c in contents)
    assert not ri.has_pending_instructions()
    assert not ri.deferred_selection_expected()


def test_build_initial_messages_skip_prompt_loads_instructions(monkeypatch, workdir):
    from uagent.util_message import build_initial_messages

    monkeypatch.setattr(sys, "stdin", _Tty())
    monkeypatch.chdir(workdir)

    def _fail_prompt(candidates):  # pragma: no cover - must not be called
        raise AssertionError("console prompt must not run when skip_prompt")

    monkeypatch.setattr(ri, "_prompt_user", _fail_prompt)
    core = _FakeCore()
    messages = build_initial_messages(core=core, skip_instruction_prompt=True)
    contents = [str(m.get("content")) for m in messages]
    assert any("agents body" in c for c in contents)
    assert any("claude body" in c for c in contents)
    assert not ri.has_pending_instructions()


def test_ctrl_c_at_instruction_prompt_resolves_and_queues_exit(monkeypatch, workdir):
    import queue

    from uagent import core as _core
    from uagent.cli_impl import stdin_loop
    from uagent.runtime import display_channel

    monkeypatch.setattr(sys, "stdin", _Tty())
    ri.load_project_instruction_files(workdir=str(workdir), defer_prompt=True)
    assert ri.has_pending_instructions()

    monkeypatch.setattr(stdin_loop, "_console_view", object())
    monkeypatch.setattr(_core, "status_busy", False, raising=False)
    monkeypatch.setattr(_core, "human_ask_active", False, raising=False)
    events: queue.Queue = queue.Queue()
    monkeypatch.setattr(_core, "event_queue", events)
    monkeypatch.setattr(display_channel, "post_segment", lambda *a, **k: None)

    stdin_loop._console_view_ctrl_c()

    assert not ri.has_pending_instructions()
    assert ri.wait_for_resolved_contents() == []
    assert events.get_nowait() == {"kind": "command", "text": ":exit"}


def test_the_user_is_told_what_was_left_out(monkeypatch, workdir, capsys):
    monkeypatch.delenv("UAGENT_INSTRUCTIONS_SKIP_PROMPT")
    monkeypatch.setattr(sys, "stdin", _Tty())
    outside = workdir.parent / f"{workdir.name}-outside.md"
    outside.write_text("OUTSIDE", encoding="utf-8")
    (workdir / "AGENTS.md").write_text(f"@{outside}", encoding="utf-8")
    contents = ri.load_project_instruction_files(workdir=str(workdir))
    assert "OUTSIDE" not in str(contents)
    shown = capsys.readouterr().out
    assert str(outside) in shown and ":skills trust" in shown


def test_a_file_on_another_drive_is_loaded(monkeypatch, workdir):
    def fail(*_args):
        raise ValueError("path is on mount 'C:', start on mount 'D:'")

    monkeypatch.delenv("UAGENT_INSTRUCTIONS_SKIP_PROMPT")
    monkeypatch.setattr(sys, "stdin", _Tty())
    monkeypatch.setattr(ri.os.path, "relpath", fail)
    contents = ri.load_project_instruction_files(workdir=str(workdir))
    assert str(workdir / "AGENTS.md") in "\n".join(contents)


def test_the_model_is_told_which_files_it_has_and_whose_they_are(workdir):
    import os

    own = os.path.join(os.path.expanduser("~"), ".uag", "AGENTS.md")
    os.makedirs(os.path.dirname(own))
    with open(own, "w", encoding="utf-8") as stream:
        stream.write("own body")
    (workdir / "AGENTS.local.md").write_text("local body", encoding="utf-8")
    contents = ri.load_project_instruction_files(workdir=str(workdir), skip_prompt=True)
    # Said once, before the first file.
    assert contents[0].startswith("# Instruction files\n")
    assert "were loaded for this session" in contents[0]
    assert "# Instruction files" not in "".join(contents[1:])
    assert f"Contents of {own} (the user's own instructions" in contents[0]
    assert contents[-1] == (
        f"Contents of {workdir / 'AGENTS.local.md'} "
        "(the user's private instructions for this project):\n\nlocal body\n"
    )
    assert f"Contents of {workdir / 'AGENTS.md'} (project" in "".join(contents)


@pytest.mark.parametrize("lang", ["en", "ja", "de"])
def test_notices_follow_the_ui_language(monkeypatch, workdir, lang):
    from uagent.i18n import _, set_thread_lang

    outside = workdir.parent / f"{workdir.name}-outside.md"
    outside.write_text("OUTSIDE", encoding="utf-8")
    (workdir / "AGENTS.md").write_text(f"@{outside}" + "x" * 40_001, "utf-8")
    (workdir / "CLAUDE.md").write_text(f"@{outside}\n" + "x" * 40_001, "utf-8")
    try:
        set_thread_lang("en")
        contents = ri.load_project_instruction_files(
            workdir=str(workdir), skip_prompt=True
        )
        english = ri.last_blocked_notice()
        set_thread_lang(lang)
        notice = ri.last_blocked_notice()
        lines = "\n".join(
            ri._format_candidate_lines(ri._last_load.candidates, workdir=str(workdir))
        )
        size = _(" (large file: %(n)s characters)")
    finally:
        set_thread_lang(None)
    assert str(outside) in notice and ":skills trust" in notice
    assert (notice == english) == (lang == "en")
    assert notice in lines and size.split("%")[0] in lines
    # What the model reads does not depend on the language.
    assert "Contents of" in contents[0]

    (workdir / "CLAUDE.md").write_text("fine", encoding="utf-8")
    ri.load_project_instruction_files(workdir=str(workdir), skip_prompt=True)
    assert ri.last_blocked_notice() == ""
