# tools/file_exists.py
from __future__ import annotations

import json
import os
import time
from typing import Any, Optional

from .arg_util import get_path
from .i18n_helper import make_tool_translator
from .response_util import make_std_response
from ..runtime.workspace_context import resolve_workspace_path

_ = make_tool_translator(__file__)

BUSY_LABEL = True
STATUS_LABEL = "tool:file_exists"

TOOL_SPEC: dict[str, Any] = {
    "load_order": -1,
    "type": "function",
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "x_parallel_safe": True,
    "function": {
        "name": "file_exists",
        "description": _(
            "tool.description",
            default="Checks whether one or more paths identify existing files or directories and returns metadata for each.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "exists",
                "check file",
                "check path",
                "Check existence",
                "comprobar archivo",
                "vérifier fichier",
                "존재 확인",
                "проверить файл",
            ],
        ),
        "x_search_terms_en": [
            "exists",
            "check file",
            "check path",
            "Check existence",
            "comprobar archivo",
            "vérifier fichier",
            "존재 확인",
            "проверить файл",
        ],
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": _(
                        "param.paths.description",
                        default="Required array of file or directory paths to check. Use a one-item array for a single path. Results preserve the input order.",
                    ),
                },
            },
            "required": ["paths"],
        },
    },
}


def _fmt_ts(ts: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


def _resolve_owner_group(path: str, st: os.stat_result) -> tuple[str, str]:
    # POSIX: resolve from uid/gid
    if os.name != "nt":
        owner = "unknown"
        group = "unknown"
        try:
            import pwd  # type: ignore

            owner = pwd.getpwuid(st.st_uid).pw_name
        except Exception:
            try:
                owner = str(st.st_uid)
            except Exception:
                pass

        try:
            import grp  # type: ignore

            group = grp.getgrgid(st.st_gid).gr_name
        except Exception:
            try:
                group = str(st.st_gid)
            except Exception:
                pass

        return owner, group

    # Windows: try pywin32 for owner/group SID lookup
    try:
        import win32security  # type: ignore

        sec_info = (
            win32security.OWNER_SECURITY_INFORMATION
            | win32security.GROUP_SECURITY_INFORMATION
        )
        sd = win32security.GetFileSecurity(path, sec_info)

        owner_sid = sd.GetSecurityDescriptorOwner()
        group_sid = sd.GetSecurityDescriptorGroup()

        owner_name, owner_domain, _ = win32security.LookupAccountSid(None, owner_sid)
        group_name, group_domain, _ = win32security.LookupAccountSid(None, group_sid)

        owner = f"{owner_domain}\\{owner_name}" if owner_domain else owner_name
        group = f"{group_domain}\\{group_name}" if group_domain else group_name
        return owner, group
    except Exception:
        # Fallback when pywin32 is unavailable or ACL lookup fails
        return "unknown", "unknown"


def _inspect_path(expanded: str) -> dict[str, Any]:
    if not os.path.exists(expanded):
        return {"path": expanded, "exists": False}

    is_dir = os.path.isdir(expanded)
    st = os.stat(expanded)
    mtime = _fmt_ts(st.st_mtime)
    atime = _fmt_ts(st.st_atime)
    ctime = _fmt_ts(st.st_ctime)

    birthtime_val: Optional[float] = getattr(st, "st_birthtime", None)
    created_time_best_effort = (
        _fmt_ts(birthtime_val) if birthtime_val is not None else ctime
    )
    created_time_basis = (
        "birthtime"
        if birthtime_val is not None
        else ("ctime" if os.name == "nt" else "ctime(metadata-change-time)")
    )
    owner, group = _resolve_owner_group(expanded, st)
    size_str = "n/a (directory)" if is_dir else f"{st.st_size} bytes"
    return {
        "path": expanded,
        "exists": True,
        "is_dir": is_dir,
        "size": size_str,
        "created_time": created_time_best_effort,
        "created_time_basis": created_time_basis,
        "mtime": mtime,
        "atime": atime,
        "ctime": ctime,
        "owner": owner,
        "group": group,
    }


def _run_tool_impl(args: dict[str, Any]) -> str:
    raw_paths = args.get("paths")
    if raw_paths is None or raw_paths == []:
        return json.dumps(
            {
                "ok": False,
                "error": _(
                    "err.path_empty", default="[file_exists error] path is empty"
                ),
            },
            ensure_ascii=False,
        )
    if not isinstance(raw_paths, list):
        return json.dumps(
            {
                "ok": False,
                "error": _(
                    "err.paths_invalid",
                    default="Provide a list of non-empty paths.",
                ),
            },
            ensure_ascii=False,
        )

    if all(isinstance(path, str) and path.strip() for path in raw_paths):
        items = [path.strip() for path in raw_paths]
    else:
        return json.dumps(
            {
                "ok": False,
                "error": _(
                    "err.paths_invalid",
                    default="Provide a list of non-empty paths.",
                ),
            },
            ensure_ascii=False,
        )

    expanded_paths = [
        resolve_workspace_path(get_path({"path": path}, "path", "")) for path in items
    ]
    if any(not path for path in expanded_paths):
        return json.dumps(
            {
                "ok": False,
                "error": _(
                    "err.path_empty", default="[file_exists error] path is empty"
                ),
            },
            ensure_ascii=False,
        )

    results: list[dict[str, Any]] = []
    for path in expanded_paths:
        try:
            results.append(_inspect_path(path))
        except Exception as e:
            results.append({"path": path, "error": f"{type(e).__name__}: {e}"})
    return json.dumps(
        {
            "ok": True,
            "results": results,
            "count": len(results),
            "existing_count": sum(1 for result in results if result.get("exists")),
        },
        ensure_ascii=False,
    )


def run_tool(args: dict[str, Any]) -> str:
    """Tool boundary: convert the implementation's payload to the envelope.

    _run_tool_impl returns the tool's JSON payload (an "ok" flag, an
    optional "error" string, and result fields). Every failure
    here is an argument problem, so failures map to the args outcome.
    """
    payload = json.loads(_run_tool_impl(args))
    data = {key: value for key, value in payload.items() if key not in ("ok", "error")}
    if payload.get("ok"):
        return make_std_response(
            True,
            f"{payload.get('existing_count', 0)} of {payload.get('count', 0)} path(s) exist",
            data,
        )
    return make_std_response(
        False, str(payload.get("error") or "error"), data, status="invalid_args"
    )
