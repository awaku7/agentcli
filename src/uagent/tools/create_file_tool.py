# tools/create_file_tool.py

from __future__ import annotations

import os
from typing import Any

from .i18n_helper import make_tool_translator
from .response_util import make_std_response
from .safe_file_ops_extras import automatic_backups_enabled, ensure_within_workdir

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
        "name": "create_file",
        "description": _(
            "tool.description",
            default="Create a text file. Optional overwrite with backup (.org). Choose encoding for Excel (utf-8-sig) or programmatic (utf-8).",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "create file",
                "new file",
                "write file",
                "Create file",
                "crear archivo",
                "créer fichier",
                "파일 만들기",
                "создать файл",
            ],
        ),
        "x_search_terms_en": [
            "create file",
            "new file",
            "write file",
            "Create file",
            "crear archivo",
            "créer fichier",
            "파일 만들기",
            "создать файл",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "filename": {
                    "type": "string",
                    "description": _(
                        "param.filename.description",
                        default="File path to create.",
                    ),
                },
                "content": {
                    "type": "string",
                    "description": _(
                        "param.content.description",
                        default="Text content.",
                    ),
                },
                "encoding": {
                    "type": "string",
                    "description": _(
                        "param.encoding.description",
                        default="Encoding (e.g. utf-8, cp932; default: utf-8).",
                    ),
                },
                "overwrite": {
                    "type": "boolean",
                    "description": _(
                        "param.overwrite.description",
                        default="Overwrite if exists (default: false).",
                    ),
                },
            },
            "required": ["content"],
        },
    },
}


def _backup_path(path: str) -> str:
    base = path + ".org"
    if not os.path.exists(base):
        return base
    i = 1
    while True:
        cand = f"{path}.org{i}"
        if not os.path.exists(cand):
            return cand
        i += 1


def run_tool(args: dict[str, Any]) -> str:
    try:
        raw_filename = str(args.get("filename") or args.get("path") or "").strip()
        content = str(args.get("content", ""))
        encoding_raw = args.get("encoding")
        if encoding_raw is None or str(encoding_raw).strip() == "":
            ext = os.path.splitext(raw_filename)[1].lower()
            encoding = "utf-8-sig" if ext in (".csv", ".tsv") else "utf-8"
        else:
            encoding = str(encoding_raw)
        overwrite_raw = args.get("overwrite", False)
        if not isinstance(overwrite_raw, bool):
            return make_std_response(
                False, "overwrite must be a boolean", status="invalid_args"
            )
        overwrite = overwrite_raw

        if not raw_filename:
            return make_std_response(
                False,
                _("err.path_missing", default="filename/path is required"),
                status="invalid_args",
            )

        safe_path = ensure_within_workdir(raw_filename)
        existed_before = os.path.exists(safe_path)

        if existed_before and not overwrite:
            return make_std_response(
                False,
                _(
                    "err.file_exists",
                    default="File already exists: {path}",
                ).format(path=safe_path),
            )

        backup_path = None
        backups_enabled = automatic_backups_enabled(safe_path)
        if existed_before and overwrite and backups_enabled:
            backup_path = _backup_path(safe_path)
            with open(safe_path, "rb") as fsrc, open(backup_path, "wb") as fdst:
                fdst.write(fsrc.read())

        os.makedirs(os.path.dirname(safe_path) or ".", exist_ok=True)
        with open(safe_path, "w", encoding=encoding, newline="") as f:
            f.write(content)

        message = (
            _("msg.created", default="Created file: {path}").format(path=safe_path)
            if not existed_before
            else _("msg.overwrote", default="Overwrote file: {path}").format(
                path=safe_path
            )
        )
        return make_std_response(
            True,
            message,
            {
                "path": safe_path,
                "created": not existed_before,
                "overwritten": bool(existed_before and overwrite),
                "backup_path": backup_path,
                "backup_suppressed": bool(
                    existed_before and overwrite and not backups_enabled
                ),
                "encoding": encoding,
            },
        )
    except Exception as e:
        return make_std_response(False, str(e))


def describe(args: dict[str, Any]) -> str:
    """Localized pre-execution action line for UAGENT_SHOW_TOOL_RESULTS=2."""
    return _("describe.write", default="Writing a file")


TOOL_DESCRIBER = describe
