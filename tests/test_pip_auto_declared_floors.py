"""The installer applies uag's declared minimum versions (pyproject)."""

from __future__ import annotations

import sys
import threading
import types
from concurrent.futures import ThreadPoolExecutor

import pytest

from uagent import _pip_auto

pytest.importorskip("packaging")

# Illustrative declared metadata for the parser tests; these values are
# fixtures and intentionally do not track pyproject.toml.
REQUIRES = [
    "uag-envsec>=0.1.2",
    'llmcapa>=0.6.24; extra == "core"',
    'google-genai[httpx]<4,>=3.9.0; extra == "providers"',
    'openai>=3.66.0; extra == "providers"',
    'openai>=3.60.0; extra == "test"',
    'pywin32>=311; sys_platform == "win32" and extra == "core"',
    'openrouter; extra == "providers"',
    'tree-sitter==0.26.1; extra == "test"',
]


@pytest.fixture
def declared(monkeypatch):
    import importlib.metadata as md

    def fake_requires(name):
        assert name == "uag"
        return list(REQUIRES)

    monkeypatch.setattr(md, "requires", fake_requires)
    _pip_auto._declared_requirements.cache_clear()
    yield
    _pip_auto._declared_requirements.cache_clear()


def test_declared_specs_follow_the_metadata(declared, monkeypatch):
    spec = _pip_auto.declared_version_spec

    assert spec("llmcapa") == ">=0.6.24"
    assert spec("google-genai[httpx]") == "<4,>=3.9.0"
    assert spec("Google_GenAI") == "<4,>=3.9.0"
    # Two extras: both clauses apply.
    assert set(spec("openai").split(",")) == {">=3.66.0", ">=3.60.0"}
    # No specifier, not declared, or another platform's entry.
    assert spec("openrouter") is None
    assert spec("numpy") is None
    if sys.platform != "win32":
        assert spec("pywin32") is None


def test_no_metadata_means_no_declared_specs(monkeypatch):
    import importlib.metadata as md

    def missing(name):
        raise md.PackageNotFoundError(name)

    monkeypatch.setattr(md, "requires", missing)
    _pip_auto._declared_requirements.cache_clear()
    try:
        assert _pip_auto.declared_version_spec("openai") is None
    finally:
        _pip_auto._declared_requirements.cache_clear()


def test_lower_bounds_keep_only_minimums():
    assert _pip_auto._lower_bounds("<4,>=3.9.0") == ">=3.9.0"
    assert _pip_auto._lower_bounds("==0.26.1") == ">=0.26.1"
    assert _pip_auto._lower_bounds("<2") == ""


def _install(monkeypatch, installed: dict[str, str]):
    """Run install_with_status against fake metadata and a fake pip."""
    import importlib.metadata as md

    pip_calls: list[list[str]] = []

    def fake_version(name):
        if name not in installed:
            raise md.PackageNotFoundError(name)
        return installed[name]

    def fake_run(argv, *, timeout):
        pip_calls.append(argv)
        spec = argv[-1]
        name = spec.split("[", 1)[0].split("<", 1)[0].split(">", 1)[0]
        installed[name] = "9.0.0" if name == "fakepkg" else "3.9.5"
        return 0, ""

    monkeypatch.setattr(md, "version", fake_version)
    monkeypatch.setattr(_pip_auto, "_run_captured", fake_run)
    monkeypatch.setattr(_pip_auto, "_status", lambda message: None)
    monkeypatch.setattr(_pip_auto, "_may_install", lambda *a, **k: True)
    return pip_calls


def test_an_install_below_the_declared_minimum_is_upgraded(declared, monkeypatch):
    calls = _install(monkeypatch, {"google-genai": "3.6.1"})
    monkeypatch.setitem(sys.modules, "json", sys.modules["json"])

    assert _pip_auto.install_with_status("google-genai[httpx]", module_name="json")
    # The full specifier is installed, upper bound included.
    assert calls == [
        [sys.executable, "-m", "pip", "install", "google-genai[httpx]<4,>=3.9.0"]
    ]


def test_an_install_above_an_upper_bound_is_not_downgraded(declared, monkeypatch):
    calls = _install(monkeypatch, {"google-genai": "4.1.0"})

    assert _pip_auto.install_with_status("google-genai[httpx]", module_name="json")
    assert calls == []


