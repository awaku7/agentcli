"""Z.AI (Zhipu AI) chat completion helper using the zai-sdk.

Compared to the DeepSeek path (llm_deepseek.py):

- ``thinking`` is passed as a **direct** SDK parameter (not via ``extra_body``).
- ``reasoning_effort`` is passed through ``extra_body`` because the zai-sdk
  does **not** expose it as a top-level parameter, whereas the Z.AI REST API
  accepts it as a top-level JSON field.
"""

from __future__ import annotations

from typing import Any

from ..env_utils import env_get
from ..llm_helpers import _choose_auto_effort, _is_thinking_task

from .llm_deepseek import _strip_reasoning_content_no_tool

# ---------------------------------------------------------------------------
# Thinking-mode effort mapping
# ---------------------------------------------------------------------------
# Z.AI supports: max, xhigh, high, medium, low, minimal, none
# We map our internal values to these.
_EFFORT_MAP: dict[str, str] = {
    "minimal": "minimal",
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "xhigh",
    "max": "max",
}


def _get_valid_zai_efforts(model_name: str = "") -> frozenset:
    """Return valid reasoning_effort values for a Z.AI model.

    Uses llmcapa data when available, falls back to safe defaults.
    """
    if model_name:
        try:
            from uagent.llmcapa_util import get_capability, current_provider

            cap = get_capability(model_name, current_provider() or "zai")
            if cap is not None and getattr(cap, "supports_reasoning_effort", False):
                vals = cap.get_reasoning_effort_values() or []
                return frozenset(vals)
        except Exception:
            pass
    return frozenset({"max", "xhigh", "high", "medium", "low", "minimal"})


_VALID_EFFORTS = frozenset({"max", "xhigh", "high", "medium", "low", "minimal"})

_ENV_PREFIX = "UAGENT_ZAI"


def build_zai_chat_kwargs(
    *,
    depname: str,
    call_messages: list[dict[str, Any]],
    send_tools: bool,
    req_tools: list[dict[str, Any]] | None,
    reasoning: str,
    auto_user_text: str,
) -> tuple[dict[str, Any], str | None]:
    """Build the kwargs dict for ``client.chat.completions.create`` (zai-sdk).

    Returns ``(chat_kwargs, effort_used)`` where ``effort_used`` is the
    resolved reasoning_effort string (or None if thinking is disabled).
    """
    # Strip reasoning_content from incoming messages to avoid 400.
    clean_messages = _strip_reasoning_content_no_tool(call_messages)

    chat_kwargs: dict[str, Any] = {
        "model": depname,
        "messages": clean_messages,
    }

    if send_tools and req_tools:
        chat_kwargs["tools"] = req_tools
        chat_kwargs["tool_choice"] = "auto"

    # Add stream parameter later in the caller, not here.

    effort_used: str | None = None

    if reasoning == "auto":
        if _is_thinking_task(auto_user_text):
            effort_used = _choose_auto_effort(auto_user_text)
            effort_used = _EFFORT_MAP.get(effort_used, "high")
    elif reasoning in ("off", ""):
        # Explicitly disable thinking via the SDK's thinking parameter
        chat_kwargs["thinking"] = {"type": "disabled"}
    else:
        mapped = _EFFORT_MAP.get(reasoning)
        if mapped:
            effort_used = mapped

    valid_efforts = _get_valid_zai_efforts(depname)
    if effort_used in valid_efforts:
        # zai-sdk's create() has a direct `thinking` parameter
        chat_kwargs["thinking"] = {"type": "enabled"}
        # reasoning_effort is NOT a parameter of zai-sdk, but the Z.AI REST
        # API accepts it as a top-level JSON field.  Pass through extra_body.
        chat_kwargs.setdefault("extra_body", {})
        chat_kwargs["extra_body"]["reasoning_effort"] = effort_used
    elif "thinking" not in chat_kwargs:
        # No explicit thinking toggle -> API default
        pass

    # Non-thinking-mode parameters: temperature, top_p, presence_penalty,
    # frequency_penalty.  In thinking mode these are silently ignored or
    # rejected by the API, so we only send them when thinking is disabled.
    if effort_used not in valid_efforts:
        # temperature (default 0.2 to match other tool-using providers)
        temp_env = (
            env_get(f"{_ENV_PREFIX}_TEMPERATURE") or env_get("UAGENT_TEMPERATURE") or ""
        ).strip()
        try:
            resolved_temp = float(temp_env) if temp_env else 0.2
        except ValueError:
            resolved_temp = 0.2
        chat_kwargs["temperature"] = resolved_temp

        # top_p (default: 1.0)
        top_p_env = (
            env_get(f"{_ENV_PREFIX}_TOP_P") or env_get("UAGENT_TOP_P") or ""
        ).strip()
        try:
            chat_kwargs["top_p"] = float(top_p_env) if top_p_env else 1.0
        except ValueError:
            chat_kwargs["top_p"] = 1.0

        # presence_penalty (default: 0.0)
        pp_env = (env_get(f"{_ENV_PREFIX}_PRESENCE_PENALTY") or "").strip()
        try:
            chat_kwargs["presence_penalty"] = float(pp_env) if pp_env else 0.0
        except ValueError:
            chat_kwargs["presence_penalty"] = 0.0

        # frequency_penalty (default: 0.0)
        fp_env = (env_get(f"{_ENV_PREFIX}_FREQUENCY_PENALTY") or "").strip()
        try:
            chat_kwargs["frequency_penalty"] = float(fp_env) if fp_env else 0.0
        except ValueError:
            chat_kwargs["frequency_penalty"] = 0.0

    try:
        from uagent.llmcapa_util import apply_shared_max_tokens

        apply_shared_max_tokens(chat_kwargs, model_id=depname, provider="zai")
    except Exception:
        pass

    return chat_kwargs, effort_used


# ---------------------------------------------------------------------------
# zai-sdk error wrappers
# ---------------------------------------------------------------------------

_ZaiAPIReachLimitError: type[Exception] | None = None
