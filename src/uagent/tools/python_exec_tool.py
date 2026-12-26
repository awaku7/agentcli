from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from typing import Any

from . import exec_background
from .context import get_callbacks
from .i18n_helper import make_tool_translator
from .response_util import make_std_response
from .safe_exec_ops import SubprocessInterrupted, run_interruptible
from .safe_file_ops_extras import current_workdir_root

_ = make_tool_translator(__file__)

BUSY_LABEL = True
STATUS_LABEL = "tool:python_exec"


TOOL_SPEC: dict[str, Any] = {
    "computer_use_conflict": True,
    "type": "function",
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "function": {
        "name": "python_exec",
        "description": _(
            "tool.description",
            default=(
                "Run short Python code as a temporary script and return output. It is not an interactive REPL; stdin is closed, a timeout applies, and the script inherits the agent's working directory and environment. Check tool_catalog for a dedicated tool first and prefer it when available."
            ),
        )
        + _(
            "tool.description.background",
            default=(
                " Long code: pass background=true to start it in the background and get an exec_id back immediately; a synchronous call that runs long is likewise moved to the background and returns a running result with an exec_id and the output so far. Use exec_poll to fetch further output and exec_kill to stop it."
            ),
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "python",
                "run python",
                "execute script",
                "Execute Python",
                "ejecutar python",
                "exécuter python",
                "파이썬 실행",
                "запустить python",
            ],
        ),
        "x_search_terms_en": [
            "python",
            "run python",
            "execute script",
            "Execute Python",
            "ejecutar python",
            "exécuter python",
            "파이썬 실행",
            "запустить python",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "code": {
                    "type": "string",
                    "description": _(
                        "param.code.description",
                        default=(
                            "Python code to run, such as a short calculation or data-processing script."
                        ),
                    ),
                },
                "background": {
                    "type": "boolean",
                    "description": _(
                        "param.background.description",
                        default=(
                            "Start the code in the background and return an exec_id immediately instead of waiting for it to finish. Fetch output with exec_poll; stop it with exec_kill."
                        ),
                    ),
                },
            },
            "required": ["code"],
        },
    },
}


def _run_python_code(args: dict[str, Any], cb: Any) -> str:
    code = args.get("code", "")
    if not isinstance(code, str):
        code = str(code)

    tmp_path: str | None = None
    keep_tmp = False  # a backgrounded process still needs its script file

    def _cleanup_tmp() -> None:
        try:
            if tmp_path and os.path.exists(tmp_path):
                os.remove(tmp_path)
        except Exception:
            pass

    def _running_response(entry: exec_background.BackgroundExec) -> str:
        out_str, err_str = entry.running_output()
        out_str = str(out_str or "")
        err_str = str(err_str or "")
        if cb.truncate_output is not None:
            out_str = cb.truncate_output("python_exec", out_str, 400_000)
            err_str = cb.truncate_output("python_exec", err_str, 400_000)
        return make_std_response(
            True,
            _(
                "msg.running",
                default="[python_exec] running in background (exec_id=%(exec_id)s); fetch output with exec_poll, stop with exec_kill",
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

    try:
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".py", delete=False, encoding="utf-8"
        ) as tf:
            tf.write(code)
            tmp_path = tf.name

        child_env = os.environ.copy()
        child_env["PYTHONIOENCODING"] = "utf-8"
        run_kwargs: dict[str, Any] = {
            "args": [sys.executable, tmp_path],
            "cwd": str(current_workdir_root()),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "encoding": (cb.cmd_encoding or "utf-8"),
            "errors": "replace",
            "timeout": cb.python_exec_timeout_ms / 1000.0,
            "shell": False,
            "env": child_env,
        }
        label = next((line.strip() for line in code.splitlines() if line.strip()), "")
        label = label[:120] or "python_exec"

        if bool(args.get("background", False)):
            bg_kwargs = dict(run_kwargs)
            bg_kwargs.pop("timeout", None)
            try:
                entry = exec_background.start_background(
                    bg_kwargs,
                    tool="python_exec",
                    label=label,
                    on_finish=_cleanup_tmp,
                )
            except exec_background.ExecCapacityError as e:
                return make_std_response(False, str(e))
            keep_tmp = True
            return _running_response(entry)

        progress_enabled, slice_ms = exec_background.progress_settings()
        sink = (
            exec_background.make_progress_sink("python_exec")
            if progress_enabled
            else None
        )
        proc = exec_background.run_foreground(
            run_kwargs,
            tool="python_exec",
            label=label,
            on_progress=sink,
            slice_ms=slice_ms,
            on_finish=_cleanup_tmp,
            runner=run_interruptible,
        )
        if isinstance(proc, exec_background.BackgroundExec):
            keep_tmp = True
            return _running_response(proc)
    except subprocess.TimeoutExpired:
        return make_std_response(
            False,
            f"[python_exec timeout] Did not finish within {cb.python_exec_timeout_ms / 1000:.0f} seconds",
            status="timeout",
        )
    except (KeyboardInterrupt, SubprocessInterrupted) as e:
        # The output produced before the interrupt is kept
        # (SubprocessInterrupted carries it, like TimeoutExpired does).
        return make_std_response(
            False,
            "[python_exec interrupted] Python execution was interrupted",
            {
                "stdout": str(getattr(e, "output", None) or ""),
                "stderr": str(getattr(e, "stderr", None) or ""),
            },
            status="cancelled",
        )
    except Exception as e:
        return make_std_response(False, f"[python_exec error] {type(e).__name__}: {e}")
    finally:
        if not keep_tmp:
            _cleanup_tmp()

    out_str = proc.stdout or ""
    err_str = proc.stderr or ""

    # Bound the payload itself, on both the success and failure paths:
    # the envelope carries stdout/stderr in "d", so truncating only the
    # summary line would let arbitrarily large output through.
    if cb.truncate_output is not None:
        out_str = cb.truncate_output("python_exec", out_str, 400_000)
        err_str = cb.truncate_output("python_exec", err_str, 400_000)

    if proc.returncode != 0:
        return make_std_response(
            False,
            f"[python_exec error] returncode={proc.returncode}",
            {"returncode": proc.returncode, "stdout": out_str, "stderr": err_str},
        )

    display = out_str if out_str.strip() else "(no output)"
    return make_std_response(
        True,
        display.splitlines()[0] if display else "(no output)",
        {"returncode": 0, "stdout": out_str, "stderr": err_str},
    )


def run_tool(args: dict[str, Any]) -> str:
    cb = get_callbacks()
    if "code" not in args:
        return make_std_response(
            False, _("[python_exec error] Provide 'code'."), status="invalid_args"
        )
    return _run_python_code(args, cb)


def describe(_args: dict[str, Any]) -> str:
    """Describe the action without echoing any submitted source code."""
    return str(
        _(
            "describe.python",
            default="Run Python code as a temporary script.",
        )
    )


TOOL_DESCRIBER = describe
