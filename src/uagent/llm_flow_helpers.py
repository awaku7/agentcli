from __future__ import annotations

import json
import os
import sys
import traceback
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from typing import Any, Callable, Iterator

from . import tools
from .tools.context import get_callbacks as get_tool_callbacks
from .env_utils import env_get
from .i18n import _
from .llm_helpers import _effectively_empty_text
from .runtime.nested_instructions import INSTRUCTIONS_KEY, instructions_for_call
from .runtime.reasoning_renderer import render_reasoning
from .runtime.history import (
    history_tool_result_max_chars,
    register_large_tool_result_artifact,
    truncate_history_tool_result,
    truncate_tool_result_projection,
)
from .runtime.context_manager import ContextManager
from .runtime.identity_context import EXTERNAL_TOOL_PREFIX
from .runtime.runtime_instructions import _shown_path
from .runtime.spinner import stop_quietly as _spinner_stop_quietly
from .runtime.tool_result_display import (
    MODE_DEFAULT,
    MODE_LOCALIZED,
    tool_result_display_mode,
)

_EXTERNAL_CONTENT_BEGIN = "---BEGIN_UAGENT_EXTERNAL_CONTENT---"
_EXTERNAL_CONTENT_END = "---END_UAGENT_EXTERNAL_CONTENT---"


# ---------------------------------------------------------------------------
# Tool event sink
# ---------------------------------------------------------------------------
#
# A consumer (today the AG-UI translation layer on the A2A server)
# binds a sink for the duration of one turn, modeled on
# runtime.display_channel.bind_stream_relay.  _execute_tool_calls
# notifies it at each tool call start and result.  Unbound -- every
# existing frontend -- the notifications are no-ops, and a broken sink
# can never break a turn: every notification is swallowed on error.
# The sink receives raw values; masking for external consumers is the
# sink's own responsibility.

_TOOL_EVENT_SINK: ContextVar[Callable[[dict[str, Any]], None] | None] = ContextVar(
    "uagent_tool_event_sink", default=None
)


def tool_event_sink() -> Callable[[dict[str, Any]], None] | None:
    """The tool event sink bound in this context, if any."""
    return _TOOL_EVENT_SINK.get()


@contextmanager
def bind_tool_event_sink(
    sink: Callable[[dict[str, Any]], None],
) -> Iterator[None]:
    """Bind ``sink`` as this context's tool event sink."""
    token = _TOOL_EVENT_SINK.set(sink)
    try:
        yield
    finally:
        _TOOL_EVENT_SINK.reset(token)


def _notify_tool_event(event: dict[str, Any]) -> None:
    sink = _TOOL_EVENT_SINK.get()
    if sink is None:
        return
    # Stream deltas reach the sink's consumer asynchronously through
    # the display channel's pump, while this notification is delivered
    # synchronously.  Drain the relay first so text the provider
    # already queued is rendered (and its message closed by the tool
    # start) before the tool event: without this, TOOL_CALL_START /
    # TOOL_CALL_RESULT can overtake the preceding text, and pre- and
    # post-tool text can merge into one message.
    _drain_relayed_stream()
    try:
        sink(event)
    except Exception:
        pass


def _escape_external_content_markers(text: str) -> str:
    return (
        str(text)
        .replace(_EXTERNAL_CONTENT_BEGIN, "[escaped external-content begin marker]")
        .replace(_EXTERNAL_CONTENT_END, "[escaped external-content end marker]")
    )


def _wrap_external_content(text: str) -> str:
    safe_text = _escape_external_content_markers(text)
    return f"{_EXTERNAL_CONTENT_BEGIN}\n{safe_text}\n{_EXTERNAL_CONTENT_END}"


def _unwrap_external_content(text: str) -> str:
    prefix = f"{_EXTERNAL_CONTENT_BEGIN}\n"
    suffix = f"\n{_EXTERNAL_CONTENT_END}"
    value = str(text)
    if value.startswith(prefix) and value.endswith(suffix):
        return value[len(prefix) : -len(suffix)]
    return value


def _bound_final_tool_projection(
    text: str,
    *,
    max_chars: int,
    original_length: int,
    external_content: bool,
    artifact_ref: str = "",
) -> str:
    if max_chars == 0:
        return _wrap_external_content(text) if external_content else str(text)

    if artifact_ref:
        reference_line = f"artifact_ref: {artifact_ref}"
        lines = str(text).splitlines()
        try:
            lines.remove(reference_line)
        except ValueError:
            pass
        remainder = "\n".join(lines)
        wrapper_overhead = (
            len(_EXTERNAL_CONTENT_BEGIN) + len(_EXTERNAL_CONTENT_END) + 2
            if external_content
            else 0
        )
        available = max_chars - wrapper_overhead
        if available <= len(reference_line):
            bounded = reference_line
        else:
            remainder_limit = available - len(reference_line) - 1
            truncation_marker_length = len(
                f"\n[tool output truncated: original length={original_length}]\n"
            )
            if remainder_limit <= truncation_marker_length:
                bounded_remainder = ""
            elif len(remainder) <= remainder_limit:
                bounded_remainder = remainder
            else:
                bounded_remainder = truncate_tool_result_projection(
                    remainder,
                    max_chars=remainder_limit,
                    original_length=original_length,
                )
            bounded = reference_line
            if bounded_remainder:
                bounded += "\n" + bounded_remainder
        return _wrap_external_content(bounded) if external_content else bounded

    if not external_content:
        return truncate_tool_result_projection(
            text, max_chars=max_chars, original_length=original_length
        )

    wrapper_overhead = len(_EXTERNAL_CONTENT_BEGIN) + len(_EXTERNAL_CONTENT_END) + 2
    safe_text = _escape_external_content_markers(text)
    if max_chars > 0:
        if max_chars <= wrapper_overhead:
            # Preserving both untrusted-content delimiters takes precedence
            # over an impossibly small configured output limit.
            return f"{_EXTERNAL_CONTENT_BEGIN}\n{_EXTERNAL_CONTENT_END}"
        safe_text = truncate_tool_result_projection(
            safe_text,
            max_chars=max_chars - wrapper_overhead,
            original_length=original_length,
        )
    return f"{_EXTERNAL_CONTENT_BEGIN}\n{safe_text}\n{_EXTERNAL_CONTENT_END}"


@lru_cache(maxsize=None)
def _external_data_tool_registered(name: str) -> bool:
    """Registry lookup only; the external-data registry is process-static."""
    return name in tools.get_external_data_tools()


def _is_external_data_tool(name: str) -> bool:
    """Check if a tool fetches external/third-party content.

    Results from these tools are wrapped with isolation markers to prevent
    embedded instructions from being interpreted as commands.
    """
    try:
        from .runtime.execution_broker import (
            SecurityProfile,
            current_profile,
            current_remote_host_execution_allowed,
        )

        if current_profile() is SecurityProfile.REMOTE and (
            not current_remote_host_execution_allowed()
        ):
            # Denied Remote calls reach only fixed broker operations;
            # consulting the dynamic external-tool registry here would import
            # plugins after a deliberately rejected unknown tool call. A
            # Remote context that explicitly permits host execution (the A2A
            # server's default ``--sandbox off`` mode) runs the tool on the
            # host instead, so its results need the same isolation as local
            # results. The context check stays outside the cached registry
            # lookup so one context's answer never leaks into another.
            return False
    except Exception:
        return False
    return _external_data_tool_registered(name)


