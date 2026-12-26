"""What the model is told when the working directory changes."""

from __future__ import annotations

import copy
import os
from types import SimpleNamespace

import pytest

from uagent.runtime import nested_instructions as nested
from uagent.runtime import runtime_instructions as ri
from uagent.runtime.provider_context import project_messages_for_provider
from uagent.util_cmd_files import _handle_cmd_cd
from uagent.util_message import _format_cwd_system_content

NOTE = nested.WORKDIR_KEY


def write(path, text) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, "utf-8")


@pytest.fixture(autouse=True)
def places(tmp_path, monkeypatch):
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
    write(tmp_path / "home" / ".uag" / "AGENTS.md", "MINE")
    write(tmp_path / "one" / "AGENTS.md", "FIRST")
    write(tmp_path / "two" / "AGENTS.md", "SECOND")
    write(tmp_path / "two" / "api" / "AGENTS.md", "API")
    write(tmp_path / "two" / "api" / "a.py", "code")
    monkeypatch.chdir(tmp_path / "one")
    return tmp_path


def start() -> list[dict]:
    return [
        {"role": "system", "content": "BASE"},
        *(
            {"role": "system", "content": text}
            for text in ri.load_project_instruction_files(skip_prompt=True)
        ),
        {
            "role": "system",
            "content": _format_cwd_system_content(event="startup", path=os.getcwd()),
        },
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "hi"},
    ]


def sent(messages) -> list[dict]:
    return project_messages_for_provider(messages, provider="openai")


def test_the_next_message_brings_the_new_directory_and_its_files(places) -> None:
    messages = start()
    before = sent(messages)
    logged: list[dict] = []
    core = SimpleNamespace(log_message=logged.append)
    _handle_cmd_cd(str(places / "two"), messages, core=core, tr=str)
    # The move is still recorded for a later resume of the session.
    assert logged[0]["content"].startswith("[CWD] ")
    messages.append({"role": "user", "content": "go on"})

    files, notice = nested.note_workdir_change(messages)
    assert files == [str(places / "two" / "AGENTS.md")] and notice == ""
    assert messages[-1]["content"] == "go on"

    request = sent(messages)
    # What was sent before is unchanged, so the prompt cache still holds.
    assert request[: len(before)] == before
    text = request[-1]["content"]
    assert f"The working directory is now {places / 'two'}" in text
    assert "SECOND" in text and text.endswith("go on")
    # The user's own file was given at startup, and still applies.
    assert "MINE" not in text
    assert f"- {places / 'home' / '.uag' / 'AGENTS.md'}" in text
    assert str(places / "one" / "AGENTS.md") not in text

    # Told once.
    messages.append({"role": "assistant", "content": "ok"})
    messages.append({"role": "user", "content": "next"})
    assert nested.note_workdir_change(messages) is None


def test_going_back_does_not_repeat_the_files(places, monkeypatch) -> None:
    messages = start()
    monkeypatch.chdir(places / "two")
    messages.append({"role": "user", "content": "a"})
    nested.note_workdir_change(messages)
    messages.append({"role": "assistant", "content": "b"})
    messages.append({"role": "user", "content": "c"})
    monkeypatch.chdir(places / "one")
    assert nested.note_workdir_change(messages) == ([], "")
    text = messages[-1][NOTE]["text"]
    assert "FIRST" not in text
    assert f"- {places / 'one' / 'AGENTS.md'}" in text


def test_a_move_by_a_tool_goes_on_its_result(places, monkeypatch) -> None:
    messages = start()
    messages.append({"role": "tool", "tool_call_id": "c", "content": '{"ok": true}'})
    monkeypatch.chdir(places / "two")
    nested.note_workdir_change(messages)
    assert messages[-1]["content"] == '{"ok": true}'
    assert sent(messages)[-1]["content"].startswith('{"ok": true}\n\n# Working dir')
    # Subfolder files are found from the new directory, without repeats.
    added = nested.instructions_for_call(
        "read_file", {"filename": "api/a.py"}, messages
    )
    assert added is not None
    assert added["files"] == [str(places / "two" / "api" / "AGENTS.md")]


def test_a_message_with_parts(places, monkeypatch) -> None:
    messages = start()
    image = {"type": "image_url", "image_url": {"url": "data:,"}}
    messages.append({"role": "user", "content": [image]})
    monkeypatch.chdir(places / "two")
    nested.note_workdir_change(messages)
    note, last = sent(messages)[-1]["content"]
    assert "SECOND" in note["text"] and last == image


