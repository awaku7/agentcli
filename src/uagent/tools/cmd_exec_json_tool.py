from __future__ import annotations

import json
import locale
import os
import shlex
import subprocess
from typing import Any, Optional

from . import exec_background
from .i18n_helper import make_tool_translator
from .response_util import make_std_response
from .safe_exec_ops import (
    SubprocessInterrupted,
    confirm_if_needed,
    decide_cmd_exec,
    run_interruptible,
)
from .safe_file_ops_extras import current_workdir_root, ensure_within_workdir

_ = make_tool_translator(__file__)

BUSY_LABEL = True

TOOL_SPEC: dict[str, Any] = {
    "computer_use_conflict": True,
    "type": "function",
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "function": {
        "name": "cmd_exec_json",
        "description": _(
            "tool.description",
            default="As a last resort, execute a shell command and return a JSON result. Use only when no safer or more specific tool is available (e.",
        )
        + _(
            "tool.description.background",
            default=" Long commands: pass background=true to start the command in the background and get an exec_id back immediately; a synchronous call that runs long is likewise moved to the background and returns a running result with an exec_id and the output so far. Use exec_poll to fetch further output and exec_kill to stop it.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "cmd_exec_json",
                "cmd exec json",
                "shell command",
                "execute shell",
                "json command",
                "cmd",
            ],
        ),
        "x_search_terms_en": [
            "cmd_exec_json",
            "cmd exec json",
            "shell command",
            "execute shell",
            "json command",
            "cmd",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": _(
                        "param.command.description",
                        default="Command string passed to the OS shell. On Windows, cmd.exe /c is used.",
                    ),
                },
                "cwd": {
                    "type": "string",
                    "description": _(
                        "param.cwd.description",
                        default=(
                            "Working directory. Only relative paths under workdir are allowed. If null, uses the current directory."
                        ),
                    ),
                },
                "background": {
                    "type": "boolean",
                    "description": _(
                        "param.background.description",
                        default=(
                            "Start the command in the background and return an exec_id immediately instead of waiting for it to finish. Fetch output with exec_poll; stop it with exec_kill."
                        ),
                    ),
                },
            },
            "required": ["command"],
        },
    },
}


def _blocked_result(reason: str) -> dict[str, Any]:
    return {
        "ok": False,
        "blocked": True,
        "reason": reason,
        "error": reason,
        "returncode": 1,
        "stdout": "",
        "stderr": "",
    }


