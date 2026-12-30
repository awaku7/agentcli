"""Message history helpers (split from core.py)."""

from __future__ import annotations

import json
import sys
import time
import dataclasses
from dataclasses import dataclass
from typing import Any, Callable, Optional

from ..env_utils import env_get
from ..i18n import _
from .. import core as _core
from ..runtime.spinner import stop_quietly as _stop_spinner_quietly
from .logs import log_message

# Output budget for a history summary (the legacy prose summary), and for
# structured compaction, whose JSON record (facts with basis, quotes,
# caveats, rejected options, ...) is several times longer. On reasoning
# models the budget also pays for the reasoning tokens, so 2048 cut the
# structured record off and its repair as well. Both are clamped to the
# model's known output limit. Reasoning models (DeepSeek, gpt-5.x) spent
# most of 16384 on reasoning and cut records off at about 6000 characters;
# a budget is only a cap, so the unused part costs nothing.
_SUMMARY_MAX_OUTPUT_TOKENS = 2048
_STRUCTURED_SUMMARY_MAX_OUTPUT_TOKENS = 32768


def _estimate_history_summary_tokens(
    messages: list[dict[str, Any]],
    depname: str,
    provider: str,
    *,
    client: Any = None,
    use_responses_api: bool = False,
    allow_provider_counter: bool = False,
) -> int:
    """Estimate the tokens in the exact text-message shape sent to the summarizer.

    Prefer a model-aware local tokenizer, then an available exact Responses
    count endpoint, and finally a conservative UTF-8 estimate.
    """
    try:
        from ..llmcapa_util import count_messages_tokens

        count = count_messages_tokens(messages, depname, provider or None)
        if count is not None:
            return max(0, int(count))
    except Exception:
        pass

    # Some stateful Responses providers expose an exact token-count endpoint.
    # Use it only for finalized chunks, never for every candidate message while
    # packing, so token budgeting does not add one network round trip per item.
    if allow_provider_counter and use_responses_api and client is not None:
        try:
            from ..providers.responses_manager import ResponsesManager

            instructions = str(messages[0].get("content") or "") if messages else None
            input_items = [
                {
                    "role": str(message.get("role") or "user"),
                    "content": [
                        {
                            "type": "input_text",
                            "text": str(message.get("content") or ""),
                        }
                    ],
                }
                for message in messages[1:]
            ]
            result = ResponsesManager(
                client, provider=provider, model=depname
            ).count_input_tokens(
                input=input_items,
                instructions=instructions,
                model=depname,
            )
            if isinstance(result, dict):
                count = result.get("input_tokens")
            else:
                count = getattr(result, "input_tokens", None)
            if count is not None:
                return max(0, int(count))
        except Exception:
            pass

    try:
        serialized = json.dumps(messages, ensure_ascii=False, separators=(",", ":"))
    except Exception:
        serialized = str(messages)
    byte_count = len(serialized.encode("utf-8", errors="replace"))
    # Two UTF-8 bytes per token is a cautious cross-language estimate. Include
    # framing overhead for each system/user message.
    return max(1, (byte_count + 1) // 2 + len(messages) * 8)


def _history_summary_chunk_token_budget(depname: str, provider: str) -> int | None:
    """Use the model context window, or an explicit user-specified budget."""
    raw = (env_get("UAGENT_SHRINK_CHUNK_TOKENS", "") or "").strip()
    configured_budget: int | None = None
    try:
        configured_budget = int(raw) if raw else None
    except Exception:
        configured_budget = None
    if configured_budget is not None and configured_budget <= 0:
        configured_budget = None

    # The provider context length is the only implicit token ceiling. Any
    # additional headroom must be explicitly configured rather than guessed.
    try:
        from ..llmcapa_util import get_context_window

        context_window = get_context_window(depname, provider or None)
        if context_window and context_window > 0:
            context_budget = max(1, int(context_window * 0.5) - 2048)
            if configured_budget is not None:
                return min(configured_budget, context_budget)
            return context_budget
    except Exception:
        pass

    # Without model metadata there is no implicit token budget. Keep using the
    # existing message-count ceiling and context-length retry path unless the
    # user supplies an explicit token budget.
    return configured_budget


def normalize_message_from_log(obj: dict[str, Any]) -> Optional[dict[str, Any]]:
    """
    Normalize a single line dict from past logs into a minimal message dict
    that can be passed to the current ChatCompletion API.
    - Remove unnecessary keys.
    - Skip broken formats by returning None.
    """
    role = obj.get("role")
    if role not in ("system", "user", "assistant", "tool"):
        return None

    msg: dict[str, Any] = {"role": role}

    if role == "tool":
        msg["content"] = str(obj.get("content") or "")
        if "tool_call_id" in obj:
            msg["tool_call_id"] = obj["tool_call_id"]
        # The instruction files that came with the result.
        if "_uagent_instructions" in obj:
            msg["_uagent_instructions"] = obj["_uagent_instructions"]
        if "name" in obj:
            msg["name"] = obj["name"]
        for key in ("attachments", "saved_path", "saved_files"):
            if key in obj:
                msg[key] = obj.get(key)
        return msg

    # Common for system / user / assistant
    msg["content"] = obj.get("content") or ""

    # OpenRouter (and compatible stacks) may include assistant.reasoning_details.
    # Preserve it so a loaded conversation can continue the chain.
    if role == "assistant" and "reasoning_details" in obj:
        try:
            msg["reasoning_details"] = obj.get("reasoning_details")
        except Exception:
            pass

    # Keep future structured fields such as image attachments
    for key in ("attachments", "saved_path", "saved_files"):
        if key in obj:
            msg[key] = obj.get(key)

    # A user-form skill activation keeps its record (and the note
    # ``:skills clear`` appends keeps its marker) across a reload, so the
    # loaded history still says which skill is active. These ``_uagent_*``
    # keys never reach a provider (project_messages_for_provider).
    if role == "user":
        for key in ("_uagent_skill", "_uagent_skill_note", "_uagent_time"):
            if key in obj:
                msg[key] = obj.get(key)

    # If tool_calls was present in past logs, keep it aligned with the current format
    tcs = obj.get("tool_calls")
    if isinstance(tcs, list):
        new_tcs: list[dict[str, Any]] = []
        for tc in tcs:
            if not isinstance(tc, dict):
                continue

            fn = tc.get("function") or {}
            if not isinstance(fn, dict):
                fn = {}

            name = fn.get("name") or tc.get("name")
            arguments = fn.get("arguments") or "{}"

            if not name or not isinstance(arguments, str):
                continue

            new_tcs.append(
                {
                    "id": tc.get("id") or "",
                    "type": "function",
                    "function": {
                        "name": name,
                        "arguments": arguments,
                    },
                }
            )

        if new_tcs:
            msg["tool_calls"] = new_tcs

    return msg


def sanitize_messages_for_tools(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Remove "isolated tool messages that do not have a corresponding assistant.tool_calls" from messages.
    Also strip tool_calls from assistant messages whose tool_call_ids have no matching tool response
    (e.g. after :load of a session that was interrupted mid-tool-call).
    """
    cleaned: list[dict[str, Any]] = []
    pending_tool_ids: set[str] = set()
    pending_tool_block_start: int | None = None

    def _drop_pending_tool_block() -> None:
        nonlocal pending_tool_block_start
        if pending_tool_block_start is not None:
            del cleaned[pending_tool_block_start:]
        pending_tool_ids.clear()
        pending_tool_block_start = None

    for m in messages:
        if not isinstance(m, dict):
            continue
        # Never send UI-only / internal control messages to the model.
        if m.get("_uagent_ui_only") or m.get("_uagent_internal"):
            continue

        while True:
            role = m.get("role")
            tool_calls = m.get("tool_calls") or []
            has_tool_calls = isinstance(tool_calls, list) and bool(tool_calls)

            # If a tool-call block is interrupted by any non-tool message, drop the
            # incomplete block and keep later history instead of truncating the tail.
            if pending_tool_block_start is not None and role != "tool":
                _drop_pending_tool_block()
                continue

            if role == "assistant" and has_tool_calls:
                tool_ids: set[str] = set()
                for tc in tool_calls:
                    if not isinstance(tc, dict):
                        continue
                    tcid = tc.get("id")
                    if isinstance(tcid, str) and tcid:
                        tool_ids.add(tcid)

                # Keep the assistant turn even when tool IDs are missing, but do not
                # enter pending-tool mode because we cannot reliably match tool results.
                cleaned.append(m)
                if tool_ids:
                    pending_tool_ids = tool_ids
                    pending_tool_block_start = len(cleaned) - 1
                break

            if role == "tool":
                tcid = m.get("tool_call_id")
                if pending_tool_block_start is None:
                    # Orphan tool result: ignore it and continue with later history.
                    break

                if not (isinstance(tcid, str) and tcid in pending_tool_ids):
                    # Mismatched tool result: ignore it. The pending block will be
                    # dropped later if it is interrupted by a non-tool message.
                    break

                cleaned.append(m)
                pending_tool_ids.discard(tcid)
                if not pending_tool_ids:
                    pending_tool_block_start = None
                break

            cleaned.append(m)
            break

    if pending_tool_block_start is not None:
        del cleaned[pending_tool_block_start:]

    return cleaned


def load_conversation_from_log(
    path: str,
    system_prompt: Optional[str] = None,
) -> list[dict[str, Any]]:
    """
    Read conversation history from log file (JSONL) and reconstruct messages:
    - Normalize messages.
    - Discard normal system messages but maintain skill/hook-injected system messages.
    - Re-insert the specified system_prompt at the beginning
      (use the current SYSTEM_PROMPT if not specified).
    """
    raw_messages: list[dict[str, Any]] = []

    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                # Skip broken lines
                continue
            if not isinstance(obj, dict) or "role" not in obj:
                continue
            raw_messages.append(obj)

    # First, normalize
    messages: list[dict[str, Any]] = [
        nm
        for obj in raw_messages
        if (nm := normalize_message_from_log(obj)) is not None
    ]

    # Keep skill/hook-injected system messages; discard other system messages
    skill_prefix = "[SKILL] "
    hook_prefix = "[HOOK] "
    preserved_system_messages = [
        m
        for m in messages
        if m.get("role") == "system"
        and isinstance(m.get("content"), str)
        and (
            m.get("content").startswith(skill_prefix)
            or m.get("content").startswith(hook_prefix)
        )
    ]
    messages = [m for m in messages if m.get("role") != "system"]

    # Use the current SYSTEM_PROMPT if the argument is None
    if system_prompt is None:
        system_prompt = _core.SYSTEM_PROMPT

    # Re-insert the specified system_prompt at the beginning
    system_msg = {"role": "system", "content": system_prompt}
    messages.insert(0, system_msg)

    # Put skill/hook system messages back immediately after system_prompt
    if preserved_system_messages:
        messages[1:1] = preserved_system_messages

    return list(messages)


def _shrink_messages_impl(
    messages: list[dict[str, Any]], keep_last: int = 40
) -> list[dict[str, Any]]:
    """
    Simply compress messages in memory:
    - Keep the leading system messages as they are.
    - Keep only the last keep_last messages for others (user/assistant/tool) and discard the rest.
    """
    # system is assumed to be at the beginning (SYSTEM_PROMPT, long-term memory notes, etc.)
    system_msgs: list[dict[str, Any]] = []
    others: list[dict[str, Any]] = []

    hit_non_system = False
    for m in messages:
        if m.get("role") == "system" and not hit_non_system:
            system_msgs.append(m)
        else:
            hit_non_system = True
            others.append(m)

    if len(others) <= keep_last:
        _stop_spinner_quietly()
        print(
            _(
                "[INFO] There were %(count)d messages to compress, so nothing was changed."
            )
            % {"count": len(others)},
            file=sys.stderr,
        )
        return list(messages)

    if keep_last > 0:
        tail_start = _tool_aware_tail_start(others, len(others) - keep_last)
        trimmed_others = others[tail_start:]
    else:
        trimmed_others = others[-keep_last:]
    trimmed_others = _fix_tool_call_boundaries(trimmed_others)
    _stop_spinner_quietly()
    print(
        _(
            "[INFO] Compressed in-memory conversation history: %(old_n)d -> %(new_n)d messages (keep_last=%(keep_last)d)"
        )
        % {
            "old_n": len(others),
            "new_n": len(trimmed_others),
            "keep_last": keep_last,
        },
        file=sys.stderr,
    )

    new_messages = system_msgs + trimmed_others
    # Preserve the newest [CWD] marker: final-workdir resolution takes
    # the LAST marker in the history, and a marker sitting after user
    # turns (tool-recorded or room-recorded) falls into the trimmed
    # region. Dropping it would silently revert the session to an
    # older directory.
    from ..runtime.session_store import cwd_path_from_content

    last_marker: dict[str, Any] | None = None
    for m in messages:
        if m.get("role") == "system" and cwd_path_from_content(m.get("content")):
            last_marker = m
    if last_marker is not None and all(m is not last_marker for m in new_messages):
        new_messages.append(last_marker)
    return new_messages


def _fix_tool_call_boundaries(
    msgs: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Fix message list boundaries so it doesn't start or end mid-tool-call.

    - Drop leading ``tool`` messages whose corresponding assistant tool_calls
      were truncated away.
    - Drop trailing assistant messages that have ``tool_calls`` but whose
      ``tool`` responses were truncated away.
    - Also drop leading assistant messages that have ``tool_calls`` but whose
      ``tool`` responses were truncated away.
    """
    if not msgs:
        return msgs

    result = list(msgs)

    # ---- Fix leading edge ----
    # Remove leading tool messages that have no preceding assistant with tool_calls.
    while result:
        first = result[0]
        if first.get("role") == "tool":
            result.pop(0)
            continue
        # If the first message is an assistant with tool_calls but the
        # following tool responses are missing, drop it too.
        if first.get("role") == "assistant" and first.get("tool_calls"):
            # Check if all tool_call IDs have matching tool messages.
            tc_ids = set()
            for tc in first.get("tool_calls") or []:
                tc_id = tc.get("id") if isinstance(tc, dict) else None
                if tc_id:
                    tc_ids.add(tc_id)
            if tc_ids:
                # Find matching tool messages in the next few messages.
                found_ids = set()
                for m in result[1:]:
                    if m.get("role") == "tool" and m.get("tool_call_id") in tc_ids:
                        found_ids.add(m["tool_call_id"])
                    elif m.get("role") != "tool":
                        break
                missing = tc_ids - found_ids
                if missing:
                    # Drop the assistant message and any partial tool responses.
                    result.pop(0)
                    while result and result[0].get("role") == "tool":
                        result.pop(0)
                    continue
        break

    # ---- Fix trailing edge ----
    # Remove trailing assistant messages with tool_calls that have no tool responses.
    while result:
        last = result[-1]
        if last.get("role") == "assistant" and last.get("tool_calls"):
            tc_ids = set()
            for tc in last.get("tool_calls") or []:
                tc_id = tc.get("id") if isinstance(tc, dict) else None
                if tc_id:
                    tc_ids.add(tc_id)
            if tc_ids:
                # Check if there are matching tool messages after this assistant.
                found_ids = set()
                for m in reversed(result[:-1]):
                    if m.get("role") == "tool" and m.get("tool_call_id") in tc_ids:
                        found_ids.add(m["tool_call_id"])
                missing = tc_ids - found_ids
                if missing:
                    result.pop()
                    continue
        # Remove trailing tool messages whose assistant was removed.
        if last.get("role") == "tool":
            # Check if there's a preceding assistant with matching tool_call_id.
            tool_id = last.get("tool_call_id")
            has_match = False
            for m in reversed(result[:-1]):
                if m.get("role") == "assistant" and m.get("tool_calls"):
                    for tc in m.get("tool_calls") or []:
                        tc_id = tc.get("id") if isinstance(tc, dict) else None
                        if tc_id == tool_id:
                            has_match = True
                            break
                    if has_match:
                        break
                if m.get("role") != "tool":
                    break
            if not has_match:
                result.pop()
                continue
        break

    return result


def _logical_turn_spans(messages: list[dict[str, Any]]) -> list[tuple[int, int]]:
    """Return half-open message ranges for complete logical turns.

    A turn starts at a user message and normally ends immediately before the
    next user message. A new user message does not close a turn while a tool
    call is still awaiting its result. This conservatively keeps parallel
    tool calls and their results in the same unit for compaction.
    """
    if not messages:
        return []

    spans: list[tuple[int, int]] = []
    start = 0
    saw_user = False
    pending_tool_ids: set[str] = set()
    pending_unknown_tool_call = False
    saw_unknown_tool_result = False

    for index, message in enumerate(messages):
        message = message if isinstance(message, dict) else {}
        role = str(message.get("role") or "")

        if (
            index > start
            and role == "user"
            and saw_user
            and not pending_tool_ids
            and not pending_unknown_tool_call
        ):
            spans.append((start, index))
            start = index
            saw_user = False
            pending_tool_ids.clear()
            pending_unknown_tool_call = False
            saw_unknown_tool_result = False

        if role == "user":
            saw_user = True
        elif role == "assistant":
            tool_calls = message.get("tool_calls")
            if isinstance(tool_calls, list) and tool_calls:
                for tool_call in tool_calls:
                    call_id = (
                        tool_call.get("id") if isinstance(tool_call, dict) else None
                    )
                    if isinstance(call_id, str) and call_id:
                        pending_tool_ids.add(call_id)
                    else:
                        pending_unknown_tool_call = True
            elif pending_unknown_tool_call and saw_unknown_tool_result:
                # Legacy tool calls without IDs can only be considered closed
                # after a tool result and a subsequent assistant continuation.
                pending_unknown_tool_call = False
                saw_unknown_tool_result = False
        elif role == "tool":
            result_id = message.get("tool_call_id")
            if isinstance(result_id, str) and result_id in pending_tool_ids:
                pending_tool_ids.discard(result_id)
            elif pending_unknown_tool_call:
                saw_unknown_tool_result = True

    spans.append((start, len(messages)))
    return spans


def _safe_assistant_cut_points(
    messages: list[dict[str, Any]], start: int, end: int
) -> list[int]:
    """Return assistant-message boundaries that do not bisect tool work."""
    pending_tool_ids: set[str] = set()
    pending_unknown_tool_call = False
    saw_unknown_tool_result = False
    cut_points: list[int] = []

    for index in range(start, end):
        message = messages[index] if isinstance(messages[index], dict) else {}
        role = str(message.get("role") or "")
        if role == "assistant":
            tool_calls = message.get("tool_calls")
            if isinstance(tool_calls, list) and tool_calls:
                for tool_call in tool_calls:
                    call_id = (
                        tool_call.get("id") if isinstance(tool_call, dict) else None
                    )
                    if isinstance(call_id, str) and call_id:
                        pending_tool_ids.add(call_id)
                    else:
                        pending_unknown_tool_call = True
            elif pending_unknown_tool_call and saw_unknown_tool_result:
                pending_unknown_tool_call = False
                saw_unknown_tool_result = False

            if (
                index + 1 < end
                and not (isinstance(tool_calls, list) and tool_calls)
                and not pending_tool_ids
                and not pending_unknown_tool_call
            ):
                cut_points.append(index + 1)
        elif role == "tool":
            result_id = message.get("tool_call_id")
            if isinstance(result_id, str) and result_id in pending_tool_ids:
                pending_tool_ids.discard(result_id)
                # Split here only when the next assistant immediately
                # starts another tool call. A plain assistant response is
                # already handled by the assistant boundary above.
                next_message = (
                    messages[index + 1]
                    if index + 1 < end and isinstance(messages[index + 1], dict)
                    else {}
                )
                if (
                    next_message.get("role") == "assistant"
                    and isinstance(next_message.get("tool_calls"), list)
                    and next_message["tool_calls"]
                    and not pending_tool_ids
                    and not pending_unknown_tool_call
                ):
                    cut_points.append(index + 1)
            elif pending_unknown_tool_call:
                saw_unknown_tool_result = True

    return cut_points


def _oversized_turn_split_cut(
    messages: list[dict[str, Any]],
    desired_start: int,
    *,
    depname: str,
    provider: str,
    token_budget: int | None,
    measure_tokens: Callable[[list[dict[str, Any]]], int] | None = None,
) -> int | None:
    """Split an oversized tail turn only at a safe assistant boundary.

    Leave a suffix in the live request and return its first message index. The
    split is attempted only when the turn itself exceeds the summary chunk
    budget and some prefix can fit conservatively within that budget.
    """
    if not messages or token_budget is None or token_budget <= 0:
        return None

    target = min(len(messages), max(0, desired_start))
    spans = _logical_turn_spans(messages)
    eligible_spans = [span for span in spans if span[1] > target]
    if target == len(messages) and spans:
        eligible_spans = [spans[-1]]
    # When available, measure the actual prompt shape; otherwise reserve room
    # for summarizer instructions and the rolling-summary prompt.
    prefix_budget = (
        token_budget if callable(measure_tokens) else max(1, int(token_budget * 0.8))
    )

    def _measure(turn_messages: list[dict[str, Any]]) -> int:
        if callable(measure_tokens):
            return int(measure_tokens(turn_messages))
        return _estimate_history_summary_tokens(turn_messages, depname, provider)

    for turn_start, turn_end in reversed(eligible_spans):
        turn_messages = messages[turn_start:turn_end]
        try:
            if _measure(turn_messages) <= token_budget:
                continue
        except Exception:
            continue

        candidates: list[int] = []
        for cut in _safe_assistant_cut_points(messages, turn_start, turn_end):
            prefix = messages[turn_start:cut]
            try:
                if _measure(prefix) <= prefix_budget:
                    candidates.append(cut)
            except Exception:
                candidates = []
                break
        if candidates:
            target_in_turn = min(max(target, turn_start), turn_end)
            return min(candidates, key=lambda cut: (abs(cut - target_in_turn), cut))
    return None


def _tool_aware_tail_start(messages: list[dict[str, Any]], start: int) -> int:
    """Move a compression boundary back to the start of its logical turn."""
    if start <= 0 or start >= len(messages):
        return max(0, start)
    for turn_start, turn_end in _logical_turn_spans(messages):
        if turn_start < start < turn_end:
            return turn_start
    return start


def _messages_api_enabled(provider: str | None) -> bool:
    """Whether ``make_client`` returned an Anthropic Messages client
    for this provider (Bedrock / OpenRouter / DeepSeek opt into that
    transport via ``UAGENT_<PROVIDER>_API=messages``). The call
    surface follows the transport, so the history summarizer asks
    the same helper the client factory consulted."""
    try:
        from ..runtime.tool_discovery import provider_messages_api_enabled

        return bool(provider_messages_api_enabled(provider))
    except Exception:
        return False


def _converse_api_enabled(provider: str | None) -> bool:
    """Whether ``make_client`` returned a boto3 Converse client for
    this provider (the default Bedrock route)."""
    try:
        from ..runtime.tool_discovery import provider_converse_api_enabled

        return bool(provider_converse_api_enabled(provider))
    except Exception:
        return False


@dataclass(frozen=True)
class HistoryCompressionOutcome:
    """Optional metadata for automatic compression persistence decisions."""

    messages: list[dict[str, Any]]
    preserve_raw_history: bool = False
    structured_status: str = "legacy"


def _compress_history_with_llm_impl(
    client: Any,
    depname: str,
    messages: list[dict[str, Any]],
    keep_last: int = 20,
    use_responses_api: bool = False,
    emit_log: bool = True,
    structured_compaction: bool = False,
    return_outcome: bool = False,
    structured_store: Any = None,
    structured_session_id: str | None = None,
) -> list[dict[str, Any]] | HistoryCompressionOutcome:
    """
    Summarize old user/assistant/tool messages in rolling, token-budgeted chunks
    and compress them into a single system message.
    On context-length errors, retry with smaller token and message-count budgets.
    """
    preserve_raw_history = False
    structured_status = "legacy"

    def _finish(result: list[dict[str, Any]]):
        if return_outcome:
            return HistoryCompressionOutcome(
                list(result), preserve_raw_history, structured_status
            )
        return result

    try:
        from ..profile_manager import run_profiling_async

        # make_client() reads helpers such as get_env_url from the
        # assembled core module; this split module does not have them.
        run_profiling_async(messages, _core)
    except Exception:
        pass

    try:
        from ..runtime.memory_consolidation import run_memory_consolidation_async

        run_memory_consolidation_async(messages, _core)
    except Exception:
        pass

    try:
        from ..providers.gemini_cache_mgr import GeminiCacheManager

        mgr = GeminiCacheManager(depname)
        mgr.clear_cache(client)
    except Exception:
        pass

    from ..llm_message_helpers import (
        _is_history_summary_message,
        _strip_history_summary_prefix,
    )

    system_msgs: list[dict[str, Any]] = []
    others: list[dict[str, Any]] = []
    prior_summary_bodies: list[str] = []

    hit_non_system = False
    for m in messages:
        # History-compression summaries are system-role but must not be treated
        # as permanent system instructions: fold them into the rolling summary
        # and keep only one summary message in the result.
        if _is_history_summary_message(m):
            body = _strip_history_summary_prefix(str(m.get("content") or ""))
            if body:
                prior_summary_bodies.append(body)
            hit_non_system = True
            continue
        if m.get("role") == "system" and not hit_non_system:
            system_msgs.append(m)
        else:
            hit_non_system = True
            others.append(m)

    desired_tail_start = min(len(others), max(0, len(others) - keep_last))
    tail_start = desired_tail_start
    tail_start = _tool_aware_tail_start(others, tail_start)
    old_part = others[:tail_start]
    tail_part = others[tail_start:]
    split_turn = False

    # Message count is a secondary ceiling; token budget is the primary limit.
    chunk_size_raw = (env_get("UAGENT_SHRINK_CHUNK_SIZE", "") or "").strip()
    try:
        initial_chunk_size = int(chunk_size_raw) if chunk_size_raw else 100
    except Exception:
        initial_chunk_size = 100
    if initial_chunk_size <= 0:
        initial_chunk_size = 100

    # Single-shot mode: send all old messages in one LLM call (UAGENT_SHRINK_SINGLE_SHOT=1)
    single_shot_raw = (env_get("UAGENT_SHRINK_SINGLE_SHOT", "") or "").strip().lower()
    single_shot_requested = single_shot_raw in ("1", "true", "yes", "on")
    if single_shot_requested:
        if len(old_part) > 0:
            initial_chunk_size = len(old_part)

    max_retries_429 = int(env_get("UAGENT_429_MAX_RETRIES", "20"))
    retry_base = float(env_get("UAGENT_429_BACKOFF_BASE", "2"))
    retry_cap = float(env_get("UAGENT_429_BACKOFF_CAP", "300"))

    from ..llm_errors import _rate_limit_retry_step

    def _recreate_client() -> Any:
        try:
            from ..providers import util_providers
            import sys as _sys

            _core_mod = _sys.modules[__name__]
            _unused_p, new_client, _unused_m = util_providers.make_client(_core_mod)
            return new_client
        except Exception:
            return None

    from ..providers import util_providers

    try:
        provider = util_providers.detect_provider()
    except Exception:
        provider = (env_get("UAGENT_PROVIDER") or "").strip().lower() or "openai"
    initial_chunk_token_budget = _history_summary_chunk_token_budget(depname, provider)

    translator = globals().get("_")
    try:
        from ..i18n import get_locale

        active_locale = get_locale()
    except Exception:
        active_locale = "en"

    def _t(s: str) -> str:
        try:
            return translator(s) if callable(translator) else s
        except Exception:
            return s

    def _message_to_text(m: dict[str, Any]) -> tuple[str | None, str]:
        role = str(m.get("role") or "")
        content = m.get("content") or ""
        if isinstance(content, (dict, list)):
            content = json.dumps(content, ensure_ascii=False)
        content = str(content).strip()
        if not content:
            return None, role

        if role == "user":
            return f"User: {content}", role
        if role == "assistant":
            return f"Assistant: {content}", role
        if role == "tool":
            tname = m.get("name") or "(unknown_tool)"
            return f"Tool: {tname} {content}", role
        return None, role

    def _is_context_length_exceeded(err: Exception) -> bool:
        s = f"{type(err).__name__}: {err}".lower()
        return (
            "context_length_exceeded" in s
            or "exceeds the context window" in s
            or "input exceeds the context window" in s
        )

    def _is_openai_module_deadlock(err: Exception) -> bool:
        """Return whether a lazy OpenAI resource import hit a module deadlock."""
        text = f"{type(err).__name__}: {err}".lower()
        return "_modulelock" in text and "openai.resources" in text

    def _is_temperature_rejected(err: Exception) -> bool:
        """Return whether the provider rejected the temperature parameter."""
        s = f"{type(err).__name__}: {err}".lower()
        if "temperature" not in s:
            return False
        return any(
            marker in s
            for marker in (
                "unsupported value",
                "unsupported parameter",
                "does not support",
                "not support",
                "only the default",
                "unknown parameter",
                "unexpected keyword",
            )
        )

    def _is_legacy_max_tokens_rejected(err: Exception) -> bool:
        """Return whether the API explicitly asks for max_completion_tokens."""
        s = f"{type(err).__name__}: {err}".lower()
        return (
            "max_tokens" in s
            and "max_completion_tokens" in s
            and any(
                marker in s
                for marker in (
                    "unsupported parameter",
                    "unknown parameter",
                    "unexpected keyword",
                    "not supported",
                )
            )
        )

    summary_debug_raw = env_get("UAGENT_SESSION_SUMMARY_DEBUG", "") or ""
    summary_debug_enabled = summary_debug_raw.strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }

    def _debug_summary(event: str, **fields: Any) -> None:
        """Emit opt-in, content-free diagnostics for session summaries."""
        if not summary_debug_enabled:
            return
        record = {
            "event": event,
            "provider": provider,
            "model": depname,
            "use_responses_api": bool(use_responses_api),
            **fields,
        }
        try:
            print(
                "[session-summary-debug] "
                + json.dumps(record, ensure_ascii=False, default=str),
                file=sys.stderr,
            )
        except Exception:
            # Debug output must never interfere with history compression.
            pass

    def _obj_field(value: Any, name: str, default: Any = None) -> Any:
        if isinstance(value, dict):
            return value.get(name, default)
        return getattr(value, name, default)

    _debug_summary(
        "compression_input",
        client_type=type(client).__name__,
        message_count=len(messages),
        message_roles=[str(message.get("role") or "") for message in messages],
        message_content_chars=[
            len(str(message.get("content") or "")) for message in messages
        ],
        old_message_count=len(old_part),
        tail_message_count=len(tail_part),
        keep_last=keep_last,
    )

    def _summarize_with_llm(
        summary_messages: list[dict[str, Any]],
        max_output_tokens: int = _SUMMARY_MAX_OUTPUT_TOKENS,
    ) -> tuple[str | None, Exception | None]:
        # Compaction is background work: the summarizer's reasoning is not
        # shown on any provider (Gemini's thoughts used to appear, while the
        # OpenAI-compatible paths never request them).
        from ..reasoning_display import reasoning_hidden

        with reasoning_hidden():
            return _summarize_with_llm_call(summary_messages, max_output_tokens)

    def _summarize_with_llm_call(
        summary_messages: list[dict[str, Any]],
        max_output_tokens: int,
    ) -> tuple[str | None, Exception | None]:
        nonlocal client
        summary_content = ""
        attempt_429 = 0
        module_deadlock_retries = 0
        call_path = "unselected"
        while True:
            try:
                if provider in ("gemini", "vertexai") or "genai.Client" in str(
                    type(client)
                ):
                    call_path = "gemini"
                    from ..providers.llm_gemini import gemini_chat_with_tools

                    summary_content, _summary_unused1, _summary_unused2 = (
                        gemini_chat_with_tools(
                            client=client,
                            model_name=depname,
                            messages=summary_messages,
                            core=sys.modules[__name__],
                            # History summaries need a final text payload, not
                            # a reasoning-only response. Disable tools and
                            # request the weakest available thinking mode.
                            force_thinking_level="off",
                            send_tools=False,
                            # Preserve the active provider during history
                            # compression. Otherwise this helper defaults to
                            # "gemini" and sends the Developer API-only
                            # server-side tool flag to Vertex AI.
                            provider=provider,
                        )
                    )
                elif _converse_api_enabled(provider):
                    call_path = "converse"
                    from ..providers.llm_bedrock_converse import (
                        bedrock_converse_chat_with_tools,
                    )

                    converse_result = bedrock_converse_chat_with_tools(
                        client=client,
                        model_name=depname,
                        messages=summary_messages,
                        core=sys.modules[__name__],
                        # A summary has no tool-execution loop: a
                        # tool-only response would yield empty text and
                        # the caller would drop the summarized history.
                        send_tools=False,
                        provider=provider,
                    )
                    if isinstance(converse_result, tuple):
                        summary_content = (
                            converse_result[0] if len(converse_result) >= 1 else ""
                        )
                    else:
                        summary_content = str(converse_result)
                elif provider == "claude" or _messages_api_enabled(provider):
                    call_path = "claude"
                    from ..providers.llm_claude import claude_chat_with_tools

                    claude_result = claude_chat_with_tools(
                        client=client,
                        model_name=depname,
                        messages=summary_messages,
                        core=sys.modules[__name__],
                        # Same tool-less contract as the Converse and
                        # Gemini summary routes above.
                        send_tools=False,
                        provider=provider,
                    )
                    if isinstance(claude_result, tuple):
                        summary_content = (
                            claude_result[0] if len(claude_result) >= 1 else ""
                        )
                    else:
                        summary_content = str(claude_result)
                else:
                    # Shared max tokens for history-summary generation.
                    _sum_max = max_output_tokens
                    try:
                        from ..llmcapa_util import clamp_max_tokens

                        _sum_max = clamp_max_tokens(_sum_max, depname, provider)
                    except Exception:
                        pass

                    if use_responses_api:
                        call_path = "responses"
                        resp = client.responses.create(
                            model=depname,
                            instructions=summary_messages[0]["content"],
                            input=[
                                {
                                    "role": "user",
                                    "content": [
                                        {
                                            "type": "input_text",
                                            "text": summary_messages[1]["content"],
                                        },
                                    ],
                                }
                            ],
                            max_output_tokens=_sum_max,
                        )
                        response_output = _obj_field(resp, "output", None) or []
                        output_shape = []
                        for item in response_output:
                            item_type = _obj_field(item, "type", None)
                            item_content = _obj_field(item, "content", None) or []
                            content_shape = []
                            for content_item in item_content:
                                text_value = _obj_field(content_item, "text", None)
                                content_shape.append(
                                    {
                                        "type": _obj_field(content_item, "type", None),
                                        "text_chars": (
                                            len(text_value)
                                            if isinstance(text_value, str)
                                            else None
                                        ),
                                    }
                                )
                                if (
                                    item_type == "message"
                                    and _obj_field(content_item, "type", None)
                                    == "output_text"
                                    and isinstance(text_value, str)
                                ):
                                    summary_content += text_value
                            output_shape.append(
                                {
                                    "type": item_type,
                                    "status": _obj_field(item, "status", None),
                                    "content": content_shape,
                                }
                            )
                        incomplete_details = _obj_field(
                            resp, "incomplete_details", None
                        )
                        _debug_summary(
                            "provider_response",
                            call_path=call_path,
                            response_type=type(resp).__name__,
                            response_status=_obj_field(resp, "status", None),
                            incomplete_reason=_obj_field(
                                incomplete_details, "reason", None
                            ),
                            output_item_count=len(response_output),
                            output_shape=output_shape,
                        )
                    elif (
                        hasattr(client, "chat")
                        and hasattr(client.chat, "create")
                        and not hasattr(client.chat, "completions")
                    ):
                        # xai_sdk (gRPC): convert OpenAI-format messages first
                        call_path = "xai_sdk.chat"
                        from ..providers.llm_grok import simple_xai_chat

                        summary_content = simple_xai_chat(
                            client,
                            depname,
                            summary_messages,
                            max_tokens=_sum_max,
                            temperature=0.0,
                        )
                    elif hasattr(client, "chat") and hasattr(
                        client.chat, "completions"
                    ):
                        call_path = "chat.completions"
                        _summary_kwargs = {
                            "model": depname,
                            "messages": summary_messages,
                            "temperature": 0.0,
                        }
                        from ..llmcapa_util import openai_uses_max_completion_tokens

                        if openai_uses_max_completion_tokens(depname, provider):
                            _summary_kwargs["max_completion_tokens"] = _sum_max
                        else:
                            _summary_kwargs["max_tokens"] = _sum_max
                        # Retry only when the endpoint explicitly rejects one
                        # of these optional/request-compatibility parameters.
                        # This also covers newly released model IDs before the
                        # capability catalog has learned their requirements.
                        while True:
                            try:
                                resp = client.chat.completions.create(**_summary_kwargs)
                                break
                            except Exception as request_error:
                                if (
                                    "max_tokens" in _summary_kwargs
                                    and _is_legacy_max_tokens_rejected(request_error)
                                ):
                                    _summary_kwargs["max_completion_tokens"] = (
                                        _summary_kwargs.pop("max_tokens")
                                    )
                                    continue
                                if (
                                    "temperature" in _summary_kwargs
                                    and _is_temperature_rejected(request_error)
                                ):
                                    # Some reasoning models require their
                                    # default temperature and reject the field.
                                    _summary_kwargs.pop("temperature", None)
                                    continue
                                raise
                        choices = _obj_field(resp, "choices", None) or []
                        choice = choices[0] if choices else None
                        response_message = _obj_field(choice, "message", None)
                        response_text = _obj_field(response_message, "content", None)
                        summary_content = response_text or ""
                        _debug_summary(
                            "provider_response",
                            call_path=call_path,
                            response_type=type(resp).__name__,
                            choice_count=len(choices),
                            finish_reason=_obj_field(choice, "finish_reason", None),
                            message_content_type=(
                                type(response_text).__name__
                                if response_text is not None
                                else None
                            ),
                            message_content_chars=(
                                len(response_text)
                                if isinstance(response_text, str)
                                else None
                            ),
                        )
                    else:
                        raise AttributeError(
                            f"Client {type(client)} has no attribute 'chat' and is not recognized as Gemini."
                        )
                _debug_summary(
                    "summary_text",
                    call_path=call_path,
                    text_type=type(summary_content).__name__,
                    text_chars=(
                        len(summary_content)
                        if isinstance(summary_content, str)
                        else None
                    ),
                    blank=not bool(str(summary_content or "").strip()),
                )
                return summary_content, None
            except Exception as e:
                _debug_summary(
                    "provider_error",
                    call_path=call_path,
                    error_type=type(e).__name__,
                    error_message_chars=len(str(e)),
                    attempt_429=attempt_429,
                )
                if _is_openai_module_deadlock(e) and module_deadlock_retries < 3:
                    module_deadlock_retries += 1
                    time.sleep(0.25 * module_deadlock_retries)
                    continue
                if _is_context_length_exceeded(e):
                    return None, e

                attempt_429, new_client, action = _rate_limit_retry_step(
                    exception=e,
                    provider="summarize",
                    model=depname,
                    attempt=attempt_429,
                    max_retries=max_retries_429,
                    base=retry_base,
                    cap=retry_cap,
                    recreate_client_fn=_recreate_client,
                )

                if action == "retry":
                    if new_client is not None:
                        client = new_client
                    continue

                if action == "give_up":
                    _stop_spinner_quietly()
                    print(
                        "[WARN] "
                        + _t(
                            "429 retry limit (%(max_retries)s) reached while history compression."
                        )
                        % {"max_retries": max_retries_429},
                        file=sys.stderr,
                    )
                    print(repr(e), file=sys.stderr)
                    return None, e

                _stop_spinner_quietly()
                print(
                    "[WARN] "
                    + _t("Error while calling LLM for history compression: %(err)r")
                    % {"err": e},
                    file=sys.stderr,
                )
                return None, e

    def _build_summary_messages(
        rolling_summary: str, chunk: list[dict[str, Any]]
    ) -> list[dict[str, Any]] | None:
        lines = [
            rendered for m in chunk if (rendered := _message_to_text(m)[0]) is not None
        ]
        if not lines:
            return None
        chunk_text = "\n\n".join(lines)

        if not rolling_summary:
            summary_system_prompt = (
                _t(
                    "- Write the summary in the same language as the user messages; "
                    "prefer the active UI locale (%(locale)s).\n"
                )
                % {"locale": active_locale}
                + _t(
                    "- Keep the summary concise, but state the user's main goal and success criteria; include key decisions, constraints, current status, completed work, and pending next steps. Preserve critical names, values, and identifiers, and do not invent or silently drop unresolved requirements.\n"
                )
                + _t("- Output should be directly usable as a system message.")
            )
            summary_user_content = (
                _t("Conversation chunk:\n")
                + f"{chunk_text}\n\n"
                + _t("Write a concise summary of this chunk.")
            )
        else:
            summary_system_prompt = (
                _t("- You are updating an existing conversation summary.\n")
                + _t(
                    "- Preserve the user's main goal, success criteria, and important facts from the previous summary.\n"
                )
                + _t(
                    "- Merge in the new chunk, updating current status while preserving constraints, decisions, completed work, and pending next steps.\n"
                )
                + _t("- Keep the result concise and suitable for a system message.")
            )
            summary_user_content = (
                _t("Previous summary:\n")
                + f"{rolling_summary}\n\n"
                + _t("New chunk:\n")
                + f"{chunk_text}\n\n"
                + _t("Update the summary while keeping the prior context intact.")
            )

        return [
            {"role": "system", "content": summary_system_prompt},
            {"role": "user", "content": summary_user_content},
        ]

    def _measure_split_prompt(turn_messages: list[dict[str, Any]]) -> int:
        prompt = _build_summary_messages(
            "\n\n".join(prior_summary_bodies).strip(), turn_messages
        )
        if prompt is None:
            return (initial_chunk_token_budget or 0) + 1
        return _estimate_history_summary_tokens(prompt, depname, provider)

    split_cut = _oversized_turn_split_cut(
        others,
        desired_tail_start,
        depname=depname,
        provider=provider,
        token_budget=initial_chunk_token_budget,
        measure_tokens=_measure_split_prompt,
    )
    if split_cut is not None:
        old_part = others[:split_cut]
        tail_part = others[split_cut:]
        split_turn = True
        if single_shot_requested:
            initial_chunk_size = len(old_part)

    if structured_compaction and structured_store is not None and structured_session_id:
        # The SessionStore owns durable evidence. Never overwrite raw history
        # when no trustworthy, budget-fitting structured cut is available.
        preserve_raw_history = True
        structured_status = "fallback"
        from ..runtime.structured_compaction import select_structured_source_prefix

        limit = split_cut if split_cut is not None else desired_tail_start
        limit = max(0, min(len(others), limit))
        spans = _logical_turn_spans(others)
        cuts: list[int] = []
        for turn_start, turn_end in spans:
            if turn_end <= limit:
                cuts.append(turn_end)
            # A single large tool-heavy turn can contain safe completed
            # assistant boundaries even without another user turn.
            cuts.extend(
                cut
                for cut in _safe_assistant_cut_points(others, turn_start, turn_end)
                if cut <= limit
            )
        boundary = select_structured_source_prefix(
            store=structured_store,
            session_id=str(structured_session_id),
            source_messages=others[:limit],
            safe_cut_points=cuts,
            locale=active_locale,
            measure_tokens=lambda prompt: _estimate_history_summary_tokens(
                prompt,
                depname,
                provider,
                client=client,
                use_responses_api=use_responses_api,
            ),
            max_input_tokens=initial_chunk_token_budget,
        )
        if boundary is None:
            old_part = []
            tail_part = others
            split_turn = False
        else:
            old_part = others[:boundary]
            tail_part = others[boundary:]
            split_turn = all(turn_end != boundary for _, turn_end in spans)

    def _deterministic_structured_fallback() -> list[dict[str, Any]]:
        if not preserve_raw_history:
            return list(messages)
        raw_limit = env_get("UAGENT_STRUCTURED_COMPACTION_FALLBACK_CHARS", "4000")
        try:
            char_limit = max(500, min(10_000, int(raw_limit)))
        except (TypeError, ValueError):
            char_limit = 4000
        excerpts: list[str] = []
        remaining = char_limit
        # Keep a small chronological window of literal excerpts. They are
        # explicitly labeled as excerpts rather than semantic conclusions.
        rendered = [
            text
            for message in old_part
            if (text := _message_to_text(message)[0]) is not None
        ]
        for text in rendered[-12:]:
            snippet = text[: min(350, remaining)]
            if not snippet:
                break
            excerpts.append(f"- {snippet}")
            remaining -= len(snippet) + 1
            if remaining <= 0:
                break
        if not excerpts:
            return list(messages)
        body = (
            "Deterministic excerpts (not a semantic summary; raw history is retained):\n"
            + "\n".join(excerpts)
        )
        summary_msg = {
            "role": "system",
            "content": _t("Summary of the conversation so far:\n") + body,
        }
        return system_msgs + [summary_msg] + tail_part

    oversized_single_chunk = False

    def _compress_once(
        current_chunk_size: int,
        current_token_budget: int | None,
        force_single_shot: bool,
    ) -> tuple[list[dict[str, Any]] | None, Exception | None]:
        nonlocal oversized_single_chunk
        oversized_single_chunk = False
        current_chunk_size = max(1, current_chunk_size)
        turn_spans = _logical_turn_spans(old_part)
        rolling_summary = "\n\n".join(prior_summary_bodies).strip()
        turn_cursor = 0
        chunk_index = 0

        while turn_cursor < len(turn_spans):
            if force_single_shot:
                selected_turns = turn_spans[turn_cursor:]
                turn_cursor = len(turn_spans)
                chunk = [
                    message
                    for start, end in selected_turns
                    for message in old_part[start:end]
                ]
            else:
                chunk = []
                selected_turns: list[tuple[int, int]] = []
                while turn_cursor < len(turn_spans) and len(chunk) < current_chunk_size:
                    turn_start, turn_end = turn_spans[turn_cursor]
                    turn_messages = old_part[turn_start:turn_end]
                    candidate = chunk + turn_messages
                    prompt = _build_summary_messages(rolling_summary, candidate)
                    candidate_tokens = (
                        _estimate_history_summary_tokens(prompt, depname, provider)
                        if prompt is not None and current_token_budget is not None
                        else 0
                    )
                    if (
                        chunk
                        and current_token_budget is not None
                        and candidate_tokens > current_token_budget
                    ):
                        break
                    if (
                        not chunk
                        and current_token_budget is not None
                        and candidate_tokens > current_token_budget
                    ):
                        # A logical turn is indivisible at this stage. Try it
                        # once; retries must not split its tool interaction.
                        oversized_single_chunk = True
                    chunk.extend(turn_messages)
                    selected_turns.append((turn_start, turn_end))
                    turn_cursor += 1

            summary_messages = _build_summary_messages(rolling_summary, chunk)
            if summary_messages is None:
                continue

            if not force_single_shot and current_token_budget is not None:
                measured_tokens = _estimate_history_summary_tokens(
                    summary_messages,
                    depname,
                    provider,
                    client=client,
                    use_responses_api=use_responses_api,
                    allow_provider_counter=True,
                )
                while (
                    measured_tokens > current_token_budget and len(selected_turns) > 1
                ):
                    split_at = max(1, len(selected_turns) // 2)
                    deferred = selected_turns[split_at:]
                    turn_cursor -= len(deferred)
                    selected_turns = selected_turns[:split_at]
                    chunk = [
                        message
                        for start, end in selected_turns
                        for message in old_part[start:end]
                    ]
                    summary_messages = _build_summary_messages(rolling_summary, chunk)
                    if summary_messages is None:
                        chunk = []
                        break
                    measured_tokens = _estimate_history_summary_tokens(
                        summary_messages,
                        depname,
                        provider,
                        client=client,
                        use_responses_api=use_responses_api,
                        allow_provider_counter=True,
                    )
                if summary_messages is None:
                    continue
                if measured_tokens > current_token_budget and len(selected_turns) == 1:
                    oversized_single_chunk = True

            chunk_index += 1
            if emit_log and (chunk_index > 1 or turn_cursor < len(turn_spans)):
                _stop_spinner_quietly()
                print(
                    _t("[shrink_llm] Summarizing chunk %(i)d...") % {"i": chunk_index},
                    file=sys.stderr,
                )

            call_started = time.monotonic()
            summary_content, error = _summarize_with_llm(summary_messages)
            _debug_summary(
                "summary_llm_call",
                chunk_index=chunk_index,
                duration_ms=int((time.monotonic() - call_started) * 1000),
                error_type=type(error).__name__ if error is not None else "",
            )
            if error is not None:
                return None, error
            if summary_content is None:
                return None, RuntimeError("history compression returned no summary")
            if not summary_content.strip():
                # An empty summary must not replace the history it was
                # meant to preserve (e.g. a tool-only response whose
                # text is empty); fail so the caller leaves the
                # history unchanged instead.
                return None, RuntimeError(
                    "history compression returned an empty summary"
                )

            oversized_single_chunk = False
            rolling_summary = summary_content.strip()

        if not rolling_summary:
            # No new summary text and no prior summary body to keep.
            return system_msgs + tail_part, None

        summary_msg = {
            "role": "system",
            "content": _t("Summary of the conversation so far:\n") + rolling_summary,
        }

        new_messages = system_msgs + [summary_msg] + tail_part

        if emit_log:
            _stop_spinner_quietly()
            print(
                _t(
                    "[INFO] shrink_llm: {old_n} -> {new_n} messages "
                    "(compressed {old_part_n} older messages into 1 summary; kept {tail_n} tail)"
                ).format(
                    old_n=len(messages),
                    new_n=len(new_messages),
                    old_part_n=len(old_part),
                    tail_n=len(tail_part),
                ),
                file=sys.stderr,
            )

        if emit_log and not preserve_raw_history:
            log_message(summary_msg)
        return new_messages, None

    if structured_compaction and old_part:
        store = structured_store or getattr(_core, "session_store", None)
        session_id = (
            structured_session_id
            or getattr(_core, "_session_store_active_id", None)
            or getattr(_core, "session_id", None)
        )
        if store is not None and session_id:
            # Once opted in with a persistent SessionStore, never replace the
            # source messages. The compressed list is a provider projection;
            # the raw rows remain available as provenance and recovery input.
            preserve_raw_history = True
            structured_status = "fallback"
            try:
                from ..runtime.structured_compaction import (
                    attempt_structured_compaction,
                )

                def _generate_structured_text(
                    prompt_messages: list[dict[str, str]],
                ) -> str:
                    call_started = time.monotonic()
                    content, error = _summarize_with_llm(
                        prompt_messages,
                        max_output_tokens=_STRUCTURED_SUMMARY_MAX_OUTPUT_TOKENS,
                    )
                    _debug_summary(
                        "summary_llm_call",
                        structured=True,
                        duration_ms=int((time.monotonic() - call_started) * 1000),
                        error_type=type(error).__name__ if error is not None else "",
                    )
                    if error is not None:
                        raise error
                    if content is None or not content.strip():
                        raise RuntimeError("structured compaction returned no output")
                    return content

                outcome = attempt_structured_compaction(
                    store=store,
                    session_id=str(session_id),
                    source_messages=old_part,
                    provider=provider,
                    model=depname,
                    locale=active_locale,
                    generate_text=_generate_structured_text,
                    measure_tokens=lambda prompt: _estimate_history_summary_tokens(
                        prompt,
                        depname,
                        provider,
                        client=client,
                        use_responses_api=use_responses_api,
                    ),
                    max_input_tokens=initial_chunk_token_budget,
                    split_turn=split_turn,
                    first_kept_message=tail_part[0] if split_turn else None,
                )
                structured_status = outcome.status
                if outcome.status == "applied" and outcome.summary:
                    summary_msg = {
                        "role": "system",
                        "content": _t("Summary of the conversation so far:\n")
                        + outcome.summary,
                    }
                    new_messages = system_msgs + [summary_msg] + tail_part
                    if emit_log:
                        _stop_spinner_quietly()
                        print(
                            _t(
                                "[INFO] structured compaction: {old_n} -> {new_n} messages "
                                "(compressed {old_part_n} older messages into 1 projection; "
                                "kept {tail_n} tail)"
                            ).format(
                                old_n=len(messages),
                                new_n=len(new_messages),
                                old_part_n=len(old_part),
                                tail_n=len(tail_part),
                            ),
                            file=sys.stderr,
                        )
                    return _finish(new_messages)
            except Exception:
                # A generation/runtime failure may use the legacy compressor
                # below, but the persistent raw history remains untouched.
                structured_status = "fallback"

    current_chunk_size = initial_chunk_size
    current_token_budget = initial_chunk_token_budget
    force_single_shot = single_shot_requested
    while True:
        compressed_messages, error = _compress_once(
            current_chunk_size, current_token_budget, force_single_shot
        )
        if error is None:
            return _finish(
                compressed_messages
                if compressed_messages is not None
                else list(messages)
            )

        if _is_context_length_exceeded(error):
            if oversized_single_chunk or current_chunk_size <= 1:
                _stop_spinner_quietly()
                print(
                    _(
                        "[WARN] history compression hit context length at the minimum chunk size; history was left unchanged."
                    ),
                    file=sys.stderr,
                )
                return _finish(_deterministic_structured_fallback())

            next_chunk_size = max(1, current_chunk_size // 2)
            next_token_budget = (
                max(1, current_token_budget // 2)
                if current_token_budget is not None
                else None
            )
            if (
                next_chunk_size == current_chunk_size
                and next_token_budget == current_token_budget
                and not force_single_shot
            ):
                _stop_spinner_quietly()
                print(
                    _(
                        "[WARN] history compression could not reduce the chunk budget; history was left unchanged."
                    ),
                    file=sys.stderr,
                )
                return _finish(_deterministic_structured_fallback())

            _stop_spinner_quietly()
            print(
                _(
                    "[WARN] history compression context length exceeded; retrying with chunk_tokens=%(chunk_tokens)s and max_messages=%(max_messages)d"
                )
                % {
                    "chunk_tokens": (
                        str(next_token_budget)
                        if next_token_budget is not None
                        else "model-default"
                    ),
                    "max_messages": next_chunk_size,
                },
                file=sys.stderr,
            )
            current_chunk_size = next_chunk_size
            current_token_budget = next_token_budget
            force_single_shot = False
            continue

        _stop_spinner_quietly()
        print(
            _t(
                "[WARN] history compression failed due to an LLM error; history was left unchanged."
            ),
            file=sys.stderr,
        )
        return _finish(_deterministic_structured_fallback())


def _keep_active_skill_messages(
    original: list[dict[str, Any]], result: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Put active user-form skill messages back after a shrink.

    A skill invoked with ``:skills`` (default ``user`` injection) is a user
    message in the conversation; summarizing or trimming it would lose the
    instructions the skill is still running under. Every active skill
    message of *original* missing from *result* is re-inserted right after
    the leading system block of *result* (the system prompt and the
    summary), in its original order. A finished skill's message is
    summarized like any other.
    """
    from ..util_message import is_active_skill_user_message

    active = [m for m in original if is_active_skill_user_message(m)]
    if not active:
        return result
    present = {id(m) for m in result}
    missing = [m for m in active if id(m) not in present and m not in result]
    if not missing:
        return result
    index = 0
    while index < len(result) and result[index].get("role") == "system":
        index += 1
    return result[:index] + missing + result[index:]


def shrink_messages(
    messages: list[dict[str, Any]], keep_last: int = 40
) -> list[dict[str, Any]]:
    """Keep the leading system messages and the last *keep_last* others.

    Active user-form skill messages are kept as well (see
    :func:`_keep_active_skill_messages`).
    """
    return _keep_active_skill_messages(
        messages, _shrink_messages_impl(messages, keep_last=keep_last)
    )


def compress_history_with_llm(
    client: Any,
    depname: str,
    messages: list[dict[str, Any]],
    keep_last: int = 20,
    use_responses_api: bool = False,
    emit_log: bool = True,
    structured_compaction: bool = False,
    return_outcome: bool = False,
    structured_store: Any = None,
    structured_session_id: str | None = None,
) -> list[dict[str, Any]] | HistoryCompressionOutcome:
    """Summarize old history into one system message (see the impl).

    Active user-form skill messages are not summarized away: they are put
    back after the summary (see :func:`_keep_active_skill_messages`).
    """
    result = _compress_history_with_llm_impl(
        client,
        depname,
        messages,
        keep_last=keep_last,
        use_responses_api=use_responses_api,
        emit_log=emit_log,
        structured_compaction=structured_compaction,
        return_outcome=return_outcome,
        structured_store=structured_store,
        structured_session_id=structured_session_id,
    )
    if isinstance(result, HistoryCompressionOutcome):
        return dataclasses.replace(
            result,
            messages=_keep_active_skill_messages(messages, result.messages),
        )
    if isinstance(result, list):
        return _keep_active_skill_messages(messages, result)
    return result
