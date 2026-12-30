from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from typing import Any

from . import tools
from .env_utils import env_get
from .tools.context import get_callbacks
from .image_session import build_image_session_message
from .i18n import _
from .providers.llm_gemini import _message_content_text, _sanitize_gemini_parameters
from .providers.gemini_api_mode import gemini_api_mode
from .providers.responses_manager import is_server_side_compaction_enabled

from ._lazy_sdk import gemini_types as _lazy_gemini_types


def _init_gemini_cache(
    *,
    provider: str,
    client: Any,
    depname: str,
    messages: list[dict[str, Any]],
    core: Any = None,
) -> Any:
    from .providers.gemini_cache_mgr import GeminiCacheManager

    cache_mgr = GeminiCacheManager(depname)
    gemini_cache_name = None

    use_cache_env = env_get("UAGENT_GEMINI_CACHE", "1").lower()
    # Resolve the Gemini SDK only for Gemini traffic: every other provider
    # would otherwise pay the ~1s google.genai import for this call.
    gemini_types = (
        _lazy_gemini_types()
        if provider in ("gemini", "vertexai")
        and gemini_api_mode(depname, provider) != "interactions"
        and use_cache_env not in ("0", "false", "no")
        else None
    )
    if gemini_types is not None:
        clear_on_start = env_get("UAGENT_GEMINI_CACHE_CLEAR_ON_START", "1").lower() in (
            "1",
            "true",
        )
        if clear_on_start:
            try:
                cache_mgr.clear_cache(client)
            except Exception:
                pass
        try:
            from .runtime.nested_instructions import without_later_workdir_records
            from .runtime.time_context import with_time_guidance

            # A request with cached content cannot carry a system prompt, so
            # what requests add to it has to be in the cache.
            messages = with_time_guidance(without_later_workdir_records(messages))
            system_instruction = "\n".join(
                [_message_content_text(m) for m in messages if m["role"] == "system"]
            )
            context_tool_specs = getattr(core, "context_tool_specs", None)
            tool_specs = list(
                context_tool_specs
                if context_tool_specs is not None
                else (tools.get_tool_specs() or [])
            )

            if cache_mgr.is_cache_valid(system_instruction, tool_specs):
                gemini_cache_name = cache_mgr.get_cache_name()
            else:
                func_decls = []
                for spec in tool_specs:
                    fn = spec.get("function", {})
                    func_decls.append(
                        gemini_types.FunctionDeclaration(
                            name=fn.get("name"),
                            description=fn.get("description", ""),
                            parameters=_sanitize_gemini_parameters(
                                fn.get("parameters", {})
                            ),
                        )
                    )

                # 繧ｭ繝｣繝・す繝･縺ｫ縺ｯ繧ｷ繧ｹ繝・Β繝励Ο繝ｳ繝励ヨ縺ｮ縺ｿ繧貞性繧√ｋ縲・
                # 繝ｦ繝ｼ繧ｶ繝ｼ縺ｮ蝠上＞縺九￠縺ｯ繝ｪ繧ｯ繧ｨ繧ｹ繝域悽菴・generate_content)縺ｧ騾√ｋ縲・
                cache_initial_msgs = [m for m in messages if m["role"] == "system"]
                gemini_cache_name = cache_mgr.create_cache(
                    client, system_instruction, func_decls, cache_initial_msgs
                )
        except Exception:
            pass

    return cache_mgr, gemini_cache_name


# Token counts of recently counted histories, as (model, message signature) ->
# total. Matching is by content: the round loop counts a fresh copy of the
# history every time, so object identity would never match.
_token_count_cache: dict[tuple[str | None, tuple[int, ...]], int] = {}
_TOKEN_COUNT_CACHE_SIZE = 8


