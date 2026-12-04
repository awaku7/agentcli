from __future__ import annotations

import json
import time
from typing import Any

from .echonet_node_status_tool import (
    _merge_properties,
    _property_map,
    _query_node,
    _resolve_target_eoj,
    _now_iso,
    _normalize_int,
)
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

BUSY_LABEL = True
STATUS_LABEL = "tool:echonet_monitor"

_DEFAULT_INTERVAL = 5
_DEFAULT_DURATION = 30
_DEFAULT_TIMEOUT = 4


def _interrupt_requested() -> bool:
    try:
        from .. import core

        return bool(getattr(core, "interrupt_requested", False))
    except Exception:
        return False


def _sleep_interruptibly(seconds: float) -> bool:
    """Sleep in slices; return False when an interrupt is requested."""
    deadline = time.monotonic() + seconds
    while True:
        if _interrupt_requested():
            return False
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return True
        time.sleep(min(remaining, 0.25))


TOOL_SPEC: dict[str, Any] = {
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "type": "function",
    "x_parallel_safe": True,
    "function": {
        "name": "echonet_monitor",
        "description": _(
            "tool.description",
            default=(
                "Poll an ECHONET Lite node repeatedly, detect property changes, and return a JSON or text summary."
            ),
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "echonet monitor",
                "echonet_monitor",
                "echonet",
                "ECHONET",
                "repeatedly",
                "detect",
            ],
        ),
        "x_search_terms_en": [
            "echonet monitor",
            "echonet_monitor",
            "echonet",
            "ECHONET",
            "repeatedly",
            "detect",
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
                "interval": {
                    "type": "integer",
                    "default": _DEFAULT_INTERVAL,
                    "minimum": 1,
                    "description": _(
                        "param.interval.description",
                        default="Polling interval in seconds.",
                    ),
                },
                "duration": {
                    "type": "integer",
                    "default": _DEFAULT_DURATION,
                    "minimum": 1,
                    "description": _(
                        "param.duration.description",
                        default="Monitoring duration in seconds.",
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


def _safe_json(value: Any) -> Any:
    if value is None:
        return None
    try:
        json.dumps(value, ensure_ascii=False, sort_keys=True)
        return value
    except Exception:
        return str(value)


def _extract_properties(frames: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    merged = _merge_properties(*(frame.get("properties") or [] for frame in frames))
    return _property_map(merged)


def _snapshot_from_frames(frames: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    props = _extract_properties(frames)
    snapshot: dict[str, dict[str, Any]] = {}
    for epc, prop in props.items():
        snapshot[epc] = {
            "epc": prop.get("epc"),
            "name": prop.get("name"),
            "value": _safe_json(prop.get("value")),
            "format": prop.get("format"),
            "raw_hex": prop.get("raw_hex"),
        }
    return snapshot


def _snapshot_changes(
    previous: dict[str, dict[str, Any]] | None,
    current: dict[str, dict[str, Any]],
    *,
    timestamp: str,
    ip_address: str,
    target_eoj: str,
    target_name: str | None,
) -> list[dict[str, Any]]:
    if previous is None:
        return []

    changes: list[dict[str, Any]] = []
    keys = sorted(set(previous) | set(current))
    for epc in keys:
        before = previous.get(epc)
        after = current.get(epc)
        before_key = (
            None
            if before is None
            else (before.get("raw_hex"), before.get("value"), before.get("format"))
        )
        after_key = (
            None
            if after is None
            else (after.get("raw_hex"), after.get("value"), after.get("format"))
        )
        if before_key == after_key:
            continue
        changes.append(
            {
                "timestamp": timestamp,
                "node": {
                    "ip": ip_address,
                    "node_id": ip_address,
                },
                "object": {
                    "eoj": target_eoj,
                    "class_name": target_name,
                },
                "property": after or before or {"epc": epc},
                "before": before.get("value") if before else None,
                "after": after.get("value") if after else None,
            }
        )
    return changes


def run_tool(args: dict[str, Any]) -> str:
    ip_address = str(args.get("ip") or "").strip()
    eoj_arg = args.get("eoj")
    object_code_arg = args.get("obj")
    interval = _normalize_int(
        args.get("interval", _DEFAULT_INTERVAL), _DEFAULT_INTERVAL, 1
    )
    duration = _normalize_int(
        args.get("duration", _DEFAULT_DURATION), _DEFAULT_DURATION, 1
    )
    timeout = _normalize_int(args.get("timeout", _DEFAULT_TIMEOUT), _DEFAULT_TIMEOUT, 1)
    if not ip_address:
        message = _(
            "err.invalid_argument",
            default="Error: ip_address is required.",
        )
        return make_std_response(False, message, status="invalid_args")

    try:
        target_eoj_text, target_eoj_bytes, target_name = _resolve_target_eoj(
            eoj_arg, object_code_arg
        )
    except ValueError as exc:
        return make_std_response(False, str(exc), status="invalid_args")

    start = time.monotonic()
    deadline = start + duration
    previous_snapshot: dict[str, dict[str, Any]] | None = None
    all_changes: list[dict[str, Any]] = []
    polls = 0
    seen_response = False
    stopped_reason = "duration_elapsed"

    while True:
        now = time.monotonic()
        if now >= deadline:
            break
        if _interrupt_requested():
            stopped_reason = "interrupted"
            break
        remaining = max(1, int(deadline - now))
        poll_timeout = min(timeout, remaining)
        frames = _query_node(
            ip_address=ip_address,
            target_eoj=target_eoj_bytes,
            target_eoj_text=target_eoj_text,
            timeout=poll_timeout,
        )
        polls += 1
        if frames:
            seen_response = True
            current_snapshot = _snapshot_from_frames(frames)
            timestamp = _now_iso()
            changes = _snapshot_changes(
                previous_snapshot,
                current_snapshot,
                timestamp=timestamp,
                ip_address=ip_address,
                target_eoj=target_eoj_text,
                target_name=target_name,
            )
            all_changes.extend(changes)
            previous_snapshot = current_snapshot
        else:
            if previous_snapshot is None and not seen_response:
                stopped_reason = "no_response"

        next_tick = time.monotonic() + interval
        if next_tick >= deadline:
            break
        sleep_for = max(0.0, min(interval, deadline - time.monotonic()))
        if sleep_for > 0 and not _sleep_interruptibly(sleep_for):
            stopped_reason = "interrupted"
            break

    elapsed_ms = int((time.monotonic() - start) * 1000)

    stats = {
        "target": {
            "ip": ip_address,
            "eoj": target_eoj_text,
            "obj": object_code_arg,
            "name": target_name,
        },
        "interval": interval,
        "duration": duration,
        "timeout": timeout,
        "polls": polls,
        "stopped_reason": stopped_reason,
        "elapsed_ms": elapsed_ms,
    }

    if not seen_response:
        message = _(
            "msg.no_response",
            default="No ECHONET Lite response was received during monitoring.",
        )
        return make_std_response(False, message, stats, status="timeout")

    payload = {"count": len(all_changes), "changes": all_changes, **stats}

    return make_std_response(
        True,
        _(
            "msg.summary",
            default="ECHONET Lite monitoring completed: {count} change(s) in {elapsed_ms} ms.",
            count=len(all_changes),
            elapsed_ms=elapsed_ms,
        ),
        payload,
    )
