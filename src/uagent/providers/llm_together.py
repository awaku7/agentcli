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

import json
import uuid
from typing import Any
from urllib.error import URLError

from .. import tools as _tools
from ..env_utils import env_get
from ..i18n import _
from ..runtime.retry_coordinator import RoundRetryCoordinator
from ..llm_helpers import (
    _extract_latest_user_text,
    _is_thinking_task,
    _maybe_print_certifi_where,
)
from ..reasoning_display import show_reasoning
from ..runtime.stream_renderer import StreamCallbacks
from ..runtime.provider_usage import together_chat_usage_to_dict
from .._lazy_sdk import is_openai_error
from ..llm_helpers import (
    iter_until_stopped,
    stream_stop_requested,
    stream_terminal_event,
)

_LABEL = "Together"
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


def _extract_reasoning_content(msg: Any) -> str:
    """Pull reasoning_content out of an OpenAI SDK message object or dict."""
    rc = getattr(msg, "reasoning_content", None)
    if isinstance(rc, str):
        return rc
    if isinstance(msg, dict):
        rc = msg.get("reasoning_content")
        if isinstance(rc, str):
            return rc
    return ""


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
# Response parser (non-streaming)
# ---------------------------------------------------------------------------


def _parse_together_response(resp: Any) -> tuple[str, str, list[dict[str, Any]]]:
    """Parse a non-streaming chat completion response from Together.

    Returns ``(assistant_text, reasoning_content, tool_calls_list)``.
    """
    choice = resp.choices[0]
    msg = choice.message

    reasoning_content = _extract_reasoning_content(msg)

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
        _tid = tc_id if tc_id else uuid.uuid4().hex[:12]
        tool_calls_list.append(
            {
                "id": _tid,
                "type": "function",
                "function": {"name": fn_name, "arguments": fn_args},
            }
        )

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