def test_nothing_to_tell(places, monkeypatch) -> None:
    messages = [*start(), {"role": "user", "content": "x"}]
    assert nested.note_workdir_change(messages) is None
    monkeypatch.chdir(places / "two")
    # The model has not been told a directory at all (no startup record).
    assert nested.note_workdir_change([{"role": "user", "content": "x"}]) is None
    # Nothing unsent to put it on.
    assert nested.note_workdir_change(messages[:-1]) is None


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("UAGENT_LOAD_INSTRUCTIONS", "0"),
        ("UAGENT_NON_INTERACTIVE", "1"),
        ("UAGENT_INSTRUCTIONS_SKIP_PROMPT", "0"),
    ],
)
def test_only_the_directory_where_files_are_off(
    places, monkeypatch, name, value
) -> None:
    messages = [*start(), {"role": "user", "content": "x"}]
    monkeypatch.setenv(name, value)
    monkeypatch.chdir(places / "two")
    assert nested.note_workdir_change(messages) == ([], "")
    text = messages[-1][NOTE]["text"]
    assert str(places / "two") in text and "SECOND" not in text


def test_the_user_hears_about_files_left_out(places, monkeypatch) -> None:
    write(places / "secret.md", "SECRET")
    write(places / "two" / "AGENTS.md", "SECOND @../secret.md")
    messages = [*start(), {"role": "user", "content": "x"}]
    monkeypatch.chdir(places / "two")
    noted = nested.note_workdir_change(messages)
    assert noted is not None and str(places / "secret.md") in noted[1]
    assert "SECRET" not in messages[-1][NOTE]["text"]


def test_reload_moves_the_files_to_the_top(places, monkeypatch) -> None:
    messages = [*start(), {"role": "user", "content": "x"}]
    monkeypatch.chdir(places / "two")
    nested.note_workdir_change(messages)
    ri.reload_instruction_files(messages)
    nested.refresh_added_instructions(messages)
    assert str(sent(messages)).count("SECOND") == 1
    assert str(places / "two") in messages[-1][NOTE]["text"]


def test_reload_takes_out_a_rule_deleted_at_the_end(places, monkeypatch) -> None:
    write(places / "two" / "AGENTS.md", "SECOND\nOBSOLETE\n")
    messages = [*start(), {"role": "user", "content": "x"}]
    monkeypatch.chdir(places / "two")
    nested.note_workdir_change(messages)
    messages.append({"role": "tool", "tool_call_id": "c", "content": "code"})
    write(places / "two" / "api" / "AGENTS.md", "API\nOBSOLETE\n")
    messages[-1][nested.INSTRUCTIONS_KEY] = nested.instructions_for_call(
        "read_file", {"filename": "api/a.py"}, messages
    )
    assert nested.refresh_added_instructions(messages) is None
    # Reloaded from elsewhere, so the files stay where they were given.
    monkeypatch.chdir(places / "one")
    write(places / "two" / "AGENTS.md", "SECOND\n")
    write(places / "two" / "api" / "AGENTS.md", "API\n")
    assert nested.refresh_added_instructions(messages) == 2
    text = str(sent(messages))
    assert "OBSOLETE" not in text and "SECOND" in text and "API" in text
    # What was in force there without being repeated is still named.
    assert str(places / "home" / ".uag" / "AGENTS.md") in messages[-2][NOTE]["text"]


def test_what_a_compaction_dropped_is_given_again(places, monkeypatch) -> None:
    messages = start()
    monkeypatch.chdir(places / "two")
    messages.append({"role": "user", "content": "a"})
    nested.note_workdir_change(messages)
    tool = {"role": "tool", "tool_call_id": "c", "content": "code"}
    tool[nested.INSTRUCTIONS_KEY] = nested.instructions_for_call(
        "read_file", {"filename": "api/a.py"}, messages
    )
    messages += [tool, {"role": "assistant", "content": "b"}]
    messages.append({"role": "user", "content": "c"})

    # The compacted request keeps the last message only; the conversation
    # itself stays as it is.
    projected = copy.deepcopy([*messages[:4], messages[-1]])
    noted = nested.follow_projection(messages, projected)
    assert noted == ([str(places / "two" / "AGENTS.md")], "")
    assert "SECOND" in sent(projected)[-1]["content"]
    assert nested.INSTRUCTIONS_KEY not in tool
    assert nested.instructions_for_call("read_file", {"filename": "api/a.py"}, messages)

    # The next request starts from the same summary: nothing changes.
    again = copy.deepcopy(projected)
    assert nested.follow_projection(messages, again) is None
    assert again == projected


def test_a_note_that_counts_on_dropped_files_is_renewed(places, monkeypatch) -> None:
    messages = start()
    for place in ("two", "one", "two"):
        monkeypatch.chdir(places / place)
        messages.append({"role": "user", "content": f"to {place}"})
        nested.note_workdir_change(messages)
        messages.append({"role": "assistant", "content": "ok"})
    messages.append({"role": "user", "content": "now"})
    assert nested.note_workdir_change(messages) is None

    # Only the last of the three notes is left; it names the file without
    # its text.
    projected = copy.deepcopy([*messages[:4], *messages[-3:]])
    assert "SECOND" not in str(projected)
    noted = nested.follow_projection(messages, projected)
    assert noted == ([str(places / "two" / "AGENTS.md")], "")
    assert "SECOND" in sent(projected)[-1]["content"]
    assert nested.follow_projection(messages, copy.deepcopy(projected)) is None

    # A file that is gone is not looked for again and again.
    (places / "two" / "AGENTS.md").unlink()
    projected = copy.deepcopy([*messages[:4], messages[-3], {**messages[-1]}])
    del projected[-1][NOTE]
    del messages[-1][NOTE]
    nested.follow_projection(messages, projected)
    assert nested.note_workdir_change(messages) is None


