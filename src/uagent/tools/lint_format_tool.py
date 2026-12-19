# tools/lint_format_tool.py
"""lint_format_tool

Wrapper tool for running static analysis and formatters.

- Python: Prioritizes ruff / black / mypy
- JavaScript: Does not execute npx aggressively for safety (avoids unintended downloads)

Safety:
- mode=fix modifies files, so the common tool policy requests confirmation.
- Arguments are received as an array and rejected if they contain dangerous shell metacharacters.

Implementation:
- Utilizes cmd_exec_json_tool.
"""

from __future__ import annotations
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)


import json
import os
import re
import shlex
import subprocess
from pathlib import Path
from typing import Any, Optional

from .safe_file_ops_extras import ensure_within_workdir, is_path_dangerous

BUSY_LABEL = True
STATUS_LABEL = "tool:lint_format"


TOOL_SPEC: dict[str, Any] = {
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "type": "function",
    "function": {
        "name": "lint_format",
        "description": _(
            "tool.description",
            default="Run static analysis/formatters (ruff/black/mypy). mode=fix modifies files, needs confirmation.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "lint_format",
                "lint format",
                "lint",
                "format",
                "ruff",
                "black",
            ],
        ),
        "x_search_terms_en": [
            "lint_format",
            "lint format",
            "lint",
            "format",
            "ruff",
            "black",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "tools": {
                    "type": "array",
                    "items": {"type": "string"},
                    "default": [],
                    "description": _(
                        "param.tools.description",
                        default="An array of tool names to run. If empty, tools are auto-selected (ruff, black, mypy in that order).",
                    ),
                },
                "mode": {
                    "type": "string",
                    "enum": ["check", "fix"],
                    "default": "check",
                    "description": _(
                        "param.mode.description",
                        default="Execution mode: check=check only / fix=auto-fix",
                    ),
                },
                "targets": {
                    "type": "array",
                    "items": {"type": "string"},
                    "default": ["."],
                    "description": _(
                        "param.targets.description",
                        default="An array of target paths (must be under workdir).",
                    ),
                },
                "xargs": {
                    "type": "array",
                    "items": {"type": "string"},
                    "default": [],
                    "description": _(
                        "param.xargs.description",
                        default="Additional arguments (array). Dangerous metacharacters are rejected.",
                    ),
                },
                "cwd": {
                    "type": "string",
                    "default": "",
                    "description": _(
                        "param.cwd.description",
                        default="Working dir (under workdir).",
                    ),
                },
                "auto_install": {
                    "type": "boolean",
                    "default": True,
                    "description": _(
                        "param.auto_install.description",
                        default=(
                            "Automatically install missing formatter/linter tools with pip before running."
                        ),
                    ),
                },
            },
        },
    },
}


_META_RE = re.compile(r"(&&|\|\||[&|;!<>`$])")


def _reject_if_meta(s: str) -> Optional[str]:
    if _META_RE.search(s or ""):
        return f"shell metacharacters are not allowed in arguments: {s!r}"
    return None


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
    command: str, cwd: Optional[str]
) -> tuple[str, str, int, Optional[str]]:
    try:
        from .cmd_exec_json_tool import run_tool as cmd_exec_json

        out = cmd_exec_json({"command": command, "cwd": cwd, "_sync": True})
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
            # returncode is not known yet. (_sync above disables the
            # auto-slice for this helper's calls; this guards any
            # other path that could still hand back a running result.)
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


def _tool_exists_py(module: str) -> bool:
    """Return True if `python -m <module> --version` succeeds."""
    so, se, code, _ = _cmd_exec_json(f"python -m {module} --version", cwd=None)
    return code == 0


def _tool_exists_mdformat() -> bool:
    """mdformat doesn't have a stable `--version`; use `--help` to detect."""
    so, se, code, _ = _cmd_exec_json("python -m mdformat --help", cwd=None)
    return code == 0


def _pip_install(package: str) -> bool:
    so, se, code, _ = _cmd_exec_json(
        f"python -m pip install --disable-pip-version-check {package}", cwd=None
    )
    return code == 0


def _ensure_py_tool(module: str, auto_install: bool) -> bool:
    if _tool_exists_py(module):
        return True
    if not auto_install:
        return False
    return _pip_install(module) and _tool_exists_py(module)


def _ensure_mdformat_tool(auto_install: bool) -> bool:
    if _tool_exists_mdformat():
        return True
    if not auto_install:
        return False
    return _pip_install("mdformat") and _tool_exists_mdformat()


_TOOL_SUFFIXES: dict[str, set[str]] = {
    "ruff": {".py"},
    "black": {".py"},
    "mypy": {".py"},
    "mdformat": {".md"},
}


