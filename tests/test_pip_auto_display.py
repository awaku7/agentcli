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
    notices: list[str] = []
    monkeypatch.setattr(display_channel, "_active_console_view", lambda: object())
    monkeypatch.setattr(
        display_channel,
        "post_notice",
        lambda text, *, source, **kw: notices.append(text),
    )
    monkeypatch.setattr(
        _pip_auto.subprocess,
        "run",
        lambda argv, **kw: SimpleNamespace(
            returncode=1, stdout="Collecting fastapi\nERROR: boom\n"
        ),
    )

    assert not _pip_auto.install_with_status("fastapi", "missing_module_xyz_123")

    assert any("Installing fastapi" in text for text in notices)
    assert any("Failed to install fastapi" in text for text in notices)
    assert any("ERROR: boom" in text for text in notices)
    # Nothing raw reached the terminal.
    assert "ERROR: boom" not in capsys.readouterr().err
