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


def test_browser_download_is_captured_and_announced(monkeypatch) -> None:
    # Its progress bar wrote over the full-screen CLI.
    import sys
    import types

    from uagent.tools import browser_playwright_tool

    calls: list[tuple[list[str], dict]] = []
    said: list[str] = []

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(returncode=0, stdout="|====| 100%")

    class SlowDownload:
        """A timer whose time is up at once."""

        daemon = False

        def __init__(self, _seconds, fn, args):
            self.start = lambda: fn(*args)

        def cancel(self):
            said.append("cancelled")

    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setattr(_pip_auto, "install_with_status", lambda *_a, **_k: True)
    monkeypatch.setattr(_pip_auto.subprocess, "run", fake_run)
    monkeypatch.setattr(_pip_auto.threading, "Timer", SlowDownload)
    monkeypatch.setattr(_pip_auto, "_status", said.append)

    assert browser_playwright_tool._ensure_playwright_installed() is None
    ((argv, kwargs),) = calls
    assert argv[1:] == ["-m", "playwright", "install", "chromium"]
    assert kwargs["stdout"] is _pip_auto.subprocess.PIPE
    assert kwargs["stderr"] is _pip_auto.subprocess.STDOUT
    assert len(said) == 2 and "Chromium" in said[0] and said[1] == "cancelled"


def test_installers_never_write_to_the_terminal() -> None:
    """Every ``-m pip`` / ``-m playwright`` child of a tool is captured."""
    import ast
    from pathlib import Path

    import uagent

    direct: list[str] = []
    for path in (Path(uagent.__file__).parent / "tools").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            words = {n.value for n in ast.walk(node) if isinstance(n, ast.Constant)}
            name = getattr(node.func, "attr", "")
            if (
                name in {"run", "call", "check_call", "Popen"}
                and "-m" in words
                and words & {"pip", "playwright"}
            ):
                given = {k.arg for k in node.keywords}
                if not ("capture_output" in given or {"stdout", "stderr"} <= given):
                    direct.append(f"{path.name}:{node.lineno}")
    assert direct == []


def test_packages_of_the_diagram_tool_may_be_installed() -> None:
    for name in ("mermaidx", "fonttools", "playwright"):
        assert name in _pip_auto._ALLOWED_PACKAGES
