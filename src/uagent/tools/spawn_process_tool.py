from __future__ import annotations

# tools/spawn_process.py
import os
import subprocess
from typing import Any

from ..runtime.workspace_context import current_workdir
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

TOOL_SPEC: dict[str, Any] = {
    "computer_use_conflict": True,
    "function": {
        "description": _(
            "tool.description",
            default=(
                "Asynchronously start an external GUI or browser process. Avoid repeated spawns for the same request."
            ),
        ),
        "name": "spawn_process",
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "spawn_process",
                "spawn process",
                "launch process",
                "start app",
                "gui process",
                "browser process",
            ],
        ),
        "x_search_terms_en": [
            "spawn_process",
            "spawn process",
            "launch process",
            "start app",
            "gui process",
            "browser process",
        ],
        "parameters": {
            "properties": {
                "command": {
                    "description": _(
                        "param.command.description",
                        default="Command line to execute.",
                    ),
                    "type": "string",
                }
            },
            "required": ["command"],
            "type": "object",
        },
    },
    "type": "function",
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
}


def _validate_command(raw: str) -> str | None:
    """Rough validation for the command string.

    Returns:
      - error message (str) if invalid
      - None if valid
    """
    if not raw:
        return _("err.command_empty", default="[spawn_process error] command is empty")

    if os.name == "nt":
        lower = raw.strip().lower()
        # 'start' or 'start ""' alone has no target
        if lower == "start" or lower == 'start ""':
            return _(
                "err.windows_start_missing_target",
                default="[spawn_process error] Windows 'start' command has no URL or executable path.\\nExample: start \"\" https://www.google.com",
            )

    return None


def run_tool(args: dict[str, Any]) -> str:
    raw = (args.get("command") or "").strip()
    print(raw)
    err = _validate_command(raw)
    if err is not None:
        return make_std_response(False, err, status="invalid_args")

    # Execute
    try:
        if os.name == "nt":
            # pass through to cmd.exe /c
            cmdline = f"cmd.exe /c {raw}"
            subprocess.Popen(
                cmdline,
                shell=False,
                cwd=current_workdir(),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        else:
            cmdline = raw
            subprocess.Popen(
                cmdline,
                shell=True,
                cwd=current_workdir(),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

        _text = (
            "[spawn_process] Tried to start a process with the following command:\n"
            f"{cmdline}"
        )
        return make_std_response(True, _text.splitlines()[0], {"text": _text})
    except Exception as e:
        # return command line for debugging
        _text = (
            "[spawn_process error] Exception occurred while executing the command.\n"
            f"command={raw!r}\n"
            f"error={type(e).__name__}: {e}"
        )
        return make_std_response(False, _text.splitlines()[0], {"text": _text})
