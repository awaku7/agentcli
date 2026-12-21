from __future__ import annotations

from pathlib import Path


def test_call_with_resolved_turn_context_binds_and_restores(
    tmp_path, monkeypatch
) -> None:
    from uagent.runtime.identity_context import (
        get_current_identity_context,
        get_current_turn_context,
    )
    from uagent.runtime.turn_context_runtime import call_with_resolved_turn_context

    monkeypatch.setenv("UAGENT_IDENTITY_MODE", "local")

    def capture():
        return get_current_identity_context(), get_current_turn_context()

    identity, turn = call_with_resolved_turn_context(
        capture,
        entry_point="cli",
        project_path=str(tmp_path),
        session_id="session-1",
    )

    assert identity is not None
    assert turn is not None
    assert identity.principal_id == "local"
    assert turn.principal_id == "local"
    assert turn.entry_point == "cli"
    assert turn.project_id == tmp_path.name
    assert turn.session_id == "session-1"
    assert get_current_identity_context() is None
    assert get_current_turn_context() is None


def test_resolved_turn_context_can_wrap_outer_lifecycle_boundary(
    tmp_path, monkeypatch
) -> None:
    from uagent.runtime.identity_context import get_current_turn_context
    from uagent.runtime.turn_context_runtime import resolved_turn_context

    monkeypatch.setenv("UAGENT_IDENTITY_MODE", "local")

    with resolved_turn_context(
        entry_point="gui",
        project_path=str(tmp_path),
        session_id="session-outer",
    ) as turn:
        assert get_current_turn_context() is turn
        assert turn.entry_point == "gui"
        assert turn.session_id == "session-outer"

    assert get_current_turn_context() is None


def test_web_coordinates_remain_distinct(tmp_path, monkeypatch) -> None:
    from uagent.runtime.identity_context import get_current_turn_context
    from uagent.runtime.turn_context_runtime import call_with_resolved_turn_context

    monkeypatch.setenv("UAGENT_IDENTITY_MODE", "local")

    turn = call_with_resolved_turn_context(
        get_current_turn_context,
        entry_point="web",
        room_id="room-X",
        project_path=str(tmp_path),
        session_id="session-X",
    )

    assert turn is not None
    assert turn.principal_id == "local"
    assert turn.room_id == "room-X"
    assert turn.project_id == tmp_path.name
    assert turn.session_id == "session-X"
    assert len({turn.principal_id, turn.room_id, turn.project_id, turn.session_id}) == 4


def test_parallel_tool_workers_receive_current_turn_context(
    tmp_path, monkeypatch
) -> None:
    from uagent import tools
    from uagent.runtime.identity_context import get_current_turn_context
    from uagent.runtime.turn_context_runtime import call_with_resolved_turn_context

    monkeypatch.setenv("UAGENT_IDENTITY_MODE", "local")
    monkeypatch.setattr(tools, "_ensure_loaded", lambda: None)

    def fake_run_tool(name, args):
        del args
        turn = get_current_turn_context()
        return f"{name}:{turn.principal_id}:{turn.entry_point}" if turn else "missing"

    monkeypatch.setattr(tools, "run_tool", fake_run_tool)

    results = call_with_resolved_turn_context(
        tools.run_tools_parallel,
        [("one", {}), ("two", {})],
        entry_point="gui",
        project_path=str(tmp_path),
        session_id="session-gui",
    )

    assert [item[2] for item in results] == ["one:local:gui", "two:local:gui"]


def test_host_adapters_use_resolved_turn_context_helper() -> None:
    root = Path(__file__).resolve().parents[1]
    expected = {
        "src/uagent/cli_impl/main.py": 'entry_point="cli"',
        "src/uagent/cli_startup.py": 'entry_point="cli"',
        "src/uagent/scheckgui_impl/worker.py": 'entry_point="gui"',
        "src/uagent/web_impl/agent_worker.py": 'entry_point="web"',
    }
    for relative, marker in expected.items():
        source = (root / relative).read_text(encoding="utf-8")
        assert "call_with_resolved_turn_context" in source
        assert marker in source

    # The A2A adapter goes through its run-identity helper instead:
    # call_with_a2a_run_turn resolves the same local turn through
    # resolved_turn_context when no principal is configured, and binds
    # the configured principal's scoped turn when one is.
    engine = (root / "src/uagent/a2a/engine.py").read_text(encoding="utf-8")
    assert "call_with_a2a_run_turn" in engine
    assert 'entry_point="a2a"' in engine
    run_identity = (root / "src/uagent/a2a/run_identity.py").read_text(encoding="utf-8")
    assert "resolved_turn_context" in run_identity
    assert 'entry_point="a2a"' in run_identity


