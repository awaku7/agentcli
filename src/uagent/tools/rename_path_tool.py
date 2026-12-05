# -*- coding: utf-8 -*-
"""tools/rename_path_tool.py

Implementation of the rename_path tool.
"""

from __future__ import annotations
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)


from typing import Any

from .safe_file_ops import safe_rename_path
from .tool_policy import (
    CONFIRMATION_GRANTED_ARG,
    CONFIRMATION_GRANTED_TOKEN,
)

BUSY_LABEL = True
STATUS_LABEL = "tool:rename_path"

TOOL_SPEC: dict[str, Any] = {
    "load_order": -1,
    "type": "function",
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "function": {
        "name": "rename_path",
        "description": _(
            "tool.description", default="Rename (move) a file or directory."
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "rename file",
                "move file",
                "rename path",
                "Rename",
                "renombrar archivo",
                "renommer fichier",
                "이름 변경",
                "переименовать",
            ],
        ),
        "x_search_terms_en": [
            "rename file",
            "move file",
            "rename path",
            "Rename",
            "renombrar archivo",
            "renommer fichier",
            "이름 변경",
            "переименовать",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "src": {
                    "type": "string",
                    "description": _(
                        "param.src.description",
                        default="The source path (file or directory). Relative path is recommended.",
                    ),
                },
                "dst": {
                    "type": "string",
                    "description": _(
                        "param.dst.description",
                        default="The destination path (file or directory). Relative path is recommended.",
                    ),
                },
                "overwrite": {
                    "type": "boolean",
                    "description": _(
                        "param.overwrite.description",
                        default="If true, delete and replace the destination if it already exists (requires confirmation).",
                    ),
                    "default": False,
                },
                "mkdirs": {
                    "type": "boolean",
                    "description": _(
                        "param.mkdirs.description",
                        default="If true, create the parent directory of the destination before execution.",
                    ),
                    "default": False,
                },
            },
            "required": ["src", "dst"],
        },
    },
}


def run_tool(args: dict[str, Any]) -> str:
    src = str(args.get("src") or "").strip()
    dst = str(args.get("dst") or "").strip()

    overwrite_raw = args.get("overwrite", False)
    mkdirs_raw = args.get("mkdirs", False)

    if not isinstance(overwrite_raw, bool):
        return make_std_response(
            False, "overwrite must be a boolean", status="invalid_args"
        )
    if not isinstance(mkdirs_raw, bool):
        return make_std_response(
            False, "mkdirs must be a boolean", status="invalid_args"
        )

    overwrite = overwrite_raw
    mkdirs = mkdirs_raw
    # The common dispatcher confirms every rename_path call. Forward that
    # approval so safe_rename_path does not prompt a second time for risky
    # paths or overwrites. Direct runner calls keep the safe layer's own check.
    confirmation_already_granted = (
        args.pop(CONFIRMATION_GRANTED_ARG, None) is CONFIRMATION_GRANTED_TOKEN
    )

    try:
        safe_rename_path(
            src=src,
            dst=dst,
            overwrite=overwrite,
            mkdirs=mkdirs,
            confirmation_already_granted=confirmation_already_granted,
        )
    except Exception as e:
        return make_std_response(False, f"[rename_path error] {type(e).__name__}: {e}")

    return make_std_response(
        True, f"[OK] renamed: {src} -> {dst}", {"src": src, "dst": dst}
    )


def describe(args: dict[str, Any]) -> str:
    """Localized pre-execution action line for UAGENT_SHOW_TOOL_RESULTS=2."""
    return _("describe.rename", default="Renaming a file")


TOOL_DESCRIBER = describe