def _decode_process_output(value: Any, preferred_encoding: str) -> str:
    """Decode subprocess bytes without trusting the host console code page.

    On Windows, Python child processes may emit UTF-8 while the parent locale
    still reports CP932. Prefer the configured encoding, then UTF-8, then the
    locale encoding; never let malformed output crash the reader thread.
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if not isinstance(value, (bytes, bytearray)):
        return str(value)
    if not value:
        return ""

    candidates = [
        str(preferred_encoding or "utf-8"),
        "utf-8-sig",
        locale.getpreferredencoding(False) or "utf-8",
    ]
    attempted: set[str] = set()
    for encoding in candidates:
        normalized = encoding.casefold()
        if normalized in attempted:
            continue
        attempted.add(normalized)
        try:
            return bytes(value).decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return bytes(value).decode("utf-8", errors="replace")


def _command_output_encoding(
    command: str, configured_encoding: str, *, is_windows: bool
) -> str:
    """Match decoding to the encoding selected for command output."""
    if is_windows and not command.startswith(("python -c ", "python3 -c ")):
        # _run prefixes shell commands with `chcp 65001`, so their output is UTF-8
        # even if the parent process was started under a CP932 locale.
        return "utf-8"
    return str(configured_encoding or "utf-8")


def _build_run_kwargs(
    command: str, cwd: Optional[str], timeout_sec: Optional[float]
) -> dict[str, Any]:
    run_kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        # Capture bytes, then decode explicitly. TextIOWrapper can otherwise
        # raise in subprocess' reader thread when child output is UTF-8 but
        # the Windows locale encoding is CP932.
        "capture_output": True,
        "cwd": cwd,
    }
    if timeout_sec is not None:
        run_kwargs["timeout"] = timeout_sec

    if os.name == "nt":
        create_new_process_group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        creationflags = create_new_process_group | create_no_window
        if creationflags:
            run_kwargs["creationflags"] = creationflags

        if command.startswith(("python -c ", "python3 -c ")):
            run_kwargs["args"] = shlex.split(command)
            run_kwargs["shell"] = False
        else:
            run_kwargs["args"] = f"chcp 65001 >nul & {command}"
            run_kwargs["shell"] = True
    else:
        run_kwargs["args"] = ["sh", "-lc", command]
    return run_kwargs


def _running_result(
    entry: exec_background.BackgroundExec, encoding: str
) -> dict[str, Any]:
    stdout_raw, stderr_raw = entry.running_output()
    if entry.sliced_output is not None:
        # Auto-sliced entry: its cursors already sit past this output,
        # so this snapshot is the one delivery of these bytes (later
        # polls start after them).  Decode through the entry's
        # per-stream incremental decoders so a multibyte character
        # split at the slice boundary is held there and completed by
        # the next poll, instead of being replaced here and again
        # there.  A background-started entry (cursors still 0) is only
        # peeked at here — exec_poll will deliver the same bytes — so
        # it keeps the stateless decode and leaves the decoders
        # untouched for the polls.
        with entry.lock:
            stdout = entry.decode_stream("stdout", stdout_raw)
            stderr = entry.decode_stream("stderr", stderr_raw)
    else:
        stdout = _decode_process_output(stdout_raw, encoding)
        stderr = _decode_process_output(stderr_raw, encoding)
    return {
        "ok": True,
        "running": True,
        "exec_id": entry.exec_id,
        "returncode": None,
        "stdout": stdout,
        "stderr": stderr,
    }


def _run(
    command: str,
    cwd: Optional[str],
    timeout_ms: Optional[int] = None,
    *,
    background: bool = False,
    sync: bool = False,
) -> dict[str, Any]:
    encoding = "utf-8"
    try:
        from .context import get_callbacks

        cb = get_callbacks()
        encoding = _command_output_encoding(
            command,
            str(getattr(cb, "cmd_encoding", "utf-8") or "utf-8"),
            is_windows=os.name == "nt",
        )
        progress_enabled, slice_ms = exec_background.progress_settings()
        if sync:
            # Internal callers (run_tests, lint_format) read the exit
            # status from this call's result; an auto-sliced "running"
            # result has no returncode yet and they would mistake the
            # still-running command for a finished, successful one.
            # Progress streaming stays on; only the move to the
            # background is disabled for this call.
            slice_ms = None

        if background:
            run_kwargs = _build_run_kwargs(command, cwd, None)
            try:
                entry = exec_background.start_background(
                    run_kwargs,
                    tool="cmd_exec_json",
                    label=command[:200],
                    output_decode=lambda value: _decode_process_output(value, encoding),
                    output_encoding=encoding,
                )
            except exec_background.ExecCapacityError as e:
                return {
                    "ok": False,
                    "returncode": 1,
                    "stdout": "",
                    "stderr": "",
                    "error": str(e),
                }
            return _running_result(entry, encoding)

        timeout_ms = timeout_ms or getattr(cb, "cmd_exec_timeout_ms", 60_000)
        timeout_sec = max(0.001, float(timeout_ms) / 1000.0)
        run_kwargs = _build_run_kwargs(command, cwd, timeout_sec)
        sink = (
            exec_background.make_progress_sink("cmd_exec_json")
            if progress_enabled
            else None
        )
        p = exec_background.run_foreground(
            run_kwargs,
            tool="cmd_exec_json",
            label=command[:200],
            on_progress=sink,
            slice_ms=slice_ms,
            runner=run_interruptible,
            output_decode=lambda value: _decode_process_output(value, encoding),
            output_encoding=encoding,
        )
        if isinstance(p, exec_background.BackgroundExec):
            return _running_result(p, encoding)

        stdout = _decode_process_output(p.stdout, encoding)
        stderr = _decode_process_output(p.stderr, encoding)
        result: dict[str, Any] = {
            "ok": p.returncode == 0,
            "returncode": p.returncode,
            "stdout": stdout,
            "stderr": stderr,
        }
        if not result["ok"]:
            result["error"] = stderr.strip() or _(
                "error.exit_code", default="command exited with code %(returncode)s"
            ) % {"returncode": p.returncode}
        return result
    except subprocess.TimeoutExpired as e:
        stdout = _decode_process_output(e.stdout, encoding)
        stderr = _decode_process_output(e.stderr, encoding)
        return {
            "ok": False,
            "timeout": True,
            "returncode": 124,
            "stdout": stdout,
            "stderr": stderr,
            "error": _(
                "error.timeout",
                default="command did not finish within %(seconds)s seconds",
            )
            % {"seconds": e.timeout},
        }
    except (KeyboardInterrupt, SubprocessInterrupted) as e:
        # An interrupted command keeps the output it produced so far
        # (SubprocessInterrupted carries it, like TimeoutExpired does);
        # a bare KeyboardInterrupt has none to keep.
        stdout = _decode_process_output(getattr(e, "output", None), encoding)
        stderr = _decode_process_output(getattr(e, "stderr", None), encoding)
        return {
            "ok": False,
            "interrupted": True,
            "returncode": 130,
            "stdout": stdout,
            "stderr": stderr,
            "error": _(
                "error.interrupted",
                default="command execution was interrupted",
            ),
        }
    except OSError as e:
        return {
            "ok": False,
            "returncode": -1,
            "stdout": "",
            "stderr": str(e),
            "error": _(
                "error.os_error",
                default="command execution failed (OS error): %(error)s",
            )
            % {"error": str(e)},
        }
    except Exception as e:
        return {
            "ok": False,
            "returncode": -1,
            "stdout": "",
            "stderr": str(e),
            "error": _(
                "error.exec_failed",
                default="command execution failed: %(error)s",
            )
            % {"error": str(e)},
        }


def _run_tool_impl(args: dict[str, Any]) -> str:
    command = str(args.get("command", "") or "")
    if not command:
        raise ValueError("command is required")

    decision = decide_cmd_exec(command, require_confirm_for_shell_metachar=False)
    if not decision.allowed:
        return json.dumps(_blocked_result(decision.reason), ensure_ascii=False)

    confirm_err = confirm_if_needed(decision)
    if confirm_err is not None:
        return json.dumps(_blocked_result(confirm_err), ensure_ascii=False)

    cwd_raw = args.get("cwd", None)
    if cwd_raw is None:
        cwd = str(current_workdir_root())
    elif not isinstance(cwd_raw, str):
        raise ValueError("cwd must be a string or null")
    elif cwd_raw.strip() == "":
        cwd = str(current_workdir_root())
    else:
        cwd = ensure_within_workdir(cwd_raw)

    timeout_override = args.get("_timeout_ms")
    if timeout_override is not None:
        try:
            timeout_override = max(1, int(timeout_override))
        except (TypeError, ValueError):
            raise ValueError("_timeout_ms must be an integer")
    out = _run(
        command,
        cwd,
        timeout_ms=timeout_override,
        background=bool(args.get("background", False)),
        sync=bool(args.get("_sync", False)),
    )
    return json.dumps(out, ensure_ascii=False)


def describe(args: dict[str, Any]) -> str:
    """Localized pre-execution action line for UAGENT_SHOW_TOOL_RESULTS=2."""
    return _("describe.exec", default="Running a command.")


TOOL_DESCRIBER = describe


def run_tool(args: dict[str, Any]) -> str:
    """Tool boundary: the command payload moves under d; the blocked /
    timeout / interrupted flags select the outcome code."""
    raw = _run_tool_impl(args)
    payload = json.loads(raw)
    if "ok" in payload and "msg" in payload:
        return raw
    data = {k: v for k, v in payload.items() if k not in ("ok", "error")}
    error = payload.get("error")
    if payload.get("running"):
        return make_std_response(
            True,
            _(
                "msg.running",
                default="running in background (exec_id=%(exec_id)s); fetch output with exec_poll, stop with exec_kill",
            )
            % {"exec_id": payload.get("exec_id")},
            data,
        )
    if payload.get("blocked"):
        return make_std_response(
            False,
            str(payload.get("reason") or error or "blocked"),
            data,
            status="policy",
        )
    if payload.get("timeout"):
        return make_std_response(False, str(error or "timeout"), data, status="timeout")
    if payload.get("interrupted"):
        return make_std_response(
            False, str(error or "interrupted"), data, status="cancelled"
        )
    if payload.get("ok"):
        stdout = str(payload.get("stdout") or "")
        return make_std_response(True, stdout.splitlines()[0] if stdout else "ok", data)
    return make_std_response(False, str(error or "command failed"), data)