def _count_messages_tokens_fallback(messages: list[dict[str, Any]]) -> int:
    """Fallback token counting using a simple character-based heuristic."""
    total_chars = 0
    for m in messages:
        content = m.get("content")
        if isinstance(content, str):
            total_chars += len(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    total_chars += len(part.get("text", ""))
    return total_chars // 3


def _count_auxiliary_tokens(value: Any, depname: str | None = None) -> int:
    """Count JSON-shaped request data not represented by message content.

    Tool schemas and tool-call fields are sent alongside the conversation, so
    counting only message content can substantially under-report the request.
    This helper is local-only and never calls a provider API.
    """
    try:
        text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    except Exception:
        text = str(value)

    if depname:
        try:
            import llmcapa

            n = llmcapa.count_tokens(text, depname)
            if n is not None:
                return int(n)
        except Exception:
            pass

    return len(text) // 3


def _count_request_extras_tokens(
    messages: list[dict[str, Any]],
    tool_specs: list[dict[str, Any]] | None = None,
    depname: str | None = None,
) -> int:
    """Count non-content message fields and separately supplied tool schemas."""
    total = 0
    for message in messages:
        if not isinstance(message, dict):
            total += _count_auxiliary_tokens(message, depname)
            continue
        # The model-aware message counter already accounts for role framing;
        # only count fields it cannot see through content-only fallbacks.
        extras = {k: v for k, v in message.items() if k not in ("role", "content")}
        if extras:
            total += _count_auxiliary_tokens(extras, depname)
    if tool_specs:
        total += _count_auxiliary_tokens(tool_specs, depname)
    return total


def _message_signature(message: Any) -> int:
    """Hash the parts of one message that affect its token count."""
    if not isinstance(message, dict):
        return hash(repr(message))
    content = message.get("content")
    return hash(
        (
            message.get("role"),
            content if isinstance(content, str) else repr(content),
            repr(message.get("tool_calls")),
            message.get("tool_call_id"),
        )
    )


def _count_messages_tokens(
    messages: list[dict[str, Any]],
    depname: str | None = None,
) -> int:
    """Count tokens for messages, counting only what was not counted before.

    When ``depname`` is provided and llmcapa is available, uses
    ``llmcapa.count_messages_tokens`` with a resolved model id (provider
    aliases applied). Otherwise falls back to a character-based heuristic.

    A previous result is reused when its messages are still a prefix of this
    history; insertions or replacements elsewhere trigger a full recount.
    """

    def _count_chunk(chunk: list[dict[str, Any]]) -> int:
        if depname:
            try:
                from .llmcapa_util import count_messages_tokens, current_provider

                n = count_messages_tokens(chunk, depname, current_provider() or None)
                if n is not None:
                    return n
            except Exception:
                pass
        return _count_messages_tokens_fallback(chunk)

    signature = tuple(_message_signature(message) for message in messages)
    known: tuple[int, ...] = ()
    for model, counted in list(_token_count_cache):
        if (
            model == depname
            and len(counted) > len(known)
            and signature[: len(counted)] == counted
        ):
            known = counted
    total = _token_count_cache.pop((depname, known), None) if known else None
    if total is None:
        total = _count_chunk(messages)
    elif len(known) < len(signature):
        # Each count includes the request's fixed framing; keep only one.
        total += _count_chunk(messages[len(known) :]) - _count_chunk([])
    _token_count_cache[(depname, signature)] = total
    while len(_token_count_cache) > _TOKEN_COUNT_CACHE_SIZE:
        _token_count_cache.pop(next(iter(_token_count_cache)), None)
    return total


def estimate_request_tokens(
    messages: list[dict[str, Any]], *, core: Any, depname: str = ""
) -> int:
    """Estimate a whole request: messages, tool calls and tool schemas."""
    tool_specs: list[dict[str, Any]] = []
    if getattr(core, "tools_enabled", True):
        try:
            from . import tools
            from .llmcapa_util import current_provider
            from .runtime.tool_discovery import resolve_tool_discovery_from_environment

            state = getattr(core, "responses_state", {})
            state = state if isinstance(state, dict) else {}
            provider = str(
                state.get("provider")
                or getattr(core, "provider", "")
                or current_provider()
                or ""
            )
            use_responses = bool(state.get("previous_response_id")) or (
                env_get("UAGENT_RESPONSES") or ""
            ).strip().lower() in ("1", "true", "yes", "on")
            # With provider-side tool search the deferred schemas are not in
            # the context until the model finds them, and nothing tells which
            # were found before the first response reports its size.
            deferred = tools._should_preload_lazy_specs() or (
                use_responses
                and resolve_tool_discovery_from_environment(
                    provider=provider.strip().lower(),
                    depname=depname,
                    use_responses_api=True,
                ).uses_native_search
            )
            if not deferred:
                tool_specs = tools.get_tool_specs() or []
        except Exception:
            tool_specs = []
    return _count_messages_tokens(
        messages, depname or None
    ) + _count_request_extras_tokens(
        messages, tool_specs=tool_specs, depname=depname or None
    )


def _log_context_size_difference(
    core: Any,
    messages: list[dict[str, Any]],
    *,
    depname: str,
    estimated: int,
    limit: int,
) -> None:
    """Log how the shrink trigger's estimate compares with the ledger.

    The trigger still uses the estimate; this gathers the evidence for
    switching it to the measured size.
    """
    try:
        from .core_impl.display import _ledger_and_session
        from .runtime.logging_setup import log_event

        ledger, session_id = _ledger_and_session(core)
        size = ledger.context(messages, model=depname, session_id=session_id)
        if size is None:
            return
        log_event(
            "context.size.compared",
            model=depname,
            estimated_tokens=estimated,
            ledger_tokens=size.tokens,
            ledger_measured=size.measured,
            shrink_limit=limit,
            triggers_differ=(estimated >= limit) != (size.tokens >= limit),
        )
    except Exception:
        pass


def _get_default_shrink_max_tokens(depname: str) -> int:
    try:
        ratio_str = (env_get("UAGENT_SHRINK_RATIO") or "").strip()
        ratio = float(ratio_str) if ratio_str else 0.5
    except Exception:
        ratio = 0.5

    try:
        from .llmcapa_util import current_model, current_provider, get_context_window

        provider = current_provider() or None
        ctx = get_context_window(depname, provider)
        if ctx is None:
            actual = current_model(provider)
            if actual and actual != depname:
                ctx = get_context_window(actual, provider)
        if ctx is not None and ctx > 0:
            return max(1, int(ctx * ratio))
    except Exception:
        pass

    return 100000


def _get_shrink_max_tokens(depname: str) -> int:
    """Read the shared limit or use the model's default context-based limit."""
    configured = (env_get("UAGENT_SHRINK_MAX_TOKENS") or "").strip()
    if configured:
        try:
            return int(configured)
        except ValueError:
            pass
    return _get_default_shrink_max_tokens(depname)


# Prefix used for LLM history-compression summary system messages (msgid).
_HISTORY_SUMMARY_MSGID = "Summary of the conversation so far:" + chr(10)


def _history_summary_prefixes(translator: Any | None = None) -> list[str]:
    """Return candidate summary prefixes (English msgid + optional translation)."""
    prefixes: set[str] = set()
    candidates = [_HISTORY_SUMMARY_MSGID]
    tr = translator if callable(translator) else _
    try:
        translated = tr(_HISTORY_SUMMARY_MSGID)
        if isinstance(translated, str) and translated:
            candidates.append(translated)
    except Exception:
        pass
    for c in candidates:
        if not isinstance(c, str) or not c:
            continue
        prefixes.add(c)
        stripped = c.rstrip(chr(10))
        prefixes.add(stripped)
        prefixes.add(stripped + chr(10))
    # Longest first so strip prefers the full prefix.
    return sorted((p for p in prefixes if p), key=len, reverse=True)


def _is_history_summary_content(content: Any, translator: Any | None = None) -> bool:
    if not isinstance(content, str) or not content:
        return False
    for prefix in _history_summary_prefixes(translator):
        if content.startswith(prefix):
            return True
    return False


def _strip_history_summary_prefix(content: str, translator: Any | None = None) -> str:
    for prefix in _history_summary_prefixes(translator):
        if content.startswith(prefix):
            return content[len(prefix) :].strip()
    return content.strip()


def _is_history_summary_message(
    m: dict[str, Any], translator: Any | None = None
) -> bool:
    if not isinstance(m, dict) or m.get("role") != "system":
        return False
    return _is_history_summary_content(m.get("content"), translator)


def _messages_have_history_summary(
    messages: list[dict[str, Any]], translator: Any | None = None
) -> bool:
    for m in messages:
        if _is_history_summary_message(m, translator):
            return True
    return False


def _xai_effective_messages(
    core: Any, provider: str, depname: str, messages: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Messages a Grok request carries after xAI compaction (else ``messages``)."""

    if str(provider or "").strip().lower() != "grok":
        return messages
    try:
        from .providers.xai_compaction import effective_messages_for_shrink

        effective = effective_messages_for_shrink(core, provider, depname, messages)
    except Exception:
        effective = None
    return effective if effective is not None else messages


def _maybe_auto_shrink_messages(
    *,
    provider: str,
    client: Any,
    depname: str,
    messages: list[dict[str, Any]],
    core: Any,
    cache_mgr: Any,
    gemini_cache_name: Any,
    call_maybe_thread_fn: Any,
    use_responses_api: bool = False,
    persist: bool = True,
) -> Any:

    # Auto shrink_llm (optional)
    shrink_cnt_raw = (env_get("UAGENT_SHRINK_CNT", "") or "").strip()
    try:
        shrink_cnt = int(shrink_cnt_raw) if shrink_cnt_raw != "" else 0
    except Exception:
        shrink_cnt = 0

    shrink_max_tokens = _get_shrink_max_tokens(depname)

    # Responses providers with server-side compaction already compact the
    # active request at this threshold. Avoid making a second, local summary
    # projection for that same request. Providers/transports without this
    # capability continue to use the local auto-shrink path.
    if is_server_side_compaction_enabled(
        provider,
        use_responses_api=use_responses_api,
        compact_threshold=shrink_max_tokens,
        model=depname,
    ):
        return gemini_cache_name

    # A Grok request whose earlier history is replaced by a stored xAI
    # compaction item is judged by what it really sends; when even that is
    # too large, the full history is shrunk below (the safety net).
    decision_messages = _xai_effective_messages(core, provider, depname, messages)

    # Count non-system messages (same rule as core.shrink_messages)
    # History-summary system messages are excluded: they are rolling context,
    # not permanent instructions, and must not inflate others_count / hysteresis.
    others_count = 0
    hit_non_system = False
    for m in decision_messages:
        if _is_history_summary_message(m):
            hit_non_system = True
            continue
        if m.get("role") == "system" and not hit_non_system:
            continue
        hit_non_system = True
        others_count += 1

    keep_last_raw = (env_get("UAGENT_SHRINK_KEEP_LAST", "") or "").strip()
    try:
        keep_last = int(keep_last_raw) if keep_last_raw != "" else 20
    except Exception:
        keep_last = 20

    # Ordinarily the protected tail is not shrinkable. An oversized logical
    # turn can now be split at a safe assistant boundary, so still honor an
    # explicit token-budget trigger even when the raw message count is small.
    if others_count <= keep_last:
        if shrink_max_tokens <= 0:
            return gemini_cache_name
        try:
            if _count_messages_tokens(decision_messages, depname) < shrink_max_tokens:
                return gemini_cache_name
        except Exception:
            return gemini_cache_name

    # After a prior LLM summary exists, require enough NEW tail growth
    # (hysteresis) so we do not re-shrink immediately on the next tool round.
    should_shrink = False
    has_summary = _messages_have_history_summary(decision_messages)
    if has_summary:
        # Need more than keep_last messages after the previous compress.
        # Default hysteresis: re-trigger only when others_count >= keep_last * 2
        # or when token budget is exceeded again.
        re_cnt = max(keep_last * 2, keep_last + 10)
        if shrink_cnt > 0:
            re_cnt = max(re_cnt, shrink_cnt)
        if others_count >= re_cnt:
            should_shrink = True
        elif shrink_max_tokens > 0:
            total_tokens = _count_messages_tokens(decision_messages, depname)
            if total_tokens >= shrink_max_tokens:
                should_shrink = True
    else:
        if shrink_cnt > 0 and others_count >= shrink_cnt:
            should_shrink = True
        elif shrink_max_tokens > 0:
            total_tokens = _count_messages_tokens(decision_messages, depname)
            if total_tokens >= shrink_max_tokens:
                should_shrink = True

    if not should_shrink:
        return gemini_cache_name

    try:
        # A projection may differ from the provider cache. Do not reuse the
        # cache for that request; persistent-mode callers also delete it so
        # the next round can rebuild it from the updated history.
        if provider in ("gemini", "vertexai"):
            if persist:
                try:
                    cache_mgr.clear_cache(client)
                except Exception:
                    pass
            gemini_cache_name = None
            try:
                core._gemini_cache_needs_refresh = True
            except Exception:
                pass

        store = getattr(core, "session_store", None)
        session_id = getattr(core, "_session_store_active_id", None) or getattr(
            core, "session_id", None
        )
        structured_requested = (
            persist
            and store is not None
            and bool(session_id)
            and _structured_compaction_enabled(store, session_id)
        )
        if structured_requested:
            compression_result = call_maybe_thread_fn(
                lambda: core.compress_history_with_llm(
                    client=client,
                    depname=depname,
                    messages=messages,
                    keep_last=max(1, keep_last),
                    use_responses_api=use_responses_api,
                    structured_compaction=True,
                    return_outcome=True,
                    structured_store=store,
                    structured_session_id=str(session_id),
                )
            )
            preserve_raw_history = bool(
                getattr(compression_result, "preserve_raw_history", False)
            )
            new_messages = getattr(compression_result, "messages", compression_result)
        else:
            preserve_raw_history = False
            new_messages = call_maybe_thread_fn(
                lambda: core.compress_history_with_llm(
                    client=client,
                    depname=depname,
                    messages=messages,
                    keep_last=keep_last,
                    use_responses_api=use_responses_api,
                )
            )
        messages.clear()
        messages.extend(new_messages)

        if not persist:
            return gemini_cache_name

        if preserve_raw_history:
            # The system summary is a provider-only projection of the
            # committed AgentState (or its legacy fallback). Keep a display
            # copy for session listings, but never replace raw messages or
            # rewrite the source log in structured mode.
            try:
                summary = next(
                    (
                        _strip_history_summary_prefix(str(m.get("content", "")))
                        for m in messages
                        if _is_history_summary_message(m)
                    ),
                    "",
                )
                if summary:
                    store.save_session_summary(str(session_id), summary)
            except Exception as exc:
                print(
                    _(
                        "[WARN] Structured compaction summary persistence failed: %(err)s"
                    )
                    % {"err": f"{type(exc).__name__}: {exc}"}
                )
            return gemini_cache_name

        # Keep the SQLite session in sync with the in-memory auto-compression.
        # The normal log rewrite callback is JSONL-oriented and does not update
        # the session store attached to the core.
        try:
            store = getattr(core, "session_store", None)
            session_id = getattr(core, "_session_store_active_id", None) or getattr(
                core, "session_id", None
            )
            if store is not None and session_id:
                store.replace_messages(str(session_id), messages)
                summary = next(
                    (
                        _strip_history_summary_prefix(str(m.get("content", "")))
                        for m in messages
                        if _is_history_summary_message(m)
                    ),
                    "",
                )
                if summary:
                    store.save_session_summary(str(session_id), summary)
        except Exception as exc:
            print(
                _("[WARN] Auto shrink SQLite persistence failed: %(err)s")
                % {"err": f"{type(exc).__name__}: {exc}"}
            )

        # Persist into current session log
        try:
            cb = get_callbacks()
            rewrite_current_log = getattr(cb, "rewrite_current_log_from_messages", None)
            if rewrite_current_log is not None:
                rewrite_current_log(messages)
            else:
                core.rewrite_current_log_from_messages(messages)
        except Exception:
            pass

    except Exception as e:
        print(
            _("[WARN] Auto shrink_llm failed: %(err)s")
            % {"err": f"{type(e).__name__}: {e}"}
        )

    return gemini_cache_name


@dataclass(frozen=True)
class AutoShrinkProjection:
    """Provider-neutral auto-shrink result for the ContextPlan hand-off."""

    cache_name: Any
    messages: tuple[dict[str, Any], ...]
    changed: bool
    source_message_count: int
    projected_message_count: int


def build_auto_shrink_projection(
    **kwargs: Any,
) -> AutoShrinkProjection:
    """Build shrink output plus explicit metadata without mutating history."""

    source_messages = kwargs.get("messages") or []
    projected_cache, projected = _build_auto_shrink_projection(**kwargs)
    return AutoShrinkProjection(
        cache_name=projected_cache,
        messages=tuple(dict(message) for message in projected),
        changed=projected != source_messages,
        source_message_count=len(source_messages),
        projected_message_count=len(projected),
    )


def _structured_compaction_enabled(store: Any, session_id: Any) -> bool:
    """Use Structured Compaction whenever a persistent session is available.

    Explicit UAGENT_STRUCTURED_COMPACTION=0 opts out on every host.
    """
    if store is None or not session_id:
        return False
    flag = (env_get("UAGENT_STRUCTURED_COMPACTION") or "").strip().lower()
    return flag not in {"0", "false", "no", "off"}


def build_structured_auto_shrink_projection(
    *,
    provider: str,
    client: Any,
    depname: str,
    messages: list[dict[str, Any]],
    core: Any,
    cache_mgr: Any,
    gemini_cache_name: Any,
    call_maybe_thread_fn: Any,
    use_responses_api: bool,
    previous_response_id: bool,
    allow_checkpoint_creation: bool = True,
) -> AutoShrinkProjection | None:
    """Compact canonical session sources while keeping the live history intact.

    The mutable conversation may contain provider-only memory/state injections.
    Structured source references must instead resolve against exact, persisted
    SessionStore rows. Committed checkpoints determine the *next* source window,
    so old evidence is never fed back to the reducer as a new observation.
    """
    store = getattr(core, "session_store", None)
    session_id = getattr(core, "_session_store_active_id", None) or getattr(
        core, "session_id", None
    )
    if not _structured_compaction_enabled(store, session_id):
        return None
    if is_server_side_compaction_enabled(
        provider,
        use_responses_api=use_responses_api,
        compact_threshold=_get_shrink_max_tokens(depname),
        model=depname,
    ):
        return None

    try:
        indexed = store.list_indexed_messages(str(session_id))
        if not indexed or any(
            item.get("ordering_quality") != "exact"
            or item.get("availability") != "available"
            or item.get("message_id") is None
            for item in indexed
        ):
            return None
        raw_messages = [
            (
                copy.deepcopy(item["payload"])
                if isinstance(item.get("payload"), dict)
                else {"role": item["role"], "content": item["content"]}
            )
            for item in indexed
        ]
        # Startup system instructions already come from the live conversation.
        # Do not inject their persisted copies a second time.
        while raw_messages and raw_messages[0].get("role") == "system":
            raw_messages.pop(0)
            indexed.pop(0)
        if not raw_messages:
            return None
        if allow_checkpoint_creation:
            if raw_messages[-1].get("role") != "user":
                return None
        else:
            # Stateless tool continuations must reuse a committed checkpoint
            # without generating another one or crossing a pending tool block.
            if (
                previous_response_id
                or not messages
                or messages[-1].get("role") != "tool"
                or raw_messages[-1].get("role") != "tool"
                or raw_messages[-1].get("content") != messages[-1].get("content")
            ):
                return None
        checkpoints = store.list_compaction_records(str(session_id), limit=1)
        if not allow_checkpoint_creation and not checkpoints:
            return None
        unsupported_schema = getattr(store, "unsupported_compaction_schema", None)
        if (
            callable(unsupported_schema)
            and unsupported_schema(str(session_id)) is not None
        ):
            # Another release's checkpoints/state are kept read-only; their
            # source boundaries and summaries are not reinterpreted here.
            return None
    except Exception:
        # No trusted, exactly ordered sources: do not create a checkpoint.
        return None

    system_prefix = []
    for message in messages:
        if message.get("role") != "system":
            break
        if not _is_history_summary_message(message):
            system_prefix.append(copy.deepcopy(message))

    recent = raw_messages
    summary_message = None
    pinned_skills: list[dict[str, Any]] = []
    if checkpoints:
        from .runtime.structured_compaction import project_agent_state

        try:
            checkpoint_end = int(checkpoints[0]["source_end_seq"])
            recent = [
                message
                for item, message in zip(indexed, raw_messages)
                if int(item["session_seq"]) > checkpoint_end
            ]
            # An active user-form skill message older than the checkpoint
            # is folded into the summary; keep it verbatim right after the
            # summary instead, so the skill's instructions stay in force.
            from .util_message import is_active_skill_user_message

            pinned_skills = [
                message
                for item, message in zip(indexed, raw_messages)
                if int(item["session_seq"]) <= checkpoint_end
                and is_active_skill_user_message(message)
            ]
            summary = project_agent_state(store.get_agent_state(str(session_id)) or {})
            if not summary:
                return None
            summary_message = {
                "role": "system",
                "content": "Summary of the conversation so far:\n" + summary,
            }
        except Exception:
            return None

    source = (
        system_prefix
        + ([summary_message] if summary_message else [])
        + (pinned_skills if summary_message else [])
        + recent
    )
    if not source or not recent:
        return None
    original_count = len(messages)

    # The normal rolling-summary hysteresis applies to *new* persisted rows,
    # not the source rows retained for audit and source-reference resolution.
    if checkpoints and not allow_checkpoint_creation:
        # Never summarize a live tool continuation. The exact tool block is
        # appended after the previously committed AgentState projection.
        projected = source
    elif checkpoints:
        keep_raw = (env_get("UAGENT_SHRINK_KEEP_LAST", "") or "").strip()
        count_raw = (env_get("UAGENT_SHRINK_CNT", "") or "").strip()
        try:
            keep_last = max(0, int(keep_raw)) if keep_raw else 20
        except ValueError:
            keep_last = 20
        try:
            shrink_cnt = max(0, int(count_raw)) if count_raw else 0
        except ValueError:
            shrink_cnt = 0
        re_cnt = max(keep_last * 2, keep_last + 10, shrink_cnt)
        token_limit = _get_shrink_max_tokens(depname)
        # Judge a Grok request by what it sends after xAI compaction.
        effective_source = _xai_effective_messages(core, provider, depname, source)
        recent_count = max(0, len(recent) - (len(source) - len(effective_source)))
        token_trigger = False
        if token_limit > 0:
            estimated = _count_messages_tokens(effective_source, depname)
            token_trigger = estimated >= token_limit
            _log_context_size_difference(
                core, messages, depname=depname, estimated=estimated, limit=token_limit
            )
        if recent_count < re_cnt and not token_trigger:
            if previous_response_id:
                return None
            projected = source
        else:
            projected = copy.deepcopy(source)
            _maybe_auto_shrink_messages(
                provider=provider,
                client=client,
                depname=depname,
                messages=projected,
                core=core,
                cache_mgr=cache_mgr,
                gemini_cache_name=gemini_cache_name,
                call_maybe_thread_fn=call_maybe_thread_fn,
                use_responses_api=use_responses_api,
                persist=True,
            )
    else:
        projected = copy.deepcopy(source)
        _maybe_auto_shrink_messages(
            provider=provider,
            client=client,
            depname=depname,
            messages=projected,
            core=core,
            cache_mgr=cache_mgr,
            gemini_cache_name=gemini_cache_name,
            call_maybe_thread_fn=call_maybe_thread_fn,
            use_responses_api=use_responses_api,
            persist=True,
        )
        if projected == source:
            return None

    # Keep temporary user-turn context in the provider projection for every
    # tool round, while checkpoint evidence continues to use canonical rows.
    latest_user = next(
        (item for item in reversed(messages) if item.get("role") == "user"),
        None,
    )
    if latest_user is not None:
        for index in range(len(projected) - 1, -1, -1):
            if projected[index].get("role") == "user":
                projected[index] = copy.deepcopy(latest_user)
                break
    return AutoShrinkProjection(
        cache_name=None,
        messages=tuple(projected),
        changed=True,
        source_message_count=original_count,
        projected_message_count=len(projected),
    )


def _without_attachments(message: Any) -> Any:
    """A message as it was written. What the program adds to it later does not
    make an earlier summary of the history out of date."""
    from .runtime.nested_instructions import ATTACHED_KEYS

    if not isinstance(message, dict):
        return message
    return {key: value for key, value in message.items() if key not in ATTACHED_KEYS}


def _build_auto_shrink_projection(
    *,
    provider: str,
    client: Any,
    depname: str,
    messages: list[dict[str, Any]],
    core: Any,
    cache_mgr: Any,
    gemini_cache_name: Any,
    call_maybe_thread_fn: Any,
    use_responses_api: bool = False,
) -> tuple[Any, list[dict[str, Any]]]:
    """Build a shrink projection without changing persistent conversation state."""
    # Reuse a prior non-persistent projection for the exact same source prefix
    # so consecutive tool rounds do not re-summarize the same older history.
    cache_state = getattr(core, "_auto_shrink_projection_cache", None)
    if isinstance(cache_state, dict):
        cached_source_count = cache_state.get("source_count")
        cached_source_tail = cache_state.get("source_tail")
        cached_projected = cache_state.get("projected_prefix")
        cached_provider = cache_state.get("provider")
        cached_depname = cache_state.get("depname")
        if (
            isinstance(cached_source_count, int)
            and 0 < cached_source_count <= len(messages)
            and isinstance(cached_projected, list)
            and cached_provider == provider
            and cached_depname == depname
            and _without_attachments(messages[cached_source_count - 1])
            == _without_attachments(cached_source_tail)
        ):
            reused_base = copy.deepcopy(cached_projected) + copy.deepcopy(
                messages[cached_source_count:]
            )
            reused = copy.deepcopy(reused_base)
            projected_cache = _maybe_auto_shrink_messages(
                provider=provider,
                client=client,
                depname=depname,
                messages=reused,
                core=core,
                cache_mgr=cache_mgr,
                gemini_cache_name=gemini_cache_name,
                call_maybe_thread_fn=call_maybe_thread_fn,
                use_responses_api=use_responses_api,
                persist=False,
            )
            if reused != reused_base:
                try:
                    core._auto_shrink_projection_cache = {
                        "provider": provider,
                        "depname": depname,
                        "source_count": len(messages),
                        "source_tail": copy.deepcopy(messages[-1]),
                        "projected_prefix": copy.deepcopy(reused),
                    }
                except Exception:
                    pass
            elif provider in ("gemini", "vertexai") and _messages_have_history_summary(
                reused
            ):
                # Reused summary is not present in the raw-messages cache,
                # so bypass the cache for this request and keep refresh flagged.
                projected_cache = None
                try:
                    core._gemini_cache_needs_refresh = True
                except Exception:
                    pass
            return projected_cache, reused

    projected = copy.deepcopy(messages)
    projected_cache = _maybe_auto_shrink_messages(
        provider=provider,
        client=client,
        depname=depname,
        messages=projected,
        core=core,
        cache_mgr=cache_mgr,
        gemini_cache_name=gemini_cache_name,
        call_maybe_thread_fn=call_maybe_thread_fn,
        use_responses_api=use_responses_api,
        persist=False,
    )
    if projected != messages and messages:
        try:
            core._auto_shrink_projection_cache = {
                "provider": provider,
                "depname": depname,
                "source_count": len(messages),
                "source_tail": copy.deepcopy(messages[-1]),
                "projected_prefix": copy.deepcopy(projected),
            }
        except Exception:
            pass
    return projected_cache, projected


def _strip_local_message_metadata(
    messages: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Remove local-only fields before messages are sent to provider APIs.

    ``actor_id`` is retained in Web conversation history for local ownership and
    profiling, but it is not part of the OpenAI message schema (including the
    Responses API input format).
    """
    sanitized: list[dict[str, Any]] = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        if "actor_id" not in message:
            sanitized.append(message)
            continue
        provider_message = dict(message)
        provider_message.pop("actor_id", None)
        sanitized.append(provider_message)
    return sanitized


def _build_call_messages(
    *,
    provider: str,
    messages: list[dict[str, Any]],
    core: Any,
    depname: str,
    gemini_cache_name: Any,
) -> list[dict[str, Any]]:
    if provider in ("gemini", "vertexai"):
        src_messages = (
            [m for m in messages if m.get("role") != "system"]
            if gemini_cache_name
            else list(messages)
        )

        call_messages: list[dict[str, Any]] = []
        pending_tool_ids: set[str] = set()
        pending_tool_block_start: int | None = None

        def _drop_pending_tool_block() -> None:
            nonlocal pending_tool_block_start
            if pending_tool_block_start is not None:
                del call_messages[pending_tool_block_start:]
            pending_tool_ids.clear()
            pending_tool_block_start = None

        for m in src_messages:
            if not isinstance(m, dict):
                continue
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
                    call_messages.append(m)
                    if tool_ids:
                        pending_tool_ids = tool_ids
                        pending_tool_block_start = len(call_messages) - 1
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

                    call_messages.append(m)
                    pending_tool_ids.discard(tcid)
                    if not pending_tool_ids:
                        pending_tool_block_start = None
                    break

                call_messages.append(m)
                break

        if pending_tool_block_start is not None:
            del call_messages[pending_tool_block_start:]

        return _strip_local_message_metadata(call_messages)

    call_messages = core.sanitize_messages_for_tools(messages)

    image_session_msg = build_image_session_message(call_messages, depname)
    if image_session_msg is not None:
        call_messages = [image_session_msg] + call_messages
    return _strip_local_message_metadata(call_messages)