def test_notes_are_put_back_on_messages_read_from_the_store(
    places, monkeypatch
) -> None:
    messages = start()
    monkeypatch.chdir(places / "two")
    messages.append({"role": "user", "content": "same"})
    saved = copy.deepcopy(messages)
    nested.note_workdir_change(messages)
    for text in ("ok", "same"):
        role = "assistant" if text == "ok" else "user"
        messages.append({"role": role, "content": text})
        saved.append({"role": role, "content": text})
    assert nested.follow_projection(messages, saved) is None
    # On the message it was on, not on the later one with the same text.
    assert NOTE not in saved[-1]
    assert "SECOND" in saved[-3][NOTE]["text"]


def test_gemini_keeps_its_cached_system_prompt(places) -> None:
    messages = start()
    moved = {
        "role": "system",
        "content": _format_cwd_system_content(event="cd", path=str(places / "two")),
    }
    assert nested.without_later_workdir_records([*messages, moved]) == messages


def test_a_real_round_sends_the_note(places, monkeypatch) -> None:
    import uagent.core as core_mod
    from tests.test_registry_chat_parity import _Core
    from tests.test_round_integration_regressions import (
        DeterministicTestWorkspaceKeyProvider,
    )
    from uagent import tools, uagent_llm

    monkeypatch.setenv("UAGENT_PROVIDER", "deepseek")
    monkeypatch.setenv("UAGENT_RESPONSES", "0")
    monkeypatch.setenv("UAGENT_STREAMING", "0")
    monkeypatch.setattr(core_mod, "tools_enabled", False)
    monkeypatch.setattr(tools, "get_tool_specs", lambda: [])
    monkeypatch.setattr(
        "uagent.runtime.round_identity.CredentialStoreWorkspaceKeyProvider",
        lambda: DeterministicTestWorkspaceKeyProvider(),
    )
    calls: list[dict] = []

    def create(**kwargs):
        calls.append(copy.deepcopy(kwargs))
        message = SimpleNamespace(role="assistant", content="ok", tool_calls=None)
        return SimpleNamespace(
            id="r",
            choices=[SimpleNamespace(message=message, finish_reason="stop")],
            usage=None,
        )

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
    )
    messages = [*start(), {"role": "user", "content": "go on"}]
    monkeypatch.chdir(places / "two")
    core = _Core()
    monkeypatch.setattr(core_mod, "responses_state", core.responses_state)
    uagent_llm.run_llm_rounds(
        "deepseek",
        client,
        "deepseek-chat",
        messages,
        core=core,
        make_client_fn=lambda _core: ("deepseek", client, "deepseek-chat"),
        append_result_to_outfile_fn=lambda _text: None,
        try_open_images_from_text_fn=lambda _text: None,
    )
    last = [m for m in calls[0]["messages"] if m["role"] == "user"][-1]
    assert "SECOND" in str(last["content"]) and "go on" in str(last["content"])


def test_a_saved_checkpoint_does_not_lose_the_directory(
    places, monkeypatch, tmp_path
) -> None:
    from tests.test_structured_compaction_cli_path import (
        _options,
        _seed_one_checkpoint,
    )
    from uagent.runtime.session_store import SessionStore

    monkeypatch.setenv("UAGENT_STRUCTURED_COMPACTION", "1")
    with SessionStore(tmp_path / "session.sqlite3") as store:
        session_id = store.create_session(project="demo", entry_point="cli").session_id
        _seed_one_checkpoint(store, session_id)
        messages = start()
        messages[-2]["content"] = "Task A uses Python 3.14"
        # The move was told on the message the checkpoint has summarized.
        monkeypatch.chdir(places / "two")
        del messages[-1]
        nested.note_workdir_change(messages)
        for message in (
            {"role": "assistant", "content": "done"},
            {"role": "user", "content": "newer"},
        ):
            messages.append(message)
            store.append_message(
                session_id, message["role"], message["content"], payload=message
            )
        assert nested.note_workdir_change(messages) is None

        result = _options(store, session_id, messages, SimpleNamespace())
        assert result is not None
        shortened = list(result.messages)
        assert "SECOND" not in str(shortened)
        nested.follow_projection(messages, shortened)
        assert "SECOND" in sent(shortened)[-1]["content"]
