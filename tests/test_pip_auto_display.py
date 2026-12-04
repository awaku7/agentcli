from __future__ import annotations

from types import SimpleNamespace

from uagent import _pip_auto
from uagent.runtime import display_channel


def test_pip_output_is_captured_not_inherited(monkeypatch) -> None:
    # pip's progress bars rewrite the terminal line; inheriting stderr
    # lets them scribble over the spinner / console view mid-turn.
    seen: dict = {}

    def fake_run(argv, **kwargs):
        seen.update(kwargs)
        return SimpleNamespace(returncode=0, stdout="")

    monkeypatch.setattr(_pip_auto.subprocess, "run", fake_run)

    assert not _pip_auto.auto_install("fastapi", "missing_module_xyz_123")
    assert seen.get("stdout") is _pip_auto.subprocess.PIPE
    assert seen.get("stderr") is _pip_auto.subprocess.STDOUT


def test_status_posts_notice_when_view_active(monkeypatch, capsys) -> None:
    notices: list[tuple[str, str]] = []
    monkeypatch.setattr(display_channel, "_active_console_view", lambda: object())
    monkeypatch.setattr(
        display_channel,
        "post_notice",
        lambda text, *, source, **kw: notices.append((text, source)),
    )

    _pip_auto._status("Installing something...")

    assert notices == [("Installing something...", "auto-install")]
    assert capsys.readouterr().err == ""


def test_status_prints_to_stderr_without_display(monkeypatch, capsys) -> None:
    monkeypatch.setattr(_pip_auto, "_display_active", lambda: False)

    _pip_auto._status("plain status")

    assert "plain status" in capsys.readouterr().err


def test_install_failure_surfaces_output_tail_as_notice(monkeypatch, capsys) -> None:
    import builtins
    from uuid import uuid4

    notices: list[str] = []
    install_with_status = _pip_auto.install_with_status
    module_globals = install_with_status.__globals__
    missing_module = f"missing_module_{uuid4().hex}"
    real_import = builtins.__import__
    import_attempts: list[str] = []

    def import_without_target(name, *args, **kwargs):
        if name == missing_module:
            import_attempts.append(name)
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    # Override the import builtin in this module's global namespace so the
    # test remains deterministic even if another test reloaded/replaced the
    # module object or polluted sys.modules.
    monkeypatch.setitem(module_globals, "__import__", import_without_target)
    monkeypatch.setitem(module_globals, "_status", lambda text: notices.append(text))
    monkeypatch.setitem(module_globals, "_may_install", lambda *args, **kwargs: True)
    monkeypatch.setitem(module_globals, "_", lambda text: text)
    monkeypatch.setattr(
        module_globals["subprocess"],
        "run",
        lambda argv, **kw: SimpleNamespace(
            returncode=1, stdout="Collecting fastapi\nERROR: boom\n"
        ),
    )

    assert not install_with_status("fastapi", missing_module)
    assert len(import_attempts) >= 3

    assert any("Installing fastapi" in text for text in notices)
    assert any("Failed to install fastapi" in text for text in notices)
    assert any("ERROR: boom" in text for text in notices)
    # Nothing raw reached the terminal.
    assert "ERROR: boom" not in capsys.readouterr().err
