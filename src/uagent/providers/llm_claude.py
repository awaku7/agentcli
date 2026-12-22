from __future__ import annotations

import copy
import hashlib
import json
import re
import time
from typing import Any, Optional

from ..env_utils import env_get
from ..i18n import _
from .. import tools
from ..reasoning_display import show_reasoning

_ANTHROPIC_EAGER_TOOL_NAMES = (
    "human_ask",
    "calculator",
    "fetch_url",
    "search_web",
    "python_exec",
)


def _anthropic_block_to_dict(block: Any) -> dict[str, Any] | None:
    """Convert an Anthropic SDK content block to its API-shaped mapping."""
    if isinstance(block, dict):
        return copy.deepcopy(block)
    dump = getattr(block, "model_dump", None)
    if callable(dump):
        try:
            value = dump(mode="json", exclude_none=True)
        except TypeError:
            try:
                value = dump(exclude_none=True)
            except Exception:
                value = None
        except Exception:
            value = None
        if isinstance(value, dict):
            return value
    to_dict = getattr(block, "to_dict", None)
    if callable(to_dict):
        try:
            value = to_dict()
            if isinstance(value, dict):
                return value
        except Exception:
            pass
    try:
        value = vars(block)
    except Exception:
        return None
    if not isinstance(value, dict) or not isinstance(value.get("type"), str):
        return None
    return {
        key: copy.deepcopy(item)
        for key, item in value.items()
        if not key.startswith("_") and item is not None
    }


_REASONING_BLOCK_TYPES = frozenset({"thinking", "redacted_thinking"})


def _has_reasoning_blocks(blocks: Any) -> bool:
    """True if any content block (dict or SDK object) is a thinking block."""
    for block in blocks or []:
        btype = (
            block.get("type")
            if isinstance(block, dict)
            else getattr(block, "type", None)
        )
        if btype in _REASONING_BLOCK_TYPES:
            return True
    return False


def _drop_reasoning_blocks(
    messages: list[dict[str, Any]],
) -> list[dict[str, Any]] | None:
    """Copy of ``messages`` with thinking blocks removed, or None if none.

    Only ``thinking`` / ``redacted_thinking`` blocks are dropped; text,
    tool_use and tool_result blocks are kept untouched. A message left
    with no blocks carried only reasoning, so it is dropped as well (it
    holds no tool_use a later tool_result could reference).
    """
    changed = False
    out: list[dict[str, Any]] = []
    for message in messages:
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list) or not _has_reasoning_blocks(content):
            out.append(message)
            continue
        kept = [
            block
            for block in content
            if not (
                isinstance(block, dict) and block.get("type") in _REASONING_BLOCK_TYPES
            )
        ]
        changed = True
        if kept:
            out.append({**message, "content": kept})
    return out if changed else None


def _is_preserved_thinking_rejection(ml: str) -> bool:
    """True for the API's thinking-block integrity rejections.

    Matches the documented wordings for resent thinking blocks the
    server refuses (blocks that "cannot be modified" / "must remain as
    they were", or an invalid thinking-block signature). Claude 5.6's
    preserved-thinking rejection (thinking resent after the tool list
    or system prompt changed) belongs to this same error family; its
    exact wording is not published in the SDK, so the match stays
    within the established family and the caller additionally requires
    reasoning blocks to actually be present in the request.
    """
    if "thinking" not in ml:
        return False
    return (
        "cannot be modified" in ml
        or "must remain as they were" in ml
        or ("signature" in ml and "invalid" in ml)
    )


def _parse_claude_model(
    model_name: str,
) -> tuple[Optional[str], Optional[int], Optional[int]]:
    """Best-effort parse Claude model name.

    Examples:
      - claude-opus-4-6   -> ("opus", 4, 6)
      - claude-opus-4.6   -> ("opus", 4, 6)
      - claude-sonnet-4-6 -> ("sonnet", 4, 6)
      - claude-3-7-sonnet -> ("sonnet", 3, 7)
      - claude-fable-5    -> ("fable", 5, 0)

    Returns: (family, major, minor) where family is one of {"opus","sonnet","fable"}, or None.
    """

    s = (model_name or "").strip().lower()

    # 1. claude-fable-5 or similar (family-major-minor or family-major)
    m_fable = re.search(r"claude-(fable|opus|sonnet|haiku)-(\d+)(?:[\.-](\d+))?", s)
    if m_fable:
        fam = m_fable.group(1)
        try:
            major = int(m_fable.group(2))
            minor = int(m_fable.group(3)) if m_fable.group(3) else 0
            return fam, major, minor
        except Exception:
            pass

    # 2. claude-3-7-sonnet or similar (major-minor-family)
    m_num_first = re.search(r"claude-(\d+)[\.-](\d+)-(sonnet|opus|haiku|fable)", s)
    if m_num_first:
        try:
            major = int(m_num_first.group(1))
            minor = int(m_num_first.group(2))
            fam = m_num_first.group(3)
            return fam, major, minor
        except Exception:
            pass

    # 3. Fallback for simple major version like claude-3-sonnet
    m_simple = re.search(r"claude-(\d+)-(sonnet|opus|haiku|fable)", s)
    if m_simple:
        try:
            major = int(m_simple.group(1))
            fam = m_simple.group(2)
            return fam, major, 0
        except Exception:
            pass

    # 4. Classic format
    m = re.search(r"claude-(opus|sonnet|haiku|fable)-(\d+)[\.-](\d+)", s)
    if not m:
        return None, None, None
    fam = m.group(1)
    try:
        major = int(m.group(2))
        minor = int(m.group(3))
    except Exception:
        return fam, None, None
    return fam, major, minor


# Models that rejected thinking.type=enabled in this session (per-process memo).
# These require thinking.type=adaptive + output_config.effort.
_ADAPTIVE_THINKING_MODELS: set[str] = set()


def _claude_requires_adaptive_thinking(model_name: str) -> bool:
    """Return True if the model requires thinking.type=adaptive.

    Per API documentation, Claude 4.6+ and newer models (including Fable 5+)
    reject thinking.type=enabled and require adaptive + output_config.effort.
    Also returns True if the model was memoized after a runtime rejection.
    """

    if model_name in _ADAPTIVE_THINKING_MODELS:
        return True
    fam, major, minor = _parse_claude_model(model_name)
    if fam == "fable":
        return True
    if major is not None and major >= 5:
        return True
    # Anthropic's Claude 4.6+ models use adaptive thinking; Claude 4.5
    # remains on the enabled/budget_tokens path.
    if fam in ("opus", "sonnet") and major == 4 and minor is not None and minor >= 6:
        return True
    return False


def _claude_doc_effort_levels(model_name: str) -> set[str]:
    """Effort levels per the Anthropic effort documentation (fallback data).

    - max:   Opus 4.6+, Sonnet 4.6+, Haiku 5.5+, Fable/Mythos
    - xhigh: Opus 4.7+, Sonnet 5+, Haiku 5.5+, Fable/Mythos
    """

    fam, major, minor = _parse_claude_model(model_name)
    if fam is None or major is None:
        return set()
    ver = (major, minor or 0)
    levels: set[str] = set()
    if fam == "fable":
        return {"max", "xhigh"}
    if fam == "opus":
        if ver >= (4, 6):
            levels.add("max")
        if ver >= (4, 7):
            levels.add("xhigh")
    elif fam == "sonnet":
        if ver >= (4, 6):
            levels.add("max")
        if major >= 5:
            levels.add("xhigh")
    elif fam == "haiku":
        if major >= 5:
            levels.update({"max", "xhigh"})
    return levels


def _claude_catalog_effort_levels(model_name: str) -> set[str]:
    """Effort levels advertised by llmcapa (may be stale or empty)."""

    try:
        from uagent.llmcapa_util import get_capability, current_provider

        cap = get_capability(model_name, current_provider() or None)
        if cap is not None and getattr(cap, "supports_reasoning_effort", False):
            return {str(v) for v in (cap.get_reasoning_effort_values() or [])}
    except Exception:
        pass
    return set()


def _claude_supports_max_effort(model_name: str) -> bool:
    """True if the model accepts effort "max" (llmcapa or documented support)."""

    return "max" in (
        _claude_catalog_effort_levels(model_name)
        | _claude_doc_effort_levels(model_name)
    )


def _claude_supports_xhigh_effort(model_name: str) -> bool:
    """True if the model accepts effort "xhigh" (llmcapa or documented support)."""

    return "xhigh" in (
        _claude_catalog_effort_levels(model_name)
        | _claude_doc_effort_levels(model_name)
    )


