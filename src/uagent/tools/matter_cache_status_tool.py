from __future__ import annotations

import json
from typing import Any

from ._matter_cache import matter_cache_stats
import time
from ._matter_log import matter_log
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

BUSY_LABEL = False
STATUS_LABEL = "tool:matter_cache_status"

TOOL_SPEC: dict[str, Any] = {
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "type": "function",
    "x_parallel_safe": True,
    "function": {
        "name": "matter_cache_status",
        "description": _(
            "tool.description",
            default="Show Matter cache statistics: hit ratio, entry count, TTL.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "matter cache status",
                "matter_cache_status",
                "matter",
                "MATTER",
                "statistics",
                "ratio",
                "entry",
                "count",
            ],
        ),
        "x_search_terms_en": [
            "matter cache status",
            "matter_cache_status",
            "matter",
            "MATTER",
            "statistics",
            "ratio",
            "entry",
            "count",
        ],
        "parameters": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
}


def _format_text(stats: dict[str, Any]) -> str:
    return (
        f"Matter cache statistics:\n"
        f"  Cached entries: {stats['cached_entries']}\n"
        f"  Expired entries: {stats['expired_entries']}\n"
        f"  Total slots: {stats['total_slots']}\n"
        f"  Hits: {stats['hits']}\n"
        f"  Misses: {stats['misses']}\n"
        f"  Puts: {stats['puts']}\n"
        f"  Hit ratio: {stats['hit_ratio']}\n"
        f"  TTL: {stats['ttl_seconds']}s"
    )


def _run_tool_impl(args: dict[str, Any]) -> str:
    _log_start = time.time()
    stats = matter_cache_stats()
    result = {"ok": True, **stats}
    matter_log(
        "matter_cache_status",
        args,
        ok=True,
        elapsed_ms=(time.time() - _log_start) * 1000,
    )
    return json.dumps(result, ensure_ascii=False)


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
