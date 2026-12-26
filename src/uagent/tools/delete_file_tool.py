# tools/delete_file_tool.py
from __future__ import annotations

import json
import os
import shutil
from typing import Any

from .i18n_helper import make_tool_translator
from .response_util import make_std_response
from .safe_file_ops_extras import current_workdir_root, ensure_within_workdir

_ = make_tool_translator(__file__)

BUSY_LABEL = True

TOOL_SPEC: dict[str, Any] = {
    "load_order": -1,
    "type": "function",
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "function": {
        "name": "delete_files",
        "description": _(
            "tool.description",
            default=(
                "Delete one or more files or directories using paths or glob patterns (*, ?, [] and **). Directories are deleted recursively. "
                "Because this is dangerous, confirmation may be required."
            ),
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "delete file",
                "remove file",
                "erase",
                "delete multiple files",
                "delete files by wildcard",
                "Delete file",
                "eliminar archivo",
                "supprimer fichier",
                "파일 삭제",
                "удалить файл",
            ],
        ),
        "x_search_terms_en": [
            "delete file",
            "remove file",
            "erase",
            "delete multiple files",
            "delete files by wildcard",
            "Delete file",
            "eliminar archivo",
            "supprimer fichier",
            "파일 삭제",
            "удалить файл",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "filenames": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": _(
                        "param.filename.description",
                        default="Paths or glob patterns to delete (supports *, ?, [] and **).",
                    ),
                },
                "filename": {
                    "oneOf": [
                        {"type": "string"},
                        {"type": "array", "items": {"type": "string"}},
                    ],
                    "description": _(
                        "param.filename.description",
                        default="Legacy path(s) or glob pattern(s) to delete; supports *, ?, [] and **.",
                    ),
                },
                "skip": {
                    "type": "boolean",
                    "default": False,
                    "description": _(
                        "param.skip.description",
                        default="If true, do not error when the path does not exist.",
                    ),
                },
                "dry_run": {
                    "type": "boolean",
                    "default": True,
                    "description": _(
                        "param.dry_run.description",
                        default="If true, only list matched paths and do not delete anything.",
                    ),
                },
                "allow_dir": {
                    "type": "boolean",
                    "default": True,
                    "description": _(
                        "param.allow_dir.description",
                        default="If true, allow deleting directories matched by glob.",
                    ),
                },
                "confirmed": {
                    "type": "boolean",
                    "default": False,
                },
            },
            "required": [],
        },
    },
}


def _human_confirm(message: str) -> bool:
    from .tool_confirmation import confirm_operation

    return confirm_operation(message, tool_name="delete_files")


def _has_glob_meta(s: str) -> bool:
    # Spec: treat as glob only when meta characters are present.
    return any(ch in s for ch in ("*", "?", "["))


def _resolve_matches(raw_item: str, allow_dir: bool) -> list[str]:
    """Resolve one path/glob input into concrete absolute paths under workdir."""

    if not _has_glob_meta(raw_item):
        safe_path = ensure_within_workdir(raw_item)
        if os.path.normcase(safe_path) == os.path.normcase(
            os.path.realpath(current_workdir_root())
        ):
            raise PermissionError("The workdir root cannot be deleted.")
        if not os.path.exists(safe_path):
            return []
        if os.path.isdir(safe_path) and not allow_dir:
            return []
        return [safe_path]

    import glob

    pattern = os.path.expandvars(os.path.expanduser(raw_item))
    pattern = pattern.replace("\\", os.sep)
    root = current_workdir_root()
    if not os.path.isabs(pattern):
        pattern = os.path.join(str(root), pattern)

    matches = sorted(set(glob.glob(pattern, recursive=True)))

    filtered: list[str] = []
    workdir_root = os.path.normcase(os.path.realpath(root))
    for m in matches:
        try:
            safe_m = ensure_within_workdir(os.path.abspath(m))
        except Exception:
            continue
        if os.path.normcase(safe_m) == workdir_root:
            continue
        if os.path.isdir(safe_m) and not allow_dir:
            continue
        filtered.append(safe_m)

    return filtered


