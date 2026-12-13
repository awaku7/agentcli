from __future__ import annotations

# src/uagent/tools/a2a_poll_tool.py

import json
from typing import Any

from .arg_util import get_int, get_str
from .context import get_callbacks
from .i18n_helper import make_tool_translator
from .response_util import make_std_response
from .a2a_servers_tool import record_profile_outcome, resolve_profile

_ = make_tool_translator(__file__)


def _json_ok(**obj: Any) -> str:
    out: dict[str, Any] = {"ok": True}
    out.update(obj)
    return json.dumps(out, ensure_ascii=False)


def _json_err(message: str, **extra: Any) -> str:
    out: dict[str, Any] = {"ok": False, "error": message}
    out.update(extra)
    return json.dumps(out, ensure_ascii=False)


TOOL_SPEC: dict[str, Any] = {
    "load_order": 9000,
    "type": "function",
    "x_parallel_safe": True,
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "function": {
        "name": "a2a_poll",
        "description": _(
            "tool.description",
            default="Poll an A2A task until terminal state. Use only when no local tool can substitute.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "a2a_poll",
                "a2a poll",
                "poll task",
                "check status",
                "wait for task",
                "task status",
                "poll result",
                "task polling",
                "progress check",
                "monitor task",
            ],
        ),
        "x_search_terms_en": [
            "a2a_poll",
            "a2a poll",
            "poll task",
            "check status",
            "wait for task",
            "task status",
            "poll result",
            "task polling",
            "progress check",
            "monitor task",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "profile": {
                    "type": "string",
                    "description": _(
                        "param.profile.description",
                        default="Profile name or a2a://name. If omitted, uses default profile.",
                    ),
                },
                "task_id": {
                    "type": "string",
                    "description": _(
                        "param.task_id.description",
                        default="Task ID to poll.",
                    ),
                },
                "interval_ms": {
                    "type": "integer",
                    "description": _(
                        "param.interval_ms.description",
                        default="Override polling interval (ms).",
                    ),
                },
                "timeout_s": {
                    "type": "integer",
                    "description": _(
                        "param.timeout_s.description",
                        default="Override timeout (seconds).",
                    ),
                },
            },
            "required": ["task_id"],
            "additionalProperties": False,
        },
    },
}


def _run_tool_impl(args: dict[str, Any]) -> str:
    cb = get_callbacks()
    if cb.set_status:
        cb.set_status(True, "tool:a2a_poll")
    profile = ""
    resolved_name: Any = None
    try:
        profile = get_str(args, "profile", "")
        resolved_name = profile or None
        task_id = get_str(args, "task_id", "")
        if not task_id:
            return _json_err(_("err.missing_task_id", default="Missing 'task_id'."))

        prof = resolve_profile(profile or None)
        # Capture the resolved profile name now: recording the
        # outcome with None after the network operation would
        # re-resolve the default at that later time, and another
        # process changing the default in between would put the
        # record on the wrong profile.
        resolved_name = prof.get("name") or resolved_name

        interval_ms = get_int(args, "interval_ms", int(prof.get("interval_ms") or 500))
        timeout_s = get_int(args, "timeout_s", int(prof.get("timeout_s") or 300))

        # Imported here: the client pulls in httpx (~150 ms), which the
        # plugin loader should not pay for when the tool is never called.
        from ..a2a.client import A2AClient

        client = A2AClient(
            base_url=str(prof.get("base_url")),
            token=str(prof.get("token") or ""),
            timeout_sec=float(timeout_s),
        )

        final_task = client.poll_task(task_id=task_id, interval_ms=int(interval_ms))
        # Record the terminal outcome on the profile, like a2a_send
        # does, so a task that failed on the server is diagnosable
        # from a2a_servers list afterwards.
        raw = final_task.get("task") or final_task
        status = raw.get("status") if isinstance(raw, dict) else None
        state = (
            str(status.get("state") or "").upper()
            if isinstance(status, dict)
            else str(status or "").upper()
        )
        if state in ("TASK_STATE_FAILED", "FAILED", "TASK_STATE_REJECTED", "REJECTED"):
            detail = ""
            metadata = raw.get("metadata") if isinstance(raw, dict) else None
            if isinstance(metadata, dict) and isinstance(metadata.get("error"), dict):
                detail = str(metadata["error"].get("message") or "")
            record_profile_outcome(
                resolved_name, ok=False, kind="task_failed", detail=detail
            )
        elif state in ("TASK_STATE_CANCELED", "CANCELLED", "CANCELED"):
            record_profile_outcome(resolved_name, ok=False, kind="task_cancelled")
        else:
            record_profile_outcome(resolved_name, ok=True, kind="ok")
        from .a2a_send_tool import _task_result

        return _task_result(final_task)

    except Exception as e:
        try:
            from ..a2a.client import classify_a2a_error

            kind, detail = classify_a2a_error(e)
        except Exception:
            kind, detail = type(e).__name__, str(e)
        record_profile_outcome(resolved_name, ok=False, kind=kind, detail=detail)
        return _json_err(
            _("err.exception", default="Exception"),
            exception=type(e).__name__,
            detail=str(e),
        )
    finally:
        if cb.set_status:
            cb.set_status(False, "tool:a2a_poll")


def run_tool(args: dict[str, Any]) -> str:
    """Tool boundary: convert the implementation's payload to the envelope."""
    raw = _run_tool_impl(args)
    payload = json.loads(raw)
    if "ok" in payload and "msg" in payload:
        # Already an envelope (an early validation return).
        return raw
    message = payload.get("message")
    data = {
        key: value
        for key, value in payload.items()
        if key not in ("ok", "error")
        and not (key == "message" and isinstance(message, str))
    }
    if payload.get("ok", True):
        summary = message if isinstance(message, str) and message else "ok"
        return make_std_response(True, summary, data)
    error = payload.get("error")
    code = ""
    if isinstance(error, dict):
        summary = str(error.get("message") or "")
        code = str(error.get("code") or "")
        data["error"] = error
    elif error is not None:
        summary = message if isinstance(message, str) and message else str(error)
    else:
        summary = message if isinstance(message, str) else ""
    status = None
    if code == "invalid_argument":
        status = "invalid_args"
    elif code == "timeout":
        status = "timeout"
    return make_std_response(False, summary or "error", data, status=status)
