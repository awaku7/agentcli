from __future__ import annotations

import sys
import types

import pytest


@pytest.mark.parametrize(
    ("flags", "expected", "expected_content"),
    [
        (["--otel"], True, False),
        (["--no-otel"], False, False),
        (["--otel", "--otel-content"], True, True),
        (["--no-otel", "--otel-content"], False, False),
    ],
)
def test_a2a_main_accepts_explicit_otel_argv(
    monkeypatch: pytest.MonkeyPatch,
    flags: list[str],
    expected: bool,
    expected_content: bool,
) -> None:
    import uagent
    from uagent.a2a import server
    from uagent.runtime.observability.settings import (
        _reset_observability_settings_for_tests,
        get_observability_settings,
        refresh_observability_settings,
    )

    class _Stdout:
        def reconfigure(self, **_kwargs) -> None:
            return None

    _reset_observability_settings_for_tests()
    monkeypatch.delenv("UAGENT_OTEL_ENABLED", raising=False)
    monkeypatch.setattr(sys, "stdout", _Stdout())

    monkeypatch.setattr(
        server,
        "reload_dotenv_custom",
        lambda: refresh_observability_settings(environ={}),
    )
    monkeypatch.setattr(
        server,
        "validate_or_exit_startup_env",
        lambda *, context: None,
    )

    fake_tools = types.ModuleType("uagent.tools")
    fake_tools.configure_default_confirmation = lambda: None
    monkeypatch.setitem(sys.modules, "uagent.tools", fake_tools)

    fake_core = types.SimpleNamespace(tools_enabled=True)
    monkeypatch.setattr(uagent, "core", fake_core, raising=False)

    app = object()
    build_app_calls = []

    def fake_build_app(*, recover_tasks, sandbox_mode, tck_scenarios_enabled):
        assert tck_scenarios_enabled is False
        build_app_calls.append((recover_tasks, sandbox_mode))
        return app

    monkeypatch.setattr(server, "build_app", fake_build_app)
    uvicorn_calls: list[tuple[object, str, int, bool]] = []
    monkeypatch.setattr(
        server.uvicorn,
        "run",
        lambda value, *, host, port, reload: uvicorn_calls.append(
            (value, host, port, reload)
        ),
    )

    server.main([*flags, "--host", "127.0.0.1", "--port", "9876"])

    settings = get_observability_settings()
    assert settings.enabled is expected
    assert settings.capture_content is expected_content
    if expected_content:
        assert settings.capture_categories == frozenset(
            {"user_input", "assistant_output", "tool_arguments", "tool_result"}
        )
    assert settings.enabled_source == "explicit"
    assert uvicorn_calls == [(app, "127.0.0.1", 9876, False)]
    # No --sandbox flag: main forwards the mode as unspecified (None),
    # which build_app resolves to the default off mode.
    assert build_app_calls == [(True, None)]
    _reset_observability_settings_for_tests()
