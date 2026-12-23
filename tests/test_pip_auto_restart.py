"""A package that was replaced on disk but cannot be loaded by this process."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from uagent import _pip_auto

MODULE = "module_only_a_new_process_can_load"


@pytest.fixture
def install(monkeypatch):
    """Run an install whose import always fails here; return what happened."""
    notices: list[str] = []
    pip_calls: list[list[str]] = []
    monkeypatch.setattr(_pip_auto, "_RESTART_NEEDED", set())
    monkeypatch.setattr(_pip_auto, "_may_install", lambda *a, **k: True)
    monkeypatch.setattr(_pip_auto, "_status", notices.append)
    monkeypatch.delenv(_pip_auto._RELAUNCHED_ENV, raising=False)

    def run(*, pip_code: int, new_process_works: bool) -> bool:
        def fake_pip(argv, *, timeout):
            pip_calls.append(argv)
            return pip_code, "pip output"

        monkeypatch.setattr(_pip_auto, "_run_captured", fake_pip)
        monkeypatch.setattr(
            _pip_auto, "_imports_in_new_process", lambda _modules: new_process_works
        )
        return _pip_auto.install_with_status("demo", MODULE)

    return SimpleNamespace(run=run, notices=notices, pip_calls=pip_calls)


def _relaunch(monkeypatch) -> list:
    started: list = []

    def fake_call(argv, env):
        started.append((argv, env))
        return 7

    monkeypatch.setattr(_pip_auto.subprocess, "call", fake_call)
    _pip_auto.relaunch_after_install("demo")
    return started


def test_a_working_install_is_not_repeated(install, monkeypatch) -> None:
    assert install.run(pip_code=0, new_process_works=True) is False
    assert len(install.pip_calls) == 1
    assert "restart" in install.notices[-1].lower() or "demo" in install.notices[-1]

    with pytest.raises(SystemExit) as stopped:
        _relaunch(monkeypatch)
    assert stopped.value.code == 7


def test_relaunch_repeats_the_command_only_once(install, monkeypatch) -> None:
    install.run(pip_code=0, new_process_works=True)
    monkeypatch.setattr(sys, "orig_argv", ["python", "scheck.py", "gui"])
    calls: list = []
    monkeypatch.setattr(
        _pip_auto.subprocess,
        "call",
        lambda argv, env: calls.append((argv, env)) or 0,
    )
    with pytest.raises(SystemExit):
        _pip_auto.relaunch_after_install("demo")
    argv, env = calls[0]
    assert argv == [sys.executable, "scheck.py", "gui"]

    monkeypatch.setenv(_pip_auto._RELAUNCHED_ENV, env[_pip_auto._RELAUNCHED_ENV])
    _pip_auto.relaunch_after_install("demo")
    assert len(calls) == 1


@pytest.mark.parametrize("pip_code", [0, 1])
def test_a_broken_install_reports_the_import_error(
    install, monkeypatch, pip_code
) -> None:
    assert install.run(pip_code=pip_code, new_process_works=pip_code != 0) is False
    assert len(install.pip_calls) == 2
    assert "ModuleNotFoundError" in install.notices[-1]
    assert MODULE in install.notices[-1]
    assert _relaunch(monkeypatch) == []


def test_new_process_check() -> None:
    assert _pip_auto._imports_in_new_process(["json", "json.decoder"])
    assert not _pip_auto._imports_in_new_process([MODULE])