def _collect_targets_for_tool(
    targets: list[str], tool: str
) -> tuple[list[str], list[str]]:
    suffixes = _TOOL_SUFFIXES.get(tool, set())
    matched: list[str] = []
    missing: list[str] = []
    seen: set[str] = set()

    for target in targets:
        p = Path(target)
        if not p.exists():
            missing.append(str(p))
            continue

        if p.is_file():
            if p.suffix.lower() in suffixes:
                item = str(p)
                if item not in seen:
                    seen.add(item)
                    matched.append(item)
            continue

        if p.is_dir():
            for child in p.rglob("*"):
                if child.is_file() and child.suffix.lower() in suffixes:
                    item = str(child)
                    if item not in seen:
                        seen.add(item)
                        matched.append(item)
            continue

    return matched, missing


def _run_tool_impl(args: dict[str, Any]) -> str:
    tools = args.get("tools", []) or []
    mode = str(args.get("mode") or "check")
    targets = args.get("targets", ["."]) or ["."]
    extra_args = args.get("xargs", []) or []
    cwd = args.get("cwd", None)

    if mode not in ("check", "fix"):
        return json.dumps(
            {"ok": False, "error": f"invalid mode: {mode}"}, ensure_ascii=False
        )

    sanitized_extra: list[str] = []
    for a in extra_args:
        a = str(a)
        err = _reject_if_meta(a)
        if err:
            return json.dumps({"ok": False, "error": err}, ensure_ascii=False)
        sanitized_extra.append(a)

    safe_targets: list[str] = []
    for t in targets:
        t = str(t)
        if is_path_dangerous(t):
            return json.dumps(
                {"ok": False, "error": f"dangerous target rejected: {t}"},
                ensure_ascii=False,
            )
        try:
            safe_targets.append(ensure_within_workdir(t))
        except Exception as e:
            return json.dumps(
                {"ok": False, "error": f"target not allowed: {e}"}, ensure_ascii=False
            )

    run_cwd: Optional[str] = None
    if cwd is not None:
        if is_path_dangerous(str(cwd)):
            return json.dumps(
                {"ok": False, "error": f"dangerous cwd rejected: {cwd}"},
                ensure_ascii=False,
            )
        try:
            run_cwd = ensure_within_workdir(str(cwd))
        except Exception as e:
            return json.dumps(
                {"ok": False, "error": f"cwd not allowed: {e}"}, ensure_ascii=False
            )

    selected: list[str] = []
    if tools:
        selected = [str(x) for x in tools]
    else:
        if _tool_exists_py("ruff"):
            selected.append("ruff")
        if _tool_exists_py("black"):
            selected.append("black")
        if _tool_exists_py("mypy"):
            selected.append("mypy")
        if _tool_exists_mdformat():
            selected.append("mdformat")

    if not selected:
        return json.dumps(
            {"ok": False, "error": "no supported tools found (ruff/black/mypy)"},
            ensure_ascii=False,
        )

    overall_ok = True
    results: list[dict[str, Any]] = []

    for tool in selected:
        tool_safe_targets = safe_targets

        if tool == "ruff":
            if mode == "check":
                cmd_parts = (
                    ["python", "-m", "ruff", "check"]
                    + tool_safe_targets
                    + sanitized_extra
                )
            else:
                cmd_parts = (
                    ["python", "-m", "ruff", "check", "--fix"]
                    + tool_safe_targets
                    + sanitized_extra
                )
        elif tool == "black":
            if mode == "check":
                cmd_parts = (
                    ["python", "-m", "black", "--check"]
                    + tool_safe_targets
                    + sanitized_extra
                )
            else:
                cmd_parts = (
                    ["python", "-m", "black"] + tool_safe_targets + sanitized_extra
                )
        elif tool == "mypy":
            cmd_parts = ["python", "-m", "mypy"] + tool_safe_targets + sanitized_extra
        elif tool == "mdformat":
            if mode == "check":
                cmd_parts = (
                    ["python", "-m", "mdformat", "--check"]
                    + tool_safe_targets
                    + sanitized_extra
                )
            else:
                cmd_parts = (
                    ["python", "-m", "mdformat"] + tool_safe_targets + sanitized_extra
                )
        else:
            results.append({"tool": tool, "ok": False, "error": "unsupported tool"})
            overall_ok = False
            continue

        cmd_str = _quote_cmd_parts(cmd_parts)
        so, se, code, err_tag = _cmd_exec_json(cmd_str, cwd=run_cwd)
        so_t = _truncate(f"{tool} stdout", so)
        se_t = _truncate(f"{tool} stderr", se)

        ok = code == 0
        if not ok:
            overall_ok = False

        r: dict[str, Any] = {
            "tool": tool,
            "command": cmd_str,
            "cwd": run_cwd,
            "returncode": code,
            "ok": ok,
            "stdout": so_t,
            "stderr": se_t,
        }
        if err_tag:
            r["error_tag"] = err_tag
        results.append(r)

    return json.dumps(
        {"ok": overall_ok, "mode": mode, "results": results}, ensure_ascii=False
    )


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