def _claude_supports_effort(model_name: str) -> bool:
    """Per docs, effort is supported on:

    - Claude Fable 5+
    - Claude 3.7+ (Sonnet, Opus, etc.)
    - Claude Opus 4.6
    - Claude Sonnet 4.6
    - Claude Opus 4.5
    - Claude Haiku 5.5

    Prefer llmcapa's model-specific capability data; the family/version checks
    below are conservative fallbacks for catalogs that do not provide it.
    """
    try:
        from uagent.llmcapa_util import get_capability, current_provider

        cap = get_capability(model_name, current_provider() or None)
        if cap is not None and getattr(cap, "supports_reasoning_effort", False):
            return True
    except Exception:
        pass

    fam, major, minor = _parse_claude_model(model_name)
    if fam is None or major is None or minor is None:
        # Fallback: if model name contains "3-7", "3.7", "claude-4", "fable", "claude-5", assume it supports effort
        s = (model_name or "").strip().lower()
        if any(x in s for x in ("3-7", "3.7", "claude-4", "fable", "claude-5")):
            return True
        return False

    if fam == "fable":
        return major >= 5
    if fam == "opus":
        return (major, minor) >= (4, 5)
    if fam == "sonnet":
        return (major, minor) >= (4, 6)
    if fam == "haiku" and major >= 5:
        return True
    if major == 3 and minor >= 7:
        return True
    return False


def _claude_supports_manual_thinking_budget(model_name: str) -> bool:
    """Whether a non-adaptive Claude model supports budget-based thinking."""
    if _claude_requires_adaptive_thinking(model_name):
        return False
    try:
        from uagent.llmcapa_util import current_provider, get_capability

        cap = get_capability(model_name, current_provider() or "claude")
        return bool(cap and getattr(cap, "supports_thinking_budget", False))
    except Exception:
        return False


def build_claude_output_config_for_effort(
    model_name: str,
    effort: str | None,
) -> Optional[dict[str, Any]]:
    """Convert UAG effort to an Anthropic effort or manual-budget hint.

    Adaptive-thinking models receive ``output_config.effort``. Models that
    expose only ``thinking.budget_tokens`` receive an internal effort hint
    that the request builder converts to ``thinking.type=enabled``.

    UAG levels are minimal|low|medium|high|xhigh; Anthropic effort levels are
    low|medium|high|max. llmcapa determines which controls the model supports.
    """

    e = (effort or "").strip().lower()
    if not e:
        return None

    supports_effort = _claude_supports_effort(model_name)
    supports_manual_budget = (
        not supports_effort and _claude_supports_manual_thinking_budget(model_name)
    )

    # Older models such as Claude Haiku 4.5 support manual thinking budgets,
    # not output_config.effort. Return an internal effort hint; the request
    # builder translates it to thinking.type=enabled + budget_tokens.
    if supports_manual_budget:
        if e in ("minimal", "low"):
            return {"effort": "low"}
        if e == "medium":
            return {"effort": "medium"}
        if e in ("high", "xhigh", "max"):
            return {"effort": "high"}
        return None

    # If the model supports neither effort nor manual budget thinking, omit it.
    if not supports_effort:
        return None

    # Map UAG levels (minimal|low|medium|high|xhigh) to Anthropic levels
    # (low|medium|high|xhigh|max). Pass xhigh through only where supported.
    if e in ("minimal", "low"):
        return {"effort": "low"}
    if e == "medium":
        return {"effort": "medium"}
    if e == "high":
        return {"effort": "high"}
    if e == "xhigh":
        if _claude_supports_xhigh_effort(model_name):
            return {"effort": "xhigh"}
        if _claude_supports_max_effort(model_name):
            return {"effort": "max"}
        return {"effort": "high"}
    if e == "max":
        if _claude_supports_max_effort(model_name):
            return {"effort": "max"}
        return {"effort": "high"}
    return None


def _claude_adaptive_thinking_param(provider: str) -> dict[str, Any]:
    """Build thinking={"type": "adaptive"} for the request.

    Claude 5+ defaults to display="omitted" (empty thinking text). Request the
    summarized form on the direct Anthropic route so reasoning can be shown.
    Compatible gateways may reject the extra field, so it is not sent there.
    """

    param: dict[str, Any] = {"type": "adaptive"}
    if provider == "claude":
        param["display"] = "summarized"
    return param


def _claude_stable_cache_control() -> dict[str, Any]:
    """Build the cache_control directive for the stable Claude breakpoints.

    The directive goes on the last non-deferred tool definition and the
    system block. Both layers share the 1-hour cache by default: with
    server-side tool search the tool definitions are sent as one fixed
    set, so the prefix is stable, and the longer lifetime covers pauses
    over 5 minutes in interactive sessions. The layers must share one
    TTL because a longer-TTL breakpoint may not follow a shorter one.
    UAGENT_CLAUDE_CACHE_TTL="5m" selects the 5-minute ephemeral cache
    instead; any other value keeps the 1-hour default. The top-level
    automatic breakpoint stays at the 5-minute default.
    """

    directive: dict[str, Any] = {"type": "ephemeral"}
    if (env_get("UAGENT_CLAUDE_CACHE_TTL") or "").strip().lower() != "5m":
        directive["ttl"] = "1h"
    return directive


_CLAUDE_COMPACTION_BETA = "compact-2026-09-04"


def _claude_compaction_model_version(
    model_name: str,
) -> tuple[str, int | None, int | None]:
    """(family, major, minor) parsed for the compaction support check.

    Unlike ``_parse_claude_model``, date suffixes (``-20250929``) are
    not mistaken for a minor version, and the mythos family is
    recognized. Version numbers are read from after the family keyword
    (family-first IDs), falling back to before it (version-first IDs).
    """

    name = (model_name or "").lower()
    family = ""
    family_at = -1
    for keyword in ("fable", "mythos", "opus", "sonnet", "haiku"):
        at = name.find(keyword)
        if at >= 0:
            family, family_at = keyword, at
            break
    if not family:
        return "", None, None
    groups = [
        (m.start(), int(m.group()))
        for m in re.finditer(r"\d+", name)
        if len(m.group()) < 8
    ]
    after = [value for pos, value in groups if pos > family_at]
    before = [value for pos, value in groups if pos < family_at]
    version = after if after else before
    major = version[0] if version else None
    minor = version[1] if len(version) > 1 else None
    return family, major, minor


def _claude_supports_on_demand_compaction(model_name: str) -> bool:
    """Whether the model supports Anthropic on-demand compaction.

    llmcapa decides when it knows the model (``server_compaction_forms``
    contains ``"on_demand"``). For a model llmcapa has no compaction
    data for, the model-name rule below keeps today's behavior.
    """

    from ..llmcapa_util import server_compaction_forms

    forms = server_compaction_forms(model_name, "claude")
    if forms is not None:
        return "on_demand" in forms
    return _claude_on_demand_compaction_by_name(model_name)


def _claude_on_demand_compaction_by_name(model_name: str) -> bool:
    """Fallback for models llmcapa does not know.

    Model list per the compaction documentation (beta
    ``compact-2026-09-04``): Fable 5+, Mythos 5+ (including Preview),
    Opus 4.6+ / 5+, Sonnet 4.6+ / 5+, Haiku 5.5+. Unknown shapes fail
    closed.
    """

    family, major, minor = _claude_compaction_model_version(model_name)
    if family in {"fable", "mythos"}:
        if major is not None:
            return major >= 5
        return "preview" in (model_name or "").lower()
    if family in {"opus", "sonnet"}:
        return (major or 0) > 4 or (major == 4 and (minor or 0) >= 6)
    if family == "haiku":
        return (major or 0) > 5 or (major == 5 and (minor or 0) >= 5)
    return False


def _claude_server_compaction_enabled() -> bool:
    """Server compaction is on unless UAGENT_CLAUDE_SERVER_COMPACTION opts out."""

    raw = (env_get("UAGENT_CLAUDE_SERVER_COMPACTION") or "").strip().lower()
    return raw not in {"off", "0", "false", "no"}


def _claude_compaction_idle_seconds() -> float:
    """Idle gap that must pass before a resume may compact (default 10 min)."""

    raw = (env_get("UAGENT_CLAUDE_COMPACTION_IDLE_MIN") or "").strip()
    try:
        minutes = float(raw) if raw else 10.0
    except ValueError:
        minutes = 10.0
    return max(0.0, minutes) * 60.0


