from __future__ import annotations

import importlib.metadata
import re
from pathlib import Path

import pytest

from uagent import _pip_auto, llmcapa_util


@pytest.fixture(autouse=True)
def _fallback_spec(monkeypatch):
    # These tests exercise the fallback floor; the declared one (uag's
    # installed metadata) has its own test below.
    monkeypatch.setattr(_pip_auto, "declared_version_spec", lambda name: None)


def _stub_install(monkeypatch, *, result=True):
    calls = []

    def fake_install(package_name, **kwargs):
        calls.append((package_name, kwargs))
        return result

    monkeypatch.setattr(_pip_auto, "install_with_status", fake_install)
    return calls


def _stub_version(monkeypatch, version_text):
    def fake_version(name):
        assert name == "llmcapa"
        return version_text

    monkeypatch.setattr(importlib.metadata, "version", fake_version)


def _fallback_floor_version() -> str:
    # The version LLMCAPA_VERSION_SPEC names as its minimum, so this
    # file never hardcodes the current floor value.
    (version,) = re.findall(r">=([0-9][^,\"]*)", llmcapa_util.LLMCAPA_VERSION_SPEC)
    return version


def test_current_version_skips_install(monkeypatch) -> None:
    calls = _stub_install(monkeypatch)
    _stub_version(monkeypatch, _fallback_floor_version())

    assert llmcapa_util.ensure_llmcapa_version()
    assert calls == []


def test_newer_version_skips_install(monkeypatch) -> None:
    calls = _stub_install(monkeypatch)
    _stub_version(monkeypatch, "0.7.1")

    assert llmcapa_util.ensure_llmcapa_version()
    assert calls == []


def test_old_version_installs_with_spec(monkeypatch) -> None:
    calls = _stub_install(monkeypatch)
    _stub_version(monkeypatch, "0.6.10")

    assert llmcapa_util.ensure_llmcapa_version()
    assert calls == [
        (
            "llmcapa",
            {
                "version_spec": llmcapa_util.LLMCAPA_VERSION_SPEC,
                "confirm_install": None,
            },
        )
    ]


def test_confirm_callback_is_forwarded_to_installer(monkeypatch) -> None:
    calls = _stub_install(monkeypatch)
    _stub_version(monkeypatch, "0.6.6")

    def confirm(label):
        return True

    assert llmcapa_util.ensure_llmcapa_version(confirm_install=confirm)
    assert calls[0][1]["confirm_install"] is confirm


def test_old_version_reports_install_failure(monkeypatch) -> None:
    calls = _stub_install(monkeypatch, result=False)
    _stub_version(monkeypatch, "0.6.6")

    assert not llmcapa_util.ensure_llmcapa_version()
    assert len(calls) == 1


def test_missing_package_installs(monkeypatch) -> None:
    calls = _stub_install(monkeypatch)

    def fake_version(name):
        raise importlib.metadata.PackageNotFoundError("llmcapa")

    monkeypatch.setattr(importlib.metadata, "version", fake_version)

    assert llmcapa_util.ensure_llmcapa_version()
    assert len(calls) == 1


def test_install_error_never_raises(monkeypatch) -> None:
    def broken_install(package_name, **kwargs):
        raise RuntimeError("pip exploded")

    monkeypatch.setattr(_pip_auto, "install_with_status", broken_install)
    _stub_version(monkeypatch, "0.6.6")

    assert not llmcapa_util.ensure_llmcapa_version()


def test_fallback_floor_never_exceeds_pyproject() -> None:
    # The constant is an independent safety floor: it must never demand
    # more than pyproject declares, or the intersection would outrun
    # the declared requirement after a pyproject-only bump.  So the
    # floor version pyproject names must satisfy the constant.
    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    (declared,) = re.findall(r'"llmcapa(>=[^"]+)"', pyproject.read_text("utf-8"))
    (declared_floor,) = re.findall(r">=([0-9][^,\"]*)", declared)
    assert _pip_auto._version_satisfies(
        declared_floor, llmcapa_util.LLMCAPA_VERSION_SPEC
    )


