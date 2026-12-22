"""DeepSeek/MiMo-specific chat completion helper.

Differences from the generic OpenAI-compatible path:
- Thinking Mode: ``extra_body={"thinking": {"type": "enabled/disabled"}}``
  + ``reasoning_effort="high/max"`` (passed as a top-level kwarg).
- ``reasoning_content``: CoT text returned alongside ``content``.
  * No tool calls  -> drop from next-turn context (model ignores it anyway).
  * Tool calls present -> MUST be carried forward in the assistant message,
    otherwise the API returns HTTP 400.
- Unsupported parameters in Thinking Mode: ``temperature``, ``top_p``,
  ``presence_penalty``, ``frequency_penalty`` are silently ignored by the API,
  but ``logprobs``/``top_logprobs`` cause a 400 error.  We never send them.
- Default base_url is ``https://api.deepseek.com`` (no ``/v1`` suffix).
- Default model is ``deepseek-flash`` (``deepseek-chat`` is deprecated 2026-07-24).
- Also supports MiMo (Xiaomi) with same reasoning_content model.
"""

from __future__ import annotations

import json
import sys
import uuid
from typing import Any, Callable
from urllib.error import URLError

from .. import tools as _tools
from ..env_utils import env_get
from ..i18n import _
from ..runtime.retry_coordinator import RoundRetryCoordinator
from ..runtime.capability_resolver import native_structured_output_request_for_runtime
from ..reasoning_display import show_reasoning
from ..runtime.stream_renderer import StreamCallbacks
from ..runtime.provider_usage import deepseek_chat_usage_to_dict
from ..llm_helpers import (
    _choose_auto_effort,
    _extract_latest_user_text,
    _is_thinking_task,
    _maybe_print_certifi_where,
    iter_until_stopped,
    stream_stop_requested,
    stream_terminal_event,
)
from .._lazy_sdk import is_openai_error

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


def _provider_label(provider: str) -> str:
    """Return the display label for the given provider."""
    if provider == "zai":
        return "Z.AI"
    if provider == "mimo":
        return "MiMo"
    return "DeepSeek"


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


def extract_reasoning_content(msg: Any) -> str:
    """Pull reasoning_content out of an OpenAI SDK message object or dict."""
    # SDK object attribute
    rc = getattr(msg, "reasoning_content", None)
    if isinstance(rc, str):
        return rc
    # dict form
    if isinstance(msg, dict):
        rc = msg.get("reasoning_content")
        if isinstance(rc, str):
            return rc
    return ""


def build_assistant_message_with_reasoning(
    *,
    assistant_text: str,
    tool_calls_list: list[dict[str, Any]],
    reasoning_content: str,
) -> dict[str, Any]:
    """Build an assistant message dict with reasoning_content.

    reasoning_content is always included when present — it is stripped
    from API-bound messages by ``_strip_reasoning_content`` before
    being sent to the LLM, so storing it does not cause issues.
    """
    msg: dict[str, Any] = {
        "role": "assistant",
        "content": assistant_text,
    }
    if tool_calls_list:
        msg["tool_calls"] = tool_calls_list
    if reasoning_content:
        msg["reasoning_content"] = reasoning_content
    return msg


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
    # Strip reasoning_content from incoming messages to avoid 400.
    # (Only relevant when reasoning_content was stored in tool-call turns.)
    clean_messages = _strip_reasoning_content_no_tool(call_messages)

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

    Assistant messages WITH tool_calls must retain reasoning_content (API rule).
    Assistant messages WITHOUT tool_calls must NOT include reasoning_content
    (API returns 400 if reasoning_content is present without preceding tool call).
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


