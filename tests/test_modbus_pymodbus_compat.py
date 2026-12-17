from __future__ import annotations

import json
import socket
from typing import Any
from unittest.mock import MagicMock

import pytest

from uagent.tools import (
    modbus_monitor_tool,
    modbus_read_tool,
    modbus_scan_tool,
    modbus_write_tool,
)

# pymodbus 3.16 sync client signatures:
#   read_*(address, *, count=1, device_id=1, ...)
#   write_register(address, value, *, device_id=1, ...)
#   write_registers(address, values, *, device_id=1, ...)
#   write_coil(address, value, *, device_id=1, ...)
# ``count`` is keyword-only and the old ``unit`` argument was renamed to
# ``device_id``. These tests pin the calling convention with a mock client so
# they run without pymodbus installed and fail if a call site regresses to
# the pre-3.x form (positional count / unit=).

_READ_CASES = [
    ("holding", "read_holding_registers", {"registers": [10, 20]}, [10, 20]),
    ("input", "read_input_registers", {"registers": [30, 40]}, [30, 40]),
    ("coil", "read_coils", {"bits": [True, False, True]}, [True, False]),
    ("discrete", "read_discrete_inputs", {"bits": [False, True, False]}, [False, True]),
]


def _response(**attrs: Any) -> MagicMock:
    """Fake pymodbus response: not an error, carrying the given attributes."""
    resp = MagicMock()
    resp.isError.return_value = False
    for name, value in attrs.items():
        setattr(resp, name, value)
    return resp


def _patch_client(monkeypatch: pytest.MonkeyPatch, module: Any, client: Any) -> None:
    monkeypatch.setattr(module, "create_client", lambda ip, port, timeout: client)
    monkeypatch.setattr(module, "close_client", lambda client: None)


@pytest.mark.parametrize("reg_type,method,resp_attrs,expected", _READ_CASES)
def test_read_tool_uses_count_and_device_id_keywords(
    monkeypatch: pytest.MonkeyPatch,
    reg_type: str,
    method: str,
    resp_attrs: dict[str, Any],
    expected: list[Any],
) -> None:
    client = MagicMock()
    getattr(client, method).return_value = _response(**resp_attrs)
    _patch_client(monkeypatch, modbus_read_tool, client)

    payload = json.loads(
        modbus_read_tool._run_tool_impl(
            {
                "ip": "192.0.2.10",
                "unit": 7,
                "type": reg_type,
                "address": 100,
                "count": 2,
            }
        )
    )

    assert payload["ok"] is True
    assert payload["values"] == expected
    call = getattr(client, method).call_args
    assert call.args == (100,)
    assert call.kwargs == {"count": 2, "device_id": 7}


@pytest.mark.parametrize("reg_type,method,resp_attrs,expected", _READ_CASES)
def test_monitor_do_read_uses_count_and_device_id_keywords(
    reg_type: str,
    method: str,
    resp_attrs: dict[str, Any],
    expected: list[Any],
) -> None:
    client = MagicMock()
    getattr(client, method).return_value = _response(**resp_attrs)

    result = modbus_monitor_tool._do_read(client, reg_type, 100, 2, 7)

    assert result == expected
    call = getattr(client, method).call_args
    assert call.args == (100,)
    assert call.kwargs == {"count": 2, "device_id": 7}


def test_write_tool_single_register_uses_device_id_keyword(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = MagicMock()
    client.write_register.return_value = _response()
    _patch_client(monkeypatch, modbus_write_tool, client)

    payload = json.loads(
        modbus_write_tool._run_tool_impl(
            {
                "ip": "192.0.2.10",
                "unit": 7,
                "type": "holding",
                "address": 100,
                "values": "42",
            }
        )
    )

    assert payload["ok"] is True
    call = client.write_register.call_args
    assert call.args == (100, 42)
    assert call.kwargs == {"device_id": 7}


def test_write_tool_multiple_registers_uses_device_id_keyword(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = MagicMock()
    client.write_registers.return_value = _response()
    _patch_client(monkeypatch, modbus_write_tool, client)

    payload = json.loads(
        modbus_write_tool._run_tool_impl(
            {
                "ip": "192.0.2.10",
                "unit": 7,
                "type": "holding",
                "address": 100,
                "values": "1,2,3",
            }
        )
    )

    assert payload["ok"] is True
    call = client.write_registers.call_args
    assert call.args == (100, [1, 2, 3])
    assert call.kwargs == {"device_id": 7}


def test_write_tool_coil_uses_device_id_keyword(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = MagicMock()
    client.write_coil.return_value = _response()
    _patch_client(monkeypatch, modbus_write_tool, client)

    payload = json.loads(
        modbus_write_tool._run_tool_impl(
            {
                "ip": "192.0.2.10",
                "unit": 7,
                "type": "coil",
                "address": 100,
                "values": "on",
            }
        )
    )

    assert payload["ok"] is True
    call = client.write_coil.call_args
    assert call.args == (100, True)
    assert call.kwargs == {"device_id": 7}


def test_scan_tool_uses_count_and_device_id_keywords(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = MagicMock()
    client.connect.return_value = True
    client.read_holding_registers.return_value = _response(registers=[1234])
    monkeypatch.setattr(
        modbus_scan_tool, "_modbus_import", lambda: lambda *a, **k: client
    )
    monkeypatch.setattr(
        socket, "create_connection", lambda addr, timeout=None: MagicMock()
    )

    payload = json.loads(
        modbus_scan_tool._run_tool_impl(
            {"ip_range": "192.0.2.10", "unit_start": 3, "unit_end": 3}
        )
    )

    assert payload["ok"] is True
    assert payload["count"] == 1
    call = client.read_holding_registers.call_args
    assert call.args == (0,)
    assert call.kwargs == {"count": 1, "device_id": 3}
