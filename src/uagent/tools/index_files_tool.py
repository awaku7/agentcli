from __future__ import annotations
from ..runtime.workspace_context import resolve_workspace_path
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)


import os
import glob
from typing import Any

from ..env_utils import env_get

_ENABLE_SEMANTIC_SEARCH = str(
    env_get("UAGENT_ENABLE_SEMANTIC_SEARCH") or ""
).strip().lower() in {"1", "true", "yes", "on"}

if _ENABLE_SEMANTIC_SEARCH:
    try:
        from . import semantic_search_files_tool as vec_tool

        sync_file = getattr(vec_tool, "sync_file", None)
    except Exception:
        sync_file = None
        _ENABLE_SEMANTIC_SEARCH = False
else:
    sync_file = None

BUSY_LABEL = True
STATUS_LABEL = "tool:index_files"


if not _ENABLE_SEMANTIC_SEARCH:
    TOOL_SPEC = None  # type: ignore[assignment]
else:
    TOOL_SPEC: dict[str, Any] = {
        "type": "function",
        "tool_level": 1,
        # "std": every run_tool return is a standard-envelope JSON object
        # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
        "std": 1,
        "function": {
            "name": "index_files",
            "description": _(
                "tool.description",
                default="Indexes specified files or directories (glob pattern) into the vector DB to enable semantic search (semantic_search_files). This is useful for preparing documents for semantic queries.",
            ),
            "x_search_terms": _(
                "x_search_terms",
                default=[
                    "index_files",
                    "index files",
                    "file indexing",
                    "indexing files",
                    "semantic indexing",
                    "vector index",
                    "build index",
                    "batch index",
                    "index directory",
                    "glob index",
                ],
            ),
            "x_search_terms_en": [
                "index_files",
                "index files",
                "file indexing",
                "indexing files",
                "semantic indexing",
                "vector index",
                "build index",
                "batch index",
                "index directory",
                "glob index",
            ],
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {
                        "type": "string",
                        "description": _(
                            "param.pattern.description",
                            default="The target file name, directory name, or glob pattern (e.g., 'src/**/*.py', '*.md').",
                        ),
                    },
                    "root_path": {
                        "type": "string",
                        "description": _(
                            "param.root_path.description",
                            default="The root directory for search and indexing. Defaults to current directory.",
                        ),
                        "default": ".",
                    },
                    "recur": {
                        "type": "boolean",
                        "description": _(
                            "param.recur.description",
                            default="Whether to search recursively when the pattern contains '**'.",
                        ),
                        "default": True,
                    },
                },
                "required": ["pattern"],
            },
        },
    }


def run_tool(args: dict[str, Any]) -> str:
    if sync_file is None:
        return make_std_response(
            False,
            _(
                "err.vec_unavailable",
                default="Error: The semantic search module (semantic_search_files_tool) is not available, so indexing cannot be performed.",
            ),
            status="denied",
        )

    pattern = str(args.get("pattern", ""))
    root_path = str(args.get("root_path", "."))
    recursive = bool(args.get("recur", True))

    if not pattern:
        return make_std_response(
            False,
            _("err.pattern_required", default="Error: pattern is required."),
            status="invalid_args",
        )

    root_abs = os.path.abspath(resolve_workspace_path(root_path))
    if not os.path.isdir(root_abs):
        return make_std_response(
            False,
            _(
                "err.root_not_dir",
                default="Error: root_path is not a directory: {root_path}",
            ).format(root_path=root_path),
            status="invalid_args",
        )

    search_pattern = os.path.join(root_abs, pattern)

    try:
        files = glob.glob(search_pattern, recursive=recursive)
    except Exception as e:
        return make_std_response(
            False,
            _("err.glob_fail", default="Error: Failed to parse pattern: {err}").format(
                err=e
            ),
            status="invalid_args",
        )

    from uagent.utils.scan_filters import is_ignored_path

    def _is_binary_file(path: str) -> bool:
        try:
            with open(path, "rb") as fh:
                chunk = fh.read(4096)
            if not chunk:
                return False
            if b"\x00" in chunk:
                return True
            try:
                chunk.decode("utf-8")
                return False
            except Exception:
                return True
        except Exception:
            return True

    target_files = [
        f
        for f in files
        if os.path.isfile(f) and (not is_ignored_path(f)) and (not _is_binary_file(f))
    ]

    if not target_files:
        _text = _(
            "out.not_found",
            default="No files were found matching the pattern '{pattern}'.",
        ).format(pattern=pattern)
        return make_std_response(True, _text, {"text": _text})

    success_count = 0
    error_count = 0
    error_details = []
    total_count = len(target_files)

    for idx, fpath in enumerate(target_files, start=1):
        print(f"[index_files] {idx}/{total_count}: {fpath}")
        try:
            sync_file(fpath, root_abs)
            success_count += 1
        except Exception as e:
            error_count += 1
            error_details.append(f"{fpath}: {e}")

    result = [
        _("out.completed", default="Indexing process completed."),
        _("out.pattern", default="Target pattern: {pattern}").format(pattern=pattern),
        _("out.root", default="Root directory: {root_abs}").format(root_abs=root_abs),
        _("out.total", default="Total files: {count}").format(count=total_count),
        _("out.success", default="Success: {count}").format(count=success_count),
    ]
    if error_count > 0:
        result.append(
            _("out.fail", default="Failed: {count}").format(count=error_count)
        )
        result.extend(f"  {detail}" for detail in error_details[:5])

    if success_count == 0:
        _text = "\n".join(result)
        return make_std_response(False, error_details[0], {"text": _text})

    result.append(
        _(
            "out.footer",
            default="\nYou can now search these files using `semantic_search_files`.",
        )
    )

    _text = "\n".join(result)
    return make_std_response(True, _text.splitlines()[0], {"text": _text})
