from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import Any

from .modbus_shared import close_client, create_client
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

BUSY_LABEL = True
STATUS_LABEL = "tool:modbus_read"

_TOOL_LEVEL = 1

_REGISTER_TYPES = [
    "holding",  # Holding Registers (function code 0x03)
    "input",  # Input Registers (function code 0x04)
    "coil",  # Coils (function code 0x01)
    "discrete",  # Discrete Inputs (function code 0x02)
]

TOOL_SPEC: dict[str, Any] = {
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "type": "function",
    "x_parallel_safe": True,
    "function": {
        "name": "modbus_read",
        "description": _(
            "tool.description",
            default=(
                "Read Modbus TCP registers from a device. "
                "Supports holding registers, input registers, coils, and discrete inputs."
            ),
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "modbus read",
                "modbus_read",
                "modbus",
                "MODBUS",
                "registers",
                "supports",
            ],
        ),
        "x_search_terms_en": [
            "modbus read",
            "modbus_read",
            "modbus",
            "MODBUS",
            "registers",
            "supports",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "ip": {
                    "type": "string",
                    "description": _(
                        "param.ip.description",
                        default="Target device IPv4 address.",
                    ),
                },
                "port": {
                    "type": "integer",
                    "default": 502,
                    "description": _(
                        "param.port.description",
                        default="Modbus TCP port (default: 502).",
                    ),
                },
                "unit": {
                    "type": "integer",
                    "default": 1,
                    "minimum": 1,
                    "maximum": 247,
                    "description": _(
                        "param.unit.description",
                        default="Modbus unit ID (default: 1).",
                    ),
                },
                "type": {
                    "type": "string",
                    "enum": _REGISTER_TYPES,
                    "default": "holding",
                    "description": _(
                        "param.type.description",
                        default="Register type: holding, input, coil, or discrete.",
                    ),
                },
                "address": {
                    "type": "integer",
                    "minimum": 0,
                    "default": 0,
                    "description": _(
                        "param.address.description",
                        default="Starting register address (0-based).",
                    ),
                },
                "count": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 125,
                    "default": 1,
                    "description": _(
                        "param.count.description",
                        default="Number of registers to read (max 125 for holding/input, 2000 for coils/discrete).",
                    ),
                },
                "timeout": {
                    "type": "integer",
                    "default": 5,
                    "minimum": 1,
                    "description": _(
                        "param.timeout.description",
                        default="Timeout in seconds.",
                    ),
                },
            },
            "required": ["ip"],
            "additionalProperties": False,
        },
    },
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _format_text(payload: dict[str, Any]) -> str:
    if not payload.get("ok"):
        return f"Error: {payload.get('error', 'unknown')}"
    lines = [
        _(
            "msg.summary",
            default="Modbus read: {ip} type={t} addr={addr} count={count}",
            ip=payload.get("target", {}).get("ip", "?"),
            t=payload.get("target", {}).get("type", "?"),
            addr=payload.get("target", {}).get("address", "?"),
            count=len(payload.get("values", [])),
        )
    ]
    values = payload.get("values", [])
    for i, v in enumerate(values):
        lines.append(f"  [{payload.get('target', {}).get('address', 0) + i}] = {v}")
    return "\n".join(lines).strip()


def _run_tool_impl(args: dict[str, Any]) -> str:
    ip = str(args.get("ip") or "").strip()
    port = int(args.get("port", 502))
    unit = int(args.get("unit", 1))
    reg_type = str(args.get("type") or "holding").strip().lower()
    address = int(args.get("address", 0))
    count = min(int(args.get("count", 1)), 125)
    timeout = int(args.get("timeout", 5))

    if not ip:
        return make_std_response(
            False,
            _("err.ip_required", default="ip is required."),
            status="invalid_args",
        )

    if reg_type not in _REGISTER_TYPES:
        return make_std_response(
            False,
            _(
                "err.invalid_type",
                default="Invalid type. Valid: {types}.",
                types=", ".join(_REGISTER_TYPES),
            ),
            status="invalid_args",
        )

    start_time = time.monotonic()
    client = None
    try:
        client = create_client(ip, port, timeout)

        values: list[Any] = []
        if reg_type == "holding":
            rr = client.read_holding_registers(address, count=count, device_id=unit)
            if rr is None or hasattr(rr, "isError") and rr.isError():
                raise RuntimeError(f"Read holding registers failed: {rr}")
            values = list(rr.registers)
        elif reg_type == "input":
            rr = client.read_input_registers(address, count=count, device_id=unit)
            if rr is None or hasattr(rr, "isError") and rr.isError():
                raise RuntimeError(f"Read input registers failed: {rr}")
            values = list(rr.registers)
        elif reg_type == "coil":
            rr = client.read_coils(address, count=count, device_id=unit)
            if rr is None or hasattr(rr, "isError") and rr.isError():
                raise RuntimeError(f"Read coils failed: {rr}")
            values = [bool(rr.bits[i]) for i in range(min(count, len(rr.bits)))]
        elif reg_type == "discrete":
            rr = client.read_discrete_inputs(address, count=count, device_id=unit)
            if rr is None or hasattr(rr, "isError") and rr.isError():
                raise RuntimeError(f"Read discrete inputs failed: {rr}")
            values = [bool(rr.bits[i]) for i in range(min(count, len(rr.bits)))]

        payload = {
            "ok": True,
            "values": values,
            "target": {
                "ip": ip,
                "port": port,
                "unit": unit,
                "type": reg_type,
                "address": address,
                "count": count,
            },
            "elapsed_ms": int((time.monotonic() - start_time) * 1000),
        }
        return json.dumps(payload, ensure_ascii=False)

    except Exception as exc:
        err_payload = {
            "ok": False,
            "error": str(exc),
            "target": {
                "ip": ip,
                "port": port,
                "unit": unit,
                "type": reg_type,
                "address": address,
            },
            "elapsed_ms": int((time.monotonic() - start_time) * 1000),
        }
        return json.dumps(err_payload, ensure_ascii=False)
    finally:
        if client is not None:
            close_client(client)


def run_tool(args: dict[str, Any]) -> str:
    """Tool boundary: convert the implementation's payload to the envelope.

    _run_tool_impl returns the tool's JSON payload (an "ok" flag, an
    optional error, and result fields). The first line of the text
    rendering becomes the envelope summary; a dict error's code
    invalid_argument maps to the args outcome and timeout to tout.
    """
    raw = _run_tool_impl(args)
    payload = json.loads(raw)
    if "ok" in payload and "msg" in payload:
        # A validation return already in envelope form passes through.
        return raw
    data = {key: value for key, value in payload.items() if key not in ("ok", "error")}
    if payload.get("ok"):
        return make_std_response(True, _format_text(payload).splitlines()[0], data)
    error = payload.get("error")
    message = ""
    code = ""
    if isinstance(error, dict):
        message = str(error.get("message") or "")
        code = str(error.get("code") or "")
    elif error is not None:
        message = str(error)
    status = None
    if code == "invalid_argument":
        status = "invalid_args"
    elif code == "timeout":
        status = "timeout"
    if isinstance(error, dict):
        # Keep the structured error (code, detail) in the payload; only
        # its message is promoted to the envelope summary.
        data = {**data, "error": error}
    return make_std_response(False, message or "error", data, status=status)
