from __future__ import annotations

import importlib
import sys
import types
from typing import Any

import pytest

# These tests pin the driver classes against the real python-dali 0.16
# API; skip the whole file when python-dali is not installed.
pytest.importorskip("dali")

from uagent.tools.dali_shared import _dali_import, create_driver, send_command

_DRIVER_MODULES = (
    "dali.driver.usb",
    "dali.driver.tridonic",
    "dali.driver.hasseb",
    "dali.driver.atxled",
)


class _FakeUSBBackend:
    """Transport stand-in for the Tridonic USB backend.

    Answers every read with a USB-direction response frame carrying the
    byte 0x7F, so a query command returns a response with value 0x7F.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.written: list[bytes] = []

    def write(self, data: bytes) -> None:
        self.written.append(data)

    def read(self, timeout: Any = None) -> bytes:
        return bytes([0x12, 0x72, 0, 0, 0, 0x7F, 0, 0, 0]) + bytes(55)

    def close(self) -> None:
        pass


class _FakeHidDevice:
    def open(self, vendor: int, product: int) -> int:
        return 0

    def open_path(self, path: bytes) -> int:
        return 0

    def close(self) -> None:
        pass


class _FakeSerial:
    """Serial-port stand-in for the ATX LED HAT.

    Replies to every read with the HAT's "J" response line carrying the
    byte 0x7F. Set ``fail_open`` to simulate an unopenable port.
    """

    fail_open = False

    def __init__(self, port: Any = None, **kwargs: Any) -> None:
        if type(self).fail_open:
            raise OSError(f"could not open port {port}")
        self.port = port
        self.written: list[bytes] = []

    def write(self, data: bytes) -> int:
        self.written.append(data)
        return len(data)

    def read_until(self, terminator: bytes = b"\n") -> bytes:
        return b"J7F\n"

    def close(self) -> None:
        pass


def _usb_stub() -> types.ModuleType:
    usb = types.ModuleType("usb")
    core = types.ModuleType("usb.core")

    class USBError(Exception):
        pass

    core.USBError = USBError  # type: ignore[attr-defined]
    core.find = lambda find_all=False, **kwargs: iter(())  # type: ignore[attr-defined]
    util = types.ModuleType("usb.util")
    util.claim_interface = lambda device, interface: None  # type: ignore[attr-defined]
    util.find_descriptor = lambda intf, custom_match=None: object()  # type: ignore[attr-defined]
    usb.core = core  # type: ignore[attr-defined]
    usb.util = util  # type: ignore[attr-defined]
    return usb


def _hid_stub() -> types.ModuleType:
    hid = types.ModuleType("hid")
    hid.device = _FakeHidDevice  # type: ignore[attr-defined]
    hid.enumerate = lambda vendor, product: []  # type: ignore[attr-defined]
    return hid


def _serial_stub() -> types.ModuleType:
    serial = types.ModuleType("serial")
    serial.PARITY_NONE = "N"  # type: ignore[attr-defined]
    serial.STOPBITS_ONE = 1  # type: ignore[attr-defined]
    serial.EIGHTBITS = 8  # type: ignore[attr-defined]
    serial.Serial = _FakeSerial  # type: ignore[attr-defined]
    return serial


@pytest.fixture
def dali_hw(monkeypatch: pytest.MonkeyPatch) -> types.SimpleNamespace:
    """Rebind the python-dali driver modules to stub hardware libraries.

    The hardware libraries (pyusb, hidapi, pyserial) are not declared
    dependencies, so the driver modules are re-imported with stub
    modules in sys.modules; the originals are restored afterwards.
    """
    usb = _usb_stub()
    monkeypatch.setitem(sys.modules, "usb", usb)
    monkeypatch.setitem(sys.modules, "usb.core", usb.core)
    monkeypatch.setitem(sys.modules, "usb.util", usb.util)
    monkeypatch.setitem(sys.modules, "hid", _hid_stub())
    monkeypatch.setitem(sys.modules, "serial", _serial_stub())

    pkg = importlib.import_module("dali.driver")
    saved_modules: dict[str, Any] = {}
    saved_attrs: dict[str, Any] = {}
    for name in _DRIVER_MODULES:
        if name in sys.modules:
            saved_modules[name] = sys.modules.pop(name)
        attr = name.rsplit(".", 1)[1]
        if hasattr(pkg, attr):
            saved_attrs[attr] = getattr(pkg, attr)
    modules = {name: importlib.import_module(name) for name in _DRIVER_MODULES}
    try:
        yield types.SimpleNamespace(modules=modules)
    finally:
        for name in _DRIVER_MODULES:
            sys.modules.pop(name, None)
            attr = name.rsplit(".", 1)[1]
            if attr in saved_attrs:
                setattr(pkg, attr, saved_attrs[attr])
            elif hasattr(pkg, attr):
                delattr(pkg, attr)
        sys.modules.update(saved_modules)


def _query_actual_level() -> Any:
    gg, addr, _drv = _dali_import()
    return gg.QueryActualLevel(addr.GearShort(0))


def test_tridonic_driver_constructs_and_sends(
    dali_hw: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    # python-dali 0.16: only the Sync subclass has a usable send().
    monkeypatch.setattr(
        dali_hw.modules["dali.driver.tridonic"], "USBBackend", _FakeUSBBackend
    )
    driver = create_driver("tridonic")
    assert type(driver).__name__ == "SyncTridonicDALIUSBDriver"
    response = send_command(driver, _query_actual_level())
    assert response is not None
    assert response.value == 0x7F


def test_tridonic_without_device_fails_at_selection(
    dali_hw: types.SimpleNamespace,
) -> None:
    # The stub USB layer finds no device; selection must fail loudly
    # here instead of returning a driver that cannot send.
    with pytest.raises(RuntimeError, match="Tridonic DALI USB is unavailable"):
        create_driver("tridonic")


def test_hasseb_driver_constructs_with_send(dali_hw: types.SimpleNamespace) -> None:
    driver = create_driver("hasseb")
    assert type(driver).__name__ == "HassebDALIUSBDriver"
    assert callable(getattr(driver, "send", None))


def test_daliserver_driver_constructs() -> None:
    driver = create_driver("daliserver", host="127.0.0.1", port=55825)
    assert type(driver).__name__ == "DaliServer"
    assert callable(getattr(driver, "send", None))


def test_lunatone_fails_with_clear_error() -> None:
    # python-dali 0.16 removed the synchronous LunatoneSerial driver;
    # selection must fail with a clear error, not an ImportError.
    with pytest.raises(RuntimeError, match="Lunatone driver is not supported"):
        create_driver("lunatone", port="/dev/ttyUSB0")


def test_atxled_driver_constructs_and_sends(dali_hw: types.SimpleNamespace) -> None:
    # python-dali 0.16: the usable class is SyncDaliHatDriver.
    driver = create_driver("atxled")
    assert type(driver).__name__ == "SyncDaliHatDriver"
    response = send_command(driver, _query_actual_level())
    assert response is not None
    assert response.value == 0x7F


def test_atxled_unopenable_port_fails_at_selection(
    dali_hw: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The upstream constructor swallows serial open failures and leaves
    # conn=None; selection must fail loudly instead.
    monkeypatch.setattr(_FakeSerial, "fail_open", True)
    with pytest.raises(RuntimeError, match="ATX LED DALI HAT is unavailable"):
        create_driver("atxled")


def test_auto_prefers_working_tridonic(
    dali_hw: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        dali_hw.modules["dali.driver.tridonic"], "USBBackend", _FakeUSBBackend
    )
    driver = create_driver("auto")
    assert type(driver).__name__ == "SyncTridonicDALIUSBDriver"
    assert callable(getattr(driver, "send", None))


def test_auto_falls_back_to_daliserver(dali_hw: types.SimpleNamespace) -> None:
    # With no Tridonic device present, "auto" must land on a working
    # driver, never on the send-less plain Tridonic class.
    driver = create_driver("auto")
    assert type(driver).__name__ == "DaliServer"
    assert callable(getattr(driver, "send", None))