def _run_tool_impl(args: dict[str, Any]) -> str:
    raw_input = args.get("filenames")
    if raw_input is None:
        raw_input = args.get("filename")
    if raw_input is None:
        raw_input = args.get("path")

    # Accept schema name "skip" and legacy/test alias "missing_ok".
    if "skip" in args:
        missing_ok_raw = args.get("skip")
    elif "missing_ok" in args:
        missing_ok_raw = args.get("missing_ok")
    else:
        missing_ok_raw = False
    dry_run_is_set = "dry_run" in args
    dry_run_raw = args.get("dry_run", None)
    allow_dir_raw = args.get("allow_dir", True)
    confirmed_raw = args.get("confirmed", False)

    if not isinstance(missing_ok_raw, bool):
        raise ValueError("skip/missing_ok must be a boolean")
    if dry_run_is_set and not isinstance(dry_run_raw, bool):
        raise ValueError("dry_run must be a boolean")
    if not isinstance(allow_dir_raw, bool):
        raise ValueError("allow_dir must be a boolean")
    if not isinstance(confirmed_raw, bool):
        raise ValueError("confirmed must be a boolean")

    missing_ok = missing_ok_raw
    allow_dir = allow_dir_raw
    # confirmed=True is a legacy model argument, never trusted as approval.
    # The common host dispatcher exclusively grants the execution approval.

    if isinstance(raw_input, str):
        items = [raw_input.strip()] if raw_input.strip() else []
    elif isinstance(raw_input, list):
        items = []
        for i, v in enumerate(raw_input):
            if not isinstance(v, str):
                raise ValueError(f"filenames list item at index {i} must be a string")
            vv = v.strip()
            if vv:
                items.append(vv)
    else:
        raise ValueError("filenames must be a string or a list of strings")

    if not items:
        raise ValueError("at least one filename is required")

    # Default behavior (matches tests/spec intent):
    # - If dry_run is explicitly provided, honor it.
    # - Otherwise, default to dry_run=True when any glob pattern is used.
    if dry_run_is_set:
        dry_run = dry_run_raw
    else:
        dry_run = any(_has_glob_meta(it) for it in items)

    missing_items: list[str] = []
    all_matches: list[str] = []
    seen: set[str] = set()

    for item in items:
        matches = _resolve_matches(item, allow_dir=allow_dir)
        if not matches:
            missing_items.append(item)
            continue
        for p in matches:
            if p not in seen:
                seen.add(p)
                all_matches.append(p)

    if missing_items and not missing_ok:
        raise FileNotFoundError(f"No paths matched: {missing_items[0]}")

    if not all_matches:
        return json.dumps(
            {
                "ok": True,
                "deleted": False,
                "matches": [],
                "count": 0,
                "missing": missing_items,
            },
            ensure_ascii=False,
        )

    if dry_run:
        return json.dumps(
            {
                "ok": True,
                "dry_run": True,
                "matches": all_matches,
                "count": len(all_matches),
                "missing": missing_items,
            },
            ensure_ascii=False,
        )

    preview_list = "\n".join(all_matches)
    msg = _(
        "confirm.delete_paths_bulk",
        default=(
            "Delete {count} paths?\n\n{paths}\n\nEnter y to proceed, or c to cancel."
        ),
    ).format(count=len(all_matches), paths=preview_list)

    from .tool_confirmation import dispatcher_approved

    if not dispatcher_approved("delete_files") and not _human_confirm(msg):
        return json.dumps({"ok": False, "cancelled": True}, ensure_ascii=False)

    deleted: list[str] = []
    delete_targets: list[str] = []
    selected_directories: set[str] = set()
    for p in sorted(all_matches, key=lambda path: (path.count(os.sep), path)):
        parent = os.path.dirname(p)
        covered = False
        while parent:
            if parent in selected_directories:
                covered = True
                break
            next_parent = os.path.dirname(parent)
            if next_parent == parent:
                break
            parent = next_parent
        if not covered:
            delete_targets.append(p)
            if os.path.isdir(p):
                selected_directories.add(p)

    for p in delete_targets:
        if os.path.isdir(p):
            shutil.rmtree(p)
        else:
            os.remove(p)
        deleted.append(p)

    payload: dict[str, Any] = {
        "ok": True,
        "deleted": True,
        "matches": deleted,
        "count": len(deleted),
        "missing": missing_items,
    }

    if len(items) == 1 and len(deleted) == 1 and not _has_glob_meta(items[0]):
        payload["path"] = deleted[0]

    return json.dumps(payload, ensure_ascii=False)


def describe(args: dict[str, Any]) -> str:
    """Localized pre-execution action line for UAGENT_SHOW_TOOL_RESULTS=2."""
    dry_run = (args or {}).get("dry_run", True)
    if dry_run is None:
        dry_run = True
    key = "describe.dry_run" if bool(dry_run) else "describe.delete"
    default = "Listing deletion targets" if bool(dry_run) else "Deleting a file"
    return _(key, default=default)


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
