from __future__ import annotations

# tools/pwsh_exec_tool.py
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

from typing import Any
import os
import subprocess
import shutil

from .context import get_callbacks
from .safe_file_ops_extras import current_workdir_root

BUSY_LABEL = True
_TOOL_AVAILABLE = os.name == "nt"
LOAD_DISABLED_REASON = (
    "" if _TOOL_AVAILABLE else "This tool is available on Windows only."
)
STATUS_LABEL = "tool:pwsh_exec"


def _detect_powershell_executables() -> dict[str, bool]:
    """Return which PowerShell executables are on PATH.

    This runs at import time (the result is baked into the tool description),
    so it must stay cheap: only a PATH lookup, never a subprocess. Launching
    PowerShell to read ``$PSVersionTable`` here cost ~0.5 s on every first
    tool access.
    """
    return {
        "pwsh": bool(shutil.which("pwsh")),
        "powershell": bool(shutil.which("powershell")),
    }


def _describe_detected(found: dict[str, bool]) -> str:
    # Suffix of the LLM-facing tool description (kept in English, as before).
    if os.name == "nt":
        if found.get("pwsh") and found.get("powershell"):
            suffix = " (detected: pwsh / powershell)"
        elif found.get("pwsh"):
            suffix = " (detected: pwsh)"
        elif found.get("powershell"):
            suffix = " (detected: powershell)"
        else:
            suffix = " (PowerShell executable not found)"
    elif found.get("pwsh"):
        suffix = " (detected: pwsh)"
    else:
        suffix = " (pwsh not found)"
    return suffix


_DESC_SUFFIX = _describe_detected(_detect_powershell_executables())


TOOL_SPEC: dict[str, Any] = {
    "computer_use_conflict": True,
    "type": "function",
    "tool_level": 1 if _TOOL_AVAILABLE else -1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "function": {
        "name": "pwsh_exec",
        "description": _(
            "tool.description",
            default=(
                "Last resort: run a PowerShell command. Use only when no more "
                "appropriate tool (MCP, etc.) is available."
            ),
        )
        + _(
            "tool.description.background",
            default=(
                " Long commands: pass background=true to start the command in "
                "the background and get an exec_id back immediately; a "
                "synchronous call that runs long is likewise moved to the "
                "background and returns a running result with an exec_id and "
                "the output so far. Use exec_poll to fetch further output "
                "and exec_kill to stop it."
            ),
        )
        + _DESC_SUFFIX,
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "pwsh_exec",
                "pwsh exec",
            ],
        ),
        "x_search_terms_en": [
            "pwsh_exec",
            "pwsh exec",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": _(
                        "param.command.description",
                        default="PowerShell command string passed to -Command.",
                    ),
                },
                "shell": {
                    "type": "string",
                    "description": _(
                        "param.shell.description",
                        default="PowerShell executable to use: 'pwsh' (PowerShell 7+) or 'powershell' (Windows PowerShell). If omitted, auto-select.",
                    ),
                    "enum": ["pwsh", "powershell"],
                },
                "background": {
                    "type": "boolean",
                    "description": _(
                        "param.background.description",
                        default="Start the command in the background and return an exec_id immediately instead of waiting for it to finish. Fetch output with exec_poll; stop it with exec_kill.",
                    ),
                },
            },
            "required": ["command"],
        },
    },
}


def _choose_shell(requested: str = "") -> str:
    requested = (requested or "").strip().lower()
    if requested in ("pwsh", "powershell"):
        return requested

    if shutil.which("pwsh"):
        return "pwsh"
    if os.name == "nt" and shutil.which("powershell"):
        return "powershell"
    return "pwsh"


try:
    from . import exec_background
    from .safe_exec_ops import (
        SubprocessInterrupted,
        confirm_if_needed,
        decide_cmd_exec,
        run_interruptible,
    )
except Exception:
    decide_cmd_exec = None  # type: ignore[assignment]
    confirm_if_needed = None  # type: ignore[assignment]
    run_interruptible = None  # type: ignore[assignment]
    SubprocessInterrupted = ()  # type: ignore[assignment]
    exec_background = None  # type: ignore[assignment]


