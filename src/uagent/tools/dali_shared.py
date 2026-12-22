"""DALI shared resources."""

from __future__ import annotations

import importlib
from typing import Any

from .i18n_helper import make_tool_translator

_ = make_tool_translator(__file__)


def _dali_import():
    try:
        import dali.gear.general as gg
        import dali.address as addr
        import dali.driver as drv
    except ImportError:
        from .._pip_auto import install_with_status as _install_dali

        if not _install_dali("python-dali"):
            raise ImportError(
                _(
                    "dali.install_failed",
                    default="python-dali library could not be installed.",
                )
            )
        import dali.gear.general as gg
        import dali.address as addr
        import dali.driver as drv
    return gg, addr, drv


def _ensure_hw_library(package: str, module: str) -> None:
    """Ensure a DALI hardware library is importable, auto-installing it.

    Each hardware driver needs one library that python-dali itself does
    not declare: pyusb (module ``usb``) for Tridonic, hidapi (module
    ``hid``) for Hasseb, pyserial (module ``serial``) for the ATX LED
    HAT. Mirror _dali_import: try the import, install through _pip_auto
    on ImportError, and raise a clear ImportError if the library still
    cannot be imported.
    """
    try:
        importlib.import_module(module)
    except ImportError:
        from .._pip_auto import install_with_status

        if not install_with_status(package, module):
            raise ImportError(
                _(
                    "dali.hw_install_failed",
                    default="%(package)s library could not be installed.",
                    package=package,
                )
            )
        importlib.import_module(module)


def create_driver(driver_type: str = "auto", **kwargs) -> Any:
    """Create a DALI driver instance.

    Supported driver types:
      - "auto": try Tridonic USB first, fallback to daliserver
      - "tridonic": Tridonic DALI USB (USB vendor=0x17b5, product=0x0020)
      - "hasseb": Hasseb DALI Master
      - "daliserver": TCP connection to daliserver (host, port)
      - "lunatone": Lunatone LUBA RS232 (not supported by python-dali 0.16's
        synchronous API; selecting it raises an error)
      - "atxled": ATX LED SERIAL DALI HAT
    """
    gg, addr, drv = _dali_import()

    if driver_type == "tridonic":
        # python-dali 0.16: the plain TridonicDALIUSBDriver has no send();
        # the synchronous subclass is the usable one. Its constructor
        # opens the USB device, so a missing device fails here, at
        # selection time, instead of on the first command. Upstream's
        # failure for a missing device is a bare IndexError, so wrap it
        # in a clear error.
        try:
            _ensure_hw_library("pyusb", "usb")
            from dali.driver.tridonic import SyncTridonicDALIUSBDriver

            return SyncTridonicDALIUSBDriver()
        except Exception as exc:
            raise RuntimeError(
                _(
                    "dali.tridonic_unavailable",
                    default="Tridonic DALI USB is unavailable: %(error)s",
                    error=str(exc),
                )
            ) from exc
    elif driver_type == "hasseb":
        _ensure_hw_library("hidapi", "hid")
        from dali.driver.hasseb import HassebDALIUSBDriver

        return HassebDALIUSBDriver()
    elif driver_type == "daliserver":
        host = kwargs.get("host", "localhost")
        port = int(kwargs.get("port", 55825))
        from dali.driver.daliserver import DaliServer

        return DaliServer(host=host, port=port)
    elif driver_type == "lunatone":
        # python-dali 0.16 removed the synchronous LunatoneSerial driver;
        # its replacement (DriverLubaRs232) is asyncio-only and cannot be
        # driven from this synchronous send path. Fail at selection time
        # with a clear error instead of an ImportError.
        raise RuntimeError(
            _(
                "dali.lunatone_unsupported",
                default=(
                    "The Lunatone driver is not supported: python-dali 0.16 "
                    "only provides an asynchronous Lunatone driver."
                ),
            )
        )
    elif driver_type == "atxled":
        # python-dali 0.16: the usable synchronous class is
        # SyncDaliHatDriver (the old ATXLEDDALIDriver name is gone).
        _ensure_hw_library("pyserial", "serial")
        from dali.driver.atxled import SyncDaliHatDriver

        driver = SyncDaliHatDriver()
        if getattr(driver, "conn", None) is None:
            # The upstream constructor logs and swallows serial open
            # failures, leaving conn=None; fail at selection time
            # instead of crashing on the first command.
            raise RuntimeError(
                _(
                    "dali.atxled_unavailable",
                    default=(
                        "ATX LED DALI HAT is unavailable: "
                        "the serial port could not be opened."
                    ),
                )
            )
        return driver
    else:
        # auto: try Tridonic, fallback to daliserver
        try:
            _ensure_hw_library("pyusb", "usb")
            from dali.driver.tridonic import SyncTridonicDALIUSBDriver

            return SyncTridonicDALIUSBDriver()
        except Exception:
            from dali.driver.daliserver import DaliServer

            return DaliServer(
                host=kwargs.get("host", "localhost"),
                port=int(kwargs.get("port", 55825)),
            )


def send_command(driver: Any, command: Any) -> Any:
    """Send a DALI command and return the response."""
    if hasattr(driver, "send"):
        return driver.send(command)
    raise RuntimeError(_("dali.no_send", default="Driver does not support send()"))