def test_an_undeclared_package_installs_as_before(declared, monkeypatch):
    calls = _install(monkeypatch, {})
    module = types.ModuleType("fakepkg_mod_xyz")

    def fake_import(name, *args, **kwargs):
        if name == "fakepkg_mod_xyz":
            if not calls:
                raise ImportError(name)
            return module
        return real_import(name, *args, **kwargs)

    import builtins

    real_import = builtins.__import__
    monkeypatch.setattr(builtins, "__import__", fake_import)

    assert _pip_auto.install_with_status("fakepkg", module_name="fakepkg_mod_xyz")
    assert calls == [[sys.executable, "-m", "pip", "install", "fakepkg"]]


def test_a_package_already_loaded_is_upgraded_on_disk_but_not_reloaded(
    declared, monkeypatch
):
    # Evicting a loaded package cannot be undone safely (native extensions
    # load once per process), so it keeps running until restart.
    calls = _install(monkeypatch, {"google-genai": "3.6.1"})
    statuses: list[str] = []
    monkeypatch.setattr(_pip_auto, "_status", statuses.append)
    old_genai = types.ModuleType("google.genai")
    old_types = types.ModuleType("google.genai.types")
    monkeypatch.setitem(sys.modules, "google.genai", old_genai)
    monkeypatch.setitem(sys.modules, "google.genai.types", old_types)

    assert _pip_auto.install_with_status(
        "google-genai[httpx]", module_name="google.genai"
    )
    assert len(calls) == 1
    assert sys.modules["google.genai"] is old_genai
    assert sys.modules["google.genai.types"] is old_types
    assert any("restart" in message for message in statuses)


def test_below_declared_minimum_reads_metadata_only(declared, monkeypatch):
    import importlib.metadata as md

    versions = {"google-genai": "3.6.1", "openai": "3.70.0"}

    def fake_version(name):
        if name not in versions:
            raise md.PackageNotFoundError(name)
        return versions[name]

    monkeypatch.setattr(md, "version", fake_version)

    assert _pip_auto.below_declared_minimum("google-genai")
    assert not _pip_auto.below_declared_minimum("openai")
    # Not installed, or not declared.
    assert not _pip_auto.below_declared_minimum("llmcapa")
    assert not _pip_auto.below_declared_minimum("numpy")


def test_concurrent_install_requests_only_run_pip_once(monkeypatch):
    import builtins

    target = "concurrent_install_test_module"
    initial_imports = threading.Barrier(2)
    state_lock = threading.Lock()
    state = {"imports": 0, "installed": False}
    pip_calls: list[list[str]] = []
    real_import = builtins.__import__

    def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name != target:
            return real_import(name, globals, locals, fromlist, level)
        with state_lock:
            state["imports"] += 1
            import_number = state["imports"]
            installed = state["installed"]
        if import_number <= 2:
            initial_imports.wait(timeout=5)
        if not installed:
            raise ImportError(name)
        return types.ModuleType(name)

    def fake_run(argv, *, timeout):
        pip_calls.append(argv)
        with state_lock:
            state["installed"] = True
        return 0, ""

    monkeypatch.setattr(builtins, "__import__", fake_import)
    monkeypatch.setattr(_pip_auto, "_run_captured", fake_run)
    monkeypatch.setattr(_pip_auto, "_status", lambda message: None)
    monkeypatch.setattr(_pip_auto, "_may_install", lambda *a, **k: True)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                lambda _: _pip_auto.install_with_status(
                    "concurrent-install-test", module_name=target
                ),
                range(2),
            )
        )

    assert results == [True, True]
    assert len(pip_calls) == 1


def test_import_keyerror_during_verification_is_retried(monkeypatch):
    import builtins

    target = "keyerror_install_test_module"
    state = {"installed": False, "raise_keyerror": True}
    pip_calls: list[list[str]] = []
    real_import = builtins.__import__

    def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name != target:
            return real_import(name, globals, locals, fromlist, level)
        if not state["installed"]:
            raise ModuleNotFoundError(name)
        if state["raise_keyerror"]:
            state["raise_keyerror"] = False
            raise KeyError("openai")
        return types.ModuleType(name)

    def fake_run(argv, *, timeout):
        pip_calls.append(argv)
        state["installed"] = True
        return 0, ""

    monkeypatch.setattr(builtins, "__import__", fake_import)
    monkeypatch.setattr(_pip_auto, "_run_captured", fake_run)
    monkeypatch.setattr(_pip_auto, "_status", lambda message: None)
    monkeypatch.setattr(_pip_auto, "_may_install", lambda *a, **k: True)

    assert _pip_auto.install_with_status("keyerror-install-test", module_name=target)
    assert len(pip_calls) == 2