def _diagnose_message_structure(messages: list[dict[str, Any]]) -> None:
    """Print diagnostic info about message structure to stderr
    when DeepSeek API reports 'insufficient tool messages'."""
    try:
        tail = messages[-8:] if len(messages) > 8 else messages
        print(
            "[DeepSeek Debug] Last %d messages (diagnosing 'insufficient tool messages'):"
            % len(tail),
            file=sys.stderr,
        )
        for idx, m in enumerate(tail):
            role = m.get("role", "?")
            raw_c = m.get("content")
            if isinstance(raw_c, str):
                content_preview = raw_c[:80]
            elif raw_c is None:
                content_preview = "(null)"
            else:
                try:
                    content_preview = str(raw_c)[:80]
                except Exception:
                    content_preview = f"({type(raw_c).__name__})"

            tcs = m.get("tool_calls")
            tc_count = len(tcs) if isinstance(tcs, list) else 0
            tc_ids = set()
            if isinstance(tcs, list):
                for _tc in tcs:
                    if isinstance(_tc, dict):
                        _tid = _tc.get("id")
                        if isinstance(_tid, str):
                            tc_ids.add(_tid)

            tc_id_val = m.get("tool_call_id", "")
            rc = m.get("reasoning_content", "")
            rc_flag = " reasoning" if rc else ""

            extra = ""
            if tc_count:
                extra += " tool_calls=%d ids=%s" % (tc_count, sorted(tc_ids))
            if tc_id_val:
                extra += " tool_call_id=%r" % tc_id_val
            if rc_flag:
                extra += rc_flag

            print(
                "  [%d] role=%s%s content=%r" % (idx, role, extra, content_preview),
                file=sys.stderr,
            )
    except Exception:
        pass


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
# Response parser
# ---------------------------------------------------------------------------


def parse_deepseek_response(resp: Any) -> tuple[str, str, list[dict[str, Any]]]:
    """Parse a non-streaming chat completion response from DeepSeek.

    Returns ``(assistant_text, reasoning_content, tool_calls_list)``.
    """
    choice = resp.choices[0]
    msg = choice.message

    # reasoning_content
    reasoning_content = extract_reasoning_content(msg)

    # tool_calls
    tool_calls_list: list[dict[str, Any]] = []
    raw_tool_calls = getattr(msg, "tool_calls", None) or []
    for tc in raw_tool_calls:
        tc_id = getattr(tc, "id", None)
        fn_obj = getattr(tc, "function", None)
        if fn_obj is None and isinstance(tc, dict):
            tc_id = tc.get("id")
            fn_obj = tc.get("function") or {}
        fn_name = getattr(fn_obj, "name", None)
        fn_args = getattr(fn_obj, "arguments", None)
        if isinstance(fn_obj, dict):
            fn_name = fn_obj.get("name")
            fn_args = fn_obj.get("arguments")
        if not isinstance(fn_name, str) or not fn_name:
            continue
        if isinstance(fn_args, dict):
            fn_args = json.dumps(fn_args, ensure_ascii=False)
        elif fn_args is None:
            fn_args = "{}"
        elif not isinstance(fn_args, str):
            fn_args = str(fn_args)
        # Generate synthetic ID when the API returns empty/missing tool_call_id.
        # This prevents sanitize_messages_for_tools from dropping tool results
        # as orphans, which would cause the model to repeat the same tool call.
        _tid = tc_id if tc_id else uuid.uuid4().hex[:12]
        tool_calls_list.append(
            {
                "id": _tid,
                "type": "function",
                "function": {"name": fn_name, "arguments": fn_args},
            }
        )

    # content
    raw_content = getattr(msg, "content", "")
    if isinstance(raw_content, str):
        assistant_text = raw_content
    elif raw_content is None:
        assistant_text = ""
    elif isinstance(raw_content, list):
        parts: list[str] = []
        for item in raw_content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                for key in ("text", "content", "value"):
                    if isinstance(item.get(key), str):
                        parts.append(item[key])
                        break
            else:
                txt = getattr(item, "text", None)
                if isinstance(txt, str):
                    parts.append(txt)
        assistant_text = "".join(parts)
    else:
        assistant_text = str(raw_content)

    return assistant_text, reasoning_content, tool_calls_list


# ---------------------------------------------------------------------------
# Streaming parser
# ---------------------------------------------------------------------------


