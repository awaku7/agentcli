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
STATUS_LABEL = "tool:modbus_write"

_TOOL_LEVEL = 1

_WRITE_TYPES = [
    "holding",  # Write Single/Multiple Register (0x06/0x10)
    "coil",  # Write Single Coil (0x05)
]

TOOL_SPEC: dict[str, Any] = {
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "type": "function",
    "x_parallel_safe": True,
    "function": {
        "name": "modbus_write",
        "description": _(
            "tool.description",
            default=(
                "Write values to a Modbus TCP device. "
                "Supports holding registers (single/multiple) and coils."
            ),
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "modbus write",
                "modbus_write",
                "modbus",
                "MODBUS",
                "values",
                "supports",
            ],
        ),
        "x_search_terms_en": [
            "modbus write",
            "modbus_write",
            "modbus",
            "MODBUS",
            "values",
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
                    "enum": _WRITE_TYPES,
                    "default": "holding",
                    "description": _(
                        "param.type.description",
                        default="Register type: holding or coil.",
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
                "values": {
                    "type": "string",
                    "description": _(
                        "param.values.description",
                        default=(
                            "Values to write. "
                            "For holding registers: comma-separated integers (e.g. '100,200,300'). "
                            "For coils: 'on'/'off' or '1'/'0'."
                        ),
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
            "required": ["ip", "values"],
            "additionalProperties": False,
        },
    },
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _format_text(payload: dict[str, Any]) -> str:
    if not payload.get("ok"):
        return f"Error: {payload.get('error', 'unknown')}"
    return _(
        "msg.summary",
        default="Modbus write: {ip} type={t} addr={addr} = {vals}",
        ip=payload.get("target", {}).get("ip", "?"),
        t=payload.get("target", {}).get("type", "?"),
        addr=payload.get("target", {}).get("address", "?"),
        vals=payload.get("values_written", ""),
    )


def _run_tool_impl(args: dict[str, Any]) -> str:
    ip = str(args.get("ip") or "").strip()
    port = int(args.get("port", 502))
    unit = int(args.get("unit", 1))
    write_type = str(args.get("type") or "holding").strip().lower()
    address = int(args.get("address", 0))
    values_raw = str(args.get("values") or "").strip()
    timeout = int(args.get("timeout", 5))

    if not ip:
        return make_std_response(
            False,
            _("err.ip_required", default="ip is required."),
            status="invalid_args",
        )

    if not values_raw:
        return make_std_response(
            False,
            _("err.values_required", default="values is required."),
            status="invalid_args",
        )

    if write_type not in _WRITE_TYPES:
        return make_std_response(
            False,
            _(
                "err.invalid_type",
                default="Invalid type. Valid: {types}.",
                types=", ".join(_WRITE_TYPES),
            ),
            status="invalid_args",
        )

    start_time = time.monotonic()
    client = None
    try:
        client = create_client(ip, port, timeout)

        result_str = values_raw
        if write_type == "holding":
            parts = [int(x.strip()) for x in values_raw.split(",") if x.strip()]
            if len(parts) == 1:
                rr = client.write_register(address, parts[0], device_id=unit)
            else:
                rr = client.write_registers(address, parts, device_id=unit)
            if rr is None or hasattr(rr, "isError") and rr.isError():
                raise RuntimeError(f"Write holding registers failed: {rr}")
        elif write_type == "coil":
            val = values_raw.strip().lower() in ("1", "true", "on", "active")
            rr = client.write_coil(address, val, device_id=unit)
            if rr is None or hasattr(rr, "isError") and rr.isError():
                raise RuntimeError(f"Write coil failed: {rr}")
            result_str = "on" if val else "off"

        payload = {
            "ok": True,
            "values_written": result_str,
            "target": {
                "ip": ip,
                "port": port,
                "unit": unit,
                "type": write_type,
                "address": address,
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
                "type": write_type,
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
