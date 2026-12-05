# tools/skills_list_tool.py
"""skills_list_tool implementation for scanning Agent Skills."""

from __future__ import annotations

import os
from typing import Any

from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

from .agent_skills_shared import (
    get_default_skill_roots,
    load_skill_frontmatter_only,
    skill_md_path,
    validate_skill_frontmatter,
)

STATUS_LABEL = "tool:skills_list"

TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "function": {
        "name": "skills_list",
        "description": _(
            "tool.description",
            default="Returns a list of skills under the specified root (reads frontmatter only) based on Agent Skills spec (SKILL. md).",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "skills_list",
                "skills list",
                "agent skill",
                "skill management",
                "skill file",
                "SKILL.md",
            ],
        ),
        "x_search_terms_en": [
            "skills_list",
            "skills list",
            "agent skill",
            "skill management",
            "skill file",
            "SKILL.md",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "root_dir": {
                    "type": "string",
                    "description": _(
                        "param.root_dir.description",
                        default="Root directory for skill search. Uses UAGENT_SKILLS_DIRS (os.",
                    ),
                },
                "recur": {
                    "type": "boolean",
                    "description": _(
                        "param.recur.description",
                        default="Whether to search recursively (default: true).",
                    ),
                    "default": True,
                },
                "include_invalid": {
                    "type": "boolean",
                    "description": _(
                        "param.include_invalid.description",
                        default="Whether to include skills that failed parsing or validation (default: true).",
                    ),
                    "default": True,
                },
                "strict": {
                    "type": "boolean",
                    "description": _(
                        "param.strict.description",
                        default="Whether to treat validation warnings as errors (default: false).",
                    ),
                    "default": False,
                },
            },
            "required": [],
        },
    },
}


def _iter_candidate_skill_dirs(root_dir: str, recursive: bool) -> list[str]:
    out: list[str] = []
    root_dir = os.path.abspath(root_dir)

    if not os.path.isdir(root_dir):
        return out

    # ``root_dir`` may itself be a skill directory. This is especially
    # important for non-recursive scans: callers often pass the path selected
    # from a previous skills listing and use ``recur=false``. The old code
    # only inspected children in that mode, returned an empty list, and made
    # small models retry the identical skills_list call instead of proceeding
    # to skills_load.
    if os.path.isfile(os.path.join(root_dir, "SKILL.md")):
        out.append(root_dir)
        if not recursive:
            return out

    if recursive:
        for dirpath, dirnames, filenames in os.walk(root_dir):
            base = os.path.basename(dirpath)
            if base in (".git", "node_modules", "__pycache__", ".venv", "venv"):
                dirnames[:] = []
                continue

            if "SKILL.md" in filenames and os.path.abspath(dirpath) != root_dir:
                out.append(dirpath)
    else:
        for entry in os.scandir(root_dir):
            if not entry.is_dir():
                continue
            if os.path.isfile(os.path.join(entry.path, "SKILL.md")):
                out.append(entry.path)

    return out


def run_tool(args: dict[str, Any]) -> str:
    root_dir = (args or {}).get("root_dir")
    recursive = bool((args or {}).get("recur", (args or {}).get("recursive", True)))
    include_invalid = bool((args or {}).get("include_invalid", True))
    strict = bool((args or {}).get("strict", False))

    roots: list[str]
    if isinstance(root_dir, str) and root_dir.strip():
        roots = [root_dir.strip()]
    else:
        roots = get_default_skill_roots()

    results: list[dict[str, Any]] = []

    for r in roots:
        for skill_dir in _iter_candidate_skill_dirs(r, recursive=recursive):
            item: dict[str, Any] = {
                "root": os.path.abspath(r),
                "path": os.path.abspath(skill_dir),
                "skill_md": os.path.abspath(skill_md_path(skill_dir)),
                "name": None,
                "description": None,
                "license": None,
                "compatibility": None,
                "metadata": None,
                "allowed_tools": None,
                "ok": False,
                "errors": [],
                "warnings": [],
            }

            try:
                fm = load_skill_frontmatter_only(skill_dir)
                item["name"] = fm.get("name")
                item["description"] = fm.get("description")
                item["license"] = fm.get("license")
                item["compatibility"] = fm.get("compatibility")
                item["metadata"] = fm.get("metadata")
                item["allowed_tools"] = fm.get("allowed-tools")

                ok, errors, warnings = validate_skill_frontmatter(
                    skill_dir, fm, strict=strict
                )
                item["ok"] = ok
                item["errors"] = errors
                item["warnings"] = warnings

            except Exception as e:
                item["ok"] = False
                item["errors"] = [f"Failed to load/parse frontmatter: {e!r}"]

            if item["ok"] or include_invalid:
                results.append(item)

    try:
        from ..runtime.skill_lifecycle import SkillLifecycleManager

        lifecycle = SkillLifecycleManager()
        for item in results:
            name = str(item.get("name") or "").strip()
            if name:
                try:
                    item["lifecycle_state"] = lifecycle.get(name).state
                except Exception:
                    item["lifecycle_state"] = "draft"
    except Exception:
        for item in results:
            item["lifecycle_state"] = "draft"

    results.sort(key=lambda x: (x.get("name") or "", x.get("path") or ""))

    return make_std_response(True, f"{len(results)} skill(s)", {"skills": results})