def test_every_entry_point_ensures_after_env_validation() -> None:
    # AGENTS.md: entry points share consistent behavior. Each startup
    # path validates the environment first, then repairs llmcapa before
    # its first capability lookup.
    import uagent

    package_dir = Path(uagent.__file__).resolve().parent
    entry_points = [
        "cli_startup.py",
        "web_impl/init.py",
        "scheckgui_impl/main.py",
        "a2a/server.py",
    ]
    for relative in entry_points:
        text = (package_dir / relative).read_text(encoding="utf-8")
        assert "validate_or_exit_startup_env" in text, relative
        assert "ensure_llmcapa_version" in text, relative
        assert text.index("validate_or_exit_startup_env") < text.rindex(
            "ensure_llmcapa_version"
        ), relative


def test_web_ensure_runs_on_real_console_streams() -> None:
    # Web startup has replaced stdout/stderr with capture streams whose
    # console mirror is off and which forward only complete lines, so a
    # prompt-mode install question from ensure_llmcapa_version() would
    # be invisible while input() blocks. The call must run inside
    # _real_console_streams(), like sandbox initialization does.
    import uagent

    package_dir = Path(uagent.__file__).resolve().parent
    text = (package_dir / "web_impl/init.py").read_text(encoding="utf-8")
    assert "with _real_console_streams():\n            ensure_llmcapa_version()" in text


def test_gui_ensure_uses_dialog_confirmation() -> None:
    # GUI startup has replaced stdout/stderr with RedirectToLog, which
    # has no isatty(): the installer's terminal prompt raises / declines
    # without ever being seen, so the prompt policy silently skips the
    # repair. The GUI call must pass its QMessageBox confirmation as the
    # installer's confirm callback.
    import uagent

    package_dir = Path(uagent.__file__).resolve().parent
    text = (package_dir / "scheckgui_impl/main.py").read_text(encoding="utf-8")
    assert "ensure_llmcapa_version(confirm_install=_confirm_llmcapa_install)" in text
    assert "QtWidgets.QMessageBox.question" in text


def test_the_constant_applies_over_stale_metadata(monkeypatch) -> None:
    # An editable install keeps the floor it was installed with; the
    # independent fallback constant still applies over stale metadata.
    calls = _stub_install(monkeypatch)
    _stub_version(monkeypatch, "0.6.17")
    monkeypatch.setattr(llmcapa_util, "LLMCAPA_VERSION_SPEC", ">=0.6.22")
    monkeypatch.setattr(
        _pip_auto,
        "declared_version_spec",
        lambda name: ">=0.6.16" if name == "llmcapa" else None,
    )

    assert llmcapa_util.ensure_llmcapa_version()
    ((name, kwargs),) = calls
    assert name == "llmcapa"
    assert _pip_auto._version_satisfies("0.6.22", kwargs["version_spec"])
    assert not _pip_auto._version_satisfies("0.6.17", kwargs["version_spec"])


def test_a_declared_upper_bound_is_kept(monkeypatch) -> None:
    monkeypatch.setattr(llmcapa_util, "LLMCAPA_VERSION_SPEC", ">=0.6.22")
    monkeypatch.setattr(
        _pip_auto,
        "declared_version_spec",
        lambda name: ">=0.6.16,<0.8" if name == "llmcapa" else None,
    )

    spec = llmcapa_util.llmcapa_version_spec()

    assert _pip_auto._version_satisfies("0.7.0", spec)
    assert not _pip_auto._version_satisfies("0.6.17", spec)
    assert not _pip_auto._version_satisfies("0.8.0", spec)


def test_the_declared_requirement_is_installed(monkeypatch) -> None:
    calls = _stub_install(monkeypatch)
    _stub_version(monkeypatch, "0.6.16")
    monkeypatch.setattr(
        _pip_auto,
        "declared_version_spec",
        lambda name: ">=0.6.24" if name == "llmcapa" else None,
    )

    assert llmcapa_util.ensure_llmcapa_version()
    assert calls == [("llmcapa", {"version_spec": ">=0.6.24", "confirm_install": None})]