def parse_deepseek_stream(
    stream: Any,
    *,
    print_delta_fn: Any = None,
    core: Any = None,
    callbacks: StreamCallbacks | None = None,
    usage_sink: list[dict[str, int]] | None = None,
    usage_normalizer: Callable[[Any], dict[str, int]] = deepseek_chat_usage_to_dict,
) -> tuple[str, str, list[dict[str, Any]]]:
    """Consume a streaming response from DeepSeek.

    Returns ``(assistant_text, reasoning_content, tool_calls_list)``.
    ``reasoning_content`` deltas are accumulated but NOT printed to stdout
    (they are internal CoT; only the final content is shown).
    """
    from ..runtime.observability.runtime import response_metadata_snapshot

    text_parts: list[str] = []
    reasoning_parts: list[str] = []
    tool_calls_acc: dict[int, dict[str, Any]] = {}
    latest_usage: dict[str, int] = {}
    latest_metadata: dict[str, Any] = {}
    stream_failed = False
    is_web = bool(getattr(core, "_is_web", False)) if core else False
    callbacks = callbacks or StreamCallbacks()
    _reasoning_printed = False
    if callable(callbacks.on_terminal):
        try:
            callbacks.on_terminal("ResponseStarted", {})
        except Exception:
            pass

    try:
        for chunk in iter_until_stopped(stream, core):
            if usage_sink is not None:
                reported = usage_normalizer(getattr(chunk, "usage", None))
                if reported:
                    latest_usage = reported
                chunk_metadata = response_metadata_snapshot(chunk)
                if chunk_metadata:
                    latest_metadata.update(chunk_metadata)
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta

            # reasoning_content delta (CoT text)
            rc_delta = getattr(delta, "reasoning_content", None)
            if isinstance(rc_delta, str) and rc_delta:
                reasoning_parts.append(rc_delta)
                # Print reasoning as gray text in CLI streaming unless the
                # host supplied the provider-neutral callback contract.
                if callable(callbacks.on_reasoning):
                    try:
                        callbacks.on_reasoning(rc_delta)
                    except Exception:
                        pass
                else:
                    show_reasoning(
                        rc_delta,
                        provider="DeepSeek",
                        is_first=(not _reasoning_printed),
                        print_fn=print_delta_fn,
                        core=core,
                    )
                _reasoning_printed = True

            # content delta
            content_delta = getattr(delta, "content", None)
            if isinstance(content_delta, str) and content_delta:
                text_parts.append(content_delta)
                delta_to_emit = content_delta
                if _reasoning_printed:
                    _reasoning_printed = False
                    delta_to_emit = chr(10) + content_delta
                if callable(callbacks.on_delta):
                    try:
                        callbacks.on_delta(delta_to_emit)
                    except Exception:
                        pass
                elif print_delta_fn and not is_web:
                    print_delta_fn(delta_to_emit)
                elif is_web and core is not None:
                    try:
                        lm = getattr(core, "log_message", None)
                        if callable(lm):
                            lm(
                                {
                                    "type": "assistant_stream_delta",
                                    "delta": delta_to_emit,
                                }
                            )
                    except Exception:
                        pass

            # tool_calls delta
            tc_deltas = getattr(delta, "tool_calls", None) or []
            for tc_delta in tc_deltas:
                idx = getattr(tc_delta, "index", 0) or 0
                if idx not in tool_calls_acc:
                    tool_calls_acc[idx] = {
                        "id": "",
                        "type": "function",
                        "function": {"name": "", "arguments": ""},
                    }
                acc = tool_calls_acc[idx]
                tc_id = getattr(tc_delta, "id", None)
                if isinstance(tc_id, str) and tc_id:
                    acc["id"] = tc_id
                fn_delta = getattr(tc_delta, "function", None)
                if fn_delta is not None:
                    fn_name = getattr(fn_delta, "name", None)
                    fn_args = getattr(fn_delta, "arguments", None)
                    if isinstance(fn_name, str) and fn_name:
                        acc["function"]["name"] += fn_name
                    if isinstance(fn_args, str):
                        acc["function"]["arguments"] += fn_args
    except Exception:
        stream_failed = True

    # Never mutate the shared core from an abandoned worker thread.
    if stream_stop_requested(core):
        # Ended early by Stop: any usage seen so far is partial.
        stream_failed = True
    # The caller publishes this only after its waiting function returns.
    if usage_sink is not None and not stream_failed and latest_usage:
        merged_usage = dict(latest_usage)
        merged_usage.update(latest_metadata)
        usage_sink.append(merged_usage)

    # Web UI: signal stream end
    if is_web and core is not None:
        try:
            lm = getattr(core, "log_message", None)
            if callable(lm):
                lm({"type": "assistant_stream_end"})
        except Exception:
            pass

    # Ensure newline after streaming content
    if (text_parts or reasoning_parts) and not is_web:
        last = (
            text_parts[-1]
            if text_parts
            else (reasoning_parts[-1] if reasoning_parts else "")
        )
        if last and not last.endswith("\n"):
            if callable(callbacks.on_delta):
                try:
                    callbacks.on_delta(chr(10))
                except Exception:
                    pass
            elif print_delta_fn:
                print_delta_fn(chr(10))
            else:
                print("")

    tool_calls_list = [
        v for _, v in sorted(tool_calls_acc.items()) if v["function"]["name"]
    ]
    if callable(callbacks.on_tool_call):
        for tool_call in tool_calls_list:
            try:
                callbacks.on_tool_call(dict(tool_call))
            except Exception:
                pass
    if callable(callbacks.on_terminal):
        try:
            callbacks.on_terminal(stream_terminal_event(core), {})
        except Exception:
            pass

    return "".join(text_parts), "".join(reasoning_parts), tool_calls_list


