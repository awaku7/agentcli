from __future__ import annotations

import importlib.metadata
from pathlib import Path

from uagent import _pip_auto, llmcapa_util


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


def test_current_version_skips_install(monkeypatch) -> None:
    calls = _stub_install(monkeypatch)
    _stub_version(monkeypatch, "0.6.6")

    assert llmcapa_util.ensure_llmcapa_version()
    assert calls == []


def test_newer_version_skips_install(monkeypatch) -> None:
    calls = _stub_install(monkeypatch)
    _stub_version(monkeypatch, "0.7.1")

    assert llmcapa_util.ensure_llmcapa_version()
    assert calls == []


def test_old_version_installs_with_spec(monkeypatch) -> None:
    calls = _stub_install(monkeypatch)
    _stub_version(monkeypatch, "0.6.4")

    assert llmcapa_util.ensure_llmcapa_version()
    assert calls == [("llmcapa", {"version_spec": llmcapa_util.LLMCAPA_VERSION_SPEC})]


def test_old_version_reports_install_failure(monkeypatch) -> None:
    calls = _stub_install(monkeypatch, result=False)
    _stub_version(monkeypatch, "0.6.4")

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
    _stub_version(monkeypatch, "0.6.4")

    assert not llmcapa_util.ensure_llmcapa_version()


def test_version_spec_matches_pyproject() -> None:
    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    text = pyproject.read_text(encoding="utf-8")
    assert f'"llmcapa{llmcapa_util.LLMCAPA_VERSION_SPEC}"' in text
