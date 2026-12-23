from __future__ import annotations

from types import SimpleNamespace

import pytest

from uagent import util_cmd_session
from uagent.runtime import runtime_instructions
from uagent.runtime.session_store import SessionStore, attach_opt_in_session_store
from uagent.runtime.sub_agent_jobs import is_session_transition_command
from uagent.util_cmd_session import _handle_cmd_sessions


@pytest.fixture
def host(monkeypatch, tmp_path):
    """A core with an attached store, as a CLI host has after startup."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("UAGENT_LANG", "en")
    monkeypatch.setenv("UAGENT_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("UAGENT_SESSION_BACKEND", "sqlite")
    monkeypatch.setenv("UAGENT_SESSION_STORE", "1")
    monkeypatch.setattr(runtime_instructions, "_loaded_paths", set())
    consolidated = []
    monkeypatch.setattr(
        util_cmd_session,
        "_consolidate_captured_session",
        lambda captured, *, core: consolidated.append(captured),
    )
    core = SimpleNamespace(
        SYSTEM_PROMPT="system prompt",
        log_message=lambda _message: None,
        responses_state={"previous_response_id": "resp-1"},
        tool_context={"old": True},
        tools_enabled=False,
        consolidated=consolidated,
    )
    attach_opt_in_session_store(core, project_path=tmp_path, entry_point="gui")
    core.session_id = core._session_store_active_id
    assert isinstance(core.session_store, SessionStore)
    yield core
    core.session_store.close()


def _talk(core) -> list[dict]:
    messages = [
        {"role": "system", "content": "loaded context of the old session"},
        {"role": "user", "content": "old question"},
        {"role": "assistant", "content": "old answer"},
    ]
    for message in messages:
        core.log_message(message)
    return messages


def test_new_session_starts_fresh_and_keeps_the_old_one(host, capsys) -> None:
    messages = _talk(host)
    reference = messages
    old_id = host.session_id

    assert _handle_cmd_sessions("new", messages_ref=messages, core=host, tr=str)

    new_id = host.session_id
    assert new_id != old_id
    assert host._session_store_active_id == new_id
    assert f"id: {new_id}" in capsys.readouterr().out
    assert host.session_store.get_session(new_id)["entry_point"] == "gui"
    # The same list object: hosts keep references to it.
    assert messages is reference
    assert {message["role"] for message in messages} == {"system"}
    assert "system prompt" in str(messages) and "old" not in str(messages)
    assert "previous_response_id" not in host.responses_state
    assert host.tool_context == {}
    assert host.consolidated[0][1] == old_id

    host.log_message({"role": "user", "content": "new question"})
    stored = host.session_store.list_messages
    assert "old answer" in str(stored(old_id))
    assert "new question" not in str(stored(old_id))
    assert "new question" in str(stored(new_id))


def test_an_empty_session_is_not_replaced(host, capsys) -> None:
    messages = [{"role": "system", "content": "system prompt"}]
    old_id = host.session_id

    _handle_cmd_sessions("new", messages_ref=messages, core=host, tr=str)

    assert host.session_id == old_id
    assert len(host.session_store.list_sessions()) == 1
    assert "still empty" in capsys.readouterr().out


def test_instruction_choice_and_role_are_kept(host, monkeypatch, tmp_path) -> None:
    chosen = tmp_path / "AGENTS.md"
    chosen.write_text("chosen rules", encoding="utf-8")
    (tmp_path / "CLAUDE.md").write_text("declined rules", encoding="utf-8")
    candidates = runtime_instructions._find_instruction_files(str(tmp_path))
    path = next(item.path for item in candidates if item.basename == "AGENTS.md")
    runtime_instructions._loaded_paths.add(path)
    host._role_prompt = "You review code."

    def no_prompt(*_args, **_kwargs):
        raise AssertionError("the user must not be asked again")

    monkeypatch.setattr(runtime_instructions, "_prompt_user", no_prompt)
    monkeypatch.setattr(runtime_instructions, "_prompt_user_web", no_prompt)
    messages = _talk(host)

    _handle_cmd_sessions("new", messages_ref=messages, core=host, tr=str)

    text = str(messages)
    assert "chosen rules" in text and "declined rules" not in text
    assert "You review code." in text


def test_a_failure_leaves_the_conversation_as_it_was(host, monkeypatch, capsys) -> None:
    from uagent import util_message

    def fail(**_kwargs):
        raise RuntimeError("cannot build")

    monkeypatch.setattr(util_message, "build_initial_messages", fail)
    messages = _talk(host)
    old_id = host.session_id

    _handle_cmd_sessions("new", messages_ref=messages, core=host, tr=str)

    assert "cannot build" in capsys.readouterr().out
    assert host.session_id == host._session_store_active_id == old_id
    assert len(messages) == 3
    assert len(host.session_store.list_sessions()) == 1
    assert host.responses_state == {"previous_response_id": "resp-1"}


def test_web_rooms_and_missing_store_are_refused(host, capsys) -> None:
    messages = _talk(host)
    host._is_web = True
    _handle_cmd_sessions("new", messages_ref=messages, core=host, tr=str)
    assert "New session button" in capsys.readouterr().out
    assert len(messages) == 3

    bare = SimpleNamespace(session_store=None)
    _handle_cmd_sessions("new", messages_ref=messages, core=bare, tr=str)
    assert "not enabled" in capsys.readouterr().out


def test_hooks_run_only_without_the_sandbox(host, monkeypatch) -> None:
    from uagent import hooks_engine

    fired = []
    monkeypatch.setattr(
        hooks_engine, "fire_session_start", lambda: fired.append(True) or []
    )
    for sandbox in (True, False):
        host._sandbox_enabled = sandbox
        _handle_cmd_sessions("new", messages_ref=_talk(host), core=host, tr=str)
        assert bool(fired) is not sandbox


def test_new_is_a_session_transition() -> None:
    assert is_session_transition_command(":sessions new")
    assert not is_session_transition_command(":sessions list")
