"""xAI (Grok) on-demand server compaction for the gRPC path.

xAI offers compaction only on demand (``client.chat.compact_context``;
no automatic threshold option), so UAG decides when to compact. The
policy mirrors the Claude path (``llm_claude.py``) with one extra
trigger (design: ``docs/XAI_SERVER_COMPACTION_DESIGN.md``):

- Only models llmcapa reports with the ``"on_demand"`` form (no name
  rule), and only when ``UAGENT_XAI_SERVER_COMPACTION`` is not off.
- Only on a new user turn (the last message is a user message), never
  mid-tool-loop, and only when the history before it is estimated at
  ``UAGENT_XAI_COMPACTION_MIN_TOKENS`` (default 50000) or more.
- Then when either the session was idle ``UAGENT_XAI_COMPACTION_IDLE_MIN``
  minutes (default 10; the prompt cache is likely gone anyway), or the
  request is estimated to reach the model's long-context price threshold
  (llmcapa ``extra.long_context_threshold_tokens``).

The item (``{"id", "encrypted_content", "model"}``) is stored per
session with the fingerprint of the message prefix it replaces and is
reapplied while the history still starts with that prefix and the model
is the same. Leading system messages are never compacted (they stay in
front of the item). Every failure falls back to the full history; the
local auto-shrink stays the safety net.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from ..env_utils import env_get

logger = logging.getLogger(__name__)

PROVIDER = "grok"


@dataclass
class XaiPreparedMessages:
    """Messages ready for ``client.chat.create`` plus compaction bookkeeping."""

    instructions: Optional[str]
    messages: list[Any]
    compaction_active: bool = False
    usage: dict[str, int] = field(default_factory=dict)


def xai_server_compaction_enabled() -> bool:
    """On unless ``UAGENT_XAI_SERVER_COMPACTION`` opts out."""

    raw = (env_get("UAGENT_XAI_SERVER_COMPACTION") or "").strip().lower()
    return raw not in {"off", "0", "false", "no"}


def xai_compaction_idle_seconds() -> float:
    """Idle gap that lets a resumed turn compact (default 10 min)."""

    raw = (env_get("UAGENT_XAI_COMPACTION_IDLE_MIN") or "").strip()
    try:
        minutes = float(raw) if raw else 10.0
    except ValueError:
        minutes = 10.0
    return max(0.0, minutes) * 60.0


def xai_compaction_min_tokens() -> int:
    """Estimated history size a compaction must cover to be worth its call."""

    raw = (env_get("UAGENT_XAI_COMPACTION_MIN_TOKENS") or "").strip()
    try:
        value = int(raw) if raw else 50000
    except ValueError:
        value = 50000
    return max(0, value)


def xai_supports_on_demand_compaction(model: str) -> bool:
    """llmcapa only: the model's forms must contain ``"on_demand"``."""

    from ..llmcapa_util import server_compaction_forms

    try:
        forms = server_compaction_forms(model, PROVIDER)
    except Exception:
        return False
    return bool(forms) and "on_demand" in forms


