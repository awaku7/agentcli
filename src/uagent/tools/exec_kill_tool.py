from __future__ import annotations

from typing import Any

from . import exec_background
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

BUSY_LABEL = False
STATUS_LABEL = "tool:exec_kill"


TOOL_SPEC: dict[str, Any] = {
    "computer_use_conflict": True,
    "type": "function",
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "function": {
        "name": "exec_kill",
        "description": _(
            "tool.description",
            default=(
                "Stop a background command started by cmd_exec_json, pwsh_exec, bash_exec, or python_exec, killing its whole process tree. Use the exec_id returned when the command moved to the background. Output produced up to the kill remains available through exec_poll."
            ),
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "exec_kill",
                "exec kill",
                "stop command",
                "kill background",
                "terminate command",
            ],
        ),
        "x_search_terms_en": [
            "exec_kill",
            "exec kill",
            "stop command",
            "kill background",
            "terminate command",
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
                default="[exec_kill error] 'exec_id' is required",
            ),
            status="invalid_args",
        )

    existing = exec_background.get_exec(exec_id)
    if existing is None:
        return make_std_response(
            False,
            _(
                "err.unknown_exec_id",
                default="[exec_kill error] unknown exec_id: %(exec_id)s",
            )
            % {"exec_id": exec_id},
            status="invalid_args",
        )

    entry = exec_background.kill_exec(exec_id)
    assert entry is not None  # get_exec above found it
    data: dict[str, Any] = {
        "exec_id": entry.exec_id,
        "tool": entry.tool,
        "running": False,
        "status": entry.status,
        "returncode": entry.returncode,
    }
    if entry.status == "killed":
        return make_std_response(
            True,
            _(
                "msg.killed",
                default="[exec_kill] %(exec_id)s stopped",
            )
            % {"exec_id": exec_id},
            data,
        )
    return make_std_response(
        True,
        _(
            "msg.already_finished",
            default="[exec_kill] %(exec_id)s had already finished (returncode=%(code)s)",
        )
        % {"exec_id": exec_id, "code": entry.returncode},
        data,
    )


def describe(args: dict[str, Any]) -> str:
    """Localized pre-execution action line for UAGENT_SHOW_TOOL_RESULTS=2."""
    return _("describe.kill", default="Stopping a background command.")


TOOL_DESCRIBER = describe