def _normalize_tool_result_json(text: str) -> str:
    """Optionally decode JSON unicode escapes before passing results to an LLM."""
    raw = (env_get("UAGENT_TOOL_RESULT_JSON_UNESCAPE", "0") or "0").strip().lower()
    if raw not in {"1", "true", "yes", "on"}:
        return text
    try:
        value = json.loads(text)
    except (TypeError, ValueError, json.JSONDecodeError):
        return text
    if not isinstance(value, (dict, list)):
        return text
    return json.dumps(value, ensure_ascii=False)


def _strip_inline_binary_payloads(value: Any) -> Any:
    """Return a tool result copy without inline binary payloads.

    Tool results may keep Base64 data in attachment metadata for the UI or a
    remote client. The same data must not be sent as the textual function
    result to the next LLM turn: generated images and audio can make a
    Responses request invalid or exceed the provider's request limits.
    """
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if "base64" in str(key).lower():
                out[key] = "[binary payload omitted from LLM context]"
            else:
                out[key] = _strip_inline_binary_payloads(item)
        return out
    if isinstance(value, list):
        return [_strip_inline_binary_payloads(item) for item in value]
    return value


def _append_assistant_message(
    *,
    messages: list[dict[str, Any]],
    core: Any,
    assistant_text: str,
    tool_calls_list: list[dict[str, Any]],
    gemini_content_dump: Any = None,
    responses_output_items: list[dict[str, Any]] | None = None,
    anthropic_content_blocks: list[dict[str, Any]] | None = None,
    converse_content_blocks: list[dict[str, Any]] | None = None,
    skip_log_when_web: bool = False,
    reasoning_fields: dict[str, str] | None = None,
) -> None:
    assistant_msg: dict[str, Any] = {
        "role": "assistant",
        "content": assistant_text,
    }
    assistant_msg.update(reasoning_fields or {})
    # Keep the server-side Responses API identifier on the assistant log
    # record itself. Previously it was only emitted as a separate
    # ``responses_state`` record, and only when the lifecycle callback ran.
    try:
        response_id = str(
            (getattr(core, "responses_state", {}) or {}).get("previous_response_id", "")
            or ""
        ).strip()
        if response_id.startswith("resp_"):
            assistant_msg["response_id"] = response_id
    except Exception:
        pass
    if tool_calls_list:
        assistant_msg["tool_calls"] = tool_calls_list
    if isinstance(responses_output_items, list) and responses_output_items:
        assistant_msg["_responses_output_items"] = responses_output_items
    if isinstance(gemini_content_dump, dict) and gemini_content_dump:
        assistant_msg["_gemini_content"] = gemini_content_dump
    if isinstance(anthropic_content_blocks, list) and anthropic_content_blocks:
        assistant_msg["_anthropic_content_blocks"] = anthropic_content_blocks
    if isinstance(converse_content_blocks, list) and converse_content_blocks:
        assistant_msg["_converse_content_blocks"] = converse_content_blocks

    messages.append(assistant_msg)

    if not (skip_log_when_web and bool(getattr(core, "_is_web", False))):
        core.log_message(assistant_msg)


def _drain_relayed_stream(timeout: float = 5.0) -> None:
    """Wait for relayed stream deltas to render, when a relay is bound.

    The final-answer path below writes with a direct print() after
    rendering reasoning; while the CLI round worker relays stream
    output through the display channel, that reasoning is only queued
    at that point, so the print could overtake it (and the reasoning
    line state would still read closed).  Draining first keeps the
    on-screen order reasoning → answer.  No-op when no relay is bound
    (every other surface renders synchronously already).
    """
    try:
        from .runtime.display_channel import stream_relay

        channel = stream_relay()
        if channel is not None:
            channel.wait_for_stream_drain(timeout=timeout)
    except Exception:
        pass


def _print_final_answer(text: str) -> None:
    """Print the collected answer, keeping it in the output document.

    The document is the console view's transcript.  While the view
    runs, its stream capture would file a bare print under the
    "output" kind; while the view is suspended for a legacy reply
    prompt, the print would never reach the document at all, and the
    answer would vanish from the transcript when the view resumes.
    So record the answer as an "answer" segment unconditionally, and
    print it only when no view is on screen — on the legacy terminal,
    or on the restored terminal while suspended, where the user still
    sees it live.
    """
    try:
        from .runtime.display_channel import post_segment

        post_segment("answer", text + "\n")
    except Exception:
        pass
    view = None
    try:
        from .cli_impl.console_view import active_view

        view = active_view()
    except Exception:
        view = None
    if view is None:
        from .runtime.output_kind import output_kind

        with output_kind("answer"):
            print(text)


def _emit_final_answer_if_any(
    *,
    assistant_text: str,
    reasoning_content: str = "",
    use_responses_api: bool,
    stream_responses: bool,
    append_result_to_outfile_fn: Any,
    try_open_images_from_text_fn: Any,
    skip_print: bool = False,
    render_reasoning_when_skip_print: bool = False,
    stream_output_rendered: bool = True,
    core: Any = None,
    provider: str = "LLM",
) -> None:
    if not _effectively_empty_text(assistant_text):
        # Responses+Streaming already printed deltas in parse_responses_stream(); avoid double-print.
        should_print_answer = not skip_print and not (
            use_responses_api and stream_responses and stream_output_rendered
        )
        if should_print_answer:
            # Clear the spinner line first (no-op when disabled).
            _spinner_stop_quietly()
            if reasoning_content:
                render_reasoning(
                    reasoning_content,
                    provider=provider,
                    core=core,
                )
            # Any relayed deltas (the reasoning above, or reasoning
            # streamed live during the call) render before this direct
            # print, so the answer cannot jump ahead of them. The line-state
            # check below must observe them as well.
            _drain_relayed_stream()
            if bool(getattr(core, "_reasoning_stream_open", False)):
                # The final answer is printed below with print(), not through
                # print_stream_delta(). Close the reasoning line first so
                # the answer cannot continue on the same line.
                close_line = getattr(core, "print_stream_delta", None)
                if callable(close_line):
                    close_line("\n")
                else:
                    print()
                _drain_relayed_stream()
            _print_final_answer(assistant_text)
        elif skip_print and render_reasoning_when_skip_print and reasoning_content:
            # Registry TextDelta events already showed the answer, but that
            # observer does not render reasoning. Preserve the normal reasoning
            # display without printing the collected answer a second time.
            _spinner_stop_quietly()
            render_reasoning(
                reasoning_content,
                provider=provider,
                core=core,
            )
            _drain_relayed_stream()
            if bool(getattr(core, "_reasoning_stream_open", False)):
                close_line = getattr(core, "print_stream_delta", None)
                if callable(close_line):
                    close_line("\n")
                else:
                    print()
        append_result_to_outfile_fn(assistant_text)
        try_open_images_from_text_fn(assistant_text)


def _parse_tool_result_json(tool_result: str) -> dict[str, Any] | None:
    def _load_json(text: str) -> dict[str, Any] | None:
        try:
            parsed = json.loads(text)
        except Exception:
            return None
        return parsed if isinstance(parsed, dict) else None

    parsed = _load_json(tool_result)
    if parsed is not None:
        return parsed

    if isinstance(tool_result, str):
        head, sep, tail = tool_result.partition("\n")
        if sep and head.lstrip().startswith("[INFO]"):
            parsed = _load_json(tail)
            if parsed is not None:
                return parsed

    return None