# ---------------------------------------------------------------------------
# Main round function
# ---------------------------------------------------------------------------


def deepseek_chat_with_tools(
    client: Any,
    depname: str,
    call_messages: list[dict[str, Any]],
    *,
    core: Any,
    make_client_fn: Any,
    call_maybe_thread_fn: Any,
    send_tools_this_round: bool,
    max_retries_429: int,
    retry_base: float,
    retry_cap: float,
    stream: bool = True,
    provider: str = "deepseek",
    callbacks: StreamCallbacks | None = None,
    retry_coordinator: RoundRetryCoordinator | None = None,
) -> tuple[bool, Any, str, str, list[dict[str, Any]]]:
    """Run one DeepSeek/z.ai/MiMo chat completion round.

    Returns ``(ok, client, assistant_text, reasoning_content, tool_calls_list)``.
    """

    def _record_request_error(exc: BaseException) -> None:
        try:
            from ..runtime.llm_error_log import record_llm_error

            record_llm_error(
                core=core,
                provider=provider,
                model=depname,
                error=exc,
                messages=call_messages,
            )
        except Exception:
            # Diagnostics must never interfere with provider error handling.
            pass

    retry_coordinator = retry_coordinator or RoundRetryCoordinator(max_retries_429)
    retry_coordinator.expose_budget(core)
    attempt_429 = 0
    tool_repair_attempted = False

    # Provider-specific env var prefix and display label
    _env_prefix = _provider_env_prefix(provider)
    _label = _provider_label(provider)

    _reasoning = (env_get("UAGENT_REASONING") or "").strip().lower()
    _auto_user_text = (
        _extract_latest_user_text(call_messages) if _reasoning == "auto" else ""
    )

    context_tool_specs = getattr(core, "context_tool_specs", None)
    req_tools = (
        context_tool_specs
        if send_tools_this_round and context_tool_specs is not None
        else (_tools.get_tool_specs() if send_tools_this_round else None)
    )

    while True:
        try:
            chat_kwargs, effort_used = build_deepseek_chat_kwargs(
                depname=depname,
                call_messages=call_messages,
                send_tools=send_tools_this_round,
                req_tools=req_tools,
                reasoning=_reasoning,
                auto_user_text=_auto_user_text,
                provider=provider,
            )

            output_format = native_structured_output_request_for_runtime(
                call_messages, model_id=depname, provider=provider
            )
            if output_format is not None:
                # DeepSeek documents JSON Output via json_object. The
                # requested schema remains in the system prompt.
                chat_kwargs["response_format"] = {"type": "json_object"}

            if effort_used:
                label = (
                    f"LLM:auto->{effort_used}"
                    if _reasoning == "auto"
                    else f"LLM:{effort_used}"
                )
                try:
                    core.set_status(True, label)
                except Exception:
                    pass

            if stream:
                usage_snapshots: list[dict[str, int]] = []
                if provider == "deepseek":
                    chat_kwargs["stream_options"] = {"include_usage": True}
                assistant_text, reasoning_content, tool_calls_list = (
                    call_maybe_thread_fn(
                        lambda: parse_deepseek_stream(
                            client.chat.completions.create(**chat_kwargs, stream=True),
                            print_delta_fn=(
                                None
                                if bool(getattr(core, "_is_web", False))
                                else (
                                    getattr(core, "print_stream_delta", None)
                                    or (
                                        lambda s: (
                                            print(s, end="", flush=True) if s else None
                                        )
                                    )
                                )
                            ),
                            core=core,
                            callbacks=callbacks,
                            usage_sink=(
                                usage_snapshots
                                if provider in {"deepseek", "mimo"}
                                else None
                            ),
                        )
                    )
                )
                if usage_snapshots and core is not None:
                    try:
                        core._last_responses_usage = usage_snapshots[-1]
                    except (AttributeError, TypeError):
                        pass
            else:
                resp = call_maybe_thread_fn(
                    lambda: client.chat.completions.create(**chat_kwargs)
                )
                assistant_text, reasoning_content, tool_calls_list = (
                    parse_deepseek_response(resp)
                )
                if provider in {"deepseek", "mimo"} and core is not None:
                    measured = deepseek_chat_usage_to_dict(getattr(resp, "usage", None))
                    if measured:
                        from ..runtime.observability.runtime import (
                            response_metadata_snapshot,
                        )

                        measured.update(response_metadata_snapshot(resp))
                        try:
                            core._last_responses_usage = measured
                        except (AttributeError, TypeError):
                            pass

            return True, client, assistant_text, reasoning_content, tool_calls_list

        except Exception as e:
            attempt_429, new_client, action = retry_coordinator.rate_limit_step(
                exception=e,
                provider=provider,
                model=depname,
                attempt=attempt_429,
                max_retries=max_retries_429,
                base=retry_base,
                cap=retry_cap,
                recreate_client_fn=(lambda: make_client_fn(core)[1]),
            )
            if action == "retry":
                if new_client is not None:
                    client = new_client
                continue
            if action == "give_up":
                print(
                    f"[{_label} Error] "
                    + _("429 retry limit (%(max_retries)s) reached.")
                    % {"max_retries": max_retries_429}
                )
                _maybe_print_certifi_where(e)
                print(repr(e))
                _record_request_error(e)
                return False, client, "", "", []

            err = str(e)
            # Context window
            if "context window" in err.lower() or "exceeds the context" in err.lower():
                print(f"[{_label} Error] " + _("Input exceeds the context window."))
                _maybe_print_certifi_where(e)
                print(repr(e))
                _record_request_error(e)
                return False, client, "", "", []
            # 400 BadRequest
            if is_openai_error(e, "BadRequestError"):
                err_text_lower = err.lower()
                if "does not support tools" in err_text_lower:
                    print(
                        f"[{_label} Error] "
                        + _(
                            "Model does not support tools. "
                            "Auto-disabling tools and retrying..."
                        )
                    )
                    core.tools_enabled = False
                    send_tools_this_round = False
                    req_tools = None
                    # Without tools the skill catalog only points at a tool
                    # the model cannot call; later rounds drop it from the
                    # history too.
                    from ..runtime.skills_catalog import without_catalog

                    call_messages = without_catalog(call_messages)
                    continue
                if "does not support thinking" in err_text_lower:
                    print(
                        f"[{_label} Error] "
                        + _(
                            "Model does not support thinking. "
                            "Disabling thinking via UAGENT_REASONING=off and retrying..."
                        )
                    )
                    import os

                    os.environ["UAGENT_REASONING"] = "off"
                    continue
                if (
                    "insufficient tool messages" in err_text_lower
                    and not tool_repair_attempted
                ):
                    # Diagnose the problem
                    print(
                        f"[{_label} Error] "
                        + _("400 BadRequest - 'insufficient tool messages'")
                    )
                    _diagnose_message_structure(call_messages)
                    # Attempt repair: strip incomplete tool-call sequences
                    if _repair_incomplete_tool_sequences(call_messages):
                        tool_repair_attempted = True
                        print(
                            f"[{_label}] "
                            + _("Repaired incomplete tool sequences, retrying..."),
                            file=sys.stderr,
                        )
                        continue  # Retry with repaired messages
                    # Repair didn't change anything; fall through to normal error
                    print(
                        f"[{_label}] "
                        + _("Repair did not change messages, giving up."),
                        file=sys.stderr,
                    )
                print(f"[{_label} Error] " + _("400 BadRequest"))
                print(
                    f"[{_label} Error] "
                    + _("Error code: %(code)d - %(err)s") % {"code": 400, "err": e}
                )
                _record_request_error(e)
                return False, client, "", "", []
            if is_openai_error(e, "APIConnectionError"):
                print(f"[{_label} Error] " + _("Connection error"))
                _maybe_print_certifi_where(e)
                print(repr(e))
                _record_request_error(e)
                return False, client, "", "", []
            if isinstance(e, URLError):
                print(_("[Network Error]"))
                _maybe_print_certifi_where(e)
                print(repr(e))
                _record_request_error(e)
                return False, client, "", "", []

            print(
                f"[{_label} Error] "
                + _("An error occurred while generating a response.")
            )
            _maybe_print_certifi_where(e)
            print(repr(e))
            _record_request_error(e)
            return False, client, "", "", []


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