def _claude_compaction_min_tokens() -> int:
    """Estimated history size a compaction must save to be worth its call."""

    raw = (env_get("UAGENT_CLAUDE_COMPACTION_MIN_TOKENS") or "").strip()
    try:
        value = int(raw) if raw else 50000
    except ValueError:
        value = 50000
    return max(0, value)


def _claude_messages_fingerprint(messages: list[dict[str, Any]]) -> str:
    """Stable hash of a converted-message prefix (compaction bookkeeping)."""

    payload = json.dumps(messages, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _claude_messages_token_estimate(messages: list[dict[str, Any]]) -> int:
    """Rough token estimate for the compaction trigger (JSON size / 3)."""

    try:
        size = len(json.dumps(messages, ensure_ascii=False, default=str))
    except Exception:
        size = 0
    return size // 3


def _claude_compaction_session_id(core: Any) -> str:
    if core is None:
        return ""
    return str(
        getattr(core, "_session_store_active_id", None)
        or getattr(core, "session_id", None)
        or ""
    )


def _claude_compaction_load(core: Any) -> dict[str, Any] | None:
    """Load the session's compaction state (core memo, else the store)."""

    if core is None:
        return None
    session_id = _claude_compaction_session_id(core)
    memo = getattr(core, "_claude_compaction_memo", None)
    if isinstance(memo, dict) and session_id and memo.get("session_id") == session_id:
        return memo.get("state")
    store = getattr(core, "session_store", None)
    if store is None or not session_id:
        return None
    state = None
    try:
        state = store.get_claude_compaction_state(session_id)
    except Exception:
        state = None
    try:
        core._claude_compaction_memo = {
            "session_id": session_id,
            "state": state,
        }
    except (AttributeError, TypeError):
        pass
    return state


def _claude_compaction_save(core: Any, state: dict[str, Any] | None) -> None:
    """Persist compaction state (core memo, and the store when available)."""

    if core is None:
        return
    session_id = _claude_compaction_session_id(core)
    try:
        core._claude_compaction_memo = {
            "session_id": session_id,
            "state": state,
        }
    except (AttributeError, TypeError):
        pass
    store = getattr(core, "session_store", None)
    if store is None or not session_id:
        return
    try:
        store.save_claude_compaction_state(
            session_id,
            block=(state or {}).get("block"),
            prefix_sha256=str((state or {}).get("prefix_sha256") or ""),
            prefix_count=int((state or {}).get("prefix_count") or 0),
            last_turn_at=float((state or {}).get("last_turn_at") or 0.0),
        )
    except Exception:
        pass


def _claude_compaction_block_has_summary(block: Any) -> bool:
    """Whether a compaction block actually carries a summary.

    When the summarization produces nothing, the API can still return
    a compaction block with ``content: null``; the SDK documents those
    blocks as no-ops. Adopting one would drop the whole summarized
    prefix with no replacement summary, so only a block with non-empty
    text content counts.
    """

    return (
        isinstance(block, dict)
        and block.get("type") == "compaction"
        and isinstance(block.get("content"), str)
        and bool(block["content"].strip())
    )


def _claude_active_skill_messages_in(
    messages: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Active skill activations among the messages a compaction block replaces.

    An explicitly invoked skill (``:skills``, default ``user`` injection) is
    a user message; when the compaction block covers it, it is re-sent
    right after the block so the skill's instructions stay verbatim while
    the skill is active. Recognized by text, since the converted messages
    carry no ``_uagent_skill`` record.
    """
    try:
        from ..tools.skill_history import active_skill_message_contents

        texts = set(active_skill_message_contents())
    except Exception:
        return []
    if not texts:
        return []
    # Converting to Anthropic messages merges consecutive user messages
    # into one message whose content keeps one text block per source
    # message (e.g. a ``:skills clear`` note followed by a new
    # activation), so compare block by block and re-send only the
    # activation's own block.
    found: list[dict[str, Any]] = []
    for message in messages:
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, str):
            if content in texts:
                found.append({"role": "user", "content": content})
            continue
        if not isinstance(content, list):
            continue
        blocks = [
            copy.deepcopy(block)
            for block in content
            if isinstance(block, dict)
            and block.get("type") == "text"
            and str(block.get("text") or "") in texts
        ]
        if blocks:
            found.append({"role": "user", "content": blocks})
    return found


def _claude_compaction_block_message(
    block: dict[str, Any],
) -> dict[str, Any]:
    """Wrap a stored compaction block as the first request message.

    The block itself is sent verbatim; only the request-side
    ``cache_control`` is added, which places a 5-minute breakpoint
    right after the summary.
    """

    return {
        "role": "assistant",
        "content": [{**copy.deepcopy(block), "cache_control": {"type": "ephemeral"}}],
    }


def _merge_usage_totals(
    base: dict[str, Any], extra: dict[str, Any] | None
) -> dict[str, Any]:
    """Add one response's normalized usage totals into another's.

    Used to fold the compaction request's usage into the turn's
    published usage snapshot: the summarization call is billed like
    any other request, so leaving it out would understate consumption
    precisely for the large histories that trigger compaction.
    """

    if not extra:
        return base
    merged = dict(base)
    for key in (
        "input_tokens",
        "output_tokens",
        "cache_read_input_tokens",
        "cache_write_input_tokens",
    ):
        if key in extra:
            merged[key] = int(merged.get(key, 0)) + int(extra[key])
    if "input_tokens" in merged and "output_tokens" in merged:
        merged["total_tokens"] = merged["input_tokens"] + merged["output_tokens"]
    return merged


def _request_claude_compaction_block(
    client: Any,
    *,
    model_name: str,
    history_messages: list[dict[str, Any]],
    system_blocks: list[dict[str, Any]],
    anthropic_tools: list[dict[str, Any]],
    max_tokens: int,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Ask Anthropic to summarize ``history_messages`` server-side.

    Returns ``(block, usage)``: the verbatim compaction block and the
    summarization call's normalized usage totals. The block is None
    when no summary was produced (any error, or a stop_reason other
    than "compaction"): the caller then proceeds with the full
    history. The request sends the conversation's own system prompt
    and tools, as the API expects, and omits the fields a
    summarization call rejects (output_config, temperature, top-level
    cache_control).
    """

    kwargs: dict[str, Any] = {
        "model": model_name,
        "max_tokens": max_tokens,
        "messages": history_messages,
        "extra_headers": {"anthropic-beta": _CLAUDE_COMPACTION_BETA},
    }
    if system_blocks:
        kwargs["system"] = system_blocks
    if anthropic_tools:
        kwargs["tools"] = anthropic_tools
    if _messages_create_accepts(client, "compaction"):
        kwargs["compaction"] = {"type": "summarize"}
    else:
        kwargs["extra_body"] = {"compaction": {"type": "summarize"}}
    try:
        response = client.messages.create(**kwargs)
    except Exception:
        return None, {}
    if getattr(response, "stop_reason", None) != "compaction":
        return None, {}
    for block in getattr(response, "content", None) or []:
        block_dict = _anthropic_block_to_dict(block)
        if _claude_compaction_block_has_summary(block_dict):
            from ..runtime.telemetry import anthropic_usage_to_dict

            return block_dict, anthropic_usage_to_dict(getattr(response, "usage", None))
    return None, {}


def _messages_create_accepts(client: Any, name: str) -> bool:
    """True if ``client.messages.create`` accepts the keyword ``name``.

    anthropic 2.x removed temperature/top_p/top_k from the SDK. Unknown
    signatures (mocks, wrappers) are treated as accepting everything.
    """
    try:
        import inspect

        params = inspect.signature(client.messages.create).parameters
    except (AttributeError, TypeError, ValueError):
        return True
    if name in params:
        return True
    return any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())


def _claude_rejects_sampling_params(model_name: str) -> bool:
    """Claude 5+ / Fable reject temperature (API 2026-10-21 and later)."""

    fam, major, _minor = _parse_claude_model(model_name)
    return fam == "fable" or (major is not None and major >= 5)


# Claude's PDF limits apply to the whole request (docs: PDF support,
# "Both limits are on the entire request payload"): at most 600 pages
# (100 below a 1M-token context), and a platform-dependent request size.
# The page budget is attachment_routing.pdf_page_limit (100 unless
# UAGENT_ATTACHMENT_NATIVE_MAX_PAGES raises it up to the model's limit),
# the same value that caps one file; across the conversation the adapter
# keeps the newest PDFs within the budgets.
_REQUEST_PDF_BYTE_BUDGET = 24 * 1024 * 1024


def _pdf_attachment_data(att: Any) -> tuple[str, int] | None:
    from ..attachment_routing import pdf_attachment_data

    return pdf_attachment_data(att)


def _request_pdf_allowance(
    messages: list[dict[str, Any]], model_name: str = ""
) -> set[int]:
    """ids of the PDF attachments that fit this request's budgets."""
    from ..attachment_routing import request_pdf_allowance_for

    return request_pdf_allowance_for(messages, "claude", model_name)


def _attachment_document_blocks(
    message: dict[str, Any], allowed: set[int] | None = None
) -> list[dict[str, Any]]:
    """``document`` blocks for the message's natively routed PDF attachments.

    ``allowed`` (from :func:`_request_pdf_allowance`) limits them to the
    request's budgets; without it every qualifying PDF is included.
    """
    blocks: list[dict[str, Any]] = []
    for att in message.get("attachments") or []:
        found = _pdf_attachment_data(att)
        if found is None or (allowed is not None and id(att) not in allowed):
            continue
        blocks.append(
            {
                "type": "document",
                "source": {
                    "type": "base64",
                    "media_type": "application/pdf",
                    "data": found[0],
                },
            }
        )
    return blocks


def claude_chat_with_tools(
    client: Any,
    model_name: str,
    messages: list[dict[str, Any]],
    *,
    provider: str = "claude",
    output_config: Optional[dict[str, Any]] = None,
    on_output_config_info: Optional[Any] = None,
    on_output_config_fallback: Optional[Any] = None,
    send_tools: bool = True,
    core: Any = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Anthropic Messages API compatible routeで tool_calls 付き応答を生成する。

    OpenAI 形式の messages を Anthropic 形式に変換してからリクエストする。

    Returns:
        assistant_text: アシスタントのテキスト応答
        tool_calls_list: OpenAI 互換の tool_calls リスト
    """

    try:
        from anthropic import Anthropic  # lazy
    except ImportError:
        Anthropic = None
    if Anthropic is None:
        raise RuntimeError(_("anthropic package is not installed."))
    if core is not None:
        try:
            core._last_claude_content_blocks = None
        except (AttributeError, TypeError):
            pass

    from ..runtime.tool_discovery import (
        MANAGEMENT_TOOL_NAMES,
        anthropic_messages_tool_search_variant,
        deepseek_messages_tool_search_enabled,
    )

    tool_search_variant = (
        anthropic_messages_tool_search_variant(provider, model_name)
        if send_tools
        else None
    )
    deepseek_client_tool_search = (
        deepseek_messages_tool_search_enabled(provider, model_name)
        if send_tools
        else False
    )
    messages_tool_search_active = bool(
        tool_search_variant is not None or deepseek_client_tool_search
    )
    tool_catalog_call_ids = {
        str(tool_call.get("id") or "")
        for message in messages
        if isinstance(message, dict) and message.get("role") == "assistant"
        for tool_call in (message.get("tool_calls") or [])
        if isinstance(tool_call, dict)
        and str(((tool_call.get("function") or {}).get("name") or "")) == "tool_catalog"
        and str(tool_call.get("id") or "")
    }
    has_prior_server_search = any(
        isinstance(message, dict)
        and message.get("role") == "assistant"
        and isinstance(message.get("_anthropic_content_blocks"), list)
        and any(
            isinstance(block, dict)
            and block.get("type") in {"server_tool_use", "tool_search_tool_result"}
            for block in message["_anthropic_content_blocks"]
        )
        for message in messages
    )

    anthropic_messages: list[dict[str, Any]] = []
    system_content = ""
    pdf_allowed = _request_pdf_allowance(messages, model_name)

    # OpenAI 形式のメッセージ履歴を Anthropic 形式に変換
    # - System は system パラメータへ
    # - User/Tool -> User role (Tool は tool_result ブロック)
    # - Assistant -> Assistant role (tool_calls は tool_use ブロック)
    # - 同一ロールの連続は 1 つのメッセージに結合する

    for m in messages:
        role = m.get("role")
        content = m.get("content") or ""

        if role == "system":
            system_content += content + "\n"
            continue

        new_role = None
        new_content_blocks: list[dict[str, Any]] = []

        if role == "user":
            new_role = "user"
            # PDFs the shared attachment routing sends natively ride the
            # message's ``attachments`` with a data URL; Claude takes them
            # as document blocks, placed before the text.
            new_content_blocks.extend(_attachment_document_blocks(m, pdf_allowed))
            if isinstance(content, str):
                new_content_blocks.append({"type": "text", "text": content})
            elif isinstance(content, list):
                for item in content:
                    if not isinstance(item, dict):
                        continue
                    item_type = item.get("type")
                    if item_type == "text":
                        new_content_blocks.append(
                            {"type": "text", "text": item.get("text", "")}
                        )
                    elif item_type == "image_url":
                        img_url_obj = item.get("image_url") or {}
                        url = img_url_obj.get("url") or ""
                        if url.startswith("data:"):
                            try:
                                header, data = url.split(",", 1)
                                mime_type = header.split(";")[0].split(":")[1]
                                new_content_blocks.append(
                                    {
                                        "type": "image",
                                        "source": {
                                            "type": "base64",
                                            "media_type": mime_type,
                                            "data": data,
                                        },
                                    }
                                )
                            except Exception:
                                pass
                        else:
                            new_content_blocks.append(
                                {"type": "text", "text": f"[Image URL: {url}]"}
                            )

        elif role == "assistant":
            new_role = "assistant"
            native_blocks = m.get("_anthropic_content_blocks")
            if (
                isinstance(native_blocks, list)
                and native_blocks
                and all(isinstance(block, dict) for block in native_blocks)
                and (
                    messages_tool_search_active
                    or (provider == "claude" and _has_reasoning_blocks(native_blocks))
                )
            ):
                # Messages endpoints require native blocks (including provider
                # deferred-load state and signed thinking blocks) to be
                # replayed unchanged during tool-use turns.
                new_content_blocks.extend(copy.deepcopy(native_blocks))
            else:
                if content:
                    new_content_blocks.append({"type": "text", "text": content})

                tool_calls = m.get("tool_calls", [])
                for tc in tool_calls:
                    fn = tc.get("function", {})
                    t_name = fn.get("name", "")
                    t_args = fn.get("arguments", "{}")
                    t_id = tc.get("id")
                    try:
                        t_input = json.loads(t_args)
                    except Exception:
                        t_input = {}
                    member = tc.get("computer_member_tool")
                    if tc.get("computer_toolset_name") == "computer" and member:
                        original_member_input = tc.get("computer_member_input")
                        if isinstance(original_member_input, dict):
                            t_input = dict(original_member_input)
                        elif isinstance(t_input, dict):
                            t_input = dict(t_input)
                            t_input.pop("action", None)
                        new_content_blocks.append(
                            {
                                "type": "tool_use",
                                "id": t_id,
                                "name": str(member),
                                "toolset_name": "computer",
                                "input": t_input,
                            }
                        )
                    else:
                        new_content_blocks.append(
                            {
                                "type": "tool_use",
                                "id": t_id,
                                "name": t_name,
                                "input": t_input,
                            }
                        )

        elif role == "tool":
            new_role = "user"
            result_content: Any = content
            try:
                result_json = json.loads(content) if isinstance(content, str) else {}
                screenshot_data = result_json.get("screenshot_data")
                if screenshot_data:
                    result_content = [
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": result_json.get(
                                    "screenshot_media_type", "image/png"
                                ),
                                "data": screenshot_data,
                            },
                        }
                    ]
                    if result_json.get("error"):
                        result_content.append(
                            {"type": "text", "text": result_json["error"]}
                        )
            except Exception:
                pass
            member = m.get("computer_member_tool")
            if m.get("computer_toolset_name") == "computer" and member:
                try:
                    result_json = (
                        json.loads(content) if isinstance(content, str) else {}
                    )
                except Exception:
                    result_json = {}
                if not isinstance(result_json, dict):
                    result_json = {}
                screenshot_data = result_json.get("screenshot_data")
                succeeded = bool(result_json.get("success"))
                result_error = str(result_json.get("error") or "Computer action failed")
                result_blocks: list[dict[str, Any]] = []
                if not succeeded:
                    result_blocks.append({"type": "text", "text": result_error})
                elif member == "screenshot":
                    if screenshot_data:
                        result_blocks.append(
                            {
                                "type": "image",
                                "source": {
                                    "type": "base64",
                                    "media_type": result_json.get(
                                        "screenshot_media_type", "image/png"
                                    ),
                                    "data": screenshot_data,
                                },
                            }
                        )
                    else:
                        succeeded = False
                        result_blocks.append(
                            {
                                "type": "text",
                                "text": "Error: failed to capture screenshot.",
                            }
                        )
                else:
                    result_blocks.append({"type": "text", "text": "OK"})
                    is_last_batch_member = (
                        m.get("computer_batch_index") is not None
                        and m.get("computer_batch_size") is not None
                        and int(m["computer_batch_index"]) + 1
                        == int(m["computer_batch_size"])
                    )
                    if is_last_batch_member and screenshot_data:
                        result_blocks.append(
                            {
                                "type": "image",
                                "source": {
                                    "type": "base64",
                                    "media_type": result_json.get(
                                        "screenshot_media_type", "image/png"
                                    ),
                                    "data": screenshot_data,
                                },
                            }
                        )
                new_content_blocks.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": m.get("tool_call_id"),
                        "toolset_name": "computer",
                        "content": result_blocks,
                        "is_error": not succeeded,
                    }
                )
            else:
                if (
                    deepseek_client_tool_search
                    and str(m.get("tool_call_id") or "") in tool_catalog_call_ids
                    and isinstance(result_content, str)
                ):
                    try:
                        catalog_result = json.loads(result_content)
                    except Exception:
                        catalog_result = None
                    # tool_catalog now returns the standard envelope:
                    # the catalog rows live in the payload ("d"), not at
                    # the top level (legacy results used "data" or the
                    # top level itself).
                    catalog_payload = catalog_result
                    if isinstance(catalog_result, dict):
                        for _payload_key in ("d", "data"):
                            _payload = catalog_result.get(_payload_key)
                            if isinstance(_payload, dict):
                                catalog_payload = _payload
                                break
                    rows = (
                        catalog_payload.get("tools")
                        if isinstance(catalog_payload, dict)
                        else None
                    )
                    declared_names = {
                        str((spec.get("function") or {}).get("name") or "")
                        for spec in (tools.get_tool_specs() or [])
                        if isinstance(spec, dict)
                        and isinstance(spec.get("function"), dict)
                    }
                    references = [
                        {
                            "type": "tool_reference",
                            "tool_name": str(row.get("name") or ""),
                        }
                        for row in (rows or [])
                        if isinstance(row, dict)
                        and str(row.get("name") or "") in declared_names
                    ]
                    if references:
                        result_content = references + [
                            {"type": "text", "text": "Continue."}
                        ]
                new_content_blocks.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": m.get("tool_call_id"),
                        "content": result_content,
                    }
                )

        if new_role:
            if anthropic_messages and anthropic_messages[-1]["role"] == new_role:
                # 直前のメッセージと同じロールなら結合 (content は常に list)
                anthropic_messages[-1]["content"].extend(new_content_blocks)
            else:
                # 新規メッセージ
                anthropic_messages.append(
                    {"role": new_role, "content": new_content_blocks}
                )

    # Messages API: tool_result blocks must come first in a user message.
    # Merging consecutive same-role messages can place text before them.
    for _msg in anthropic_messages:
        if _msg.get("role") != "user" or not isinstance(_msg.get("content"), list):
            continue
        _blocks = _msg["content"]
        _results = [
            b for b in _blocks if isinstance(b, dict) and b.get("type") == "tool_result"
        ]
        if _results and len(_results) != len(_blocks):
            _msg["content"] = _results + [
                b
                for b in _blocks
                if not (isinstance(b, dict) and b.get("type") == "tool_result")
            ]

    anthropic_tools = []
    native_tool = None
    if send_tools:
        context_tool_specs = getattr(core, "context_tool_specs", None)
        _tool_specs_iter = list(
            context_tool_specs
            if context_tool_specs is not None
            else (tools.get_tool_specs() or [])
        )
        if messages_tool_search_active:
            # Native server search and DeepSeek's client-side reference loading
            # both require the complete execution-policy-filtered inventory.
            _tool_specs_iter = list(tools.get_tool_specs() or [])
        from ..runtime.execution_broker import (
            computer_use_allowed,
            is_computer_use_tool_spec,
        )

        _computer_use_allowed = computer_use_allowed()
        if not _computer_use_allowed:
            _tool_specs_iter = [
                spec for spec in _tool_specs_iter if not is_computer_use_tool_spec(spec)
            ]
        native_tool = (
            getattr(core, "computer_use_native_tool", None)
            if core is not None and _computer_use_allowed
            else None
        )
        native_toolset_active = (
            isinstance(native_tool, dict)
            and native_tool.get("type") == "computer_toolset_20260801"
        )
        if (
            core is not None
            and _computer_use_allowed
            and getattr(core, "computer_use_runtime", None) is not None
            and not native_toolset_active
        ):
            from ..computer_use.native import local_computer_tool_spec

            if not any(
                (spec.get("function", {}).get("name") == "computer")
                for spec in _tool_specs_iter
                if isinstance(spec, dict)
            ):
                _tool_specs_iter.append(local_computer_tool_spec())
    else:
        _tool_specs_iter = []
    unfiltered_tool_specs = _tool_specs_iter
    if tool_search_variant is not None:
        # Native server-side search replaces the local catalog/load bootstrap.
        # Do not expose those management tools as searchable callable tools.
        _tool_specs_iter = [
            spec
            for spec in _tool_specs_iter
            if str((spec.get("function") or {}).get("name") or "")
            not in MANAGEMENT_TOOL_NAMES
        ]
    if (
        (
            getattr(core, "computer_use_runtime", None) is None
            or (
                isinstance(native_tool, dict)
                and native_tool.get("type") == "computer_toolset_20260801"
            )
        )
        and native_tool
        and isinstance(native_tool, dict)
    ):
        # Native tools use Anthropic's top-level tool shape, not JSON Schema.
        anthropic_tools.append(dict(native_tool))

    function_tool_names = [
        str(spec.get("function", {}).get("name") or "")
        for spec in _tool_specs_iter
        if isinstance(spec, dict) and isinstance(spec.get("function"), dict)
    ]
    eager_tool_names: set[str] = set()
    if tool_search_variant is not None:
        eager_tool_names = {
            name for name in _ANTHROPIC_EAGER_TOOL_NAMES if name in function_tool_names
        }
        # Keep a small direct-call surface even when this environment has
        # different built-ins loaded than the usual CLI set.
        for name in function_tool_names:
            if len(eager_tool_names) >= min(3, len(function_tool_names)):
                break
            eager_tool_names.add(name)
        if not has_prior_server_search and not any(
            name not in eager_tool_names for name in function_tool_names
        ):
            tool_search_variant = None
            messages_tool_search_active = False
            # Once native search is abandoned, use the catalog bootstrap rather
            # than exposing the full inventory directly.
            _tool_specs_iter = [
                spec
                for spec in unfiltered_tool_specs
                if str((spec.get("function") or {}).get("name") or "")
                in MANAGEMENT_TOOL_NAMES
            ]
            function_tool_names = [
                str(spec.get("function", {}).get("name") or "")
                for spec in _tool_specs_iter
                if isinstance(spec, dict) and isinstance(spec.get("function"), dict)
            ]
            eager_tool_names = set()
    elif deepseek_client_tool_search:
        from ..runtime.tool_discovery import MANAGEMENT_TOOL_NAMES

        eager_tool_names = {
            name
            for name in (
                *MANAGEMENT_TOOL_NAMES,
                "human_ask",
                *_ANTHROPIC_EAGER_TOOL_NAMES,
            )
            if name in function_tool_names
        }
        # DeepSeek's client-side Messages protocol needs a callable catalog
        # tool whose result UAG converts to tool_reference blocks.
        can_defer = "tool_catalog" in eager_tool_names and any(
            name not in eager_tool_names for name in function_tool_names
        )
        if not can_defer:
            deepseek_client_tool_search = False
            messages_tool_search_active = tool_search_variant is not None
            eager_tool_names = set()

    if tool_search_variant is not None:
        anthropic_tools.append(
            {
                "type": f"tool_search_tool_{tool_search_variant}_20251119",
                "name": f"tool_search_tool_{tool_search_variant}",
            }
        )

    last_breakpoint_tool: dict[str, Any] | None = None
    for spec in _tool_specs_iter:
        fn = spec.get("function", {})
        name = fn.get("name", "")
        desc = fn.get("description", "")
        params = fn.get("parameters", {})
        anthropic_tool = {
            "name": name,
            "description": desc,
            "input_schema": params,
        }
        if "input_examples" in fn:
            anthropic_tool["input_examples"] = fn["input_examples"]
        if fn.get("strict") is not None:
            anthropic_tool["strict"] = fn["strict"]
        # Client-declared tools (a hosted run's own tools) are
        # always loaded: they are never deferred to tool search.
        from ..runtime.identity_context import EXTERNAL_TOOL_PREFIX

        deferred = (
            messages_tool_search_active
            and name not in eager_tool_names
            and not name.startswith(EXTERNAL_TOOL_PREFIX)
        )
        if deferred:
            anthropic_tool["defer_loading"] = True
        anthropic_tools.append(anthropic_tool)
        if not deferred:
            # A cache_control on a deferred tool is rejected by the API
            # when tool search is active, so the breakpoint tracks the
            # last non-deferred tool instead.
            last_breakpoint_tool = anthropic_tool

    # Anthropic prompt-cache directives are provider-specific. Compatible
    # gateways use their own cache policy and may reject this extension.
    # The stable breakpoints are the last non-deferred regular
    # (client-side) tool definition and the system block; the tool_search
    # server tool and the native computer tool never carry one. Each uses
    # the TTL selected by UAGENT_CLAUDE_CACHE_TTL (see
    # _claude_stable_cache_control).
    if provider == "claude" and last_breakpoint_tool is not None:
        last_breakpoint_tool["cache_control"] = _claude_stable_cache_control()
    system_blocks = []
    if system_content.strip():
        system_block = {"type": "text", "text": system_content.strip()}
        if provider == "claude":
            system_block["cache_control"] = _claude_stable_cache_control()
        system_blocks.append(system_block)

    # Normalize output_config (best-effort)
    out_cfg = None
    if isinstance(output_config, dict) and output_config:
        out_cfg = output_config

    # Resolve temperature: UAGENT_CLAUDE_TEMPERATURE, then UAGENT_TEMPERATURE.
    # Only set when explicitly configured (thinking mode may force omit later).
    claude_temp = None
    temp_env = (
        env_get("UAGENT_CLAUDE_TEMPERATURE") or env_get("UAGENT_TEMPERATURE") or ""
    ).strip()
    if temp_env:
        try:
            claude_temp = float(temp_env)
        except ValueError:
            pass

    # Parse both family-first IDs (claude-haiku-4-5) and version-first IDs
    # (claude-3-7-sonnet) so modern-model behavior applies to every family.
    model_family, major, minor = _parse_claude_model(model_name)
    is_modern_claude = bool(
        (major is not None and major >= 4)
        or (major == 3 and minor is not None and minor >= 7)
        or re.search(r"3[\.-][7-9]", model_name)
        or re.search(r"claude-[4-9]", model_name)
        or model_family == "fable"
        or "fable" in model_name.lower()
    )

    # Preserve the model/thinking default while applying the shared verbosity
    # budget and treating explicit token settings as ceilings when verbosity is on.
    default_max_tokens = 8192 if is_modern_claude or out_cfg is not None else 4096
    try:
        from uagent.llmcapa_util import current_provider, resolve_max_output_tokens

        max_tokens = resolve_max_output_tokens(
            model_name,
            current_provider() or "claude",
            default=default_max_tokens,
        )
    except Exception:
        max_tokens = default_max_tokens
    if max_tokens is None:
        max_tokens = default_max_tokens

    # Resolve thinking parameter for modern Claude models (Claude 3.7+, Claude 4+, Fable 5+)
    thinking_param = None
    use_adaptive_thinking = False
    if (
        is_modern_claude
        and out_cfg is not None
        and _claude_requires_adaptive_thinking(model_name)
    ):
        # Newer models (Fable 5+ / Claude 5+) reject thinking.type=enabled.
        # Send thinking.type=adaptive and keep output_config.effort.
        use_adaptive_thinking = True
        thinking_param: dict[str, Any] = _claude_adaptive_thinking_param(provider)
        claude_temp = None
    elif is_modern_claude and out_cfg is not None:
        eff = out_cfg.get("effort", "medium")
        # Map effort to budget_tokens
        budget = 4096
        if eff == "low":
            budget = 1024
        elif eff == "medium":
            budget = 4096
        elif eff in ("high", "max"):
            budget = 6144

        # Anthropic requires max_tokens > thinking.budget_tokens.
        # If UAGENT_MAX_TOKENS is set too small, shrink the budget; if it
        # cannot be at least 1024 (API minimum), disable thinking entirely.
        if max_tokens <= budget:
            budget = max_tokens - 1024

        if budget >= 1024:
            thinking_param = {"type": "enabled", "budget_tokens": budget}
            # When thinking is enabled, temperature must be omitted or set to 1.0.
            # We omit it by setting claude_temp to None.
            claude_temp = None

    # Anthropic on-demand server compaction (beta compact-2026-09-04).
    # When a Claude session resumes after a long idle gap with a large
    # history, the history is first replaced by a server-written summary
    # block, so the resumed turn does not rewrite the whole history into
    # the prompt cache at the cache-write rate. A stored block is
    # reapplied on later turns while the converted history still starts
    # with the messages it replaced; when it no longer does (the history
    # was rewritten locally), the block is dropped and the full history
    # is sent. Mid-loop rounds end in tool results and never trigger a
    # new compaction.
    effective_messages = anthropic_messages
    compaction_block_active = False
    compaction_usage: dict[str, Any] = {}
    compaction_state: dict[str, Any] | None = None
    if (
        provider == "claude"
        and core is not None
        and _claude_server_compaction_enabled()
        and _claude_supports_on_demand_compaction(model_name)
    ):
        compaction_state = _claude_compaction_load(core) or {
            "block": None,
            "prefix_sha256": "",
            "prefix_count": 0,
            "last_turn_at": 0.0,
        }
        stored_block = compaction_state.get("block")
        prefix_count = int(compaction_state.get("prefix_count") or 0)
        if (
            _claude_compaction_block_has_summary(stored_block)
            and 0 < prefix_count <= len(anthropic_messages)
            and _claude_messages_fingerprint(anthropic_messages[:prefix_count])
            == str(compaction_state.get("prefix_sha256") or "")
        ):
            effective_messages = (
                [_claude_compaction_block_message(stored_block)]
                + _claude_active_skill_messages_in(anthropic_messages[:prefix_count])
                + anthropic_messages[prefix_count:]
            )
            compaction_block_active = True
        else:
            if stored_block is not None:
                compaction_state = {
                    "block": None,
                    "prefix_sha256": "",
                    "prefix_count": 0,
                    "last_turn_at": float(compaction_state.get("last_turn_at") or 0.0),
                }
                _claude_compaction_save(core, compaction_state)
            last_message = anthropic_messages[-1] if anthropic_messages else None
            history_part = anthropic_messages[:-1]
            last_turn_at = float(compaction_state.get("last_turn_at") or 0.0)
            last_blocks = (
                (last_message or {}).get("content")
                if isinstance(last_message, dict)
                else None
            )
            if (
                history_part
                and isinstance(last_message, dict)
                and last_message.get("role") == "user"
                and isinstance(last_blocks, list)
                and any(
                    isinstance(b, dict) and b.get("type") == "text" for b in last_blocks
                )
                and not any(
                    isinstance(b, dict) and b.get("type") == "tool_result"
                    for b in last_blocks
                )
                and last_turn_at > 0
                and time.time() - last_turn_at >= _claude_compaction_idle_seconds()
                and _claude_messages_token_estimate(history_part)
                >= _claude_compaction_min_tokens()
            ):
                new_block, compaction_usage = _request_claude_compaction_block(
                    client,
                    model_name=model_name,
                    history_messages=history_part,
                    system_blocks=system_blocks,
                    anthropic_tools=anthropic_tools,
                    max_tokens=max_tokens,
                )
                if new_block is not None:
                    compaction_state = {
                        "block": new_block,
                        "prefix_sha256": _claude_messages_fingerprint(history_part),
                        "prefix_count": len(history_part),
                        "last_turn_at": last_turn_at,
                    }
                    _claude_compaction_save(core, compaction_state)
                    effective_messages = (
                        [_claude_compaction_block_message(new_block)]
                        + _claude_active_skill_messages_in(history_part)
                        + [last_message]
                    )
                    compaction_block_active = True
                    try:
                        info_msg = (
                            "[Claude] server compaction: replaced "
                            f"{len(history_part)} history messages with a summary"
                        )
                        if callable(on_output_config_info):
                            on_output_config_info(info_msg)
                        else:
                            print(info_msg)
                    except Exception:
                        pass

    req_kwargs: dict[str, Any] = {
        "model": model_name,
        "max_tokens": max_tokens,
        "messages": effective_messages,
    }
    # If output_config (thinking/effort) is used, temperature must be omitted.
    # Otherwise, only set temperature if explicitly configured.
    if (
        claude_temp is not None
        and out_cfg is None
        and thinking_param is None
        and not _claude_rejects_sampling_params(model_name)
    ):
        req_kwargs["temperature"] = claude_temp

    if system_blocks:
        req_kwargs["system"] = system_blocks
    if anthropic_tools:
        req_kwargs["tools"] = anthropic_tools
    native_headers = (
        getattr(core, "computer_use_native_headers", None) if core is not None else None
    )
    beta_headers = [str(h) for h in (native_headers or []) if str(h)]
    if compaction_block_active and _CLAUDE_COMPACTION_BETA not in beta_headers:
        beta_headers.append(_CLAUDE_COMPACTION_BETA)
    if beta_headers:
        req_kwargs["extra_headers"] = {"anthropic-beta": ",".join(beta_headers)}

    if use_adaptive_thinking and thinking_param is not None:
        req_kwargs["thinking"] = thinking_param
        if out_cfg is not None:
            req_kwargs["output_config"] = out_cfg
        try:
            eff = out_cfg.get("effort") if isinstance(out_cfg, dict) else None
            msg = f"[Claude] using thinking.type=adaptive, output_config.effort: {eff}"
            if callable(on_output_config_info):
                on_output_config_info(msg)
            else:
                print(msg)
        except Exception:
            pass
    elif thinking_param is not None:
        req_kwargs["thinking"] = thinking_param
        try:
            msg = f"[Claude] using thinking.budget_tokens: {thinking_param.get('budget_tokens')}"
            if callable(on_output_config_info):
                on_output_config_info(msg)
            else:
                print(msg)
        except Exception:
            pass
    elif out_cfg is not None:
        # In the legacy budget path, "effort" is only an internal hint and
        # must never be sent as output_config.effort. Keep any independent
        # output_config fields (for example, structured-output format).
        direct_out_cfg = out_cfg
        if is_modern_claude and not use_adaptive_thinking:
            direct_out_cfg = {k: v for k, v in out_cfg.items() if k != "effort"}
        if direct_out_cfg:
            req_kwargs["output_config"] = direct_out_cfg
            try:
                eff = direct_out_cfg.get("effort")
                msg = f"[Claude] using output_config.effort: {eff or direct_out_cfg}"
                if callable(on_output_config_info):
                    on_output_config_info(msg)
                else:
                    print(msg)
            except Exception:
                pass

    # Automatic prompt caching: a single top-level cache_control moves the
    # breakpoint to the last cacheable block each request, so the growing
    # conversation (not only system/tools) is read from cache. Explicit
    # breakpoints on the last tool definition and the system block are kept
    # (max 4 slots). This breakpoint always stays at the 5-minute default:
    # the stable breakpoints may carry the 1-hour TTL, and longer-TTL
    # entries must precede shorter ones.
    if provider == "claude":
        if _messages_create_accepts(client, "cache_control"):
            req_kwargs["cache_control"] = {"type": "ephemeral"}
        else:
            req_kwargs["extra_body"] = {
                **(req_kwargs.get("extra_body") or {}),
                "cache_control": {"type": "ephemeral"},
            }

    if "temperature" in req_kwargs and not _messages_create_accepts(
        client, "temperature"
    ):
        # SDK 2.x / API 2026-10-21 no longer have sampling parameters.
        req_kwargs.pop("temperature", None)

    try:
        response = client.messages.create(**req_kwargs)
    except Exception as e:
        msg = str(e)
        ml = msg.lower()

        # Case C: a stored compaction block was rejected (misplaced,
        # signature invalid, or the beta is unavailable on this route).
        # Drop the block and retry once with the full history.
        if compaction_block_active and "compaction" in ml:
            compaction_block_active = False
            if compaction_state is not None:
                compaction_state = {
                    "block": None,
                    "prefix_sha256": "",
                    "prefix_count": 0,
                    "last_turn_at": float(compaction_state.get("last_turn_at") or 0.0),
                }
                _claude_compaction_save(core, compaction_state)
            req_kwargs["messages"] = anthropic_messages
            remaining_headers = [
                h
                for h in str(
                    (req_kwargs.get("extra_headers") or {}).get("anthropic-beta", "")
                ).split(",")
                if h and h != _CLAUDE_COMPACTION_BETA
            ]
            if remaining_headers:
                req_kwargs["extra_headers"] = {
                    "anthropic-beta": ",".join(remaining_headers)
                }
            else:
                req_kwargs.pop("extra_headers", None)
            try:
                fb_msg = (
                    "[Claude] compaction block rejected; "
                    "retrying with the full history"
                )
                if callable(on_output_config_fallback):
                    on_output_config_fallback(fb_msg)
                else:
                    print(fb_msg)
            except Exception:
                pass
            response = client.messages.create(**req_kwargs)

        # Case 0: top-level cache_control is rejected (for example by a
        # platform without automatic caching). Retry without it.
        elif "cache_control" in ml and (
            "cache_control" in req_kwargs
            or "cache_control" in (req_kwargs.get("extra_body") or {})
        ):
            req_kwargs.pop("cache_control", None)
            extra_body = dict(req_kwargs.get("extra_body") or {})
            extra_body.pop("cache_control", None)
            if extra_body:
                req_kwargs["extra_body"] = extra_body
            else:
                req_kwargs.pop("extra_body", None)
            try:
                if callable(on_output_config_fallback):
                    on_output_config_fallback(
                        "[Claude] "
                        + _(
                            "cache_control rejected; retrying without automatic caching"
                        )
                    )
                else:
                    print(
                        "[Claude] "
                        + _(
                            "cache_control rejected; retrying without automatic caching"
                        )
                    )
            except Exception:
                pass
            response = client.messages.create(**req_kwargs)

        # Case 1: Temperature is rejected/deprecated
        elif "temperature" in ml and "temperature" in req_kwargs:
            try:
                try:
                    if callable(on_output_config_fallback):
                        on_output_config_fallback(
                            "[Claude] "
                            + _("temperature rejected; retrying without temperature")
                        )
                    else:
                        print(
                            "[Claude] "
                            + _("temperature rejected; retrying without temperature")
                        )
                except Exception:
                    pass
                req_kwargs.pop("temperature", None)
                response = client.messages.create(**req_kwargs)
            except Exception as retry_exc:
                retry_msg = str(retry_exc)
                retry_ml = retry_msg.lower()
                if out_cfg is not None and (
                    "output_config" in retry_ml or "output config" in retry_ml
                ):
                    try:
                        req_kwargs.pop("output_config", None)
                        response = client.messages.create(**req_kwargs)
                    except Exception:
                        raise e from retry_exc
                else:
                    raise e from retry_exc

        # Case 1.5: thinking.type "enabled" is not supported (newer models
        # require thinking.type "adaptive" + output_config.effort).
        elif "thinking" in req_kwargs and (
            "thinking.type.enabled" in ml
            or ("thinking.type" in ml and "adaptive" in ml)
        ):
            try:
                # Memoize: this model needs adaptive from the first request next time.
                _ADAPTIVE_THINKING_MODELS.add(model_name)
                fb_msg = "[Claude] " + _(
                    "thinking.type=enabled rejected; "
                    "retrying with thinking.type=adaptive + output_config.effort"
                )
                try:
                    if callable(on_output_config_fallback):
                        on_output_config_fallback(fb_msg)
                    else:
                        print(fb_msg)
                except Exception:
                    pass
                req_kwargs["thinking"] = _claude_adaptive_thinking_param(provider)
                if out_cfg is not None:
                    req_kwargs["output_config"] = out_cfg
                try:
                    response = client.messages.create(**req_kwargs)
                except Exception as retry_exc:
                    retry_ml = str(retry_exc).lower()
                    # If output_config is also rejected, drop it and retry once more.
                    if "output_config" in retry_ml or "output config" in retry_ml:
                        req_kwargs.pop("output_config", None)
                        response = client.messages.create(**req_kwargs)
                    else:
                        raise e from retry_exc
            except Exception as retry_exc:
                raise e from retry_exc

        # Case 1.6: resent (preserved) thinking blocks are rejected.
        # Claude 5.6 preserved thinking refuses signed thinking blocks
        # resent after the tool list or system prompt changed (which
        # tool_load/unload does on the selected-schemas route). Drop
        # only the thinking blocks and retry once, keeping text,
        # tool_use and tool_result blocks intact.
        elif (
            _is_preserved_thinking_rejection(ml)
            and (stripped_messages := _drop_reasoning_blocks(req_kwargs["messages"]))
            is not None
        ):
            try:
                fb_msg = "[Claude] " + _(
                    "preserved thinking rejected; " "retrying without thinking blocks"
                )
                if callable(on_output_config_fallback):
                    on_output_config_fallback(fb_msg)
                else:
                    print(fb_msg)
            except Exception:
                pass
            req_kwargs["messages"] = stripped_messages
            response = client.messages.create(**req_kwargs)

        # Case 2: output_config is rejected
        elif out_cfg is not None and ("output_config" in ml or "output config" in ml):
            try:
                try:
                    if callable(on_output_config_fallback):
                        on_output_config_fallback(
                            "[Claude] "
                            + _(
                                "output_config rejected; retrying without output_config"
                            )
                        )
                    else:
                        print(
                            "[Claude] "
                            + _(
                                "output_config rejected; retrying without output_config"
                            )
                        )
                except Exception:
                    pass
                req_kwargs.pop("output_config", None)
                # If we removed output_config, we can restore temperature if it wasn't rejected
                if claude_temp is not None:
                    req_kwargs["temperature"] = claude_temp
                try:
                    response = client.messages.create(**req_kwargs)
                except Exception as retry_exc:
                    retry_msg = str(retry_exc)
                    retry_ml = retry_msg.lower()
                    if "temperature" in retry_ml:
                        req_kwargs.pop("temperature", None)
                        response = client.messages.create(**req_kwargs)
                    else:
                        raise e from retry_exc
            except Exception as retry_exc:
                raise e from retry_exc
        else:
            raise

    assistant_text = ""
    tool_calls_list: list[dict[str, Any]] = []
    thinking_text = ""
    _thinking_blocks = 0
    _response_blocks = getattr(response, "content", None) or []
    _preserve_reasoning_blocks = (
        provider == "claude"
        and _has_reasoning_blocks(_response_blocks)
        and any(getattr(b, "type", None) == "tool_use" for b in _response_blocks)
    )
    if core is not None and (messages_tool_search_active or _preserve_reasoning_blocks):
        raw_blocks = [
            serialized
            for block in (getattr(response, "content", None) or [])
            if (serialized := _anthropic_block_to_dict(block)) is not None
        ]
        if raw_blocks:
            try:
                core._last_claude_content_blocks = raw_blocks
            except (AttributeError, TypeError):
                pass
    _stop_reason = getattr(response, "stop_reason", None)
    _stop_notice = ""
    if _stop_reason == "max_tokens":
        _stop_notice = _(
            "output truncated (stop_reason=max_tokens); raise UAGENT_MAX_TOKENS"
        )
    elif _stop_reason == "refusal":
        _stop_notice = _("model refused to respond (stop_reason=refusal)")
    elif _stop_reason == "pause_turn":
        _stop_notice = _("turn paused by the server (stop_reason=pause_turn)")
    if _stop_notice:
        try:
            if callable(on_output_config_fallback):
                on_output_config_fallback("[Claude] " + _stop_notice)
            else:
                print("[Claude] " + _stop_notice)
        except Exception:
            pass
    _computer_tool_uses = [
        block
        for block in (getattr(response, "content", None) or [])
        if getattr(block, "type", None) == "tool_use"
        and getattr(block, "toolset_name", None) == "computer"
    ]
    _batch_id = str(
        getattr(response, "id", None) or f"{provider}-messages:{id(response)}"
    )
    _batch_positions = {
        id(block): index for index, block in enumerate(_computer_tool_uses)
    }

    for block in response.content:
        if block.type == "text":
            assistant_text += block.text
        elif block.type == "thinking":
            _t = getattr(block, "thinking", None) or ""
            thinking_text += _t
            # 思考プロセスをコンソールに表示する（空ブロックは見出しを出さない）
            if _t.strip():
                show_reasoning(
                    _t, provider="Claude", is_first=(_thinking_blocks == 0), core=core
                )
                _thinking_blocks += 1
            elif (env_get("UAGENT_DEBUG") or "").strip():
                try:
                    print(f"\n[Claude Thinking] (empty thinking block) raw={block!r}\n")
                except Exception:
                    pass
        elif block.type == "redacted_thinking":
            # 暗号化された思考ブロック（内容は表示不可）
            if (env_get("UAGENT_DEBUG") or "").strip():
                print("\n[Claude Thinking] (redacted_thinking block)\n")
        elif block.type == "tool_use":
            input_payload = block.input if isinstance(block.input, dict) else {}
            tool_call = {
                "id": block.id,
                "type": "function",
                "function": {
                    "name": block.name,
                    "arguments": json.dumps(input_payload),
                },
            }
            if getattr(block, "toolset_name", None) == "computer":
                from ..computer_use.adapters.anthropic import (
                    ANTHROPIC_COMPUTER_MEMBERS,
                    AnthropicComputerAdapter,
                )

                member = str(block.name or "")
                if member not in ANTHROPIC_COMPUTER_MEMBERS:
                    raise ValueError(
                        f"unsupported Anthropic computer toolset member: {member or '<empty>'}"
                    )
                normalized_input = AnthropicComputerAdapter._normalize_member_input(
                    member, input_payload
                )
                tool_call["function"] = {
                    "name": "computer",
                    "arguments": json.dumps(normalized_input),
                }
                batch_index = _batch_positions[id(block)]
                tool_call.update(
                    {
                        "computer_toolset_name": "computer",
                        "computer_member_tool": member,
                        "computer_member_input": dict(input_payload),
                        "computer_batch_id": _batch_id,
                        "computer_batch_index": batch_index,
                        "computer_batch_size": len(_computer_tool_uses),
                    }
                )
            tool_calls_list.append(tool_call)

    # 思考プロセスが検出された場合、assistant_text の先頭に埋め込むことで
    # 上位モジュールや会話履歴に思考プロセスを正しく伝播させる
    if thinking_text:
        assistant_text = f"<thinking>\n{thinking_text}\n</thinking>\n" + assistant_text

    # A refusal carries no text; surface it instead of looping on an empty round.
    if _stop_reason == "refusal" and not assistant_text.strip() and not tool_calls_list:
        assistant_text = "[Claude] " + _stop_notice

    # Preserve the successfully completed API response's usage as a new
    # per-request snapshot. The fallback chat span maps it to standard GenAI
    # attributes; a rejected API attempt never contributes a second count.
    if core is not None:
        from ..runtime.telemetry import anthropic_usage_to_dict

        measured = anthropic_usage_to_dict(getattr(response, "usage", None))
        if compaction_usage:
            # The compaction request is a separate billed call made on
            # this turn's behalf; fold its totals into the snapshot.
            measured = _merge_usage_totals(measured, compaction_usage)
        if (env_get("UAGENT_DEBUG") or "").strip():
            _u = getattr(response, "usage", None)
            try:
                print(
                    "[Claude usage] "
                    f"provider={provider} model={model_name} "
                    f"input={getattr(_u, 'input_tokens', None)} "
                    f"cache_read={getattr(_u, 'cache_read_input_tokens', None)} "
                    f"cache_write={getattr(_u, 'cache_creation_input_tokens', None)} "
                    f"cache_control={'cache_control' in req_kwargs or 'cache_control' in (req_kwargs.get('extra_body') or {})} "
                    f"tools={len(req_kwargs.get('tools') or [])}"
                )
            except Exception:
                pass
        if measured:
            from ..runtime.observability.runtime import response_metadata_snapshot

            measured.update(response_metadata_snapshot(response))
            try:
                core._last_responses_usage = measured
            except (AttributeError, TypeError):
                pass

    if compaction_state is not None:
        # Record the turn time even when nothing compacted: the next
        # resume measures its idle gap from it.
        compaction_state = {**compaction_state, "last_turn_at": time.time()}
        _claude_compaction_save(core, compaction_state)

    return assistant_text, tool_calls_list
