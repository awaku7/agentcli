from __future__ import annotations

import json
import socket
import time
import random
import struct
from datetime import datetime, timezone
from typing import Any

from .echonet_cache_shared import cache_get, cache_set
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

BUSY_LABEL = True
STATUS_LABEL = "tool:echonet_node_status"

_DEFAULT_TIMEOUT = 4
_DEFAULT_LIMIT = 50
_CACHE_TTL_SECONDS = 10
_DEFAULT_USER_EOJ = bytes.fromhex("05FF01")
_NODE_PROFILE_EOJ = bytes.fromhex("0EF001")

_EPC_NAMES = {
    0x80: "operation_status",
    0x81: "installation_location",
    0x82: "standard_version_information",
    0x83: "identification_number",
    0x8A: "manufacturer_code",
    0x8B: "product_code",
    0x8C: "property_map",
    0x9D: "set_property_map",
    0x9E: "get_property_map",
    0x9F: "inf_property_map",
    0xD5: "self_node_instance_list_s",
    0xD6: "self_node_class_list_s",
    0xD7: "self_node_instance_list",
}

TOOL_SPEC: dict[str, Any] = {
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "type": "function",
    "x_parallel_safe": True,
    "function": {
        "name": "echonet_node_status",
        "description": _(
            "tool.description",
            default=(
                "Read the status of an ECHONET Lite node on the local network and return a JSON or text summary."
            ),
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "echonet node status",
                "echonet_node_status",
                "echonet",
                "ECHONET",
            ],
        ),
        "x_search_terms_en": [
            "echonet node status",
            "echonet_node_status",
            "echonet",
            "ECHONET",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "ip": {
                    "type": "string",
                    "description": _(
                        "param.ip.description",
                        default="Target node IPv4 address.",
                    ),
                },
                "eoj": {
                    "type": "string",
                    "description": _(
                        "param.eoj.description",
                        default=("Target EOJ (default: node profile)."),
                    ),
                },
                "obj": {
                    "type": "string",
                    "description": _(
                        "param.obj.description",
                        default=("Object code filter (e.g. '0130')."),
                    ),
                },
                "timeout": {
                    "type": "integer",
                    "default": _DEFAULT_TIMEOUT,
                    "minimum": 1,
                    "description": _(
                        "param.timeout.description",
                        default="Timeout (seconds).",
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


def _normalize_int(value: Any, default: int, minimum: int = 1) -> int:
    try:
        result = int(value)
    except Exception:
        result = default
    if result < minimum:
        result = default if default >= minimum else minimum
    return result


def _is_ipv4_address(value: str) -> bool:
    try:
        socket.inet_aton(value)
        return value.count(".") == 3
    except Exception:
        return False


def _normalize_eoj(text: str | None) -> str | None:
    if text is None:
        return None
    raw = str(text).strip()
    if not raw:
        return None
    raw = raw.replace("0x", "").replace("0X", "")
    for sep in (" ", ":", "-", "."):
        raw = raw.replace(sep, "")
    raw = raw.upper()
    if len(raw) != 6:
        return None
    try:
        bytes.fromhex(raw)
    except Exception:
        return None
    return raw


def _eoj_bytes(text: str | None) -> bytes | None:
    normalized = _normalize_eoj(text)
    if normalized is None:
        return None
    return bytes.fromhex(normalized)


def _normalize_object_code(text: str | None) -> str | None:
    if text is None:
        return None
    raw = str(text).strip()
    if not raw:
        return None
    raw = raw.replace("0x", "").replace("0X", "")
    for sep in (" ", ":", "-", "."):
        raw = raw.replace(sep, "")
    raw = raw.upper()
    if len(raw) != 4:
        return None
    try:
        bytes.fromhex(raw)
    except Exception:
        return None
    return raw


def _property_value(epc: int, edt: bytes) -> tuple[Any, str]:
    if epc in {0xD5, 0xD6, 0xD7}:
        return _decode_eoj_list(edt), "eoj_list"
    if not edt:
        return None, "empty"
    if len(edt) == 1:
        return edt[0], "uint8"
    if len(edt) == 2:
        return int.from_bytes(edt, "big"), "uint16"
    if len(edt) == 3:
        return int.from_bytes(edt, "big"), "uint24"
    if len(edt) == 4:
        return int.from_bytes(edt, "big"), "uint32"
    return edt.hex().upper(), "hex"


def _decode_eoj_list(data: bytes) -> list[str]:
    if not data:
        return []
    items: list[str] = []
    for start in range(0, len(data) - (len(data) % 3), 3):
        chunk = data[start : start + 3]
        if len(chunk) == 3:
            items.append(chunk.hex().upper())
    return items


def _build_get_request(
    target_eoj: bytes, epcs: list[int], tid: int | None = None
) -> bytes:
    tid_bytes = (
        struct.pack(">H", tid & 0xFFFF)
        if tid is not None
        else struct.pack(">H", random.randint(1, 0xFFFF))
    )
    props: list[bytes] = []
    for epc in epcs:
        props.append(bytes([epc & 0xFF, 0x00]))
    return b"".join(
        [
            b"\x10\x81",
            tid_bytes,
            _DEFAULT_USER_EOJ,
            target_eoj,
            b"\x62",
            bytes([len(props)]),
            *props,
        ]
    )


def _parse_frame(raw: bytes) -> dict[str, Any] | None:
    if len(raw) < 12:
        return None
    if raw[0] != 0x10 or raw[1] != 0x81:
        return None

    seoj = raw[4:7].hex().upper()
    deoj = raw[7:10].hex().upper()
    esv = raw[10]
    opc = raw[11]
    idx = 12
    properties: list[dict[str, Any]] = []
    for _ in range(opc):
        if idx + 2 > len(raw):
            break
        epc = raw[idx]
        pdc = raw[idx + 1]
        idx += 2
        edt = raw[idx : idx + pdc]
        idx += pdc
        value, fmt = _property_value(epc, edt)
        properties.append(
            {
                "epc": f"{epc:02X}",
                "name": _EPC_NAMES.get(epc, f"epc_{epc:02X}"),
                "value": value,
                "format": fmt,
                "access": "read",
                "raw_hex": edt.hex().upper(),
            }
        )

    return {
        "seoj": seoj,
        "deoj": deoj,
        "esv": f"{esv:02X}",
        "opc": opc,
        "properties": properties,
        "raw_hex": raw.hex().upper(),
    }


def _property_map(properties: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    mapped: dict[str, dict[str, Any]] = {}
    for prop in properties:
        epc = str(prop.get("epc") or "").upper()
        if not epc:
            continue
        mapped[epc] = dict(prop)
    return mapped


def _merge_properties(*groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    for group in groups:
        for prop in group:
            key = (str(prop.get("epc") or ""), str(prop.get("raw_hex") or ""))
            if key[0]:
                merged[key] = dict(prop)
    return list(merged.values())


def _class_name_from_eoj(eoj: str | None) -> str | None:
    normalized = _normalize_eoj(eoj)
    if not normalized:
        return None
    return f"EOJ_{normalized}"


def _object_epcs_for_eoj(eoj: str | None) -> list[int]:
    normalized = _normalize_eoj(eoj)
    if not normalized or normalized == "0EF001":
        return [0xD5, 0xD6, 0xD7, 0x80, 0x81, 0x82, 0x83, 0x8A, 0x8C, 0x9D, 0x9E, 0x9F]
    return [0x80, 0x81, 0x82, 0x83, 0x8A, 0x8C, 0x9D, 0x9E, 0x9F]


def _object_code_to_eoj(object_code: str | None) -> str | None:
    normalized = _normalize_object_code(object_code)
    if not normalized:
        return None
    return f"{normalized}01"


def _resolve_target_eoj(
    eoj: str | None, object_code: str | None
) -> tuple[str, bytes, str | None]:
    if eoj:
        normalized = _normalize_eoj(eoj)
        if normalized is None:
            raise ValueError(
                _(
                    "err.invalid_eoj",
                    default="Error: Could not parse EOJ '{eoj}'.",
                    eoj=eoj,
                )
            )
        return normalized, bytes.fromhex(normalized), _class_name_from_eoj(normalized)

    if object_code:
        object_eoj = _object_code_to_eoj(object_code)
        if object_eoj is None:
            raise ValueError(
                _(
                    "err.invalid_object_code",
                    default="Error: Could not parse object_code '{object_code}'.",
                    object_code=object_code,
                )
            )
        return object_eoj, bytes.fromhex(object_eoj), _class_name_from_eoj(object_eoj)

    return "0EF001", _NODE_PROFILE_EOJ, "node_profile"


def _query_node(
    *,
    ip_address: str,
    target_eoj: bytes,
    target_eoj_text: str,
    timeout: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        except Exception:
            pass
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        try:
            sock.bind(("0.0.0.0", 3610))
        except OSError:
            sock.bind(("0.0.0.0", 0))
        sock.settimeout(0.25)

        request_epcs = _object_epcs_for_eoj(target_eoj_text)
        packet = _build_get_request(target_eoj, request_epcs)
        sock.sendto(packet, (ip_address, 3610))

        deadline = time.monotonic() + timeout
        frames: list[dict[str, Any]] = []
        seen: set[tuple[str, str, str]] = set()
        while time.monotonic() < deadline:
            try:
                data, source = sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            parsed = _parse_frame(data)
            if not parsed:
                continue
            source_ip = source[0] if source else ip_address
            key = (source_ip, parsed.get("seoj") or "", parsed.get("deoj") or "")
            if key in seen:
                continue
            seen.add(key)
            parsed["source_ip"] = source_ip
            frames.append(parsed)
        return frames, []
    finally:
        sock.close()


def _build_object_payload(
    target_eoj: str, frames: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    objects: list[dict[str, Any]] = []
    properties_all: list[dict[str, Any]] = []

    frames_by_object: dict[str, list[dict[str, Any]]] = {}
    for frame in frames:
        key = str(frame.get("seoj") or target_eoj)
        frames_by_object.setdefault(key, []).append(frame)

    for eoj, group in frames_by_object.items():
        props = _merge_properties(*(frame.get("properties") or [] for frame in group))
        properties_all.extend(props)
        mapped = _property_map(props)
        supported_esv: list[str] = []
        if mapped:
            supported_esv = ["62", "72"]
        objects.append(
            {
                "eoj": eoj,
                "class_name": _class_name_from_eoj(eoj),
                "instance": int(eoj[-2:], 16) if len(eoj) == 6 else None,
                "properties": props,
                "supported_esv": supported_esv,
            }
        )

    return objects, properties_all


def _build_status_payload(
    *,
    ip_address: str,
    target_eoj: str,
    frames: list[dict[str, Any]],
    timeout: int,
) -> dict[str, Any]:
    objects, properties_all = _build_object_payload(target_eoj, frames)
    merged_properties = _merge_properties(properties_all)

    manufacturer = None
    model = None
    node_profile_props = {}
    if target_eoj.upper() == "0EF001":
        if merged_properties:
            node_profile_props = _property_map(merged_properties)
            if node_profile_props.get("8A"):
                manufacturer = node_profile_props["8A"].get(
                    "raw_hex"
                ) or node_profile_props["8A"].get("value")
            for candidate in ("83", "8B", "8C"):
                if node_profile_props.get(candidate):
                    model = node_profile_props[candidate].get(
                        "raw_hex"
                    ) or node_profile_props[candidate].get("value")
                    break

    node = {
        "ip": ip_address,
        "node_id": ip_address,
        "node_profile": {
            "eoj": target_eoj,
            "properties": merged_properties if target_eoj.upper() == "0EF001" else [],
        },
        "manufacturer": manufacturer,
        "model": model,
        "available": bool(frames),
        "reachable": bool(frames),
        "last_updated": _now_iso(),
    }

    status: dict[str, Any] = {
        "target_eoj": target_eoj,
        "reachable": bool(frames),
        "response_count": len(frames),
        "last_updated": _now_iso(),
    }
    if node_profile_props.get("80"):
        status["operation_status"] = node_profile_props["80"].get("value")

    return {
        "node": node,
        "objects": objects,
        "properties": merged_properties,
        "status": status,
    }


def _format_text(payload: dict[str, Any]) -> str:
    lines = [
        _(
            "msg.summary",
            default="ECHONET Lite node status fetched: {ip_address} in {elapsed_ms} ms.",
            ip_address=payload.get("node", {}).get("ip") or "(unknown)",
            elapsed_ms=payload.get("elapsed_ms", 0),
        )
    ]
    node = payload.get("node") or {}
    lines.append(f"IP: {node.get('ip_address') or '-'}")
    if node.get("node_id"):
        lines.append(f"Node ID: {node.get('node_id')}")
    if node.get("manufacturer"):
        lines.append(f"Manufacturer: {node.get('manufacturer')}")
    if node.get("model"):
        lines.append(f"Model: {node.get('model')}")
    lines.append(f"Available: {node.get('available')}")
    lines.append(f"Reachable: {node.get('reachable')}")

    objects = payload.get("objects") or []
    lines.append(f"Objects: {len(objects)}")
    for obj in objects[:10]:
        lines.append(
            f"- {obj.get('eoj') or '(unknown)'} {obj.get('class_name') or ''}".rstrip()
        )
        props = obj.get("properties") or []
        for prop in props[:10]:
            lines.append(
                "  * {epc} {name} = {value}".format(
                    epc=prop.get("epc") or "-",
                    name=prop.get("name") or "-",
                    value=prop.get("value"),
                )
            )

    if payload.get("properties"):
        lines.append(f"Properties: {len(payload.get('properties') or [])}")
    status = payload.get("status") or {}
    if status.get("operation_status") is not None:
        lines.append(f"Operation status: {status.get('operation_status')}")
    return "\n".join(lines)


def _run_tool_impl(args: dict[str, Any]) -> str:
    ip_address = str(args.get("ip") or "").strip()
    eoj = args.get("eoj")
    object_code = args.get("obj")

    try:
        timeout = _normalize_int(
            args.get("timeout", _DEFAULT_TIMEOUT), _DEFAULT_TIMEOUT, 1
        )
    except Exception:
        timeout = _DEFAULT_TIMEOUT

    if not ip_address or not _is_ipv4_address(ip_address):
        payload = {
            "ok": False,
            "error": {
                "code": "invalid_argument",
                "message": _(
                    "err.invalid_ip_address",
                    default="Error: ip_address must be a valid IPv4 address.",
                ),
            },
        }
        return json.dumps(payload, ensure_ascii=False)

    try:
        target_eoj_text, target_eoj_bytes, class_name = _resolve_target_eoj(
            str(eoj) if eoj is not None else None,
            str(object_code) if object_code is not None else None,
        )
    except ValueError as exc:
        payload = {
            "ok": False,
            "error": {
                "code": "invalid_argument",
                "message": str(exc),
            },
        }
        return json.dumps(payload, ensure_ascii=False)

    started = time.monotonic()
    cache_key = {
        "ip": ip_address,
        "eoj": target_eoj_text,
        "obj": _normalize_object_code(object_code),
        "timeout": timeout,
    }
    cached = cache_get("node_status", cache_key, ttl_seconds=_CACHE_TTL_SECONDS)
    if cached is not None:
        result = dict(cached.get("value") or {})
        result["cache"] = {
            "hit": True,
            "age_ms": cached.get("age_ms"),
            "namespace": cached.get("namespace"),
            "key": cached.get("key"),
        }
        return json.dumps(result, ensure_ascii=False)
    try:
        frames, query_meta = _query_node(
            ip_address=ip_address,
            target_eoj=target_eoj_bytes,
            target_eoj_text=target_eoj_text,
            timeout=timeout,
        )
        result = _build_status_payload(
            ip_address=ip_address,
            target_eoj=target_eoj_text,
            frames=frames,
            timeout=timeout,
        )
        result.update(
            {
                "ok": True,
                "elapsed_ms": int((time.monotonic() - started) * 1000),
                "target": {
                    "eoj": target_eoj_text,
                    "class_name": class_name,
                    "obj": _normalize_object_code(object_code),
                },
                "cache": {
                    "hit": False,
                    "namespace": "node_status",
                    "key": json.dumps(cache_key, ensure_ascii=False, sort_keys=True),
                },
            }
        )
        cache_set("node_status", cache_key, result)
        return json.dumps(result, ensure_ascii=False)
    except Exception as exc:
        err_payload = {
            "ok": False,
            "error": {
                "code": "communication_failed",
                "message": str(exc),
            },
            "elapsed_ms": int((time.monotonic() - started) * 1000),
        }
        return json.dumps(err_payload, ensure_ascii=False)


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
    if isinstance(error, dict):
        # Keep the detailed error object in the payload; the envelope
        # status carries only the outcome class.
        data["error"] = error
    status = None
    if code == "invalid_argument":
        status = "invalid_args"
    elif code == "timeout":
        status = "timeout"
    return make_std_response(False, message or "error", data, status=status)
