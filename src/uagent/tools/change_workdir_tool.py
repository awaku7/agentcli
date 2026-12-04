# tools/change_workdir_tool.py
from __future__ import annotations

import json
import os
from typing import Any

from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

BUSY_LABEL = True

TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "function": {
        "name": "change_workdir",
        "description": _(
            "tool.description",
            default="Change the current working directory after user confirmation.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "change directory",
                "cd",
                "switch dir",
                "Change directory",
                "cambiar directorio",
                "changer de répertoire",
                "디렉터리 변경",
                "сменить директорию",
            ],
        ),
        "x_search_terms_en": [
            "change directory",
            "cd",
            "switch dir",
            "Change directory",
            "cambiar directorio",
            "changer de répertoire",
            "디렉터리 변경",
            "сменить директорию",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "new_dir": {
                    "type": "string",
                    "description": _(
                        "param.new_dir.description",
                        default="The new directory path to switch to. Required.",
                    ),
                },
                "confirm": {
                    "type": "boolean",
                    "default": True,
                    "description": _(
                        "param.confirm.description",
                        default="Whether to ask for user confirmation. Default is True.",
                    ),
                },
            },
            "required": ["new_dir"],
        },
    },
}


def _run_tool_impl(args: dict[str, Any]) -> str:
    new_dir = str(args.get("new_dir") or "").strip()
    confirm = bool(args.get("confirm", True))

    if not new_dir:
        raise ValueError("new_dir is required")

    # Resolve ~ etc.
    expanded = os.path.expanduser(new_dir)
    expanded = os.path.abspath(expanded)

    if confirm:
        from .tool_confirmation import confirm_operation

        msg = _(
            "confirm.change_workdir",
            default="Change workdir to: {path}?\nEnter y to proceed, or c to cancel.",
        ).format(path=expanded, new_dir=expanded)
        if not confirm_operation(msg, tool_name="change_workdir"):
            import json

            return json.dumps({"ok": False, "cancelled": True}, ensure_ascii=False)

    prev = os.getcwd()
    os.chdir(expanded)
    now = os.getcwd()

    # Record workdir change to the log for later :load restoration
    try:
        from .context import get_callbacks
        import json

        cb = get_callbacks()
        if cb and cb.log_message:
            cwd_content = "[CWD] " + json.dumps(
                {
                    "event": "cd",
                    "path": now,
                    "prev": prev,
                    "src": new_dir,
                    "resolved": expanded,
                },
                ensure_ascii=False,
            )
            cb.log_message({"role": "system", "content": cwd_content})
    except Exception:
        pass

    return now


def describe(args: dict[str, Any]) -> str:
    """Localized pre-execution action line for UAGENT_SHOW_TOOL_RESULTS=2."""
    return _("describe.change_dir", default="Changing the working directory.")


TOOL_DESCRIBER = describe


def run_tool(args: dict[str, Any]) -> str:
    """Tool boundary: convert the implementation's payload to the envelope."""
    raw = _run_tool_impl(args)
    try:
        payload = json.loads(raw)
    except (ValueError, TypeError):
        # The success return is the new working directory as a bare path.
        return make_std_response(True, raw, {"path": raw})
    if not isinstance(payload, dict):
        return make_std_response(True, raw, {"path": raw})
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
    if payload.get("cancelled"):
        return make_std_response(False, "cancelled", data, status="cancelled")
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
