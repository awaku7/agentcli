"""Together AI chat completion helper.

Uses the official ``together`` Python SDK (``pip install together``).

- The SDK reads ``TOGETHER_API_KEY`` from the environment automatically
  when ``Together()`` is called without arguments.
- Streaming, tool calls, and reasoning (via ``reasoning_content``) are
  supported through the standard OpenAI-compatible interface.
- ``reasoning_effort`` is passed as a top-level kwarg when configured.

OpenAI-compatible Chat Completions API. Reasoning models return
``reasoning_content`` alongside ``content`` in the same format as DeepSeek's
API, so the parsing logic mirrors that of ``llm_deepseek`` but is fully
independent (no imports from DeepSeek modules).
"""

from __future__ import annotations

from typing import Any

from ..env_utils import env_get
from ..llm_helpers import _is_thinking_task

_ENV_PREFIX = "UAGENT_TOGETHER"


# ---------------------------------------------------------------------------
# Thinking-mode effort mapping
# ---------------------------------------------------------------------------
_EFFORT_MAP: dict[str, str] = {
    "minimal": "low",
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "xhigh",
    "max": "max",
}


def _get_valid_together_efforts(model_name: str = "") -> frozenset:
    """Return valid reasoning_effort values for a Together model via llmcapa."""
    if model_name:
        try:
            from uagent.llmcapa_util import get_capability, current_provider

            cap = get_capability(model_name, current_provider() or "together")
            if cap is not None and getattr(cap, "supports_reasoning_effort", False):
                vals = cap.get_reasoning_effort_values() or []
                return frozenset(vals)
        except Exception:
            pass
    return frozenset({"none", "low", "medium", "high"})


def _resolve_together_effort(
    raw: str, model_name: str, auto_user_text: str = ""
) -> str | None:
    """Map a UAGENT_REASONING value to a Together-valid reasoning_effort string."""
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


def build_together_chat_kwargs(
    *,
    depname: str,
    call_messages: list[dict[str, Any]],
    send_tools: bool,
    req_tools: list[dict[str, Any]] | None,
    reasoning: str = "",
    auto_user_text: str = "",
) -> tuple[dict[str, Any], str | None]:
    """Build the kwargs dict for ``client.chat.completions.create``.

    Together uses a standard OpenAI-compatible API.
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

        apply_shared_max_tokens(chat_kwargs, model_id=depname, provider="together")
    except Exception:
        pass

    top_p_env = (
        env_get(f"{_ENV_PREFIX}_TOP_P") or env_get("UAGENT_TOP_P") or ""
    ).strip()
    if top_p_env:
        try:
            chat_kwargs["top_p"] = float(top_p_env)
        except ValueError:
            pass

    effort_used: str | None = None
    if reasoning:
        effort_used = _resolve_together_effort(
            reasoning, depname, auto_user_text=auto_user_text
        )
        if effort_used:
            valid_efforts = _get_valid_together_efforts(depname)
            if effort_used in valid_efforts:
                chat_kwargs["reasoning_effort"] = effort_used

    return chat_kwargs, effort_used if reasoning else None
