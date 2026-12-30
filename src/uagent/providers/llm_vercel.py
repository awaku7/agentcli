"""Vercel AI Gateway chat completion helper.

Connects to Vercel AI Gateway via the OpenAI-compatible API.
No Vercel-specific SDK is needed; the gateway exposes a standard
``/v1/chat/completions`` endpoint.

- Streaming, tool calls, and reasoning (``reasoning_content``) are
  supported through the standard OpenAI-compatible interface.
- ``reasoning_effort`` is passed as a top-level kwarg when configured.
"""

from __future__ import annotations

from typing import Any

from ..env_utils import env_get
from ..llm_helpers import _is_thinking_task

_ENV_PREFIX = "UAGENT_VERCEL"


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


def _get_valid_vercel_efforts(model_name: str = "") -> frozenset:
    if model_name:
        try:
            from uagent.llmcapa_util import get_capability, current_provider

            cap = get_capability(model_name, current_provider() or "vercel")
            if cap is not None and getattr(cap, "supports_reasoning_effort", False):
                vals = cap.get_reasoning_effort_values() or []
                return frozenset(vals)
        except Exception:
            pass
    return frozenset({"none", "low", "medium", "high"})


def _resolve_vercel_effort(
    raw: str, model_name: str, auto_user_text: str = ""
) -> str | None:
    r = raw.strip().lower()
    if r in ("off", ""):
        return None
    if r == "auto":
        if _is_thinking_task(auto_user_text):
            return "high"
        return None
    return _EFFORT_MAP.get(r)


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


def build_vercel_chat_kwargs(
    *,
    depname: str,
    call_messages: list[dict[str, Any]],
    send_tools: bool,
    req_tools: list[dict[str, Any]] | None,
    reasoning: str = "",
    auto_user_text: str = "",
) -> tuple[dict[str, Any], str | None]:
    clean_messages = _strip_reasoning_content(call_messages)
    chat_kwargs: dict[str, Any] = {"model": depname, "messages": clean_messages}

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

        apply_shared_max_tokens(chat_kwargs, model_id=depname, provider="vercel")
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
        effort_used = _resolve_vercel_effort(
            reasoning, depname, auto_user_text=auto_user_text
        )
        if effort_used:
            valid_efforts = _get_valid_vercel_efforts(depname)
            if effort_used in valid_efforts:
                chat_kwargs["reasoning_effort"] = effort_used

    return chat_kwargs, effort_used if reasoning else None
