from __future__ import annotations

from typing import Any

from . import exec_background
from .context import get_callbacks
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

BUSY_LABEL = True
STATUS_LABEL = "tool:exec_poll"


TOOL_SPEC: dict[str, Any] = {
    "computer_use_conflict": True,
    "type": "function",
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "function": {
        "name": "exec_poll",
        "description": _(
            "tool.description",
            default=(
                "Fetch the new output of a background command started by cmd_exec_json, pwsh_exec, bash_exec, or python_exec (background=true, or a synchronous call that was moved to the background after running long). Returns only the output produced since the previous exec_poll for that exec_id, plus whether the command is still running and, once finished, its return code. Poll again until running is false to collect the complete output."
            ),
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "exec_poll",
                "exec poll",
                "background command",
                "command output",
                "running command",
                "poll exec",
            ],
        ),
        "x_search_terms_en": [
            "exec_poll",
            "exec poll",
            "background command",
            "command output",
            "running command",
            "poll exec",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "exec_id": {
                    "type": "string",
                    "description": _(
                        "param.exec_id.description",
                        default="The exec_id returned when the command moved to the background.",
                    ),
                },
                "wait_ms": {
                    "type": "integer",
                    "description": _(
                        "param.wait_ms.description",
                        default="Optional: wait up to this many milliseconds for the command to finish before returning. 0 (default) returns immediately with whatever output is available.",
                    ),
                },
            },
            "required": ["exec_id"],
        },
    },
}


def run_tool(args: dict[str, Any]) -> str:
    exec_id = str(args.get("exec_id", "") or "")
    if not exec_id:
        return make_std_response(
            False,
            _(
                "err.exec_id_required",
                default="[exec_poll error] 'exec_id' is required",
            ),
            status="invalid_args",
        )
    wait_raw = args.get("wait_ms", 0)
    try:
        wait_ms = max(0, int(wait_raw)) if wait_raw is not None else 0
    except (TypeError, ValueError):
        return make_std_response(
            False,
            _(
                "err.wait_ms_invalid",
                default="[exec_poll error] 'wait_ms' must be an integer",
            ),
            status="invalid_args",
        )

    snapshot = exec_background.poll_exec(exec_id, wait_ms)
    if snapshot is None:
        return make_std_response(
            False,
            _(
                "err.unknown_exec_id",
                default="[exec_poll error] unknown exec_id: %(exec_id)s",
            )
            % {"exec_id": exec_id},
            status="invalid_args",
        )

    cb = get_callbacks()

    # poll_exec already decodes binary captures with the entry's
    # selected encoding; decode defensively here too so a raw bytes
    # snapshot can never surface as a "b'...'" byte repr.
    def _as_text(value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        if isinstance(value, (bytes, bytearray)):
            return bytes(value).decode("utf-8", errors="replace")
        return str(value)

    out_str = _as_text(snapshot.get("stdout"))
    err_str = _as_text(snapshot.get("stderr"))
    if cb.truncate_output is not None:
        out_str = cb.truncate_output("exec_poll", out_str, 400_000)
        err_str = cb.truncate_output("exec_poll", err_str, 400_000)

    data: dict[str, Any] = {
        "exec_id": snapshot["exec_id"],
        "tool": snapshot["tool"],
        "running": bool(snapshot["running"]),
        "status": snapshot["status"],
        "returncode": snapshot["returncode"],
        "stdout": out_str,
        "stderr": err_str,
        "stdout_truncated": bool(snapshot["stdout_truncated"]),
        "stderr_truncated": bool(snapshot["stderr_truncated"]),
        "elapsed_sec": snapshot["elapsed_sec"],
    }
    new_output = "\n".join(part for part in (out_str, err_str) if part.strip())
    note = ""
    if not new_output:
        note = " - " + _("msg.no_new_output", default="no new output")
    elif exec_background.progress_settings()[0]:
        try:
            from ._trace import emit_tool_output_tail

            emit_tool_output_tail(
                "exec_poll",
                new_output,
                _("msg.more_lines", default="… %(count)s more lines"),
            )
        except Exception:
            pass
    if snapshot["running"]:
        return make_std_response(
            True,
            _(
                "msg.still_running",
                default="[exec_poll] %(exec_id)s still running (%(elapsed).1fs)",
            )
            % {"exec_id": exec_id, "elapsed": float(snapshot["elapsed_sec"])}
            + note,
            data,
        )
    returncode = snapshot["returncode"]
    if returncode == 0:
        return make_std_response(
            True,
            _(
                "msg.finished",
                default="[exec_poll] %(exec_id)s finished (returncode=0)",
            )
            % {"exec_id": exec_id}
            + note,
            data,
        )
    return make_std_response(
        False,
        _(
            "msg.finished_failed",
            default="[exec_poll] %(exec_id)s finished (returncode=%(code)s)",
        )
        % {"exec_id": exec_id, "code": returncode}
        + note,
        data,
    )


def describe(args: dict[str, Any]) -> str:
    """Localized pre-execution action line for UAGENT_SHOW_TOOL_RESULTS=2."""
    return _("describe.poll", default="Checking a background command.")


TOOL_DESCRIBER = describe
