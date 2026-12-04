# tools/file_hash_tool.py
"""file_hash_tool

A tool that calculates the hash (e.g., sha256) of a file.

Safety:
- Read-only.
- Rejects paths outside the workdir or dangerous paths (compliant with safe_file_ops_extras).

Output:
- JSON (paths -> hash)
"""

from __future__ import annotations
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)


import hashlib
import os
from typing import Any

from .safe_file_ops_extras import ensure_within_workdir, is_path_dangerous

BUSY_LABEL = True
STATUS_LABEL = "tool:file_hash"


TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "x_parallel_safe": True,
    "function": {
        "name": "file_hash",
        "description": _(
            "tool.description",
            default="Calculates the hash (sha256/sha1/md5) of files.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "hash",
                "sha256",
                "checksum",
                "Hash",
                "hash",
                "hachage",
                "해시",
                "хэш",
            ],
        ),
        "x_search_terms_en": [
            "hash",
            "sha256",
            "checksum",
            "Hash",
            "hash",
            "hachage",
            "해시",
            "хэш",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": _(
                        "param.paths.description",
                        default="An array of target file paths.",
                    ),
                },
                "algo": {
                    "type": "string",
                    "enum": ["sha256", "sha1", "md5"],
                    "default": "sha256",
                    "description": _(
                        "param.algo.description",
                        default="Algorithm.",
                    ),
                },
                "chunk_size": {
                    "type": "integer",
                    "default": 1048576,
                    "description": _(
                        "param.chunk_size.description",
                        default="Chunk size.",
                    ),
                },
            },
            "required": ["paths"],
        },
    },
}


def _hash_file(path: str, algo: str, chunk_size: int) -> str:
    h = hashlib.new(algo)
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk_size)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def run_tool(args: dict[str, Any]) -> str:
    paths = args.get("paths", []) or []
    algo = str(args.get("algo") or "sha256")
    chunk_size = int(args.get("chunk_size") or 1048576)

    if algo not in ("sha256", "sha1", "md5"):
        return make_std_response(False, f"invalid algo: {algo}", status="invalid_args")

    if not isinstance(paths, list) or not paths:
        return make_std_response(
            False, "paths must be a non-empty array", status="invalid_args"
        )

    results: list[dict[str, Any]] = []
    overall_ok = True

    for p in paths:
        p = str(p)
        if is_path_dangerous(p):
            results.append({"path": p, "ok": False, "error": "dangerous path rejected"})
            overall_ok = False
            continue

        try:
            sp = ensure_within_workdir(p)
        except Exception as e:
            results.append({"path": p, "ok": False, "error": f"path not allowed: {e}"})
            overall_ok = False
            continue

        if not os.path.exists(sp) or not os.path.isfile(sp):
            results.append({"path": sp, "ok": False, "error": "file not found"})
            overall_ok = False
            continue

        try:
            digest = _hash_file(sp, algo=algo, chunk_size=chunk_size)
            results.append(
                {
                    "path": sp,
                    "ok": True,
                    "algo": algo,
                    "hash": digest,
                    "size": os.path.getsize(sp),
                }
            )
        except Exception as e:
            results.append(
                {
                    "path": sp,
                    "ok": False,
                    "error": f"hash failed: {type(e).__name__}: {e}",
                }
            )
            overall_ok = False

    ok_count = sum(1 for r in results if r.get("ok"))
    return make_std_response(
        overall_ok,
        f"hashed {ok_count} of {len(results)} file(s)",
        {"results": results},
    )
