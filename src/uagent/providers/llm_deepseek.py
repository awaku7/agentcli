"""DeepSeek/MiMo-specific chat completion helper.

Differences from the generic OpenAI-compatible path:
- Thinking Mode: ``extra_body={"thinking": {"type": "enabled/disabled"}}``
  + ``reasoning_effort="high/max"`` (passed as a top-level kwarg).
- ``reasoning_content``: CoT text returned alongside ``content``.
  * DeepSeek: a request with tools MUST contain the reasoning of every earlier
    reply, with or without tool calls, otherwise the API returns HTTP 400.
    Without tools the field is ignored.
  * MiMo and Z.AI: replies with tool calls carry it forward; others drop it.
- Unsupported parameters in Thinking Mode: ``temperature``, ``top_p``,
  ``presence_penalty``, ``frequency_penalty`` are silently ignored by the API,
  but ``logprobs``/``top_logprobs`` cause a 400 error.  We never send them.
- Default base_url is ``https://api.deepseek.com`` (no ``/v1`` suffix).
- Default model is ``deepseek-flash`` (``deepseek-chat`` is deprecated 2026-07-24).
- Also supports MiMo (Xiaomi) with same reasoning_content model.
"""

from __future__ import annotations

from typing import Any

from ..env_utils import env_get
from ..llm_helpers import _choose_auto_effort, _is_thinking_task

# ---------------------------------------------------------------------------
# Thinking-mode effort mapping
# ---------------------------------------------------------------------------
# DeepSeek maps low/medium -> high, xhigh -> max (API docs).
# We mirror that locally so status display is accurate.
_EFFORT_MAP: dict[str, str] = {
    "minimal": "high",
    "low": "high",
    "medium": "high",
    "high": "high",
    "xhigh": "max",
    "max": "max",
}


def _get_valid_deepseek_efforts(model_name: str = "") -> frozenset:
    """Return valid reasoning_effort values for a DeepSeek model.

    Uses llmcapa data when available, falls back to safe defaults.
    """
    if model_name:
        try:
            from uagent.llmcapa_util import get_capability, current_provider

            cap = get_capability(model_name, current_provider() or "deepseek")
            if cap is not None and getattr(cap, "supports_reasoning_effort", False):
                vals = cap.get_reasoning_effort_values() or []
                return frozenset(vals)
        except Exception:
            pass
    return frozenset({"high", "max"})


_VALID_EFFORTS = frozenset({"high", "max"})


def _resolve_deepseek_effort(raw: str) -> str | None:
    """Map a UAGENT_REASONING value to a DeepSeek-valid reasoning_effort string.

    Returns None when thinking should be disabled or is not configured.
    """
    r = raw.strip().lower()
    if r in ("off", ""):
        return None
    if r == "auto":
        return None  # caller handles "auto" before calling this
    return _EFFORT_MAP.get(r)


# ---------------------------------------------------------------------------
# Provider-specific helpers
# ---------------------------------------------------------------------------


def _provider_env_prefix(provider: str) -> str:
    """Return the env var prefix for the given provider."""
    if provider == "zai":
        return "UAGENT_ZAI"
    if provider == "mimo":
        return "UAGENT_MIMO"
    return "UAGENT_DEEPSEEK"


# ---------------------------------------------------------------------------
# reasoning_content helpers
# ---------------------------------------------------------------------------


