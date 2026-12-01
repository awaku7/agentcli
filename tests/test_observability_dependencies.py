import sys
from types import ModuleType

from uagent._pip_auto import _install_allowed
from uagent.runtime.observability.dependencies import (
    OTEL_DEPENDENCIES,
    OTEL_VERSION,
    _reset_dependency_state_for_tests,
    ensure_otel_dependencies,
)
from uagent.runtime.observability.settings import ObservabilitySettings


def setup_function():
    _reset_dependency_state_for_tests()


def teardown_function():
    _reset_dependency_state_for_tests()


def _unload_otel_modules(monkeypatch):
    """Make the OTEL set look not-yet-imported (entries are restored after)."""

    for name in [
        name
        for name in list(sys.modules)
        if name == "opentelemetry" or name.startswith("opentelemetry.")
    ]:
        monkeypatch.delitem(sys.modules, name, raising=False)


def test_otel_packages_are_allowlisted_for_shared_auto_install():
    assert _install_allowed("opentelemetry-api") is True
    assert _install_allowed("opentelemetry-sdk") is True
    assert _install_allowed("opentelemetry-exporter-otlp") is True


def test_disabled_observability_never_invokes_installer():
    calls = []

    def installer(*args, **kwargs):
        calls.append((args, kwargs))
        return True

    ready = ensure_otel_dependencies(
        ObservabilitySettings(enabled=False), installer=installer
    )

    assert ready is False
    assert calls == []


def test_enabled_observability_installs_supported_otel_set_once(monkeypatch):
    _unload_otel_modules(monkeypatch)
    calls = []

    def installer(package_name, module_name, **kwargs):
        calls.append((package_name, module_name, kwargs))
        return True

    settings = ObservabilitySettings(enabled=True)
    assert ensure_otel_dependencies(settings, installer=installer) is True
    assert ensure_otel_dependencies(settings, installer=installer) is True

    assert len(calls) == len(OTEL_DEPENDENCIES)
    assert [call[0] for call in calls] == [
        "opentelemetry-api",
        "opentelemetry-sdk",
        "opentelemetry-exporter-otlp",
    ]
    assert all(call[2]["version_spec"] == f"=={OTEL_VERSION}" for call in calls)


def test_dependency_failure_is_cached_and_stops_at_first_failure(monkeypatch):
    _unload_otel_modules(monkeypatch)
    calls = []

    def installer(package_name, module_name, **kwargs):
        calls.append(package_name)
        return package_name != "opentelemetry-sdk"

    settings = ObservabilitySettings(enabled=True)
    assert ensure_otel_dependencies(settings, installer=installer) is False
    assert ensure_otel_dependencies(settings, installer=installer) is False
    assert calls == ["opentelemetry-api", "opentelemetry-sdk"]


def test_loaded_otel_modules_are_never_swapped_mid_process(monkeypatch):
    # Regression: with a newer OTEL already imported, enabling observability
    # reinstalled the pinned older set mid-process and re-imported
    # opentelemetry.trace, forking SpanKind so every OTLP encode raised
    # KeyError and exports silently stopped. Loaded modules must be kept.
    for dependency in OTEL_DEPENDENCIES:
        monkeypatch.setitem(
            sys.modules,
            dependency.module_name,
            ModuleType(dependency.module_name),
        )
    calls = []

    def installer(package_name, module_name, **kwargs):
        calls.append(package_name)
        return False

    settings = ObservabilitySettings(enabled=True)
    assert ensure_otel_dependencies(settings, installer=installer) is True
    assert calls == []


def test_partially_loaded_set_installs_only_missing_modules(monkeypatch):
    _unload_otel_modules(monkeypatch)
    monkeypatch.setitem(
        sys.modules, "opentelemetry.trace", ModuleType("opentelemetry.trace")
    )
    calls = []

    def installer(package_name, module_name, **kwargs):
        calls.append(package_name)
        return True

    settings = ObservabilitySettings(enabled=True)
    assert ensure_otel_dependencies(settings, installer=installer) is True
    assert calls == ["opentelemetry-sdk", "opentelemetry-exporter-otlp"]
