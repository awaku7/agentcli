"""run_tests_tool

Wrapper tool for running tests.

Purpose:
- Standardize test execution and return structured results.
- Auto-detect pytest / unittest / npm when framework=auto.

Safety:
- Tests are generally non-hazardous.
- Extra arguments are rejected if they contain shell metacharacters.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
from pathlib import Path
from typing import Any, Optional

from ..runtime.workspace_context import current_workdir_root
from .safe_file_ops_extras import ensure_within_workdir, is_path_dangerous
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

BUSY_LABEL = True
STATUS_LABEL = "tool:run_tests"


_ = make_tool_translator(__file__)


TOOL_SPEC: dict[str, Any] = {
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "type": "function",
    "function": {
        "name": "run_tests",
        "description": _(
            "tool.description",
            default="Run tests (auto-detects pytest/unittest/npm). Extra args with shell metachars rejected.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "test",
                "pytest",
                "unittest",
                "Run tests",
                "ejecutar pruebas",
                "exécuter les tests",
                "테스트 실행",
                "запустить тесты",
            ],
        ),
        "x_search_terms_en": [
            "test",
            "pytest",
            "unittest",
            "Run tests",
            "ejecutar pruebas",
            "exécuter les tests",
            "테스트 실행",
            "запустить тесты",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "framework": {
                    "type": "string",
                    "enum": ["auto", "pytest", "unittest", "npm"],
                    "default": "auto",
                    "description": _(
                        "param.framework.description", default="Test framework type."
                    ),
                },
                "target": {
                    "type": "string",
                    "default": "",
                    "description": _(
                        "param.target.description",
                        default="Target (pytest path, unittest start directory, npm script, etc.). If null, defaults are used.",
                    ),
                },
                "xargs": {
                    "type": "array",
                    "items": {"type": "string"},
                    "default": [],
                    "description": _(
                        "param.xargs.description",
                        default="Additional arguments (array). Rejected if shell metacharacters are present.",
                    ),
                },
                "cwd": {
                    "type": "string",
                    "default": "",
                    "description": _(
                        "param.cwd.description",
                        default="Working directory to run in (must be within workdir). If null, current directory.",
                    ),
                },
                "pythonpath": {
                    "type": "string",
                    "default": "",
                    "description": _(
                        "param.pythonpath.description",
                        default="Additional PYTHONPATH (e.g. 'src'). If provided, it is prefixed for the test command.",
                    ),
                },
                "report": {
                    "type": "string",
                    "enum": ["text", "json"],
                    "default": "json",
                    "description": _(
                        "param.report.description", default="Output format."
                    ),
                },
                "timeout_sec": {
                    "type": "number",
                    "default": 120,
                    "description": _(
                        "param.timeout_sec.description",
                        default="Maximum test execution time in seconds.",
                    ),
                },
            },
        },
    },
}


_META_RE = re.compile(r"(&&|\|\||\||>>|>|<)")


def _reject_if_meta(s: str) -> Optional[str]:
    if _META_RE.search(s or ""):
        return _(
            "error.shell_metacharacters_not_allowed",
            default="shell metacharacters are not allowed in arguments: {arg}",
        ).format(arg=repr(s))
    return None


def _detect_framework(root: Path | None = None) -> str:
    root = root or current_workdir_root()
    if any((root / name).exists() for name in ("pytest.ini", "conftest.py")):
        return "pytest"
    if (root / "package.json").exists():
        return "npm"
    if (root / "tests").is_dir():
        return "unittest"
    return "auto"


def _truncate(label: str, text: str) -> str:
    from .context import get_callbacks

    cb = get_callbacks()
    trunc = getattr(cb, "truncate_output", None) if cb is not None else None
    if callable(trunc):
        try:
            return trunc(label, text, 400_000)
        except Exception:
            return text
    return text


def _quote_cmd_parts(parts: list[str]) -> str:
    if os.name == "nt":
        return subprocess.list2cmdline([str(p) for p in parts])
    return " ".join(shlex.quote(str(p)) for p in parts)


def _cmd_exec_json(
    command: str, cwd: Optional[str], timeout_sec: float
) -> tuple[str, str, int, Optional[str]]:
    try:
        from .cmd_exec_json_tool import run_tool as cmd_exec_json

        out = cmd_exec_json(
            {
                "command": command,
                "cwd": cwd,
                "_timeout_ms": int(timeout_sec * 1000),
                # This helper interprets the result's returncode, so the
                # command must finish inside this call (_sync disables
                # the exec tools' auto-slice to the background).
                "_sync": True,
            }
        )
        obj = json.loads(out)
        if isinstance(obj, dict) and isinstance(obj.get("d"), dict):
            # Standard envelope: command fields live in d.
            obj = obj["d"]
        if obj.get("blocked"):
            return "", "", 1, str(obj.get("reason") or "blocked")
        if obj.get("timeout"):
            return "", "", 124, str(obj.get("message") or "timeout")
        if obj.get("running"):
            # Never report a still-running command as success: its
            # returncode is not known yet.
            return (
                str(obj.get("stdout") or ""),
                str(obj.get("stderr") or ""),
                1,
                "still-running",
            )
        stdout = str(obj.get("stdout") or "")
        stderr = str(obj.get("stderr") or "")
        code = int(obj.get("returncode") or 0)
        return stdout, stderr, code, None
    except Exception as e:
        return (
            "",
            f"cmd_exec_json unavailable: {type(e).__name__}: {e}",
            1,
            "unavailable",
        )


def _apply_pythonpath_prefix(cmd_str: str, pythonpath: Optional[str]) -> str:
    if not pythonpath:
        return cmd_str

    pp = str(pythonpath)
    err = _reject_if_meta(pp)
    if err:
        raise ValueError(err)

    if os.name == "nt":
        return f'set "PYTHONPATH={pp};%PYTHONPATH%" && {cmd_str}'

    return f"PYTHONPATH={shlex.quote(pp)}:$PYTHONPATH {cmd_str}"


def _run_tool_impl(args: dict[str, Any]) -> str:
    framework = str(args.get("framework") or "auto")
    target = args.get("target", None)
    extra_args = args.get("xargs", []) or []
    cwd = args.get("cwd", None)
    pythonpath = args.get("pythonpath", None)
    report = str(args.get("report") or "json")
    try:
        timeout_sec = float(args.get("timeout_sec", 120) or 120)
    except (TypeError, ValueError):
        return json.dumps(
            {"ok": False, "error": "timeout_sec must be a number"},
            ensure_ascii=False,
        )
    if timeout_sec <= 0:
        return json.dumps(
            {"ok": False, "error": "timeout_sec must be greater than zero"},
            ensure_ascii=False,
        )
    timeout_sec = min(timeout_sec, 3600.0)

    if framework not in ("auto", "pytest", "unittest", "npm"):
        return json.dumps(
            {
                "ok": False,
                "error": _(
                    "error.invalid_framework", default="invalid framework: {framework}"
                ).format(framework=framework),
            },
            ensure_ascii=False,
        )

    if report not in ("text", "json"):
        return json.dumps(
            {
                "ok": False,
                "error": _(
                    "error.invalid_report", default="invalid report: {report}"
                ).format(report=report),
            },
            ensure_ascii=False,
        )

    sanitized_args: list[str] = []
    for a in extra_args:
        a = str(a)
        err = _reject_if_meta(a)
        if err:
            return json.dumps({"ok": False, "error": err}, ensure_ascii=False)
        sanitized_args.append(a)

    run_cwd: Optional[str] = None
    if cwd is not None:
        if is_path_dangerous(str(cwd)):
            return json.dumps(
                {
                    "ok": False,
                    "error": _(
                        "error.dangerous_cwd_rejected",
                        default="dangerous cwd rejected: {cwd}",
                    ).format(cwd=cwd),
                },
                ensure_ascii=False,
            )
        try:
            run_cwd = ensure_within_workdir(str(cwd))
        except Exception as e:
            return json.dumps(
                {
                    "ok": False,
                    "error": _(
                        "error.cwd_not_allowed", default="cwd not allowed: {error}"
                    ).format(error=e),
                },
                ensure_ascii=False,
            )

    detected = None
    if framework == "auto":
        detection_root = Path(run_cwd) if run_cwd else current_workdir_root()
        detected = _detect_framework(detection_root)
        if detected == "auto":
            return json.dumps(
                {
                    "ok": False,
                    "error": _(
                        "error.framework_auto_detect_failed",
                        default="framework auto-detect failed",
                    ),
                },
                ensure_ascii=False,
            )
        framework = detected

    cmd_parts: list[str] = []
    if framework == "pytest":
        cmd_parts = ["python", "-m", "pytest", "-q"]
        if target:
            cmd_parts.append(str(target))
        cmd_parts.extend(sanitized_args)
    elif framework == "unittest":
        cmd_parts = ["python", "-m", "unittest", "discover"]
        if target:
            cmd_parts.extend(["-s", str(target)])
        else:
            cmd_parts.extend(["-s", "tests"])
        cmd_parts.extend(sanitized_args)
    elif framework == "npm":
        cmd_parts = ["npm", "test"]
        if target:
            cmd_parts.append(str(target))
        cmd_parts.extend(sanitized_args)
    else:
        return json.dumps(
            {
                "ok": False,
                "error": _(
                    "error.unsupported_framework",
                    default="unsupported framework: {framework}",
                ).format(framework=framework),
            },
            ensure_ascii=False,
        )

    cmd_str = _quote_cmd_parts(cmd_parts)

    try:
        cmd_str = _apply_pythonpath_prefix(cmd_str, pythonpath)
    except Exception as e:
        return json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False)

    if os.name == "nt":
        cmd_str = (
            'set "UAGENT_NON_INTERACTIVE=1" && '
            'set "UAGENT_CONFIRM_TOOLS=0" && ' + cmd_str
        )
    else:
        cmd_str = "UAGENT_NON_INTERACTIVE=1 UAGENT_CONFIRM_TOOLS=0 " + cmd_str
    stdout, stderr, code, err_tag = _cmd_exec_json(
        cmd_str, cwd=run_cwd, timeout_sec=timeout_sec
    )

    stdout_t = _truncate("run_tests stdout", stdout)
    stderr_t = _truncate("run_tests stderr", stderr)

    result: dict[str, Any] = {
        "ok": code == 0,
        "framework": framework,
        "detected": detected,
        "command": cmd_str,
        "cwd": run_cwd,
        "returncode": code,
        "stdout": stdout_t,
        "stderr": stderr_t,
    }
    if err_tag:
        result["error_tag"] = err_tag

    if report == "text":
        # The tool boundary returns JSON only: carry the formatted text
        # report inside the structured result instead of returning it raw.
        result["report"] = (
            f"framework={framework}\n"
            f"cwd={run_cwd}\n"
            f"command={cmd_str}\n"
            f"returncode={code}\n\n"
            f"[stdout]\n{stdout_t}\n\n"
            f"[stderr]\n{stderr_t}\n"
        )

    return json.dumps(result, ensure_ascii=False)


def describe(args: dict[str, Any]) -> str:
    """Localized pre-execution action line for UAGENT_SHOW_TOOL_RESULTS=2."""

    return str(
        _(
            "describe.summary",
            default="Run tests.",
        )
    )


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
