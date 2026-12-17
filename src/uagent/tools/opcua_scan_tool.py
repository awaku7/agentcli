from __future__ import annotations

import json
import socket
import time
from datetime import datetime, timezone
from typing import Any

from .i18n_helper import make_tool_translator
from .response_util import make_std_response
from .opcua_shared import _asyncua_import

_ = make_tool_translator(__file__)

BUSY_LABEL = True
STATUS_LABEL = "tool:opcua_scan"

_DEFAULT_PORT = 4840
_DEFAULT_TIMEOUT = 3

TOOL_SPEC: dict[str, Any] = {
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "type": "function",
    "x_parallel_safe": True,
    "function": {
        "name": "opcua_scan",
        "description": _(
            "tool.description",
            default=(
                "Discover OPC UA servers on the local network. "
                "Probes IP addresses on the default OPC UA port (4840) "
                "and attempts to connect and read the server's endpoint info."
            ),
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "opcua scan",
                "opcua_scan",
                "opcua",
                "OPCUA",
                "discover",
                "servers",
                "local",
                "network",
            ],
        ),
        "x_search_terms_en": [
            "opcua scan",
            "opcua_scan",
            "opcua",
            "OPCUA",
            "discover",
            "servers",
            "local",
            "network",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "ip_range": {
                    "type": "string",
                    "description": _(
                        "param.ip_range.description",
                        default="IP range (e.g. '192.168.1.1-254' or '192.168.1.0/24').",
                    ),
                },
                "port": {
                    "type": "integer",
                    "default": _DEFAULT_PORT,
                    "description": _(
                        "param.port.description",
                        default="OPC UA port (default: 4840).",
                    ),
                },
                "timeout": {
                    "type": "integer",
                    "default": _DEFAULT_TIMEOUT,
                    "minimum": 1,
                    "description": _(
                        "param.timeout.description",
                        default="Timeout per connection (seconds).",
                    ),
                },
            },
            "additionalProperties": False,
        },
    },
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _parse_ip_range(text: str) -> list[str]:
    text = text.strip()
    ips: list[str] = []
    if "/" in text:
        try:
            import ipaddress

            for host in ipaddress.ip_network(text, strict=False).hosts():
                ips.append(str(host))
            return ips
        except Exception:
            pass
    if "-" in text:
        parts = text.rsplit(".", 1)
        if len(parts) == 2:
            base = parts[0]
            range_part = parts[1]
            if "-" in range_part:
                try:
                    start_s, end_s = range_part.split("-", 1)
                    for i in range(int(start_s.strip()), int(end_s.strip()) + 1):
                        ips.append(f"{base}.{i}")
                    return ips
                except Exception:
                    pass
    try:
        socket.inet_aton(text)
        ips.append(text)
    except Exception:
        pass
    return ips


def _probe_ip(ip: str, port: int, timeout: int) -> dict[str, Any] | None:
    """Try to connect to an OPC UA endpoint and get server info."""
    import asyncio

    try:
        Client, ua = _asyncua_import()
    except Exception:
        return None

    async def _try():
        try:
            c = Client(f"opc.tcp://{ip}:{port}", timeout=timeout)
            await c.connect()
            try:
                node_id = ua.NodeId(ua.ObjectIds.Server_ServerStatus_BuildInfo)
                node = c.get_node(node_id)
                bi = await node.read_value()
                return {"build_info": str(bi)}
            except Exception:
                return {"discovered": True}
            finally:
                await c.disconnect()
        except Exception:
            return None

    try:
        return asyncio.run(_try())
    except Exception:
        return None


def _format_text(payload: dict[str, Any]) -> str:
    servers = payload.get("servers") or []
    lines = [
        _(
            "msg.summary",
            default="OPC UA scan: {count} server(s) found in {ms} ms.",
            count=len(servers),
            ms=payload.get("elapsed_ms", 0),
        )
    ]
    if not servers:
        lines.append(_("msg.no_servers", default="No OPC UA servers were found."))
        return "\n".join(lines).strip()
    for idx, s in enumerate(servers, 1):
        lines.append(f"[{idx}] {s.get('url')}")
        if s.get("build_info"):
            lines.append(f"  build: {s.get('build_info')[:80]}")
    return "\n".join(lines).strip()


def _run_tool_impl(args: dict[str, Any]) -> str:
    ip_range = str(args.get("ip_range") or "").strip()
    port = int(args.get("port", _DEFAULT_PORT))
    timeout = int(args.get("timeout", _DEFAULT_TIMEOUT))

    if not ip_range:
        err = _(
            "err.ip_range_required",
            default="ip_range is required (e.g. '192.168.1.1-254').",
        )
        return make_std_response(False, err, status="invalid_args")

    ips = _parse_ip_range(ip_range)
    if not ips:
        err = _(
            "err.invalid_ip_range",
            default="Could not parse ip_range: {text}",
            text=ip_range,
        )
        return make_std_response(False, err, status="invalid_args")

    start_time = time.monotonic()
    servers: list[dict[str, Any]] = []

    for ip in ips:
        try:
            # TCP port check first (fast)
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(timeout)
            result = sock.connect_ex((ip, port))
            sock.close()
            if result != 0:
                continue
        except Exception:
            continue

        info = _probe_ip(ip, port, timeout)
        if info is not None:
            servers.append(
                {
                    "url": f"opc.tcp://{ip}:{port}",
                    "ip": ip,
                    "port": port,
                    "build_info": info.get("build_info"),
                    "last_seen": _now_iso(),
                }
            )

    payload = {
        "ok": True,
        "count": len(servers),
        "servers": servers,
        "ip_range": ip_range,
        "ips_scanned": len(ips),
        "elapsed_ms": int((time.monotonic() - start_time) * 1000),
    }
    return json.dumps(payload, ensure_ascii=False)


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