def _fingerprint(messages: list[dict[str, Any]]) -> str:
    payload = json.dumps(messages, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _token_estimate(messages: list[dict[str, Any]]) -> int:
    """Rough token estimate (JSON size / 3), same rule as the Claude path."""

    try:
        size = len(json.dumps(messages, ensure_ascii=False, default=str))
    except Exception:
        size = 0
    return size // 3


def _session_id(core: Any) -> str:
    if core is None:
        return ""
    return str(
        getattr(core, "_session_store_active_id", None)
        or getattr(core, "session_id", None)
        or ""
    )


def _empty_state(last_turn_at: float = 0.0) -> dict[str, Any]:
    return {
        "block": None,
        "prefix_sha256": "",
        "prefix_count": 0,
        "last_turn_at": float(last_turn_at or 0.0),
    }


def load_state(core: Any) -> dict[str, Any] | None:
    """The session's state (core memo first, else the session store)."""

    if core is None:
        return None
    session_id = _session_id(core)
    memo = getattr(core, "_xai_compaction_memo", None)
    if isinstance(memo, dict) and session_id and memo.get("session_id") == session_id:
        return memo.get("state")
    store = getattr(core, "session_store", None)
    state = None
    if store is not None and session_id:
        try:
            state = store.get_server_compaction_state(session_id, PROVIDER)
        except Exception:
            state = None
    try:
        core._xai_compaction_memo = {"session_id": session_id, "state": state}
    except (AttributeError, TypeError):
        pass
    return state


def save_state(core: Any, state: dict[str, Any] | None) -> None:
    """Persist the state (core memo, and the session store when available)."""

    if core is None:
        return
    session_id = _session_id(core)
    try:
        core._xai_compaction_memo = {"session_id": session_id, "state": state}
    except (AttributeError, TypeError):
        pass
    store = getattr(core, "session_store", None)
    if store is None or not session_id:
        return
    state = state or {}
    try:
        store.save_server_compaction_state(
            session_id,
            PROVIDER,
            block=state.get("block"),
            prefix_sha256=str(state.get("prefix_sha256") or ""),
            prefix_count=int(state.get("prefix_count") or 0),
            last_turn_at=float(state.get("last_turn_at") or 0.0),
        )
    except Exception:
        logger.debug("could not save xAI compaction state", exc_info=True)


def discard_item(core: Any) -> None:
    """Drop the stored item after a request using it failed.

    The API may have rejected the item, so the rest of the current turn
    (its retries included) sends the full history without compacting
    again; the next user turn may compact anew.
    """

    if core is None:
        return
    try:
        core._xai_compaction_bypass_turn = getattr(
            core, "_xai_compaction_turn_key", None
        )
    except (AttributeError, TypeError):
        pass
    state = load_state(core)
    if not state or state.get("block") is None:
        return
    save_state(core, _empty_state(float(state.get("last_turn_at") or 0.0)))


def _turn_key(body: list[dict[str, Any]]) -> str:
    """Identify the current user turn (position and text of its user message)."""

    for index in range(len(body) - 1, -1, -1):
        message = body[index]
        if isinstance(message, dict) and message.get("role") == "user":
            return f"{index}:{_fingerprint([message])}"
    return ""


def _split_lead(
    messages: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    lead_count = 0
    for message in messages:
        if not isinstance(message, dict) or message.get("role") != "system":
            break
        lead_count += 1
    return messages[:lead_count], messages[lead_count:]


def _covered_prefix(
    state: dict[str, Any] | None, body: list[dict[str, Any]], model: str
) -> int:
    """Length of the body prefix the stored item replaces (0 when unusable)."""

    if not state:
        return 0
    prefix_count = int(state.get("prefix_count") or 0)
    if (
        _item_usable(state.get("block"), model)
        and 0 < prefix_count <= len(body)
        and _fingerprint(body[:prefix_count]) == str(state.get("prefix_sha256") or "")
    ):
        return prefix_count
    return 0


def effective_messages_for_shrink(
    core: Any, provider: str, model: str, messages: list[dict[str, Any]]
) -> list[dict[str, Any]] | None:
    """The messages a Grok request will really carry, for the local shrink check.

    When a stored item replaces a prefix of ``messages``, returns the
    messages without that prefix (leading system messages kept), so the
    local auto-shrink judges the compacted request rather than the full
    history. Returns None when no item applies (judge ``messages``).
    """

    if (
        str(provider or "").strip().lower() != PROVIDER
        or core is None
        or not messages
        or not xai_server_compaction_enabled()
    ):
        return None
    try:
        if not xai_supports_on_demand_compaction(model):
            return None
        lead, body = _split_lead(list(messages))
        covered = _covered_prefix(load_state(core), body, model)
    except Exception:
        return None
    if covered <= 0:
        return None
    return lead + _active_skill_messages_in(body[:covered], core) + body[covered:]


def _item_message(block: dict[str, Any]) -> Any:
    """Rebuild the compaction message exactly as xai_sdk's ``Chat.append`` does."""

    from xai_sdk.proto import chat_pb2

    return chat_pb2.Message(
        role=chat_pb2.MessageRole.ROLE_USER,
        encrypted_content=str(block.get("encrypted_content") or ""),
    )


def _item_usable(block: Any, model: str) -> bool:
    return (
        isinstance(block, dict)
        and bool(str(block.get("encrypted_content") or ""))
        and str(block.get("model") or "") == str(model or "")
    )


def _usage_to_dict(usage: Any) -> dict[str, int]:
    if usage is None:
        return {}
    from ..runtime.telemetry import xai_usage_to_dict

    try:
        converted = xai_usage_to_dict(usage)
    except Exception:
        converted = {}
    if converted:
        return converted
    result: dict[str, int] = {}
    for key in ("input_tokens", "output_tokens"):
        value = getattr(usage, key, None)
        if type(value) is int and value >= 0:
            result[key] = value
    return result


def merge_usage(base: dict[str, int], extra: dict[str, int]) -> dict[str, int]:
    """Add the compaction call's usage to a turn's usage."""

    if not extra:
        return base
    merged = dict(base)
    for key, value in extra.items():
        if type(value) is int:
            merged[key] = int(merged.get(key, 0) or 0) + value
    return merged


def _request_item(
    client: Any, *, model: str, messages: list[Any]
) -> tuple[dict[str, Any] | None, dict[str, int]]:
    """Call ``compact_context``; return ``(item, usage)`` or ``(None, {})``."""

    try:
        response = client.chat.compact_context(model=model, messages=messages)
    except Exception as exc:
        logger.info("xAI compaction failed; sending the full history: %s", exc)
        return None, {}
    encrypted = getattr(response, "encrypted_content", None)
    if not isinstance(encrypted, str) or not encrypted:
        return None, {}
    item = {
        "id": str(getattr(response, "id", "") or ""),
        "encrypted_content": encrypted,
        "model": model,
    }
    return item, _usage_to_dict(getattr(response, "usage", None))


def _notify(core: Any, on_info: Callable[[str], None] | None, text: str) -> None:
    try:
        if callable(on_info):
            on_info(text)
            return
        log_message = getattr(core, "log_message", None)
        if callable(log_message):
            log_message(text)
        else:
            print(text)
    except Exception:
        pass


def _active_skill_messages_in(
    messages: list[dict[str, Any]], core: Any
) -> list[dict[str, Any]]:
    """User messages of *messages* that are active skill activations.

    Recognized by their text (``skill_history.active_skill_message_contents``):
    the provider-bound copies no longer carry the ``_uagent_skill`` record.
    """
    try:
        from ..tools.skill_history import active_skill_message_contents

        texts = set(active_skill_message_contents())
    except Exception:
        return []
    if not texts:
        return []
    return [
        m
        for m in messages
        if isinstance(m, dict)
        and m.get("role") == "user"
        and isinstance(m.get("content"), str)
        and m["content"] in texts
    ]


def prepare_xai_messages(
    call_messages: list[dict[str, Any]],
    *,
    core: Any,
    client: Any,
    model: str,
    build: Callable[[list[dict[str, Any]]], tuple[Optional[str], list[Any]]],
    on_info: Callable[[str], None] | None = None,
    now: Callable[[], float] = time.time,
) -> XaiPreparedMessages:
    """Build the xAI messages for one round, applying or creating compaction.

    ``build`` is ``llm_grok.build_xai_messages`` (passed in so this module
    stays importable without xai_sdk). Without a session (``core``), with
    compaction off, or for an unsupported model, this is just ``build``.
    """

    messages = list(call_messages)
    if (
        core is None
        or not messages
        or not xai_server_compaction_enabled()
        or not xai_supports_on_demand_compaction(model)
    ):
        instructions, xai_messages = build(messages)
        return XaiPreparedMessages(instructions, xai_messages)

    lead, body = _split_lead(messages)
    lead_count = len(lead)
    turn_key = _turn_key(body)
    try:
        core._xai_compaction_turn_key = turn_key
    except (AttributeError, TypeError):
        pass
    bypass = bool(turn_key) and turn_key == getattr(
        core, "_xai_compaction_bypass_turn", None
    )

    state = load_state(core) or _empty_state()
    last_turn_at = float(state.get("last_turn_at") or 0.0)
    block = state.get("block")
    prefix_count = _covered_prefix(state, body, model)
    active = prefix_count > 0
    if not active:
        if block is not None:
            # Prefix rewritten locally, or another model: the item no longer
            # describes this history.
            state = _empty_state(last_turn_at)
            block = None
        prefix_count = 0

    usage: dict[str, int] = {}
    last = body[-1] if body else None
    new_turn = isinstance(last, dict) and last.get("role") == "user"
    uncovered = body[prefix_count:-1] if new_turn and not bypass else []
    if new_turn and uncovered:
        history_tokens = _token_estimate(uncovered)
        idle = (
            last_turn_at > 0 and now() - last_turn_at >= xai_compaction_idle_seconds()
        )
        long_context = False
        if not idle:
            from ..llmcapa_util import long_context_threshold_tokens

            try:
                threshold = long_context_threshold_tokens(model, PROVIDER)
            except Exception:
                threshold = None
            long_context = bool(
                threshold
                and _token_estimate(lead) + _token_estimate(body[prefix_count:])
                >= threshold
            )
        if history_tokens >= xai_compaction_min_tokens() and (idle or long_context):
            _, uncovered_xai = build(uncovered)
            compact_input = (
                [_item_message(block)] if active and block else []
            ) + uncovered_xai
            new_item, usage = _request_item(client, model=model, messages=compact_input)
            if new_item is not None:
                history = body[:-1]
                state = {
                    "block": new_item,
                    "prefix_sha256": _fingerprint(history),
                    "prefix_count": len(history),
                    "last_turn_at": last_turn_at,
                }
                block = new_item
                prefix_count = len(history)
                active = True
                _notify(
                    core,
                    on_info,
                    "[Grok] server compaction: replaced "
                    f"{len(uncovered)} history messages with a compacted item",
                )

    state = {**state, "last_turn_at": float(now())}
    save_state(core, state)

    if not active or not block:
        instructions, xai_messages = build(messages)
        return XaiPreparedMessages(instructions, xai_messages, usage=usage)
    # Active skill messages the item replaced are re-sent right after it,
    # so the skill's instructions stay verbatim (not only summarized).
    resend = _active_skill_messages_in(body[:prefix_count], core)
    instructions, xai_messages = build(lead + resend + body[prefix_count:])
    # build() turns each leading system message into exactly one message,
    # so the item goes right after them.
    xai_messages = (
        xai_messages[:lead_count] + [_item_message(block)] + xai_messages[lead_count:]
    )
    return XaiPreparedMessages(
        instructions, xai_messages, compaction_active=True, usage=usage
    )


__all__ = [
    "XaiPreparedMessages",
    "discard_item",
    "effective_messages_for_shrink",
    "load_state",
    "merge_usage",
    "prepare_xai_messages",
    "save_state",
    "xai_compaction_idle_seconds",
    "xai_compaction_min_tokens",
    "xai_server_compaction_enabled",
    "xai_supports_on_demand_compaction",
]