def test_scheduled_direct_tools_use_turn_context() -> None:
    root = Path(__file__).resolve().parents[1]
    cli = (root / "src/uagent/cli_impl/main.py").read_text(encoding="utf-8")
    gui = (root / "src/uagent/scheckgui_impl/worker.py").read_text(encoding="utf-8")
    assert "run_scheduled_callback_with_tools(" in cli
    assert "execute_direct_tool," in cli
    assert "target_tool," in cli
    assert "target_args," in cli
    assert "run_scheduled_callback_with_tools(" in gui
    assert "execute_direct_tool," in gui
    assert "target_tool," in gui
    assert "target_args," in gui
    assert "_run_cli_turn(" in cli
    assert "self._run_gui_turn(" in gui


def test_scheduled_tool_guards_respect_cli_and_gui_sandbox_profiles() -> None:
    root = Path(__file__).resolve().parents[1]
    cli = (root / "src/uagent/cli_impl/main.py").read_text(encoding="utf-8")
    gui = (root / "src/uagent/scheckgui_impl/worker.py").read_text(encoding="utf-8")

    assert cli.count("run_scheduled_callback_with_tools(") == 2
    assert gui.count("run_scheduled_callback_with_tools(") == 2
    assert 'tool_names=metadata.get("required_tools") or []' in cli
    assert "tool_names=required" in cli
    assert 'tool_names=metadata.get("required_tools") or []' in gui
    assert "tool_names=required" in gui
    assert 'sandbox_enabled=sandbox_mode != "off"' in cli
    assert 'sandbox_enabled=bool(getattr(core, "_sandbox_enabled", False))' in gui


def test_llm_call_thread_receives_current_turn_context(tmp_path, monkeypatch) -> None:
    from uagent.llm_helpers import _call_maybe_thread
    from uagent.runtime.identity_context import get_current_turn_context
    from uagent.runtime.turn_context_runtime import call_with_resolved_turn_context

    monkeypatch.setenv("UAGENT_IDENTITY_MODE", "local")

    turn = call_with_resolved_turn_context(
        lambda: _call_maybe_thread(get_current_turn_context, use_llm_thread=True),
        entry_point="cli",
        project_path=str(tmp_path),
        session_id="session-thread",
    )

    assert turn is not None
    assert turn.principal_id == "local"
    assert turn.entry_point == "cli"
    assert turn.session_id == "session-thread"


def test_web_turn_prefers_bound_room_session_over_process_default() -> None:
    root = Path(__file__).resolve().parents[1]
    source = (root / "src/uagent/web_impl/agent_worker.py").read_text(encoding="utf-8")
    assert (
        'session_id=str(room.session_id or getattr(core, "session_id", "") or ""),'
        in source
    )
    assert "_ensure_public_room_session(" in source
    assert "_room_session_runtime = bind_room_session_runtime(core, room)" in source


def test_gui_image_preprocessing_uses_turn_context() -> None:
    root = Path(__file__).resolve().parents[1]
    source = (root / "src/uagent/scheckgui_impl/worker.py").read_text(encoding="utf-8")
    expected = (
        "res = self._run_gui_turn(\n"
        "                                        self.tools.run_tool,\n"
        '                                        "analyze_image",\n'
        '                                        {"image_path": p},\n'
        "                                    )"
    )
    assert expected in source


def test_cli_image_confirmation_uses_turn_context() -> None:
    # The file confirmation is built by _build_cli_user_message, which asks
    # through the run_tool it is given; the loop passes one that runs the
    # tool inside the CLI turn context.
    root = Path(__file__).resolve().parents[1]
    source = (root / "src/uagent/cli_impl/main.py").read_text(encoding="utf-8")
    assert ("run_tool=lambda *a, **k: _run_cli_turn(tools.run_tool, *a, **k)") in source
    assert 'res_json = run_tool(\n            "human_ask",' in source
