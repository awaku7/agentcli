from __future__ import annotations

# src/uagent/tools/a2a_send_tool.py

import json
from typing import Any

from .arg_util import get_bool, get_str
from .context import get_callbacks
from .i18n_helper import make_tool_translator
from .response_util import make_std_response
from .a2a_servers_tool import (
    record_profile_outcome,
    remember_profile_context,
    resolve_profile,
    verify_first_use,
)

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
        "name": "a2a_send",
        "description": _(
            "tool.description",
            default="Send a message to an A2A server profile. Use only when no local tool can substitute.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "a2a_send",
                "a2a send",
                "send message",
                "send request",
                "server profile",
                "profile message",
                "remote message",
                "messaging",
                "a2a message",
                "send task",
            ],
        ),
        "x_search_terms_en": [
            "a2a_send",
            "a2a send",
            "send message",
            "send request",
            "server profile",
            "profile message",
            "remote message",
            "messaging",
            "a2a message",
            "send task",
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
                "message": {
                    "type": "string",
                    "description": _(
                        "param.message.description",
                        default="User message to send.",
                    ),
                },
                "return_immediately": {
                    "type": "boolean",
                    "description": _(
                        "param.return_immediately.description",
                        default="If true, return right after task creation.",
                    ),
                    "default": False,
                },
                "task_id": {
                    "type": "string",
                    "description": _(
                        "param.task_id.description",
                        default=(
                            "Answer a task that is waiting for input: the task_id "
                            "from an earlier result's input_required. The message "
                            "is the answer to its question."
                        ),
                    ),
                },
                "new_context": {
                    "type": "boolean",
                    "description": _(
                        "param.new_context.description",
                        default="If true, start a new conversation instead of continuing the profile's previous one.",
                    ),
                    "default": False,
                },
            },
            "required": ["message"],
            "additionalProperties": False,
        },
    },
}


def _run_tool_impl(args: dict[str, Any]) -> str:
    cb = get_callbacks()
    if cb.set_status:
        cb.set_status(True, "tool:a2a_send")
    profile = ""
    resolved_name: Any = None
    try:
        profile = get_str(args, "profile", "")
        resolved_name = profile or None
        message = get_str(args, "message", "")
        if not message:
            return _json_err(_("err.missing_message", default="Missing 'message'."))

        ret_immediately = get_bool(args, "return_immediately", False)
        new_context = get_bool(args, "new_context", False)
        answer_task_id = get_str(args, "task_id", "").strip()

        prof = resolve_profile(profile or None)
        # Capture the resolved profile name now: recording the
        # outcome (or the remembered context) with None after the
        # network operation would re-resolve the default at that
        # later time, and another process changing the default in
        # between would put the record on the wrong profile.
        resolved_name = prof.get("name") or resolved_name
        # UPnP discovery extension, Section 9: the first use of a
        # discovery-registered profile verifies the agent through
        # its authenticated extended card before anything is sent.
        verify_first_use(prof)
        # Imported here: the client pulls in httpx (~150 ms), which the
        # plugin loader should not pay for when the tool is never called.
        from ..a2a.client import A2AClient

        client = A2AClient(
            base_url=str(prof.get("base_url")),
            token=str(prof.get("token") or ""),
            timeout_sec=float(prof.get("timeout_s") or 300),
        )
        # Continue the profile's remembered conversation unless the
        # caller asked for a fresh one; the server names the context
        # in the returned task, and that name replaces the remembered
        # one so the chain survives server-assigned contexts.
        context_id = None
        if not new_context and not answer_task_id:
            # (An answer names its task; the server takes the
            # context from the task, so none is sent.)
            remembered = prof.get("context_id")
            if isinstance(remembered, str) and remembered:
                context_id = remembered
        send_kwargs: dict[str, Any] = {
            "text": message,
            "return_immediately": bool(ret_immediately),
            "context_id": context_id,
        }
        if answer_task_id:
            send_kwargs["task_id"] = answer_task_id
        task = client.send_message(**send_kwargs)
        body_task = task.get("task") if isinstance(task, dict) else None
        new_ctx = body_task.get("contextId") if isinstance(body_task, dict) else None
        if isinstance(new_ctx, str) and new_ctx:
            remember_profile_context(resolved_name, new_ctx)
        # With return_immediately=False the server executes the task
        # synchronously and still returns HTTP 200 when the task
        # itself failed, so a successful exchange is not a successful
        # send: classify the returned task's terminal state the same
        # way a2a_poll does before recording the outcome.
        raw = body_task if isinstance(body_task, dict) else task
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
        return _task_result(task)

    except Exception as e:
        # Record why this send failed on the profile, so the reason is
        # still visible in a2a_servers list after the fact.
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
            cb.set_status(False, "tool:a2a_send")


def _task_result(task: Any) -> str:
    """The tool result for a returned task, with its question if it asks one.

    a2a_send returns the task (use a2a_poll to wait for completion). A
    task waiting for input carries the remote agent's question; the
    model answers it with a2a_send(task_id=..., message=...), asking
    the user with human_ask first when it cannot answer itself.
    """
    from ..a2a.client import input_request

    request = input_request(task)
    if request is None:
        return _json_ok(task=task)
    return _json_ok(
        task=task,
        input_required=request,
        message=_(
            "msg.input_required",
            default=(
                "The remote agent asks: %(question)s\nAnswer it with a2a_send "
                "(task_id=%(task_id)s, message=<answer>). If you cannot answer "
                "from what you know, ask the user with human_ask first."
            ),
        )
        % {
            "question": request["question"] or "(no text)",
            "task_id": request["task_id"],
        },
    )


def describe(args: dict[str, Any]) -> str:
    """Localized pre-execution action line for UAGENT_SHOW_TOOL_RESULTS=2."""
    return str(_("describe.action", default="Send a message to an A2A profile."))


TOOL_DESCRIBER = describe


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
