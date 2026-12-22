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

    The driver modules are re-imported with stub hardware libraries
    (pyusb, hidapi, pyserial) in sys.modules so the tests never touch
    real hardware; the originals are restored afterwards.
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


def _block_library(monkeypatch: pytest.MonkeyPatch, module: str) -> types.ModuleType:
    """Make ``import <module>`` fail as if the library were not installed.

    Returns the stub the fixture installed so a fake installer can put
    it back, simulating a successful pip install.
    """
    stub = sys.modules[module]
    assert isinstance(stub, types.ModuleType)
    monkeypatch.setitem(sys.modules, module, None)  # type: ignore[arg-type]
    return stub


def _fake_installer(
    monkeypatch: pytest.MonkeyPatch,
    calls: list[tuple[str, str]],
    restored: dict[str, types.ModuleType],
    result: bool = True,
) -> Any:
    """Stand-in for _pip_auto.install_with_status; never runs pip."""

    def _install(package: str, module: str | None = None, **kwargs: Any) -> bool:
        calls.append((package, module or ""))
        if result:
            for name, stub in restored.items():
                monkeypatch.setitem(sys.modules, name, stub)
        return result

    return _install


def test_tridonic_auto_installs_missing_pyusb(
    dali_hw: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    # pyusb missing: selection must auto-install it (module "usb") and
    # then construct the driver.
    stub = _block_library(monkeypatch, "usb")
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "uagent._pip_auto.install_with_status",
        _fake_installer(monkeypatch, calls, {"usb": stub}),
    )
    monkeypatch.setattr(
        dali_hw.modules["dali.driver.tridonic"], "USBBackend", _FakeUSBBackend
    )
    driver = create_driver("tridonic")
    assert calls == [("pyusb", "usb")]
    assert type(driver).__name__ == "SyncTridonicDALIUSBDriver"


def test_hasseb_auto_installs_missing_hidapi(
    dali_hw: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub = _block_library(monkeypatch, "hid")
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "uagent._pip_auto.install_with_status",
        _fake_installer(monkeypatch, calls, {"hid": stub}),
    )
    driver = create_driver("hasseb")
    assert calls == [("hidapi", "hid")]
    assert type(driver).__name__ == "HassebDALIUSBDriver"


def test_atxled_auto_installs_missing_pyserial(
    dali_hw: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub = _block_library(monkeypatch, "serial")
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "uagent._pip_auto.install_with_status",
        _fake_installer(monkeypatch, calls, {"serial": stub}),
    )
    driver = create_driver("atxled")
    assert calls == [("pyserial", "serial")]
    assert type(driver).__name__ == "SyncDaliHatDriver"


def test_tridonic_failed_auto_install_keeps_selection_error(
    dali_hw: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A failed auto-install must still fail at selection time with the
    # clear Tridonic error, not return an unusable driver.
    _block_library(monkeypatch, "usb")
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "uagent._pip_auto.install_with_status",
        _fake_installer(monkeypatch, calls, {}, result=False),
    )
    with pytest.raises(RuntimeError, match="Tridonic DALI USB is unavailable"):
        create_driver("tridonic")
    assert calls == [("pyusb", "usb")]


def test_hasseb_failed_auto_install_keeps_selection_error(
    dali_hw: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _block_library(monkeypatch, "hid")
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "uagent._pip_auto.install_with_status",
        _fake_installer(monkeypatch, calls, {}, result=False),
    )
    with pytest.raises(ImportError, match="hidapi library could not be installed"):
        create_driver("hasseb")
    assert calls == [("hidapi", "hid")]