def _result_payload(parsed_tool_result: dict[str, Any]) -> dict[str, Any] | None:
    """Return a tool result's payload object.

    Legacy results nest it under "data"; the standard envelope uses "d".
    """
    data = parsed_tool_result.get("data")
    if isinstance(data, dict):
        return data
    data = parsed_tool_result.get("d")
    return data if isinstance(data, dict) else None


def _tool_result_attachments(parsed_tool_result: Any) -> list[Any] | None:
    """Return a parsed tool result's payload attachments, if any.

    Media-producing tools (generate_image, img2img, ...) return their
    output files in the payload's "attachments" list; host UIs render
    those inline from the tool message itself. Sandboxed tools (e.g.
    mermaid_render via MxcSessionManager) return the result unwrapped,
    with "attachments" at the top level instead of inside a payload,
    so fall back to the top level when the payload carries none --
    the same fallback the tool-message extraction already applies.
    """
    if not isinstance(parsed_tool_result, dict):
        return None
    payload = _result_payload(parsed_tool_result)
    if payload is not None:
        attachments = payload.get("attachments")
        if isinstance(attachments, list) and len(attachments) > 0:
            return attachments
    attachments = parsed_tool_result.get("attachments")
    if isinstance(attachments, list) and len(attachments) > 0:
        return attachments
    return None


_ATTACHMENT_PATH_KEYS = ("path", "saved_path", "file_path")


def _is_client_executed_tool(name: str) -> bool:
    """Whether a tool call executes in a client's process, not here.

    Client-declared (external) tools are offered under the reserved
    prefix and dispatched to the bound client executor; their results
    are client-controlled data, not server-produced output.
    """
    return name.startswith(EXTERNAL_TOOL_PREFIX)


def _without_attachment_paths(attachments: list[Any]) -> list[Any]:
    """Copies of attachment entries with server-local path keys removed.

    A client-executed tool's result is client-controlled: a "path" in
    it names a file in the client's namespace, not one this server
    may read.  Resolving it against the server filesystem would let
    the client make the server read and hand back arbitrary server
    files, so such results may carry their bytes inline only (base64
    / data URL entries pass through untouched).
    """
    return [
        (
            {
                key: value
                for key, value in entry.items()
                if key not in _ATTACHMENT_PATH_KEYS
            }
            if isinstance(entry, dict)
            else entry
        )
        for entry in attachments
    ]


def _build_auto_user_message_from_next_action(
    *,
    parsed_tool_result: dict[str, Any] | None,
    tool_msg: dict[str, Any],
) -> dict[str, Any] | None:
    if not isinstance(parsed_tool_result, dict):
        return None

    data = _result_payload(parsed_tool_result)
    if data is not None:
        next_action = data.get("next_action")
    else:
        next_action = parsed_tool_result.get("next_action")

    if isinstance(next_action, str):
        next_action = {
            "type": "user_message",
            "content": next_action,
        }

    if not isinstance(next_action, dict):
        return None

    action_type = str(next_action.get("type") or "").strip().lower()
    if action_type != "user_message":
        return None

    content = (
        next_action.get("content")
        or next_action.get("text")
        or next_action.get("prompt")
        or next_action.get("message")
        or ""
    )
    content = str(content).strip()
    if not content:
        return None

    auto_user_msg: dict[str, Any] = {
        "role": "user",
        "content": content,
    }

    attachments = next_action.get("attachments")
    if isinstance(attachments, list) and attachments:
        if _is_client_executed_tool(str(tool_msg.get("name") or "")):
            attachments = _without_attachment_paths(attachments)
        auto_user_msg["attachments"] = attachments
    else:
        # Generated media is for the client/UI attachment channel. Do not feed
        # its potentially large Base64 payload back into the LLM continuation.
        tool_name = str(tool_msg.get("name") or "")
        if tool_name not in {
            "generate_image",
            "mermaid_render",
            "img2img",
            "forecast",
            "generate_qr_code",
            "screenshot",
            "pdf_export",
            "audio_speech",
        }:
            tool_attachments = tool_msg.get("attachments")
            if isinstance(tool_attachments, list) and tool_attachments:
                auto_user_msg["attachments"] = tool_attachments

    return auto_user_msg


def _default_empty_no_tool_max(provider: str) -> int:
    """Default consecutive empty/no-tool tolerance.

    Grok/xAI sometimes returns empty assistant messages after tool calls more
    often than other providers, so give it a higher default before aborting.
    """
    p = (provider or "").strip().lower()
    if p in ("grok", "xai"):
        return 5
    return 2


def _resolve_empty_no_tool_max(provider: str) -> int:
    """Read UAGENT_EMPTY_NO_TOOL_MAX, falling back to provider-aware default."""
    default = _default_empty_no_tool_max(provider)
    raw = env_get("UAGENT_EMPTY_NO_TOOL_MAX", "")
    if raw is None or str(raw).strip() == "":
        return default
    try:
        value = int(str(raw).strip())
    except Exception:
        return default
    if value < 0:
        return default
    return value


def _drop_trailing_empty_assistant(messages: list[dict[str, Any]]) -> bool:
    """Remove a just-appended empty assistant message (no tool_calls).

    Empty assistant turns pollute the next-turn prompt and make providers more
    likely to emit another empty reply (especially after a short 'continue').
    """
    if not messages:
        return False
    last = messages[-1]
    if not isinstance(last, dict):
        return False
    if last.get("role") != "assistant":
        return False
    if last.get("_uagent_ui_only"):
        messages.pop()
        return True
    tcs = last.get("tool_calls")
    if isinstance(tcs, list) and tcs:
        return False
    if not _effectively_empty_text(last.get("content")):
        return False
    messages.pop()
    return True


def _should_keep_assistant_message(
    assistant_text: str,
    tool_calls_list: list[dict[str, Any]] | None,
) -> bool:
    """Whether an assistant turn should enter model-visible history."""
    if isinstance(tool_calls_list, list) and tool_calls_list:
        return True
    return not _effectively_empty_text(assistant_text)


def _empty_no_tool_recovery_text() -> str:
    return _(
        "The previous model turn ended with an empty reply after tool use. Continue the unfinished task using the most recent tool results. Prefer a concrete next step or final answer over an empty response.",
        default="The previous model turn ended with an empty reply after tool use. Continue the unfinished task using the most recent tool results. Prefer a concrete next step or final answer over an empty response.",
    )


