# tools/skills_load_tool.py
"""skills_load_tool implementation for Agent Skills."""

from __future__ import annotations

import json
from typing import Any

from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)

from .agent_skills_shared import load_skill_doc

STATUS_LABEL = "tool:skills_load"

TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "function": {
        "name": "skills_load",
        "description": _(
            "tool.description",
            default="Loads the SKILL.md for an Agent Skill and returns its YAML frontmatter and Markdown body.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "skills_load",
                "skills load",
                "agent skill",
                "skill management",
                "skill file",
                "SKILL.md",
            ],
        ),
        "x_search_terms_en": [
            "skills_load",
            "skills load",
            "agent skill",
            "skill management",
            "skill file",
            "SKILL.md",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "skill_dir": {
                    "type": "string",
                    "description": _(
                        "param.skill_dir.description",
                        default="The skill directory (must contain SKILL.md).",
                    ),
                }
            },
            "required": ["skill_dir"],
        },
    },
}


def _run_tool_impl(args: dict[str, Any]) -> str:
    if not isinstance(args, dict):
        return make_std_response(
            False,
            _("err.invalid_args", default="[tool error] invalid args"),
            status="invalid_args",
        )

    skill_dir = args.get("skill_dir")
    if not isinstance(skill_dir, str) or not skill_dir.strip():
        return make_std_response(
            False,
            _(
                "err.skill_dir_required",
                default="[tool error] skill_dir must be a non-empty string",
            ),
            status="invalid_args",
        )

    # Loading is lenient about malformed YAML (as the Agent Skills client
    # guide asks); skills_validate still reports it.
    doc = load_skill_doc(skill_dir.strip(), lenient=True)

    from .agent_skills_shared import is_user_skill_invocation, skill_model_invocable

    if not is_user_skill_invocation() and not skill_model_invocable(doc.frontmatter):
        # disable-model-invocation: only the user runs this skill (:skills).
        # Refuse before registering its tools and hooks.
        return make_std_response(
            False,
            _(
                "err.model_invocation_disabled",
                default="[tool error] This skill can only be run by the user (disable-model-invocation: true). Ask the user to run it with :skills {name}.",
            ).format(name=doc.frontmatter.get("name") or ""),
            status="policy",
        )

    # skills_load is also callable directly by the LLM (not only through the
    # :skills command). Register the skill as active here: pin the tools it
    # declares so the round-loop auto-unloader cannot remove them before
    # skill execution ends, and register any frontmatter hooks it declares
    # with the hooks engine for as long as the skill stays active.
    skill_info: dict[str, Any] = {}
    ignored_tools: list[str] = []
    try:
        from .skill_history import register_active_skill

        allowed_tools = doc.frontmatter.get("allowed-tools")
        skill_info = register_active_skill(
            name=doc.frontmatter.get("name"),
            path=doc.path,
            allowed_tools=allowed_tools,
            hooks=doc.frontmatter.get("hooks"),
        )

        # Load every tool explicitly declared by the skill.  This is needed
        # for direct LLM calls to skills_load; the :skills command only
        # preloads the core skill-management tools.  The declaration may be
        # a string or a list, and Claude Code tool names are mapped
        # (parse_allowed_tools).
        from ._tool_load_util import enable_single_tool
        from .agent_skills_shared import parse_allowed_tools

        parsed_tools = parse_allowed_tools(allowed_tools)
        ignored_tools = list(parsed_tools.unmapped)
        management_tools = {"tool_catalog", "tool_load", "unload_tool"}
        for tool_name in parsed_tools.names:
            if tool_name not in management_tools:
                try:
                    enable_single_tool(tool_name)
                except Exception:
                    pass
    except Exception:
        # Loading a skill must remain usable even if optional pinning/loading fails.
        pass

    out: dict[str, Any] = {
        "path": doc.path,
        "frontmatter": doc.frontmatter,
        "body_markdown": doc.body_markdown,
    }
    # Bundled files, listed but not read: relative paths in the body are
    # relative to ``path``; read them with skills_read_file when needed.
    try:
        from .agent_skills_shared import list_skill_resources

        resources, truncated = list_skill_resources(doc.path)
        out["resources"] = resources
        if truncated:
            out["resources_truncated"] = True
    except OSError:
        pass
    if "hooks" in doc.frontmatter:
        # Events whose hooks were actually registered (empty when the
        # definition was invalid and the skill loaded without hooks).
        out["hooks_registered"] = skill_info.get("hook_events") or []
    if ignored_tools:
        # Claude Code tools in allowed-tools that uag has no counterpart for.
        out["allowed_tools_ignored"] = ignored_tools
    return json.dumps(out, ensure_ascii=False, indent=2)


def run_tool(args: dict[str, Any]) -> str:
    """Tool boundary: JSON payloads move under d; plain catalog error
    texts become failure envelopes (invalid-argument texts are args)."""
    raw = _run_tool_impl(args)
    try:
        payload = json.loads(raw)
    except (ValueError, TypeError):
        payload = None
    if isinstance(payload, dict):
        if "ok" in payload and "msg" in payload:
            return raw
        message = payload.get("message")
        data = {
            k: v
            for k, v in payload.items()
            if k not in ("ok", "error")
            and not (k == "message" and isinstance(message, str))
        }
        if payload.get("ok", True):
            return make_std_response(
                True,
                message if isinstance(message, str) and message else "loaded",
                data,
            )
        return make_std_response(False, str(payload.get("error") or "error"), data)
    text = raw if isinstance(raw, str) else str(raw)
    return make_std_response(False, text)