def _parse_together_stream(
    stream: Any,
    *,
    print_delta_fn: Any = None,
    core: Any = None,
    callbacks: StreamCallbacks | None = None,
    usage_sink: list[dict[str, int]] | None = None,
) -> tuple[str, str, list[dict[str, Any]]]:
    """Consume a streaming response from Together.

    Returns ``(assistant_text, reasoning_content, tool_calls_list)``.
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
                reported = together_chat_usage_to_dict(getattr(chunk, "usage", None))
                if reported:
                    latest_usage = reported
                chunk_metadata = response_metadata_snapshot(chunk)
                if chunk_metadata:
                    latest_metadata.update(chunk_metadata)
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta

            rc_delta = getattr(delta, "reasoning_content", None)
            if isinstance(rc_delta, str) and rc_delta:
                reasoning_parts.append(rc_delta)
                if callable(callbacks.on_reasoning):
                    try:
                        callbacks.on_reasoning(rc_delta)
                    except Exception:
                        pass
                else:
                    show_reasoning(
                        rc_delta,
                        provider="Together",
                        is_first=(not _reasoning_printed),
                        print_fn=print_delta_fn,
                        core=core,
                    )
                _reasoning_printed = True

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

    if stream_stop_requested(core):
        # Ended early by Stop: any usage seen so far is partial.
        stream_failed = True
    # The owning request publishes usage only after its waiting call returns;
    # abandoned worker threads must never mutate shared core state.
    if usage_sink is not None and not stream_failed and latest_usage:
        merged_usage = dict(latest_usage)
        merged_usage.update(latest_metadata)
        usage_sink.append(merged_usage)

    if is_web and core is not None:
        try:
            lm = getattr(core, "log_message", None)
            if callable(lm):
                lm({"type": "assistant_stream_end"})
        except Exception:
            pass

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


# ---------------------------------------------------------------------------
# Main chat completion round
# ---------------------------------------------------------------------------


def together_chat_with_tools(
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
    callbacks: StreamCallbacks | None = None,
    retry_coordinator: RoundRetryCoordinator | None = None,
) -> tuple[bool, Any, str, str, list[dict[str, Any]]]:
    """Run one Together AI chat completion round.

    Returns ``(ok, client, assistant_text, reasoning_content, tool_calls_list)``.
    """

    def _record_request_error(exc: BaseException) -> None:
        try:
            from ..runtime.llm_error_log import record_llm_error

            record_llm_error(
                core=core,
                provider="together",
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

    context_tool_specs = getattr(core, "context_tool_specs", None)
    req_tools = (
        context_tool_specs
        if send_tools_this_round and context_tool_specs is not None
        else (_tools.get_tool_specs() if send_tools_this_round else None)
    )

    _reasoning_raw = (env_get("UAGENT_REASONING") or "").strip().lower()
    _auto_user_text = (
        _extract_latest_user_text(call_messages) if _reasoning_raw == "auto" else ""
    )

    while True:
        try:
            chat_kwargs, _effort_used = build_together_chat_kwargs(
                depname=depname,
                call_messages=call_messages,
                send_tools=send_tools_this_round,
                req_tools=req_tools,
                reasoning=_reasoning_raw,
                auto_user_text=_auto_user_text,
            )

            if _effort_used:
                _label = (
                    f"LLM:auto->{_effort_used}"
                    if _reasoning_raw == "auto"
                    else f"LLM:{_effort_used}"
                )
                try:
                    core.set_status(True, _label)
                except Exception:
                    pass

            if stream:
                usage_snapshots: list[dict[str, int]] = []
                # The native Together SDK accepts streaming usage options
                # only through extra_body (not as a top-level SDK keyword).
                extra_body = dict(chat_kwargs.get("extra_body") or {})
                stream_options = dict(extra_body.get("stream_options") or {})
                stream_options["include_usage"] = True
                extra_body["stream_options"] = stream_options
                chat_kwargs["extra_body"] = extra_body
                assistant_text, reasoning_content, tool_calls_list = (
                    call_maybe_thread_fn(
                        lambda: _parse_together_stream(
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
                            usage_sink=usage_snapshots,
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
                    _parse_together_response(resp)
                )
                measured = together_chat_usage_to_dict(getattr(resp, "usage", None))
                if measured:
                    from ..runtime.observability.runtime import (
                        response_metadata_snapshot,
                    )

                    measured.update(response_metadata_snapshot(resp))
                if measured and core is not None:
                    try:
                        core._last_responses_usage = measured
                    except (AttributeError, TypeError):
                        pass

            return True, client, assistant_text, reasoning_content, tool_calls_list

        except Exception as e:
            attempt_429, new_client, action = retry_coordinator.rate_limit_step(
                exception=e,
                provider="together",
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
                    f"[{_LABEL} Error] "
                    + _("429 retry limit (%(max_retries)s) reached.")
                    % {"max_retries": max_retries_429}
                )
                _maybe_print_certifi_where(e)
                print(repr(e))
                _record_request_error(e)
                return False, client, "", "", []

            err = str(e)
            if "context window" in err.lower() or "exceeds the context" in err.lower():
                print(f"[{_LABEL} Error] " + _("Input exceeds the context window."))
                _maybe_print_certifi_where(e)
                print(repr(e))
                _record_request_error(e)
                return False, client, "", "", []

            if is_openai_error(e, "BadRequestError"):
                err_text_lower = err.lower()
                if "does not support tools" in err_text_lower:
                    print(
                        f"[{_LABEL} Error] "
                        + _(
                            "Model does not support tools. "
                            "Auto-disabling tools and retrying..."
                        )
                    )
                    core.tools_enabled = False
                    send_tools_this_round = False
                    req_tools = None
                    continue
                print(f"[{_LABEL} Error] " + _("400 BadRequest"))
                print(
                    f"[{_LABEL} Error] "
                    + _("Error code: %(code)d - %(err)s") % {"code": 400, "err": e}
                )
                _record_request_error(e)
                return False, client, "", "", []

            if is_openai_error(e, "APIConnectionError"):
                print(f"[{_LABEL} Error] " + _("Connection error"))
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
                f"[{_LABEL} Error] "
                + _("An error occurred while generating a response.")
            )
            _maybe_print_certifi_where(e)
            print(repr(e))
            _record_request_error(e)
            return False, client, "", "", []