def _normalize_chat_image_content(
    messages: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Convert Responses-style input_image parts for Chat Completions.

    The same local message can reach the Chat Completions fallback after it
    was initially built for the Responses API. DeepSeek Chat Completions
    accepts ``image_url`` parts, not ``input_image`` parts.
    """
    out: list[dict[str, Any]] = []
    for message in messages:
        if not isinstance(message, dict):
            out.append(message)
            continue
        copied = dict(message)
        content = copied.get("content")
        if isinstance(content, list):
            parts: list[Any] = []
            for part in content:
                if isinstance(part, dict) and part.get("type") == "input_image":
                    image_url = part.get("image_url")
                    if isinstance(image_url, str) and image_url:
                        parts.append(
                            {
                                "type": "image_url",
                                "image_url": {"url": image_url},
                            }
                        )
                        continue
                parts.append(part)
            copied["content"] = parts
        out.append(copied)
    return out


# ---------------------------------------------------------------------------
# chat_kwargs builder
# ---------------------------------------------------------------------------


def build_deepseek_chat_kwargs(
    *,
    depname: str,
    call_messages: list[dict[str, Any]],
    send_tools: bool,
    req_tools: list[dict[str, Any]] | None,
    reasoning: str,
    auto_user_text: str,
    provider: str = "deepseek",
) -> tuple[dict[str, Any], str | None]:
    """Build the kwargs dict for ``client.chat.completions.create``.

    Returns ``(chat_kwargs, effort_used)`` where ``effort_used`` is the
    resolved reasoning_effort string (or None if thinking is disabled).
    """
    _env_prefix = _provider_env_prefix(provider)
    clean_messages = (
        call_messages
        if provider == "deepseek"
        else _strip_reasoning_content_no_tool(call_messages)
    )

    chat_kwargs: dict[str, Any] = {
        "model": depname,
        "messages": _normalize_chat_image_content(clean_messages),
    }

    if send_tools and req_tools:
        chat_kwargs["tools"] = req_tools
        chat_kwargs["tool_choice"] = "auto"

    effort_used: str | None = None

    if reasoning == "auto":
        if _is_thinking_task(auto_user_text):
            effort_used = _choose_auto_effort(auto_user_text)
            # Map to DeepSeek valid value
            effort_used = _EFFORT_MAP.get(effort_used, "high")
    elif reasoning in ("off", ""):
        # Explicitly disable thinking
        chat_kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
    else:
        mapped = _EFFORT_MAP.get(reasoning)
        if mapped:
            effort_used = mapped

    valid_efforts = _get_valid_deepseek_efforts(depname)
    if effort_used in valid_efforts:
        chat_kwargs["reasoning_effort"] = effort_used
        chat_kwargs.setdefault("extra_body", {})
        chat_kwargs["extra_body"]["thinking"] = {"type": "enabled"}
    elif "extra_body" not in chat_kwargs:
        # No explicit thinking toggle -> API default (enabled for v4 models)
        pass

    # Non-thinking-mode parameters: temperature, top_p, presence_penalty,
    # frequency_penalty.  In thinking mode these are silently ignored or
    # rejected by the API, so we only send them when thinking is disabled.
    # logprobs/top_logprobs are intentionally NOT sent (400 in thinking mode).
    if effort_used not in valid_efforts:
        # temperature (default 0.2 to match other tool-using providers)
        temp_env = (
            env_get(f"{_env_prefix}_TEMPERATURE") or env_get("UAGENT_TEMPERATURE") or ""
        ).strip()
        try:
            resolved_temp = float(temp_env) if temp_env else 0.2
        except ValueError:
            resolved_temp = 0.2
        chat_kwargs["temperature"] = resolved_temp

        # top_p (default: 1.0)
        top_p_env = (
            env_get(f"{_env_prefix}_TOP_P") or env_get("UAGENT_TOP_P") or ""
        ).strip()
        try:
            chat_kwargs["top_p"] = float(top_p_env) if top_p_env else 1.0
        except ValueError:
            chat_kwargs["top_p"] = 1.0

        # presence_penalty (default: 0.0)
        pp_env = (env_get(f"{_env_prefix}_PRESENCE_PENALTY") or "").strip()
        try:
            chat_kwargs["presence_penalty"] = float(pp_env) if pp_env else 0.0
        except ValueError:
            chat_kwargs["presence_penalty"] = 0.0

        # frequency_penalty (default: 0.0)
        fp_env = (env_get(f"{_env_prefix}_FREQUENCY_PENALTY") or "").strip()
        try:
            chat_kwargs["frequency_penalty"] = float(fp_env) if fp_env else 0.0
        except ValueError:
            chat_kwargs["frequency_penalty"] = 0.0

    # Shared max tokens (optional). Prefer provider-specific if added later.
    try:
        from uagent.llmcapa_util import apply_shared_max_tokens

        apply_shared_max_tokens(
            chat_kwargs, model_id=depname, provider=provider or "deepseek"
        )
    except Exception:
        pass

    return chat_kwargs, effort_used


def _strip_reasoning_content_no_tool(
    messages: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Return a copy of messages with reasoning_content removed from assistant
    messages that have NO tool_calls.

    MiMo and Z.AI ask only for the reasoning of messages WITH tool_calls.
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
# Diagnostic helper for "insufficient tool messages" error
# ---------------------------------------------------------------------------


def _repair_incomplete_tool_sequences(
    messages: list[dict[str, Any]],
) -> bool:
    """Remove tool_calls (and their reasoning_content) from assistant messages
    that lack complete tool responses immediately following them.

    This is a more aggressive repair than sanitize_messages_for_tools:
    it also handles empty-ID tool calls that the sanitizer may miss.

    Returns True if any messages were modified in-place.
    """
    modified = False
    i = 0
    while i < len(messages):
        m = messages[i]
        if m.get("role") == "assistant" and "tool_calls" in m:
            tcs = m.get("tool_calls") or []
            if not isinstance(tcs, list) or not tcs:
                i += 1
                continue

            # Collect tool_call IDs from this assistant message
            tool_ids: set[str] = set()
            for tc in tcs:
                if isinstance(tc, dict):
                    tid = tc.get("id")
                    if isinstance(tid, str):
                        tool_ids.add(tid)

            # Look ahead for consecutive tool messages
            j = i + 1
            found_ids: set[str] = set()
            while j < len(messages) and messages[j].get("role") == "tool":
                tcid = messages[j].get("tool_call_id")
                if isinstance(tcid, str):
                    found_ids.add(tcid)
                j += 1

            # Check completeness: every tool_call_id from the assistant
            # must have a matching tool response.
            missing = tool_ids - found_ids
            if missing:
                new_tcs = [
                    tc
                    for tc in tcs
                    if isinstance(tc, dict) and tc.get("id") not in missing
                ]
                if new_tcs:
                    m["tool_calls"] = new_tcs
                else:
                    # All tool_calls are missing responses -> remove entirely
                    del m["tool_calls"]
                    # Also strip reasoning_content since tool_calls are gone
                    if "reasoning_content" in m:
                        del m["reasoning_content"]
                modified = True
        i += 1
    return modified


# ---------------------------------------------------------------------------
# Main round function
# ---------------------------------------------------------------------------


def deepseek_fim_generate(
    *,
    base_url: str,
    model: str,
    prefix: str,
    suffix: str,
    language: str = "",
    max_tokens: int = 512,
    api_key: str | None = None,
) -> str:
    """Fill-in-the-Middle (FIM) completion via DeepSeek API.

    DeepSeek FIM uses the OpenAI-compatible ``/v1/completions`` endpoint
    at ``https://api.deepseek.com/beta``. The SDK client is configured
    with ``base_url`` + ``/beta`` suffix automatically.

    Args:
        base_url: DeepSeek API base URL (default ``https://api.deepseek.com``).
        model: Model name (e.g. ``deepseek-v4-pro``).
        prefix: Code before the cursor.
        suffix: Code after the cursor.
        language: Programming language hint (unused by DeepSeek, reserved).
        max_tokens: Maximum tokens in the completion.
        api_key: DeepSeek API key.

    Returns:
        The generated completion text (the ``middle`` part).
    """
    from openai import OpenAI

    # DeepSeek FIM endpoint requires /beta suffix on the base URL
    url = base_url.rstrip("/")
    if not url.endswith("/beta"):
        url = url + "/beta"

    client = OpenAI(base_url=url, api_key=api_key or "dummy")

    try:
        from uagent.llmcapa_util import clamp_max_tokens

        max_tokens = clamp_max_tokens(max_tokens, model, "deepseek")
    except Exception:
        pass

    try:
        resp = client.completions.create(
            model=model,
            prompt=prefix,
            suffix=suffix,
            max_tokens=max_tokens,
        )
        return resp.choices[0].text if resp.choices else ""
    except Exception as exc:
        raise RuntimeError(f"DeepSeek FIM request failed: {exc}") from exc
