"""System prompt helpers (split from core.py)."""

from __future__ import annotations

from typing import Any

from ..env_utils import env_get
from ..i18n import _
from .. import core as _core


def _strip_catalog_steering_text(text: str) -> str:
    """Remove catalog-before-answer steering bullets from prompt text."""
    return _strip_steering_lines(text, "tool_catalog")


def _parallel_edits_offered() -> bool:
    """False where the tool is hidden: embedded mode and sandboxed sessions."""
    from ..runtime.execution_broker import current_sandbox_enabled

    embedded = (env_get("UAGENT_EMBEDDED") or "").strip().lower()
    return not (
        embedded in ("1", "true", "yes", "on")
        or getattr(_core, "_sandbox_enabled", False)
        or current_sandbox_enabled()
    )


def _memory_save_offered() -> bool:
    """False where the agent cannot actually call add_long_memory.

    That is the case when the memory save tools are opted out
    (UAGENT_MEMORY_TOOL_SAVE=0), in sandboxed sessions (the tool and
    tool_load are both hidden there), and in embedded mode unless
    the tool was enabled with --enable-tool.
    """
    try:
        from ..tools.long_memory import tool_save_enabled

        if not tool_save_enabled():
            return False
    except Exception:
        pass
    from ..runtime.execution_broker import current_sandbox_enabled

    if getattr(_core, "_sandbox_enabled", False) or current_sandbox_enabled():
        return False
    embedded = (env_get("UAGENT_EMBEDDED") or "").strip().lower()
    if embedded in ("1", "true", "yes", "on"):
        try:
            from ..tools._tool_load_util import is_tool_pinned

            return bool(is_tool_pinned("add_long_memory"))
        except Exception:
            return False
    return True


def _strip_exact_line(text: str, line_text: str) -> str:
    """Remove the one bullet whose whole text is ``line_text``.

    Unlike :func:`_strip_steering_lines` this matches the complete line, so
    other bullets that merely mention the same tool name stay.
    """
    target = line_text.strip()
    if not text or not target:
        return text
    out_lines = [line for line in text.splitlines() if line.strip() != target]
    result = "\n".join(out_lines)
    while "\n\n\n" in result:
        result = result.replace("\n\n\n", "\n\n")
    if text.endswith("\n") and not result.endswith("\n"):
        result += "\n"
    return result


def _strip_steering_lines(text: str, tool_name: str) -> str:
    """Remove the bullets that steer the model to ``tool_name``.

    Every translation keeps the tool name, and no other bullet of the prompt
    uses it.
    """
    if not text:
        return text
    out_lines: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("-") and tool_name in stripped:
            continue
        out_lines.append(line)
    result = "\n".join(out_lines)
    while "\n\n\n" in result:
        result = result.replace("\n\n\n", "\n\n")
    if text.endswith("\n") and not result.endswith("\n"):
        result += "\n"
    return result


def _should_emit_catalog_steering(
    *,
    provider: str | None = None,
    depname: str | None = None,
    use_responses_api: bool | None = None,
) -> bool:
    """False when native GPT-5.4 tool_search is active (no catalog message)."""
    try:
        from ..tools.llm_tool_narrowing import should_emit_catalog_steering

        return bool(
            should_emit_catalog_steering(
                provider=provider,
                depname=depname,
                use_responses_api=use_responses_api,
            )
        )
    except Exception:
        return True


def _build_system_prompt_full() -> str:
    parts = [
        _core.SYSTEM_PROMPT_FULL_MISSION,
        "",
        _core.SYSTEM_PROMPT_FULL_RULES.rstrip("\n"),
        _core.SYSTEM_PROMPT_PARALLEL_EDITS,
        _core.SYSTEM_PROMPT_MEMORY_SAVE,
        "",
        _core.SYSTEM_PROMPT_FULL_NOTES,
        "",
        _core.SYSTEM_PROMPT_EXTERNAL_CONTENT_POLICY,
        "",
        _core.SYSTEM_PROMPT_WINDOWS_CMD_PASTE_TIP,
        "",
        _core.SYSTEM_PROMPT_DANGEROUS_DELETE_FILE,
    ]
    return "\n".join(parts).strip() + "\n"