def _consume_empty_no_tool_recovery(
    *,
    messages: list[dict[str, Any]],
    core: Any,
) -> bool:
    """Merge one pending recovery hint into the latest real user message.

    Recovery is intentionally NOT left as a standalone user turn: that caused
    stacked synthetic user messages after repeated empty WARN + 'continue'.
    """
    pending = bool(getattr(core, "_empty_no_tool_recovery_pending", False))
    if not pending:
        return False
    try:
        setattr(core, "_empty_no_tool_recovery_pending", False)
    except Exception:
        pass

    recovery = _empty_no_tool_recovery_text()
    for m in reversed(messages):
        if not isinstance(m, dict):
            continue
        if m.get("role") != "user":
            continue
        if m.get("_uagent_internal") or m.get("_uagent_ui_only"):
            continue
        content = m.get("content")
        if isinstance(content, str):
            body = content.strip()
            if not body:
                m["content"] = recovery
            elif recovery not in body:
                m["content"] = recovery + "\n\n" + content
            return True
        if isinstance(content, list):
            # Prepend a text part for multimodal user turns.
            m["content"] = [{"type": "text", "text": recovery}, *content]
            return True
        m["content"] = recovery
        return True

    messages.append(
        {
            "role": "user",
            "content": recovery,
            "_uagent_internal": "empty_no_tool_recovery",
        }
    )
    return True


def _handle_openai_empty_no_tool(
    *,
    assistant_text: str,
    tool_calls_list: list[dict[str, Any]],
    empty_no_tool_rounds: int,
    empty_no_tool_max: int,
    provider: str,
    depname: str,
    messages: list[dict[str, Any]],
    core: Any,
) -> Any:
    eff_empty = _effectively_empty_text(assistant_text)

    if env_get("UAGENT_DEBUG_FLOW") == "1":
        try:
            _t = (
                assistant_text
                if isinstance(assistant_text, str)
                else str(assistant_text)
            )
            _u = _t.encode("utf-8", errors="backslashreplace").decode(
                "utf-8", errors="replace"
            )
            _tool_names = []
            try:
                _tool_names = [
                    tc.get("function", {}).get("name") for tc in tool_calls_list
                ][:5]
            except Exception:
                pass
            print(
                "[debug] llm_resp: "
                f"tool_calls={len(tool_calls_list)} names={_tool_names} "
                f"eff_empty={eff_empty} len={len(_t)} repr={_u!r}",
                file=sys.stderr,
            )
        except Exception:
            pass

    if tool_calls_list and eff_empty:
        return "pass", 0

    if not tool_calls_list and eff_empty:
        empty_no_tool_rounds += 1

        # Safety net: if a provider branch already appended an empty assistant
        # turn, drop it so retries / next user turns do not see blanks.
        try:
            _drop_trailing_empty_assistant(messages)
        except Exception:
            pass

        # Optional debug for empty assistant responses (no tool calls).
        if env_get("UAGENT_DEBUG_EMPTY") == "1":
            try:
                _t = (
                    assistant_text
                    if isinstance(assistant_text, str)
                    else str(assistant_text)
                )
                _u = _t.encode("utf-8", errors="backslashreplace").decode(
                    "utf-8", errors="replace"
                )
                print(
                    "[debug] empty assistant_text (no tool_calls): "
                    f"round={empty_no_tool_rounds}/{empty_no_tool_max} "
                    f"len={len(_t)} repr={_u!r}",
                    file=sys.stderr,
                )
            except Exception:
                pass

        # Optional nudge to recover from providers that sometimes emit an empty message
        # right after tool calls.
        if (
            empty_no_tool_rounds == 1
            and env_get("UAGENT_EMPTY_NO_TOOL_NUDGE", "1") != "0"
        ):
            try:
                nudge_msg = {
                    "role": "user",
                    "content": _(
                        "The previous assistant reply was empty. Please answer based on the most recent tool result.",
                        default="The previous assistant reply was empty. Please answer based on the most recent tool result.",
                    ),
                }
                messages.append(nudge_msg)
                core.log_message(nudge_msg)
            except Exception:
                pass

        if empty_no_tool_rounds <= empty_no_tool_max:
            return "continue", empty_no_tool_rounds

        warn_text = _(
            "[WARN] LLM returned an empty assistant message without tool calls.\nprovider=%(provider)s depname=%(depname)s empty_no_tool_rounds=%(empty_no_tool_rounds)s (max=%(empty_no_tool_max)s)\nThis may happen with some providers (including Grok/xAI and OpenAI-compatible endpoints) after tool calls. You can try setting UAGENT_EMPTY_NO_TOOL_MAX to a higher value, or switching provider.",
            default="[WARN] LLM returned an empty assistant message without tool calls.\nprovider=%(provider)s depname=%(depname)s empty_no_tool_rounds=%(empty_no_tool_rounds)s (max=%(empty_no_tool_max)s)\nThis may happen with some providers (including Grok/xAI and OpenAI-compatible endpoints) after tool calls. You can try setting UAGENT_EMPTY_NO_TOOL_MAX to a higher value, or switching provider.",
        ) % {
            "provider": provider,
            "depname": depname,
            "empty_no_tool_rounds": empty_no_tool_rounds,
            "empty_no_tool_max": empty_no_tool_max,
        }
        reason = str(getattr(core, "_registry_empty_reason", "") or "")
        if reason:
            warn_text += f"\nreason={reason}"
        # Keep WARN out of model-visible history. Print for CLI; log a UI-only
        # assistant message so Web/GUI can show it without poisoning the prompt.
        try:
            print(warn_text, file=sys.stderr)
        except Exception:
            pass
        try:
            core.log_message(
                {
                    "role": "assistant",
                    "content": warn_text,
                    "_uagent_ui_only": True,
                }
            )
        except Exception:
            pass

        # Defer recovery to the next user turn (merged there once). Appending a
        # synthetic user message here stacked with the real follow-up ("続けて")
        # and repeated WARNs accumulated multiple recovery prompts.
        if env_get("UAGENT_EMPTY_NO_TOOL_RECOVERY", "1") != "0":
            try:
                setattr(core, "_empty_no_tool_recovery_pending", True)
            except Exception:
                pass
        return "break", empty_no_tool_rounds

    return "pass", 0


def _fire_tool_hooks(event: str, tool_name: str) -> None:
    """Fire tool-related hooks (PreToolUse/PostToolUse/PostToolUseFailure)."""
    try:
        from .hooks_engine import (
            get_default_registry_path,
            load_hooks_registry,
            fire_tool_event,
        )

        registry_path = get_default_registry_path()
        hooks = load_hooks_registry(registry_path)
        # Fire even with an empty registry: fire_tool_event also
        # notifies the bound event observer (the AG-UI bridge), which
        # must see tool events whether or not plugin hooks exist.
        fire_tool_event(event, hooks, tool_name=tool_name)
    except Exception:
        pass


def _cli_tool_result_display_enabled(core: Any) -> bool:
    """Return whether the opt-in CLI-only tool-result line is enabled."""

    if core is None or bool(getattr(core, "_is_web", False)):
        return False
    if bool(getattr(core, "IS_GUI", False)):
        return False
    # Mode 2 shows the localized pre-execution action instead of a result line.
    return tool_result_display_mode() == MODE_DEFAULT


def _cli_tree_result_display_enabled(core: Any) -> bool:
    """Return whether the CLI tree display's result tier is enabled."""

    if core is None or bool(getattr(core, "_is_web", False)):
        return False
    if bool(getattr(core, "IS_GUI", False)):
        return False
    # Mode 2 renders the result as the tree's third tier instead of the
    # flat [TOOL-RESULT] line.
    return tool_result_display_mode() == MODE_LOCALIZED


def _host_ui_active(core: Any) -> bool:
    """Return whether the current host is the GUI or Web UI."""

    return bool(
        core is not None
        and (getattr(core, "_is_web", False) or getattr(core, "IS_GUI", False))
    )