def run_tool(args: dict[str, Any]) -> str:
    cb = get_callbacks()

    command = str(args.get("command", "") or "")
    shell = _choose_shell(args.get("shell", ""))

    if not command:
        return make_std_response(
            False,
            _(
                "err.command_required",
                default="[pwsh_exec error] 'command' is required",
            ),
            status="invalid_args",
        )

    if not shutil.which(shell):
        return make_std_response(
            False,
            _(
                "err.shell_not_found",
                default="[pwsh_exec error] PowerShell executable not found: %(shell)s",
            )
            % {"shell": shell},
            status="denied",
        )

    ps_prefix = (
        "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
        "$OutputEncoding=[System.Text.Encoding]::UTF8; "
    )
    command = ps_prefix + command

    if decide_cmd_exec is not None:
        decision = decide_cmd_exec(command, require_confirm_for_shell_metachar=False)
        if not decision.allowed:
            return make_std_response(
                False,
                _(
                    "err.blocked",
                    default="[pwsh_exec blocked] %(reason)s",
                )
                % {"reason": decision.reason},
                status="policy",
            )
        if decision.require_confirm and confirm_if_needed is not None:
            err = confirm_if_needed(decision)
            if err is not None:
                return make_std_response(False, err, status="cancelled")

    # Do not inherit the host stdin. Interactive CLI treats empty readline as EOF
    # and exits; a child PowerShell that shares stdin can trigger that path.
    run_kwargs: dict[str, Any] = {
        "args": [
            shell,
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            command,
        ],
        "cwd": str(current_workdir_root()),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": cb.cmd_encoding,
        "errors": "replace",
        "timeout": cb.cmd_exec_timeout_ms / 1000.0,
    }
    if os.name == "nt":
        # Do not let the PowerShell child share the CLI's console control
        # signal group. In particular, an occasionally delivered Ctrl+C can
        # otherwise be observed by both processes and make the host look as if
        # it exited silently. CREATE_NO_WINDOW is additive: stdout/stderr are
        # already pipes, so the child has no reason to own a console window.
        create_new_process_group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        creationflags = create_new_process_group | create_no_window
        if creationflags:
            run_kwargs["creationflags"] = creationflags

    label = str(args.get("command", "") or "")[:200]

    def _running_response(entry: Any) -> str:
        _running_output = getattr(entry, "running_output", None)
        out_str, err_str = (
            _running_output() if callable(_running_output) else entry.streamed.output()
        )
        out_str = str(out_str or "")
        err_str = str(err_str or "")
        if cb.truncate_output is not None:
            out_str = cb.truncate_output("pwsh_exec", out_str, 400_000)
            err_str = cb.truncate_output("pwsh_exec", err_str, 400_000)
        return make_std_response(
            True,
            _(
                "msg.running",
                default="[pwsh_exec] running in background (exec_id=%(exec_id)s); fetch output with exec_poll, stop with exec_kill",
            )
            % {"exec_id": entry.exec_id},
            {
                "running": True,
                "exec_id": entry.exec_id,
                "returncode": None,
                "stdout": out_str,
                "stderr": err_str,
            },
        )

    if bool(args.get("background", False)) and exec_background is not None:
        bg_kwargs = dict(run_kwargs)
        bg_kwargs.pop("timeout", None)
        try:
            entry = exec_background.start_background(
                bg_kwargs, tool="pwsh_exec", label=label
            )
        except exec_background.ExecCapacityError as e:
            return make_std_response(False, str(e))
        except Exception as e:
            return make_std_response(
                False,
                _(
                    "err.exception",
                    default="[pwsh_exec error] %(type)s: %(message)s",
                )
                % {"type": type(e).__name__, "message": str(e)},
            )
        return _running_response(entry)

    try:
        if run_interruptible is not None and exec_background is not None:
            progress_enabled, slice_ms = exec_background.progress_settings()
            sink = (
                exec_background.make_progress_sink("pwsh_exec")
                if progress_enabled
                else None
            )
            proc = exec_background.run_foreground(
                run_kwargs,
                tool="pwsh_exec",
                label=label,
                on_progress=sink,
                slice_ms=slice_ms,
                runner=run_interruptible,
            )
            if isinstance(proc, exec_background.BackgroundExec):
                return _running_response(proc)
        elif run_interruptible is not None:
            proc = run_interruptible(**run_kwargs)
        else:
            proc = subprocess.run(**run_kwargs)
    except subprocess.TimeoutExpired as e:
        return make_std_response(
            False,
            _(
                "err.timeout",
                default="[pwsh_exec timeout] did not finish within %(seconds)s seconds",
            )
            % {"seconds": cb.cmd_exec_timeout_ms / 1000.0},
            {
                "stdout": str(getattr(e, "output", None) or ""),
                "stderr": str(getattr(e, "stderr", None) or ""),
            },
            status="timeout",
        )
    except (KeyboardInterrupt, SubprocessInterrupted) as e:
        # The wait was interrupted (console interrupt on the main thread,
        # or the interrupt flag via run_interruptible on a worker
        # thread). A tool must return a result, not terminate the agent
        # process, so convert it to an explicit response. The output
        # produced before the interrupt is kept (SubprocessInterrupted
        # carries it, like TimeoutExpired does).
        return make_std_response(
            False,
            _(
                "err.interrupted",
                default="[pwsh_exec interrupted] PowerShell command was interrupted",
            ),
            {
                "stdout": str(getattr(e, "output", None) or ""),
                "stderr": str(getattr(e, "stderr", None) or ""),
            },
            status="cancelled",
        )
    except Exception as e:
        return make_std_response(
            False,
            _(
                "err.exception",
                default="[pwsh_exec error] %(type)s: %(message)s",
            )
            % {"type": type(e).__name__, "message": str(e)},
        )

    out_str = proc.stdout or ""
    err_str = proc.stderr or ""

    # Bound the payload itself, on both the success and failure paths:
    # the envelope carries stdout/stderr in "d", so truncating only the
    # summary line would let arbitrarily large output through.
    if cb.truncate_output is not None:
        out_str = cb.truncate_output("pwsh_exec", out_str, 400_000)
        err_str = cb.truncate_output("pwsh_exec", err_str, 400_000)

    if proc.returncode != 0:
        # The summary goes through the translator (stdout/stderr already
        # ride in the payload, so the short "err.returncode_summary"
        # wording is used rather than the full "err.returncode" text).
        return make_std_response(
            False,
            _(
                "err.returncode_summary",
                default="[pwsh_exec error] returncode=%(code)s",
            )
            % {"code": proc.returncode},
            {"returncode": proc.returncode, "stdout": out_str, "stderr": err_str},
        )

    display = out_str if out_str.strip() else "(no output)"
    return make_std_response(
        True,
        display.splitlines()[0] if display else "(no output)",
        {"returncode": 0, "stdout": out_str, "stderr": err_str},
    )