def _build_system_prompt_compact() -> str:
    parts = [
        _core.SYSTEM_PROMPT_COMPACT_MISSION,
        "",
        _core.SYSTEM_PROMPT_COMPACT_RULES.rstrip("\n"),
        _core.SYSTEM_PROMPT_PARALLEL_EDITS,
        _core.SYSTEM_PROMPT_MEMORY_SAVE,
        "",
        _core.SYSTEM_PROMPT_COMPACT_NOTES,
        "",
        _core.SYSTEM_PROMPT_EXTERNAL_CONTENT_POLICY,
        "",
        _core.SYSTEM_PROMPT_WINDOWS_CMD_PASTE_TIP,
        "",
        _core.SYSTEM_PROMPT_DANGEROUS_DELETE_FILE,
    ]
    return "\n".join(parts).strip() + "\n"


def _base_system_prompt_for_mode() -> str:
    mode = (env_get("UAGENT_SYSTEM_PROMPT") or "").strip().lower()

    # Default (env unset): compact.
    if mode in ("full",):
        return _core.SYSTEM_PROMPT_MSGID
    if mode in ("", "compact", "short", "lite"):
        return _core.SYSTEM_PROMPT_COMPACT_MSGID

    # Unknown value: fall back to the full prompt (safer/more compatible).
    return _core.SYSTEM_PROMPT_MSGID


def get_system_prompt(
    *,
    provider: str | None = None,
    depname: str | None = None,
    use_responses_api: bool | None = None,
) -> str:
    """Return system prompt, omitting catalog steering under native tool_search."""
    text = _base_system_prompt_for_mode()
    if not _should_emit_catalog_steering(
        provider=provider,
        depname=depname,
        use_responses_api=use_responses_api,
    ):
        text = _strip_catalog_steering_text(text)
    if not _parallel_edits_offered():
        text = _strip_steering_lines(text, "parallel_edits")
    if not _memory_save_offered():
        text = _strip_exact_line(text, _core.SYSTEM_PROMPT_MEMORY_SAVE)
    return text


def _select_system_prompt() -> str:
    return get_system_prompt()


def refresh_system_prompt(
    *,
    provider: str | None = None,
    depname: str | None = None,
    use_responses_api: bool | None = None,
) -> str:
    """Rebuild module-level SYSTEM_PROMPT for the current provider/mode."""
    _core.SYSTEM_PROMPT = get_system_prompt(
        provider=provider,
        depname=depname,
        use_responses_api=use_responses_api,
    )
    return _core.SYSTEM_PROMPT


def build_tools_system_prompt(
    tool_specs: list[dict[str, Any]],
    *,
    provider: str | None = None,
    depname: str | None = None,
    use_responses_api: bool | None = None,
) -> str:
    lines: list[str] = []
    lines.append("[Available Tools]")
    if _should_emit_catalog_steering(
        provider=provider,
        depname=depname,
        use_responses_api=use_responses_api,
    ):
        lines.append(
            _(
                "The following tools are currently loaded in this session. Choose the most appropriate tool for the task. "
                "If none of these tools can do the job, or you are unsure which capability exists, call tool_catalog "
                "before answering or guessing; describe what you need in query, then tool_load any unloaded tool you need."
            )
        )
    else:
        lines.append(
            _(
                "The following tools are currently loaded in this session. "
                "Choose the most appropriate tool for the task."
            )
        )
    lines.append(
        _(
            'Many tools return results as JSON with "ok" (whether the call succeeded), '
            '"st" (the outcome code: "ok", "err", "tout" for timeout, "cx" for cancelled, '
            '"perm" for permission denied, "pol" for policy denial, '
            'or "args" for invalid arguments), '
            '"msg" (a summary), and "d" (the details). '
            'Judge the outcome by "ok" and "st", not by wording inside "d".'
        )
    )
    for spec in tool_specs:
        func = spec.get("function", {})
        name = func.get("name", "(unknown)")
        sp = func.get("system_prompt") or func.get("description") or ""
        lines.append(f"- {name}: {sp}")
    return "\n".join(lines)