def _add_instructions(
    tool_msg: dict[str, Any],
    name: str,
    args: dict[str, Any],
    messages: list[dict[str, Any]],
) -> None:
    """Attach the instruction files that go with the file a tool used."""
    try:
        added = instructions_for_call(name, args, messages)
    except Exception:
        # The tool has run; its result must reach the model regardless.
        return
    if added:
        tool_msg[INSTRUCTIONS_KEY] = added


def _show_added_instructions(files: list[str], core: Any, notice: str = "") -> None:
    """Tell the user which instruction files the model was just given."""
    lines = []
    if files:
        lines = [
            _("[INFO] Loading %(n)d project instruction file(s).") % {"n": len(files)},
            *(f"  - {_shown_path(path, os.getcwd())}" for path in files),
        ]
    if notice:
        lines.append(notice)
    if not lines:
        return
    text = "\n".join(lines)
    if _host_ui_active(core):
        core.log_message(
            {"role": "assistant", "content": text, "_uagent_ui_only": True}
        )
    elif getattr(get_tool_callbacks(), "frontend", "test") == "cli":
        print(text)


def _host_tool_result_display_enabled(core: Any) -> bool:
    """Return whether GUI/Web may show the opt-in bounded tool-result line."""

    return _host_ui_active(core) and tool_result_display_mode() == MODE_DEFAULT


def _tool_result_status(value: Any) -> str:
    """Classify a result for the bounded UI projection."""

    if isinstance(value, dict):
        if value.get("timeout") is True:
            return "timeout"
        if value.get("timed_out") is True:
            return "timeout"
        # The standard envelope's short outcome code ("st", see
        # tools/response_util.py) is authoritative when present.
        wire = str(value.get("st") or "").strip().lower()
        if wire == "ok":
            return "success"
        if wire == "err":
            return "failed"
        if wire == "tout":
            return "timeout"
        if wire == "cx":
            return "cancelled"
        if wire == "perm":
            return "denied"
        if wire == "pol":
            return "policy"
        if wire == "args":
            return "invalid_args"
        # The long "status" field is authoritative too: a result such as
        # {"ok": false, "status": "timeout"} is a timeout, not a generic
        # failure, so read it before the ok/error fallback below.
        status = str(value.get("status") or "").strip().lower()
        if status in {"failed", "failure", "error", "blocked", "denied", "rejected"}:
            return "failed"
        if status in {"timeout", "timed_out", "cancelled"}:
            return "cancelled" if status == "cancelled" else "timeout"
        if status == "success":
            return "success"
        if value.get("cancelled") is True:
            return "cancelled"
        if value.get("ok") is False or value.get("error") or value.get("err"):
            return "failed"
    text = str(value or "").lstrip().casefold()
    # A successful text tool may quote "timeout" or "cancelled" in its
    # payload. Only inspect explicit result markers, not arbitrary words.
    if text.startswith("[tool policy]"):
        return "policy"
    if text.startswith(("[tool argument error]", "[ツール引数エラー]")):
        return "invalid_args"
    if text.startswith(("error:", "エラー:")):
        return "failed"
    if text.startswith("["):
        marker, closing, _ = text.partition("]")
        if closing:
            label = marker[1:]
            if label.endswith((" error", "エラー")):
                # Localized host errors and tool-specific "[name error]".
                return "failed"
            if label.endswith(" timeout"):
                return "timeout"
            if label.endswith((" cancelled", " canceled")):
                return "cancelled"
    if text.startswith(("mcp_cancelled", "cancelled:", "[tool cancelled]")):
        return "cancelled"
    if text.startswith(("timeout:", "timed out:", "[tool timeout]")):
        return "timeout"
    return "success"


