"""Lazy OpenTelemetry dependency readiness for the observability backend."""

from __future__ import annotations

import importlib
import sys
import threading
from dataclasses import dataclass
from typing import Callable

from .settings import ObservabilitySettings

OTEL_VERSION = "1.45.2"


@dataclass(frozen=True)
class OTelDependency:
    package_name: str
    module_name: str
    version_spec: str


OTEL_DEPENDENCIES = (
    OTelDependency("opentelemetry-api", "opentelemetry.trace", f"=={OTEL_VERSION}"),
    OTelDependency("opentelemetry-sdk", "opentelemetry.sdk", f"=={OTEL_VERSION}"),
    OTelDependency(
        "opentelemetry-exporter-otlp",
        "opentelemetry.exporter.otlp",
        f"=={OTEL_VERSION}",
    ),
)

Installer = Callable[..., bool]

_LOCK = threading.Lock()
_CACHED_RESULT: bool | None = None


def ensure_otel_dependencies(
    settings: ObservabilitySettings,
    *,
    installer: Installer | None = None,
) -> bool:
    """Ensure the supported OTel package set is importable once per process.

    Nothing is installed when product-level OTel activation is disabled.
    Installation is delegated to ``_pip_auto.install_with_status`` so
    ``UAGENT_AUTO_INSTALL=allow|prompt|off`` remains authoritative.
    """

    if not settings.enabled:
        return False

    global _CACHED_RESULT
    with _LOCK:
        if _CACHED_RESULT is not None:
            return _CACHED_RESULT

        if installer is None:
            from uagent._pip_auto import install_with_status

            installer = install_with_status

        for dependency in OTEL_DEPENDENCIES:
            if _already_loaded(dependency.module_name):
                # A module that is already loaded cannot be swapped safely:
                # reinstalling a different version mid-process and
                # re-importing it forks its classes, so modules loaded
                # earlier keep the old class objects while later imports
                # bind the new ones (e.g. the OTLP encoder's SpanKind map
                # no longer matches the SDK's spans and every encode
                # raises KeyError). Keep the loaded copy for this process;
                # the pinned set is enforced on the next process start,
                # before anything imports it.
                try:
                    importlib.import_module(dependency.module_name)
                except Exception:
                    _CACHED_RESULT = False
                    return False
                continue
            ok = installer(
                dependency.package_name,
                dependency.module_name,
                display_name=dependency.package_name,
                version_spec=dependency.version_spec,
            )
            if not ok:
                _CACHED_RESULT = False
                return False

        _CACHED_RESULT = True
        return True


def _already_loaded(module_name: str) -> bool:
    """True when the module (or a submodule of it) is already imported."""

    prefix = module_name + "."
    # Snapshot first: another thread may be importing concurrently, and
    # iterating the live sys.modules dict can raise RuntimeError.
    return any(
        name == module_name or name.startswith(prefix) for name in list(sys.modules)
    )


def _reset_dependency_state_for_tests() -> None:
    """Reset process-level readiness cache for isolated unit tests."""

    global _CACHED_RESULT
    with _LOCK:
        _CACHED_RESULT = None
