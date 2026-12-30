"""Novita AI chat completion helper.

OpenAI-compatible Chat Completions API. Reasoning models return
``reasoning_content`` alongside ``content`` in the same format as DeepSeek's
API, so the parsing logic mirrors that of ``llm_deepseek`` but is fully
independent (no imports from DeepSeek modules).

- ``reasoning_effort`` is passed as a top-level kwarg when configured.
- No extra_body / thinking.type parameters needed (Novita handles it).
- No temperature suppression in thinking mode (Novita handles it server-side).
- No tool repair complexity (Novita uses standard OpenAI tool format).
"""

from __future__ import annotations

from typing import Any

from ..env_utils import env_get
from ..llm_helpers import _is_thinking_task

_ENV_PREFIX = "UAGENT_NOVITA"


# ---------------------------------------------------------------------------
# Thinking-mode effort mapping
# ---------------------------------------------------------------------------
# Maps UAGENT_REASONING normalized values to API reasoning_effort values.
# Novita serves multiple model families with different valid ranges, but the
# parameter name is always ``reasoning_effort`` (OpenAI-compatible).
_EFFORT_MAP: dict[str, str] = {
    "minimal": "low",
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "xhigh",
    "max": "max",
}


def _get_valid_novita_efforts(model_name: str = "") -> frozenset:
    """Return valid reasoning_effort values for a Novita model via llmcapa."""
    if model_name:
        try:
            from uagent.llmcapa_util import get_capability, current_provider

            cap = get_capability(model_name, current_provider() or "novita")
            if cap is not None and getattr(cap, "supports_reasoning_effort", False):
                vals = cap.get_reasoning_effort_values() or []
                return frozenset(vals)
        except Exception:
            pass
    return frozenset({"none", "low", "medium", "high"})


def _resolve_novita_effort(
    raw: str, model_name: str, auto_user_text: str = ""
) -> str | None:
    """Map a UAGENT_REASONING value to a Novita-valid reasoning_effort string.

    Returns None when thinking should be disabled or is not configured.
    """
    r = raw.strip().lower()
    if r in ("off", ""):
        return None
    if r == "auto":
        if _is_thinking_task(auto_user_text):
            return "high"
        return None
    return _EFFORT_MAP.get(r)


# ---------------------------------------------------------------------------
# reasoning_content helpers
# ---------------------------------------------------------------------------


def _strip_reasoning_content(
    messages: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Return a copy of messages with reasoning_content removed from assistant
    messages that have NO tool_calls.

    Assistant messages WITH tool_calls must retain reasoning_content.
    Assistant messages WITHOUT tool_calls must NOT include reasoning_content.
    """
    out: list[dict[str, Any]] = []
    for m in messages:
        if m.get("role") == "assistant" and "reasoning_content" in m:
            has_tool_calls = bool(m.get("tool_calls"))
            if not has_tool_calls:
                m = {k: v for k, v in m.items() if k != "reasoning_content"}
        out.append(m)
    return out


# ---------------------------------------------------------------------------
# chat_kwargs builder
# ---------------------------------------------------------------------------


def build_novita_chat_kwargs(
    *,
    depname: str,
    call_messages: list[dict[str, Any]],
    send_tools: bool,
    req_tools: list[dict[str, Any]] | None,
    reasoning: str = "",
    auto_user_text: str = "",
) -> tuple[dict[str, Any], str | None]:
    """Build the kwargs dict for ``client.chat.completions.create``.

    Novita uses a standard OpenAI-compatible API.  When ``reasoning`` is set
    (from ``UAGENT_REASONING``) and the model supports ``reasoning_effort``,
    the parameter is added to the kwargs.
    """
    clean_messages = _strip_reasoning_content(call_messages)

    chat_kwargs: dict[str, Any] = {
        "model": depname,
        "messages": clean_messages,
    }

    if send_tools and req_tools:
        chat_kwargs["tools"] = req_tools
        chat_kwargs["tool_choice"] = "auto"

    temp_env = (
        env_get(f"{_ENV_PREFIX}_TEMPERATURE") or env_get("UAGENT_TEMPERATURE") or ""
    ).strip()
    try:
        resolved_temp = float(temp_env) if temp_env else 0.0
    except ValueError:
        resolved_temp = 0.0
    chat_kwargs["temperature"] = resolved_temp

    try:
        from uagent.llmcapa_util import apply_shared_max_tokens

        apply_shared_max_tokens(chat_kwargs, model_id=depname, provider="novita")
    except Exception:
        pass

    # top_p shared fallback
    top_p_env = (
        env_get(f"{_ENV_PREFIX}_TOP_P") or env_get("UAGENT_TOP_P") or ""
    ).strip()
    if top_p_env:
        try:
            chat_kwargs["top_p"] = float(top_p_env)
        except ValueError:
            pass

    effort_used: str | None = None
    # reasoning_effort
    if reasoning:
        effort_used = _resolve_novita_effort(
            reasoning, depname, auto_user_text=auto_user_text
        )
        if effort_used:
            valid_efforts = _get_valid_novita_efforts(depname)
            if effort_used in valid_efforts:
                chat_kwargs["reasoning_effort"] = effort_used

    return chat_kwargs, effort_used if reasoning else None