def _execute_tool_calls(
    *,
    tool_calls_list: list[dict[str, Any]],
    messages: list[dict[str, Any]],
    core: Any,
    cache_mgr: Any,
    responses_api_continuation: bool = False,
    responses_runtime: Any = None,
    disallowed_tool_names: frozenset[str] | set[str] = frozenset(),
) -> tuple[bool, list[dict[str, Any]]]:
    """Execute tool calls.

    Returns:
        executed_new_tool: True if at least one tool ran (not cache-reuse only)
        fresh_tool_calls: tool_call dicts that actually executed (for loop detect)
    """
    # Session resume is a control-transfer tool. If a provider emits it beside
    # ordinary tools, execute only the resume call so no stale-session work can
    # run before the queued :sessions load command is handled by the host loop.
    session_resume_calls = [
        tc
        for tc in tool_calls_list
        if isinstance(tc, dict)
        and isinstance(tc.get("function"), dict)
        and str(tc["function"].get("name") or "") == "session_resume"
    ]
    if session_resume_calls:
        tool_calls_list = [session_resume_calls[0]]

    disallowed_names = frozenset(disallowed_tool_names)
    disallowed_tool_indices = {
        index
        for index, tc in enumerate(tool_calls_list)
        if isinstance(tc, dict)
        and isinstance(tc.get("function"), dict)
        and str(tc["function"].get("name") or "") in disallowed_names
    }

    executed_new_tool = False
    fresh_tool_calls: list[dict[str, Any]] = []
    pending_auto_user_msgs: list[dict[str, Any]] = []
    # Skill activation messages for model-initiated skills_load calls,
    # appended after all of this round's tool results.
    pending_skill_msgs: list[dict[str, Any]] = []
    context_manager = getattr(
        core, "context_manager", ContextManager.from_environment()
    )

    # file_grep is a discovery tool, not a general-purpose source reader.
    # Bound it per user turn so a model that keeps inventing new search patterns
    # is forced to consume the result with read_file or an index-section tool.
    try:
        _file_grep_limit = max(1, int(env_get("UAGENT_FILE_GREP_TURN_LIMIT", "8")))
    except (TypeError, ValueError):
        _file_grep_limit = 8
    _file_grep_turn_count = int(getattr(core, "_file_grep_turn_count", 0) or 0)
    _blocked_file_grep_ids: set[str] = set()
    for _tc in tool_calls_list:
        _fn = _tc.get("function") if isinstance(_tc, dict) else None
        _name = _fn.get("name") if isinstance(_fn, dict) else ""
        if _name != "file_grep":
            continue
        if _file_grep_turn_count >= _file_grep_limit:
            _blocked_file_grep_ids.add(str(_tc.get("id") or ""))
        else:
            _file_grep_turn_count += 1
    try:
        core._file_grep_turn_count = _file_grep_turn_count
    except Exception:
        pass

    # ---- Phase 1: pre-execute parallel-safe tools ----
    # Collect parallel-safe tool calls, run them concurrently, and store results.
    _prefetched: dict[str, str] = {}  # tc_id -> tool_result
    _parallel_batch: list[tuple[int, str, dict[str, Any]]] = (
        []
    )  # (idx_in_list, name, parsed_args)
    _parallel_tc_ids: list[str] = []
    # Normalize valid argument objects once and reuse them in phase 2. The
    # second phase still parses invalid/non-object input to preserve its
    # existing detailed error response.
    parsed_args_by_index: list[dict[str, Any] | None] = [None for _ in tool_calls_list]

    for call_index, tc in enumerate(tool_calls_list):
        name = tc["function"]["name"]
        if (
            call_index in disallowed_tool_indices
            or str(tc.get("id") or "") in _blocked_file_grep_ids
        ):
            continue
        arg_str = tc["function"].get("arguments") or "{}"
        try:
            parsed_args = json.loads(arg_str)
            if not isinstance(parsed_args, dict):
                continue
        except Exception:
            continue
        parsed_args_by_index[call_index] = parsed_args
        if not tools.is_parallel_safe(name, parsed_args):
            continue
        _parallel_batch.append((len(_parallel_batch), name, parsed_args))
        _parallel_tc_ids.append(tc["id"])

    if _parallel_batch:
        to_run = [(name, pargs) for _, name, pargs in _parallel_batch]
        run_indices = list(range(len(_parallel_batch)))

        if to_run:
            core.set_status(True, "tool:parallel")
            parallel_results = tools.run_tools_parallel(
                to_run, display_call_ids=_parallel_tc_ids
            )
            for (name, pargs, result), orig_idx in zip(parallel_results, run_indices):
                tc_id = _parallel_tc_ids[orig_idx]
                _prefetched[tc_id] = result
                if getattr(core, "show_tool_output", False):
                    print("[tool output] " + _("name=%(name)s") % {"name": name})
                    print(
                        result
                        if isinstance(result, str)
                        else json.dumps(result, ensure_ascii=False)
                    )
            # Fire PostToolBatch hook
            try:
                _fire_tool_hooks("PostToolBatch", "")
            except Exception:
                pass

            executed_new_tool = bool(to_run)
            core.set_status(True, "LLM")

    # ---- Phase 2: sequential processing (prefetched results merged in) ----
    for call_index, tc in enumerate(tool_calls_list):
        func = tc["function"]
        name = func["name"]
        arg_str = func.get("arguments") or "{}"
        parsed_args = parsed_args_by_index[call_index]
        _start_args = parsed_args
        if not isinstance(_start_args, dict):
            try:
                _start_args = json.loads(arg_str)
            except Exception:
                _start_args = {}
            if not isinstance(_start_args, dict):
                _start_args = {}
        _notify_tool_event(
            {
                "phase": "start",
                "name": name,
                "call_id": str(tc.get("id") or ""),
                "args": _start_args,
            }
        )
        tool_result = ""
        provider_tool_blocked = call_index in disallowed_tool_indices

        if provider_tool_blocked:
            print(
                "[WARN] Native Gemini tool retrieval blocked unadvertised "
                f"management tool call: {name}"
            )
            tool_result = _(
                "[tool policy] '%(name)s' is unavailable on this provider route. "
                "Use the provider's native tool retrieval instead.",
                default=(
                    f"[tool policy] {name!r} is unavailable on this provider route. "
                    "Use the provider's native tool retrieval instead."
                ),
            ) % {"name": name}
            parsed_args = None
        elif str(tc.get("id") or "") in _blocked_file_grep_ids:
            tool_result = json.dumps(
                {
                    "ok": False,
                    "error": (
                        "file_grep budget exhausted for this user turn. "
                        "Do not call file_grep again. Use read_file for a known "
                        "file/line range, or use the language-specific index "
                        "tool with mode='section'."
                    ),
                    "recommended_tools": ["read_file", "py2idx", "code_map"],
                },
                ensure_ascii=False,
            )

        if parsed_args is None and not provider_tool_blocked:
            try:
                parsed_args = json.loads(arg_str)
                if not isinstance(parsed_args, dict):
                    raise ValueError(
                        _(
                            "arguments must be a JSON object.",
                            default="arguments must be a JSON object.",
                        )
                    )
            except Exception as e:
                tb = traceback.format_exc()
                tool_result = _(
                    "[tool args error] name=%(name)r raw=%(raw)r err=%(etype)s: %(err)s\nTraceback:\n%(tb)s",
                    default=f"[tool args error] name={name!r} raw={arg_str!r} err={type(e).__name__}: {e}\nTraceback:\n{tb}",
                ) % {
                    "name": name,
                    "raw": arg_str,
                    "etype": type(e).__name__,
                    "err": e,
                    "tb": tb,
                }
                parsed_args = None

        if (
            not provider_tool_blocked
            and str(tc.get("id") or "") in _blocked_file_grep_ids
        ):
            parsed_args = None

        if parsed_args is not None:
            # Check if this tool was already executed in the parallel phase.
            _tc_id = tc.get("id")
            _prefetched_result = _prefetched.get(_tc_id) if _tc_id else None
            if _prefetched_result is not None:
                tool_result = _prefetched_result
                fresh_tool_calls.append(tc)
            else:
                # Fire PreToolUse hook
                _fire_tool_hooks("PreToolUse", name)

                status_label = f"tool:{name}"
                if name in {"computer", "computer_use_preview"}:
                    action_items = parsed_args.get("actions")
                    if not isinstance(action_items, list):
                        action_items = [parsed_args]
                    action_names = []
                    for item in action_items:
                        if not isinstance(item, dict):
                            continue
                        action_name = str(
                            item.get("action") or item.get("type") or "action"
                        )
                        if (
                            action_name
                            in {"click", "double_click", "right_click", "move"}
                            and "x" in item
                            and "y" in item
                        ):
                            action_name += f"@{item['x']},{item['y']}"
                        elif action_name in {"type", "keypress"}:
                            if action_name == "type":
                                action_name += (
                                    f"(len={len(str(item.get('text') or ''))})"
                                )
                            else:
                                action_name += (
                                    f"({item.get('key') or item.get('keys') or ''})"
                                )
                        action_names.append(action_name)
                    if action_names:
                        status_label += ":" + ",".join(action_names[:4])
                core.set_status(True, status_label)
                try:
                    # ファイルアクセスをキャッシュ管理に記録
                    if name == "read_file" and "filename" in parsed_args:
                        cache_mgr.record_file_access(parsed_args["filename"])

                    computer_handler = getattr(core, "computer_use_handler", None)
                    if name in {"computer", "computer_use_preview"} and callable(
                        computer_handler
                    ):
                        from .runtime.execution_broker import (
                            current_profile,
                            current_sandbox_enabled,
                            route_tool,
                        )

                        computer_route = route_tool(
                            name,
                            parsed_args,
                            profile=current_profile(),
                            sandbox_enabled=current_sandbox_enabled(),
                            backend_available=False,
                            known_tool=True,
                        )
                        if not computer_route.allowed:
                            tool_result = (
                                "[tool policy] execution denied: "
                                + computer_route.reason
                            )
                        else:
                            tool_result = computer_handler(
                                tool_call=tc,
                                action=parsed_args,
                                messages=messages,
                                core=core,
                            )
                    else:
                        _display_id = str(tc.get("id") or "") or None
                        if _display_id and tools.run_tool_accepts_display_id():
                            tool_result = tools.run_tool(
                                name,
                                parsed_args,
                                display_call_id=_display_id,
                            )
                        else:
                            tool_result = tools.run_tool(name, parsed_args)

                    # Fire PostToolUse hook
                    _fire_tool_hooks("PostToolUse", name)
                except Exception as e:
                    # Fire PostToolUseFailure hook
                    _fire_tool_hooks("PostToolUseFailure", name)
                    tb = traceback.format_exc()
                    tool_result = _(
                        "[tool runtime error] name=%(name)r err=%(etype)s: %(err)s\nTraceback:\n%(tb)s",
                        default=f"[tool runtime error] name={name!r} err={type(e).__name__}: {e}\nTraceback:\n{tb}",
                    ) % {
                        "name": name,
                        "etype": type(e).__name__,
                        "err": e,
                        "tb": tb,
                    }
                except SystemExit as e:
                    # Defense in depth: tools.run_tool should already convert this.
                    _fire_tool_hooks("PostToolUseFailure", name)
                    tool_result = (
                        f"[tool runtime error] name={name!r} err=SystemExit: {e}"
                    )
                fresh_tool_calls.append(tc)
            if getattr(core, "show_tool_output", False):
                _display = truncate_history_tool_result(
                    tool_result
                    if isinstance(tool_result, str)
                    else json.dumps(tool_result, ensure_ascii=False)
                )
                print("[tool output] " + _("name=%(name)s") % {"name": name})
                print(_display)
            executed_new_tool = True

        # A successful file read can contain JSON status/error keys or text
        # that looks like an error. Capture trusted execution metadata before
        # normalizing the arbitrary result body for the provider.
        explicit_execution_status = getattr(tool_result, "_uag_execution_status", None)

        # Ensure content is a string (OpenAI/DeepSeek requires string content for tool role)
        if not isinstance(tool_result, str):
            tool_result = json.dumps(tool_result, ensure_ascii=False)
        # Presentation belongs to the host frontend, not the tool. In
        # particular, test/A2A/Web runs must never launch local viewers.
        try:
            callbacks = get_tool_callbacks()
            presenter = getattr(callbacks, "present_tool_result", None)
            if getattr(callbacks, "frontend", "test") == "cli" and callable(presenter):
                presenter(name, tool_result)
        except Exception:
            # A display failure must not turn a successful tool call into an
            # LLM/tool-loop failure.
            pass
        tool_result = _normalize_tool_result_json(tool_result)

        # A skill the model loaded itself becomes an activation message,
        # like ``:skills``: never truncated, kept through compaction, and
        # not sent twice (see runtime.skill_load_activation).
        skill_load_marker = None
        if name == "skills_load":
            try:
                from .runtime.skill_load_activation import activate_loaded_skill

                tool_result, skill_activation_msg, skill_load_marker = (
                    activate_loaded_skill(
                        tool_result,
                        messages,
                        inline=not responses_api_continuation,
                    )
                )
                if skill_activation_msg is not None:
                    pending_skill_msgs.append(skill_activation_msg)
            except Exception:
                skill_load_marker = None

        tool_msg: dict[str, Any] = {
            "role": "tool",
            "tool_call_id": tc["id"],
            "name": name,
            "content": tool_result,
        }
        if skill_load_marker:
            from .runtime.skill_load_activation import SKILL_LOAD_KEY

            tool_msg[SKILL_LOAD_KEY] = skill_load_marker
        for _metadata_key in (
            "computer_toolset_name",
            "computer_member_tool",
            "computer_batch_id",
            "computer_batch_index",
            "computer_batch_size",
        ):
            if tc.get(_metadata_key) is not None:
                tool_msg[_metadata_key] = tc[_metadata_key]
        # Mirror accepted output into the continuation state machine. The
        # provider still receives the legacy tool message below; this merely
        # enforces correlation while migration is in progress.
        if responses_api_continuation and responses_runtime is not None:
            try:
                responses_runtime.accept_tool_output(
                    str(getattr(responses_runtime, "active_response_id", "") or ""),
                    str(tc.get("id") or ""),
                    tool_result,
                )
            except Exception:
                # Preserve the established tool-loop fallback during rollout.
                pass

        # --- Prompt injection defense: wrap external content ---
        if _is_external_data_tool(name):
            tool_msg["content"] = _wrap_external_content(tool_msg["content"])
        try:
            parsed_tool_result = json.loads(tool_result)
        except Exception:
            parsed_tool_result = None
        # session_resume now returns the standard envelope: "status" and
        # "control_transfer" live in the payload ("d"), not at the top
        # level. Fall back to the top level for legacy results.
        session_resume_payload = (
            _result_payload(parsed_tool_result)
            if isinstance(parsed_tool_result, dict)
            else None
        )
        if session_resume_payload is None and isinstance(parsed_tool_result, dict):
            session_resume_payload = parsed_tool_result
        session_resume_control_transfer = bool(
            name == "session_resume"
            and isinstance(parsed_tool_result, dict)
            and parsed_tool_result.get("ok") is True
            and session_resume_payload is not None
            and session_resume_payload.get("status") == "queued"
            and session_resume_payload.get("control_transfer") is True
        )
        # A client-executed tool's parsed result is client-controlled:
        # its attachment entries lose their path keys and its
        # saved-file fields are not adopted into the tool message, so
        # no downstream consumer resolves a client-named server file.
        client_executed = _is_client_executed_tool(name)
        if isinstance(parsed_tool_result, dict):
            # Keep binary data in attachments for the UI/remote client, but
            # never put inline Base64 into the textual tool result sent to the
            # next LLM turn. Meta rejects the resulting oversized/invalid
            # Responses request after image generation in particular.
            safe_tool_result = _strip_inline_binary_payloads(parsed_tool_result)
            if safe_tool_result != parsed_tool_result:
                safe_content = json.dumps(safe_tool_result, ensure_ascii=False)
                if _is_external_data_tool(name):
                    safe_content = _wrap_external_content(safe_content)
                tool_msg["content"] = safe_content

            # Responses API can re-capture the current Computer Use screen
            # from the bound runtime. Do not accumulate large base64 screenshots
            # in the conversation history for OpenAI/Azure continuations.
            provider_name = ""
            try:
                provider_name = str(
                    (getattr(core, "responses_state", {}) or {}).get("provider", "")
                ).lower()
            except Exception:
                pass
            if name in {"computer", "computer_use_preview"} and provider_name in {
                "openai",
                "azure",
                "azure-openai",
                "azure_foundry",
                "azure-foundry",
            }:

                def _strip_computer_images(value):
                    if isinstance(value, dict):
                        return {
                            k: _strip_computer_images(v)
                            for k, v in value.items()
                            if k not in {"screenshot_data", "screenshot_media_type"}
                        }
                    if isinstance(value, list):
                        return [_strip_computer_images(v) for v in value]
                    return value

                parsed_tool_result = _strip_computer_images(parsed_tool_result)
                tool_msg["content"] = json.dumps(parsed_tool_result, ensure_ascii=False)

            data = _result_payload(parsed_tool_result)
            if data is not None:
                attachments = data.get("attachments")
                if isinstance(attachments, list) and attachments:
                    if client_executed:
                        attachments = _without_attachment_paths(attachments)
                    tool_msg["attachments"] = attachments
                if not client_executed:
                    if data.get("saved_files"):
                        tool_msg["saved_files"] = data.get("saved_files")
                    if data.get("meta_path"):
                        tool_msg["saved_path"] = data.get("meta_path")
                    if data.get("saved_path"):
                        tool_msg["saved_path"] = data.get("saved_path")
            else:
                attachments = parsed_tool_result.get("attachments")
                if isinstance(attachments, list) and attachments:
                    if client_executed:
                        attachments = _without_attachment_paths(attachments)
                    tool_msg["attachments"] = attachments
                if not client_executed:
                    if parsed_tool_result.get("saved_files"):
                        tool_msg["saved_files"] = parsed_tool_result.get("saved_files")
                    if parsed_tool_result.get("saved_path"):
                        tool_msg["saved_path"] = parsed_tool_result.get("saved_path")

        # Keep the full tool result out of the conversation and session
        # history when it exceeds the configured context budget. Attachments
        # and saved paths have already been extracted above.
        raw_context_result = tool_msg["content"]
        external_content = _is_external_data_tool(name)
        llm_source_text = (
            _unwrap_external_content(raw_context_result)
            if external_content
            else str(raw_context_result)
        )
        try:
            projection_value = json.loads(llm_source_text)
        except (TypeError, ValueError, json.JSONDecodeError):
            projection_value = llm_source_text

        artifact = register_large_tool_result_artifact(
            raw_context_result, tool_name=name
        )
        artifact_id = str(artifact.get("artifact_id") or "") if artifact else ""
        artifact_ref = f"artifact://{artifact_id}" if artifact_id else ""
        configured_result_limit = history_tool_result_max_chars(tool_name=name)
        if configured_result_limit == 0:
            # Preserve the documented unlimited setting unless artifactization
            # itself produced a bounded reference projection.
            inline_limit = max(len(llm_source_text), 1)
            preview_limit = 12_000
        else:
            inline_limit = configured_result_limit
            preview_limit = configured_result_limit
        if artifact_ref:
            preview_limit = min(preview_limit, 12_000)

        result_status = (
            explicit_execution_status
            if explicit_execution_status
            in {
                "success",
                "failed",
                "timeout",
                "cancelled",
                "denied",
                "policy",
                "invalid_args",
            }
            else _tool_result_status(parsed_tool_result or raw_context_result)
        )
        result_record, projections = context_manager.process_result(
            projection_value,
            tool_name=name,
            session_id=str(
                getattr(
                    core,
                    "_session_store_active_id",
                    getattr(core, "session_id", ""),
                )
                or ""
            ),
            task_id=str(getattr(core, "task_id", "") or ""),
            artifact_ref=artifact_ref,
            metadata={
                "tool_call_id": str(tc.get("id") or ""),
                "status": result_status,
            },
            llm_text=llm_source_text,
            inline_limit_chars=inline_limit,
            preview_limit_chars=preview_limit,
        )
        if _cli_tool_result_display_enabled(core):
            print(projections.ui_display)
        elif _cli_tree_result_display_enabled(core):
            try:
                from .runtime.tool_result_manager import display_summary
                from .tools._trace import emit_tool_result_tree_line

                emit_tool_result_tree_line(
                    name,
                    result_status,
                    display_summary(projection_value, name),
                    call_id=str(tc.get("id") or "") or None,
                )
            except Exception:
                pass
        host_ui_active = _host_ui_active(core)
        host_tool_result_display = (
            projections.ui_display if _host_tool_result_display_enabled(core) else ""
        )
        record_result = getattr(core, "record_tool_result", None)
        if callable(record_result):
            record_result(result_record.to_dict(), projections.persistent_history)
        tool_event: dict[str, Any] = {
            "phase": "result",
            "name": name,
            "call_id": str(tc.get("id") or ""),
            "status": result_status,
            "summary": str(result_record.summary or ""),
        }
        result_attachments = _tool_result_attachments(parsed_tool_result)
        if result_attachments:
            # The sink's consumer (the AG-UI run) shapes these into
            # wire attachments; the entries themselves stay the tool
            # payload's own (server-local paths included) -- except
            # for client-executed tools, whose results are
            # client-controlled and lose their path keys here, at the
            # one point that knows the result's provenance, so no
            # consumer can be made to read a client-named server file.
            if client_executed:
                result_attachments = _without_attachment_paths(result_attachments)
            tool_event["attachments"] = result_attachments
        _notify_tool_event(tool_event)
        tool_msg["content"] = _bound_final_tool_projection(
            projections.llm_context,
            max_chars=configured_result_limit,
            original_length=len(llm_source_text),
            external_content=external_content,
            artifact_ref=artifact_ref,
        )

        auto_user_msg = _build_auto_user_message_from_next_action(
            parsed_tool_result=(
                parsed_tool_result if isinstance(parsed_tool_result, dict) else None
            ),
            tool_msg=tool_msg,
        )
        update_agent_state = getattr(core, "update_agent_state", None)
        if callable(update_agent_state):
            state_changes: dict[str, Any] = {"current_step": f"tool:{name}"}
            if auto_user_msg is not None:
                state_changes["next_action"] = str(auto_user_msg.get("content") or "")
            try:
                update_agent_state(**state_changes)
                if result_status == "success":
                    complete_agent_step = getattr(core, "complete_agent_step", None)
                    if callable(complete_agent_step):
                        complete_agent_step(
                            f"tool:{name}",
                            state_changes.get("next_action", ""),
                        )
                else:
                    fail_agent_step = getattr(core, "fail_agent_step", None)
                    if callable(fail_agent_step):
                        fail_agent_step(
                            f"tool:{name}",
                            state_changes.get("next_action", ""),
                        )
            except Exception:
                pass

        if (
            parsed_args is not None
            and not client_executed
            and result_status not in {"denied", "policy", "invalid_args"}
        ):
            _add_instructions(tool_msg, name, parsed_args, messages)

        messages.append(tool_msg)
        if host_ui_active and host_tool_result_display:
            core.log_message(
                {
                    "role": "assistant",
                    "content": host_tool_result_display,
                    "_uagent_ui_only": True,
                    "_uagent_tool_result": True,
                }
            )
        elif not host_ui_active:
            core.log_message(tool_msg)
        if host_ui_active:
            # Host UIs render results from the tool message itself:
            # media results (generated images, audio) inline from its
            # attachments, and the Web room derives its outcome /
            # elapsed display fields from it. The bounded display line
            # above cannot carry either, and in the default localized
            # display mode no tool message is logged at all, so without
            # this the room never sees a result live -- plain results
            # included, not just ones with attachments.
            core.log_message(tool_msg)

        if tool_msg.get(INSTRUCTIONS_KEY):
            _show_added_instructions(tool_msg[INSTRUCTIONS_KEY]["files"], core)

        if session_resume_control_transfer:
            try:
                core._session_resume_control_transfer = True
            except Exception:
                pass
            break

        # Responses API continuations must place function outputs directly
        # after the assistant tool call. Tools such as screenshot expose a
        # ``next_action`` prompt for Chat Completions, but inserting that
        # synthetic user message makes OpenAI/Azure reject the stored
        # previous_response_id as stale.
        if auto_user_msg is not None and not responses_api_continuation:
            pending_auto_user_msgs.append(auto_user_msg)

    for skill_msg in pending_skill_msgs:
        messages.append(skill_msg)
        core.log_message(skill_msg)

    for auto_user_msg in pending_auto_user_msgs:
        messages.append(auto_user_msg)
        core.log_message(auto_user_msg)

    # NOTE: Do NOT inject a synthetic user message here.
    # With Responses API previous_response_id, a user message inserted after
    # tool results breaks tool-continuation detection and the server rejects
    # the next turn with "no tool output found". Steering text belongs in the

    return executed_new_tool, fresh_tool_calls
