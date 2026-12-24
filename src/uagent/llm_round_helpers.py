from __future__ import annotations

import json
import traceback
import uuid
from urllib.error import URLError
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from .runtime.capability_resolver import CapabilityResolverPort

from . import tools
from .runtime.message_transform import normalize_surrogates as _normalize_surrogates
from .runtime.round_ui import stop_round_spinner
from .runtime.spinner import paused as _spinner_paused
from .runtime.error_renderer import (
    exception_text,
    is_zscaler_responses_block,
    provider_error_label,
)
from .runtime.openai_special_dispatch import call_special_openai_round

# Compatibility aliases for existing callers/tests.
_exception_text = exception_text
_provider_error_label = provider_error_label
_is_zscaler_responses_block = is_zscaler_responses_block
from .runtime.retry_coordinator import RoundRetryCoordinator
from .runtime.reasoning_renderer import render_tool_call_reasoning
from .runtime.legacy_round_support import record_legacy_usage_telemetry
from .runtime.logging_setup import log_event
from .runtime.telemetry import reconcile_usage
from .llm_message_helpers import _get_shrink_max_tokens
from .providers.llm_gemini import (
    gemini_chat_with_tools,
)  # noqa: F401 - compatibility hook
from .runtime.legacy_gemini_adapter import (
    _call_gemini_round as _legacy_call_gemini_round,
)
from .runtime.legacy_claude_adapter import (
    _call_claude_round as _legacy_call_claude_round,
)
from .runtime.legacy_converse_adapter import (
    _call_converse_round as _legacy_call_converse_round,
)
from .providers.llm_claude import claude_chat_with_tools
from .providers.llm_bedrock_converse import bedrock_converse_chat_with_tools
from .providers.llm_openai_responses import build_responses_request
from .providers.llm_vllm_responses import create_vllm_responses
from .providers.responses_common import (
    parse_responses_response,
    parse_responses_stream,
    parse_assistant_text_tool_calls,
)
from .providers.llm_bedrock_responses import build_bedrock_responses_request
from .runtime.inception_stream_host import (
    build_inception_stream_callbacks,
    render_inception_stream_events,
)
from .runtime.round_contracts import RoundIdentifiers
from .runtime.inception_stream_compat import (
    render_legacy_inception_stream,
)
from .runtime.stream_host import build_stream_callbacks
from .providers.provider_caps import temperature_env_name
from .providers.responses_manager import (
    get_responses_capabilities,
    is_server_side_compaction_enabled,
)
from .providers.responses_runtime import (
    _responses_session_generation,
)
from .runtime.chat_tool_policy import (
    initial_chat_completion_tools as _initial_chat_completion_tools,
    initial_sarashina_chat_completion_tools as _initial_sarashina_chat_completion_tools,
    limit_chat_completion_tools as _limit_chat_completion_tools,
)


def _render_inception_stream(
    stream: Any,
    *,
    diffusing: bool,
    print_delta_fn: Any,
    core: Any,
    usage_sink: list[dict[str, int]] | None = None,
) -> tuple[str, str, list[dict[str, Any]]]:
    """Compatibility wrapper for the shared Inception host boundary."""
    return render_legacy_inception_stream(
        stream,
        diffusing=diffusing,
        print_delta_fn=print_delta_fn,
        core=core,
        usage_sink=usage_sink,
    )


def _record_legacy_usage_telemetry(
    *,
    core: Any,
    provider: str,
    model: str,
    before: dict[str, Any],
) -> None:
    """Compatibility wrapper for the shared legacy telemetry boundary."""
    record_legacy_usage_telemetry(
        core=core,
        provider=provider,
        model=model,
        before=before,
        log_event_fn=log_event,
        reconcile_usage_fn=reconcile_usage,
    )


def _rollback_largest_recent_history(
    messages: list[dict[str, Any]],
    *,
    lookback: int = 10,
    preserve_latest_user: bool = False,
) -> dict[str, Any] | None:
    """Compatibility wrapper for bounded recovery without owning selection."""
    from .runtime.legacy_context_recovery import rollback_largest_recent_history

    return rollback_largest_recent_history(
        messages, lookback=lookback, preserve_latest_user=preserve_latest_user
    )


from .tools.llm_tool_narrowing import (
    resolve_tool_discovery,
    _select_tool_specs_legacy,
)
from .runtime.tool_discovery import (
    MANAGEMENT_TOOL_NAMES,
    record_tool_discovery_debug,
    select_tool_specs_for_discovery,
    tool_discovery_debug_enabled,
)
from .providers.llm_openrouter import (
    apply_openrouter_extra_body,
    apply_openrouter_tool_schema_compat,
    finalize_tool_schema_sync,
    apply_openrouter_fallback_models,
)
from .providers.llm_openrouter_responses import apply_openrouter_responses_compat
from .providers.llm_ollama import apply_ollama_extra_body
from .providers.llm_llama_cpp import (
    apply_llama_cpp_extra_body,
    normalize_llama_cpp_messages,
)
from .providers.structured_output import (
    apply_openai_chat_structured_output,
    apply_openai_responses_structured_output,
)
from .providers.llm_ollama_responses import apply_ollama_responses_compat
from .providers.llm_deepseek import (
    _normalize_chat_image_content,
    deepseek_chat_with_tools,
)
from .providers.llm_deepseek_responses import (
    apply_deepseek_responses_compat,
    normalize_deepseek_responses_effort,
)
from .providers.llm_responses_reasoning import apply_responses_reasoning_summary
from .providers.llm_novita import novita_chat_with_tools
from .providers.llm_together import together_chat_with_tools
from .providers.llm_vercel import vercel_chat_with_tools
from .llm_helpers import (
    _auto_low_quality,
    _bump_effort,
    _choose_auto_effort,
    _env_default_on,
    _extract_latest_user_text,
    _is_thinking_task,
    _maybe_print_certifi_where,
)
from .env_utils import env_get
from .i18n import _
from .llm_helpers import _env_default_true
from .translate import translate_text
from ._lazy_sdk import is_openai_error


def _call_gemini_round(**kwargs: Any) -> Any:
    # Compatibility wrapper preserving the historical helper import path.
    kwargs.setdefault("gemini_chat_fn", gemini_chat_with_tools)
    return _legacy_call_gemini_round(**kwargs)


def _openai_fast_mode_enabled() -> bool:
    """Return whether OpenAI Fast mode should be requested.

    Fast mode is an OpenAI-only request option. Keep the switch provider
    specific so OpenAI-compatible gateways and Azure do not receive an
    unsupported ``service_tier`` parameter.
    """
    raw = (env_get("UAGENT_OPENAI_FAST_MODE") or "").strip().lower()
    return raw in {"1", "true", "yes", "on", "fast"}


def _apply_llama_cpp_reasoning_kwargs(chat_kwargs: dict[str, Any]) -> None:
    """Map the shared reasoning preference to llama.cpp chat-template kwargs.

    llama-server's Qwen-style templates use ``enable_thinking`` rather than
    provider-neutral reasoning effort values.  Leave unset/``auto`` alone so
    the model/template default remains in control.  This is llama.cpp-only;
    Ollama has a separate, model-dependent thinking API.
    """
    # These are llama-server fields, not parameters declared by the OpenAI
    # Python SDK. Put them in extra_body so Completions.create does not reject
    # the request before it reaches llama-server (notably with Qwen).
    extra_body = chat_kwargs.get("extra_body")
    if not isinstance(extra_body, dict):
        extra_body = {}
    extra_body["reasoning_format"] = "deepseek"
    reasoning = (env_get("UAGENT_REASONING") or "").strip().lower()
    if reasoning == "off":
        extra_body["chat_template_kwargs"] = {"enable_thinking": False}
    elif reasoning in {"minimal", "low", "medium", "high", "xhigh", "max"}:
        extra_body["chat_template_kwargs"] = {"enable_thinking": True}
    chat_kwargs["extra_body"] = extra_body


def _responses_api_auto_enabled(
    *,
    provider: str,
    depname: str,
    capability_resolver: CapabilityResolverPort | None = None,
) -> bool:
    """Resolve automatic Responses selection through the shared capability gate."""
    from .runtime.capability_resolver import responses_api_auto_enabled

    return responses_api_auto_enabled(
        provider,
        depname,
        resolver=capability_resolver,
    )


def _resolve_round_runtime_flags(
    *,
    tr_cfg: Any,
    core: Any,
    provider: str = "",
    depname: str = "",
    capability_resolver: CapabilityResolverPort | None = None,
) -> Any:
    lmstudio_transport = (
        (env_get("UAGENT_LMSTUDIO_TRANSPORT", "") or "").lower().strip()
    )
    if provider == "lmstudio" and lmstudio_transport in {
        "sdk",
        "chat",
        "chat_completions",
    }:
        # The LM Studio Python SDK exposes native chat prediction, not the
        # OpenAI Responses client surface.
        responses_env = "0"
    elif provider == "lmstudio" and lmstudio_transport in {"responses", "response"}:
        responses_env = "1"
    else:
        responses_env = (env_get("UAGENT_RESPONSES", "") or "").lower().strip()

    # Meta Model API exposes the Responses API as its supported agent surface.
    # Do not allow a global Chat Completions override to route Meta elsewhere.
    if provider == "meta":
        responses_env = "1"

    from .runtime.capability_resolver import responses_api_explicit_enabled

    if responses_env in ("1", "true"):
        if provider == "lmstudio":
            from .providers.llm_lmstudio import responses_endpoint_available

            use_responses_api = responses_endpoint_available(core)
        else:
            use_responses_api = responses_api_explicit_enabled(
                provider,
                depname,
                resolver=capability_resolver,
            )
    elif responses_env in ("0", "false", "no", "off"):
        use_responses_api = False
    else:
        # LM Studio defaults to Responses, but only when the running server
        # actually exposes the endpoint (added in LM Studio v0.3.29).
        if provider == "lmstudio":
            from .providers.llm_lmstudio import responses_endpoint_available

            use_responses_api = responses_endpoint_available(core)
        else:
            # Auto-enable when provider/model can use Responses API.
            use_responses_api = _responses_api_auto_enabled(
                provider=provider,
                depname=depname,
                capability_resolver=capability_resolver,
            )

    # Explicit/derived vLLM numeric budgets are verified on Chat Completions.
    # Never override explicit Responses; projection raises a clear error instead.
    if provider.strip().lower() == "vllm" and responses_env not in ("1", "true"):
        explicit_budget = (
            env_get("UAGENT_VLLM_THINKING_TOKEN_BUDGET", "") or ""
        ).strip()
        reasoning_mode = (env_get("UAGENT_REASONING", "") or "").strip().lower()
        if explicit_budget:
            use_responses_api = False
        elif reasoning_mode in {"minimal", "low", "medium", "high", "xhigh", "auto"}:
            from .providers.openai_projection_policy import (
                _verified_vllm_budget_control,
            )

            if _verified_vllm_budget_control(depname) is not None:
                use_responses_api = False

    stream_responses = _env_default_true("UAGENT_STREAMING", default=True)
    from .runtime.capability_resolver import streaming_requested_enabled

    stream_responses = streaming_requested_enabled(
        provider,
        depname,
        requested=stream_responses,
        transport="responses" if use_responses_api else "chat_completions",
        resolver=capability_resolver,
    )

    # If translation is enabled, disable streaming to avoid mismatched partial outputs.
    # (We translate per-call, not per-delta.)
    if tr_cfg is not None and (
        (tr_cfg.to_llm or "").strip() or (tr_cfg.from_llm or "").strip()
    ):
        stream_responses = False

    # If using Responses API and reasoning=auto, disable streaming so we can retry once
    # (and avoid mixed partial outputs that cannot be "taken back").
    if use_responses_api and stream_responses:
        _r0 = (env_get("UAGENT_REASONING") or "").strip().lower()
        if _r0 == "auto":
            stream_responses = False
            try:
                core.set_status(True, "LLM:auto")
            except Exception:
                pass

    try:
        from .runtime.tool_discovery import (
            provider_converse_api_enabled,
            provider_messages_api_enabled,
        )

        if provider.strip().lower() in {
            "openrouter",
            "deepseek",
            "bedrock",
        } and (
            provider_messages_api_enabled(provider)
            or provider_converse_api_enabled(provider)
        ):
            # The Anthropic SDK's Messages request path is not the OpenAI
            # Responses streaming contract. Explicit Messages selection takes
            # precedence over the global UAGENT_RESPONSES/UAGENT_STREAMING flags.
            # The Bedrock Converse route is not a Responses surface either.
            use_responses_api = False
            stream_responses = False
    except Exception:
        pass

    return use_responses_api, stream_responses


def _translate_assistant_if_needed(
    *,
    assistant_text: str,
    tr_cfg: Any,
    use_responses_api: bool,
    stream_responses: bool,
    stream_output_rendered: bool = True,
    core: Any = None,
) -> str:
    # Translate assistant output (if enabled; avoid responses+streaming double output)
    if (
        tr_cfg is not None
        and isinstance(assistant_text, str)
        and assistant_text.strip()
        and not (use_responses_api and stream_responses and stream_output_rendered)
    ):
        out, diag = translate_text(
            assistant_text,
            direction="from_llm",
            src_lang="",
            cfg=tr_cfg,
            core=core,
        )
        if diag:
            # Non-fatal: keep original output and show diagnostics.
            print(_("[Translate Error] %(diag)s") % {"diag": diag})
        else:
            assistant_text = out

    return assistant_text


def _call_claude_round(**kwargs: Any) -> Any:
    """Compatibility wrapper preserving the historical helper import path."""
    kwargs.setdefault("claude_chat_fn", claude_chat_with_tools)
    return _legacy_call_claude_round(**kwargs)


def _call_converse_round(**kwargs: Any) -> Any:
    """Compatibility wrapper preserving the historical helper import path."""
    kwargs.setdefault("converse_chat_fn", bedrock_converse_chat_with_tools)
    return _legacy_call_converse_round(**kwargs)


def _inception_registry_enabled() -> bool:
    """Return whether the Inception adapter path is enabled."""
    return _env_default_on("UAGENT_ROUND_ORCHESTRATOR") and _env_default_on(
        "UAGENT_PROVIDER_REGISTRY_INCEPTION"
    )


def _prompt_has_catalog_steering(text: str) -> bool:
    """True when *text* still carries a tool_catalog steering bullet."""
    return any(
        line.strip().startswith("-") and "tool_catalog" in line
        for line in text.splitlines()
    )


def _reconcile_system_prompt_for_route(
    call_messages: list[dict[str, Any]],
    messages: list[dict[str, Any]] | None,
    core: Any,
    *,
    provider: str,
    depname: str,
    use_responses_api: bool,
) -> bool:
    """Align the session system prompt with this round's route.

    The prompt is built once at session start, possibly from
    environment-derived route values, so its tool_catalog steering can
    disagree with the discovery mode the round actually runs (for
    example after a mid-session model switch, or in hosts that build
    the initial messages without route values). Rebuild the prompt for
    the round's route and swap the matching system entries in both the
    outgoing and stored message lists. Only entries holding a canonical
    prompt variant (the base text or its steering-stripped form) are
    replaced, so other system messages are never touched. Returns True
    when a swap happened; any failure leaves the prompt unchanged.
    """
    try:
        refresh = getattr(core, "refresh_system_prompt", None)
        if not callable(refresh):
            return False
        from .core_impl.prompt import (
            _base_system_prompt_for_mode,
            _strip_catalog_steering_text,
        )

        base = _base_system_prompt_for_mode()
        variants = {base, _strip_catalog_steering_text(base)}
        new_prompt = refresh(
            provider=provider,
            depname=depname,
            use_responses_api=use_responses_api,
        )
        if not isinstance(new_prompt, str) or new_prompt not in variants:
            return False
        swapped = False
        for seq in (call_messages, messages):
            if not seq:
                continue
            for msg in seq:
                if not isinstance(msg, dict) or msg.get("role") != "system":
                    continue
                content = msg.get("content")
                if content not in variants:
                    continue
                if content != new_prompt:
                    msg["content"] = new_prompt
                    swapped = True
                break
        if not swapped:
            return False
        if _prompt_has_catalog_steering(new_prompt):
            notice = _(
                "[System Prompt] Rebuilt for %(provider)s/%(model)s: "
                "tool_catalog guidance restored for this route."
            ) % {"provider": provider, "model": depname}
        else:
            notice = _(
                "[System Prompt] Rebuilt for %(provider)s/%(model)s: "
                "tool_catalog guidance removed (native tool search)."
            ) % {"provider": provider, "model": depname}
        with _spinner_paused():
            print(notice)
        return True
    except Exception:
        return False


def _call_openai_azure_round(
    *,
    provider: str,
    client: Any,
    depname: str,
    call_messages: list[dict[str, Any]],
    core: Any,
    make_client_fn: Any,
    call_maybe_thread_fn: Any,
    use_responses_api: bool,
    stream_responses: bool,
    send_tools_this_round: bool | None = None,
    max_retries_429: int,
    retry_base: float,
    retry_cap: float,
    messages: list[dict[str, Any]] = None,
    responses_state: Optional[dict] = None,
    round_count: int = 1,
) -> Any:
    error_prefix = f"[{provider_error_label(provider)} Error] "

    def _record_request_error(exc: BaseException) -> None:
        try:
            from .runtime.llm_error_log import record_llm_error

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

    # Final boundary guard: the SDK serializes the complete request after
    # prompt() has returned. Remove any surrogate that escaped the UI layer.
    call_messages = _normalize_surrogates(call_messages)
    if provider.strip().lower() == "foundry_local":
        # The compatibility fallback does not expose live stream events to the
        # Foundry observer, so at least distinguish an in-flight local request
        # from the generic UAGENT_REASONING label.
        from .providers.llm_foundry_local import update_foundry_local_progress

        update_foundry_local_progress(core, "ResponseStarted")
    # Keep the original reference: a new Responses API reply replaces this
    # snapshot even when its token counts happen to match the previous one.
    legacy_usage_before = (
        getattr(core, "_last_responses_usage", None) if core is not None else None
    )
    if not isinstance(legacy_usage_before, dict):
        legacy_usage_before = {}
    vllm_stream_usage: list[Any] = []

    # PLaMo is OpenAI-compatible at the transport level, but its documented
    # tool schema/streaming contract differs. Keep its request/response path
    # isolated from the generic OpenAI/Azure implementation.
    special_result = call_special_openai_round(
        provider=provider,
        client=client,
        depname=depname,
        call_messages=call_messages,
        core=core,
        make_client_fn=make_client_fn,
        call_maybe_thread_fn=call_maybe_thread_fn,
        send_tools_this_round=bool(send_tools_this_round),
        max_retries_429=max_retries_429,
        retry_base=retry_base,
        retry_cap=retry_cap,
        callbacks=build_stream_callbacks(
            print_delta_fn=(
                None
                if bool(getattr(core, "_is_web", False))
                else (
                    getattr(core, "print_stream_delta", None)
                    or (lambda s: print(s, end="", flush=True) if s else None)
                )
            ),
            core=core,
        ),
    )
    if special_result is not None:
        return special_result

    attempt_429 = 0
    assistant_text: str = ""
    reasoning_content: str = ""
    tool_calls_list: list[dict[str, Any]] = []
    if core is not None:
        try:
            setattr(core, "_last_responses_output_items", None)
            if use_responses_api and provider in (
                "openai",
                "azure",
                "lmstudio",
                "meta",
            ):
                setattr(core, "_responses_client", client)
                setattr(core, "_responses_provider", provider)
                setattr(core, "_responses_model", depname)
        except Exception:
            pass
    resp = None
    resp_kwargs: dict[str, Any] = {}
    chat_kwargs: dict[str, Any] = {}

    # Respect the caller's send_tools_this_round (which reflects core.tools_enabled).
    # Only fall back to env var if the caller didn't set it.
    if send_tools_this_round is None:
        send_tools_this_round = _env_default_on("UAGENT_USE_TOOL")

    # Track whether thinking/reasoning has been disabled due to model rejection
    _thinking_disabled = False
    # Track whether previous_response_id caused a stale error; if so, stop using it
    _stale_rid_retried = False
    # A proxy may transiently return a block page for /v1/responses.
    _responses_proxy_retried = False
    # Context recovery is a single, bounded retry with reduced local history.
    _context_overflow_retried = False
    # One coordinator spans every retry reason in this LLM execution.
    retry_coordinator = RoundRetryCoordinator(max_retries_429)
    if core is not None:
        retry_coordinator.expose_budget(core)

    def _authorize_retry(reason: str, detail: str) -> bool:
        return retry_coordinator.authorize(reason, detail)

    def _clear_stale_rid_after_success() -> None:
        """Allow Responses API continuation again after a successful retry."""
        if not isinstance(responses_state, dict):
            return
        if responses_state.pop("_stale_rid_occurred", None) is not None:
            from .core import _save_responses_state

            _save_responses_state()

    while True:
        video_file_ids: list[str] = []
        try:
            if use_responses_api:
                # Extract previous_response_id from shared state (if any)
                _prev_rid: Optional[str] = None
                if isinstance(responses_state, dict):
                    # Provider capability metadata decides whether a server-side
                    # Responses continuation is safe for this provider.
                    if not get_responses_capabilities(provider).previous_response_id:
                        responses_state.pop("previous_response_id", None)
                    _prev_rid = responses_state.get("previous_response_id")
                    # Empty / non-resp ids are invalid for continuation.
                    if not (
                        isinstance(_prev_rid, str) and _prev_rid.startswith("resp_")
                    ):
                        _prev_rid = None
                    # Once a stale error occurred, stop using previous_response_id.
                    if responses_state.get("_stale_rid_occurred"):
                        _prev_rid = None

                # Keep previous_response_id during tool loops. The Responses
                # API expects the matching function_call_output items to be
                # submitted as the continuation of the assistant response.
                _should_track_rid = True

                responses_tool_specs: list[dict[str, Any]] = []
                if send_tools_this_round:
                    discovery = resolve_tool_discovery(
                        provider=provider,
                        depname=depname,
                        use_responses_api=use_responses_api,
                    )
                    _legacy_tool_specs: list[dict[str, Any]] | None = None
                    _native_tool_specs: list[dict[str, Any]] | None = None
                    if discovery.uses_legacy_catalog:
                        # Legacy mode: narrow tools via tool_catalog (client-side).
                        _legacy_tool_specs = _select_tool_specs_legacy(call_messages)
                    elif discovery.uses_native_search:
                        # Native mode: scan tool modules only when the call may
                        # actually send tools to the provider.
                        _excluded = MANAGEMENT_TOOL_NAMES
                        _all_tools: list[dict[str, Any]] = []
                        try:
                            from .tools._tool_load_util import _find_tool_modules
                            from .tools import is_computer_use_conflict

                            for _mname, _mod in _find_tool_modules():
                                _spec = getattr(_mod, "TOOL_SPEC", None)
                                if not isinstance(_spec, dict):
                                    continue
                                if is_computer_use_conflict(_spec):
                                    continue
                                _fn = _spec.get("function", {})
                                if not isinstance(_fn, dict):
                                    continue
                                if _fn.get("name") in _excluded:
                                    continue
                                _all_tools.append(_spec)
                        except Exception:
                            pass
                        if not _all_tools:
                            _all_tools = [
                                spec
                                for spec in tools.get_tool_specs()
                                if str((spec.get("function") or {}).get("name") or "")
                                not in _excluded
                            ]
                        _native_tool_specs = _all_tools
                    responses_tool_specs = select_tool_specs_for_discovery(
                        discovery,
                        legacy_specs=_legacy_tool_specs,
                        native_specs=_native_tool_specs,
                        selected_specs=getattr(core, "context_tool_specs", None),
                    )
                    from .runtime.execution_broker import (
                        computer_use_allowed,
                        is_computer_use_tool_spec,
                    )

                    if not computer_use_allowed():
                        responses_tool_specs = [
                            spec
                            for spec in responses_tool_specs or []
                            if not is_computer_use_tool_spec(spec)
                        ]
                _bedrock_client_search = False
                if provider == "bedrock" and send_tools_this_round:
                    from .runtime.tool_discovery import (
                        bedrock_responses_tool_search_enabled,
                    )

                    _bedrock_client_search = bedrock_responses_tool_search_enabled(
                        provider, depname
                    )
                if provider == "bedrock" and not _bedrock_client_search:
                    _bedrock_req = build_bedrock_responses_request(
                        call_messages,
                        send_tools_this_round=send_tools_this_round,
                        tool_specs=responses_tool_specs,
                    )
                    instructions_str = None
                    req_tools = _bedrock_req.get("tools")
                    resp_kwargs: dict[str, Any] = {
                        "model": depname,
                        "input": _bedrock_req.get("input", ""),
                    }
                else:
                    response_call_messages = call_messages
                    if provider == "openai" and use_responses_api:
                        from .providers.openai_video import prepare_video_references

                        response_call_messages, video_file_ids = (
                            prepare_video_references(
                                client,
                                call_messages,
                                model=depname,
                            )
                        )
                        if video_file_ids:
                            # Video turns replay local history with fresh
                            # temporary file IDs instead of relying on a
                            # server-side continuation containing expired IDs.
                            # For the same reason this response's own ID is
                            # not saved: its files are deleted right after it.
                            _prev_rid = None
                            _should_track_rid = False
                            if isinstance(responses_state, dict):
                                responses_state.pop("previous_response_id", None)
                    instructions_str, input_msgs, req_tools = build_responses_request(
                        response_call_messages,
                        send_tools_this_round=send_tools_this_round,
                        provider=provider,
                        tool_specs=responses_tool_specs,
                        previous_response_id=_prev_rid,
                        core=core,
                        model_name=depname,
                    )

                    resp_kwargs = {
                        "model": depname,
                        "input": input_msgs,
                    }

                if send_tools_this_round:
                    # Record after request construction: the builders
                    # may add tools (web_search, computer use) or fall
                    # back to the loaded set, so req_tools is the
                    # finalized outgoing list.
                    record_tool_discovery_debug(
                        discovery,
                        provider=provider,
                        depname=depname,
                        use_responses_api=use_responses_api,
                        tool_names=tools.format_tool_names_for_log(req_tools),
                        where="responses",
                        session_id=str(getattr(core, "SESSION_ID", "") or ""),
                    )

                # OpenAI Fast mode is intentionally not applied to Azure or
                # other OpenAI-compatible providers.
                if provider == "openai" and _openai_fast_mode_enabled():
                    resp_kwargs["service_tier"] = "fast"

                # Use previous_response_id for multi-turn continuity
                if _prev_rid is not None:
                    resp_kwargs["previous_response_id"] = _prev_rid

                _compact_threshold = _get_shrink_max_tokens(depname)
                if is_server_side_compaction_enabled(
                    provider,
                    use_responses_api=use_responses_api,
                    compact_threshold=_compact_threshold,
                    model=depname,
                ):
                    # Keep request capability gating and local auto-shrink
                    # gating in sync: if this request delegates compaction to
                    # the server, do not also send a locally compressed
                    # projection.
                    resp_kwargs["context_management"] = [
                        {
                            "type": "compaction",
                            "compact_threshold": _compact_threshold,
                        }
                    ]

                # Optional Responses API knobs via env (OpenAI SDK >= 2.x)
                # - UAGENT_REASONING: auto|minimal|low|medium|high|xhigh|off (unset/off => do not send)
                # - UAGENT_VERBOSITY: low|medium|high|off (unset/off => do not send)
                _reasoning = (env_get("UAGENT_REASONING") or "").strip().lower()
                _auto_user_text = ""
                _effort_used = None

                if _reasoning in ("minimal", "low", "medium", "high", "xhigh"):
                    _effort_used = _reasoning
                elif _reasoning == "auto":
                    _auto_user_text = _extract_latest_user_text(call_messages)
                    if _is_thinking_task(_auto_user_text):
                        _effort_used = _choose_auto_effort(_auto_user_text)

                if _effort_used in ("minimal", "low", "medium", "high", "xhigh"):
                    if _thinking_disabled:
                        # Model rejected thinking; skip reasoning params.
                        _effort_used = None
                    else:
                        _effort_used = normalize_deepseek_responses_effort(
                            _effort_used,
                            provider=provider,
                            depname=depname,
                        )
                        # Send the requested effort as-is. If the backend rejects
                        # minimal/xhigh for a specific model, retry once with a
                        # fallback value below.
                        resp_kwargs["reasoning"] = {"effort": _effort_used}
                        apply_responses_reasoning_summary(
                            resp_kwargs,
                            provider=provider,
                        )
                    try:
                        if _reasoning == "auto":
                            core.set_status(True, f"LLM:auto->{_effort_used}")
                        else:
                            core.set_status(True, f"LLM:{_effort_used}")
                    except Exception:
                        pass

                _verbosity = (env_get("UAGENT_VERBOSITY") or "").strip().lower()
                if _verbosity in ("low", "medium", "high"):
                    _text_cfg = resp_kwargs.get("text")
                    if not isinstance(_text_cfg, dict):
                        _text_cfg = {}
                    _text_cfg["verbosity"] = _verbosity
                    resp_kwargs["text"] = _text_cfg

                # Apply the shared verbosity budget and optional token ceiling
                # to Responses providers using the same policy as chat APIs.
                from .llmcapa_util import apply_shared_max_tokens

                apply_shared_max_tokens(
                    resp_kwargs,
                    model_id=depname,
                    provider=provider,
                    key="max_output_tokens",
                )
                if instructions_str is not None:
                    resp_kwargs["instructions"] = instructions_str
                _has_hosted_video_tool = any(
                    isinstance(item, dict) and item.get("type") == "video_read"
                    for item in req_tools or []
                )
                if req_tools and (send_tools_this_round or _has_hosted_video_tool):
                    resp_kwargs["tools"] = req_tools
                    resp_kwargs["tool_choice"] = "auto"

                apply_openai_responses_structured_output(
                    resp_kwargs,
                    provider=provider,
                    messages=call_messages,
                    model_id=depname,
                )

                apply_openrouter_responses_compat(
                    resp_kwargs,
                    provider=provider,
                    depname=depname,
                )

                # Ollama Responses-API compatibility workarounds
                apply_ollama_responses_compat(
                    resp_kwargs,
                    provider=provider,
                    depname=depname,
                )

                # DeepSeek Responses-API compatibility workarounds
                apply_deepseek_responses_compat(
                    resp_kwargs,
                    provider=provider,
                    depname=depname,
                )

                # When using previous_response_id, the instructions from the
                # first turn are already retained by the server. Sending them
                # again is redundant and some providers (e.g. xAI) reject it.
                if _prev_rid is not None:
                    resp_kwargs.pop("instructions", None)

                if provider == "lmstudio":
                    from .providers.llm_lmstudio import apply_lmstudio_transport

                    apply_lmstudio_transport(resp_kwargs, responses=True)

                if stream_responses:
                    from .providers.llm_vllm_usage import capture_vllm_responses_usage

                    vllm_stream_usage.clear()
                    _stream_result = call_maybe_thread_fn(
                        lambda: parse_responses_stream(
                            capture_vllm_responses_usage(
                                create_vllm_responses(
                                    client,
                                    resp_kwargs,
                                    provider=provider,
                                    stream=True,
                                ),
                                provider=provider,
                                sink=vllm_stream_usage,
                            ),
                            provider=provider,
                            # In Web mode, parse_responses_stream streams deltas via core.log_message.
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
                            callbacks=build_stream_callbacks(
                                print_delta_fn=(
                                    None
                                    if bool(getattr(core, "_is_web", False))
                                    else (
                                        getattr(core, "print_stream_delta", None)
                                        or (
                                            lambda s: (
                                                print(s, end="", flush=True)
                                                if s
                                                else None
                                            )
                                        )
                                    )
                                ),
                                core=core,
                            ),
                        )
                    )
                    (
                        assistant_text,
                        reasoning_content,
                        tool_calls_list,
                        _stream_rid,
                        _stream_output_items,
                    ) = _stream_result
                    if core is not None:
                        try:
                            setattr(
                                core,
                                "_last_responses_output_items",
                                _stream_output_items,
                            )
                        except Exception:
                            pass
                    if (
                        _should_track_rid
                        and _stream_rid
                        and isinstance(responses_state, dict)
                    ):
                        responses_state["previous_response_id"] = _stream_rid
                        from .core import _save_responses_state, set_active_response

                        set_active_response(_stream_rid, status="completed")

                        _save_responses_state()
                    # A successful streaming Responses API request also clears
                    # the stale marker set by an earlier fallback.
                    _clear_stale_rid_after_success()
                    # ensure newline after streaming output
                    if (
                        assistant_text
                        and not bool(getattr(core, "_is_web", False))
                        and not assistant_text.endswith("\n")
                    ):
                        print("")
                else:

                    def _create_responses_with_effort_fallback() -> Any:
                        try:
                            return create_vllm_responses(
                                client, resp_kwargs, provider=provider
                            )
                        except Exception as e:
                            err_text = str(e).lower()
                            effort = None
                            if isinstance(resp_kwargs.get("reasoning"), dict):
                                effort = resp_kwargs["reasoning"].get("effort")

                            # Only fall back for effort-related rejections.
                            # Keep reasoning.summary if present (e.g. Meta).
                            if effort == "minimal" and (
                                "reasoning.effort" in err_text
                                or "invalid value" in err_text
                                or "unsupported" in err_text
                            ):
                                _rk = resp_kwargs.get("reasoning")
                                _rk = dict(_rk) if isinstance(_rk, dict) else {}
                                _rk["effort"] = "low"
                                resp_kwargs["reasoning"] = _rk
                                return create_vllm_responses(
                                    client, resp_kwargs, provider=provider
                                )
                            if effort == "xhigh" and (
                                "reasoning.effort" in err_text
                                or "invalid value" in err_text
                                or "unsupported" in err_text
                            ):
                                _rk = resp_kwargs.get("reasoning")
                                _rk = dict(_rk) if isinstance(_rk, dict) else {}
                                _rk["effort"] = "high"
                                resp_kwargs["reasoning"] = _rk
                                return create_vllm_responses(
                                    client, resp_kwargs, provider=provider
                                )
                            raise

                    _resp_result = call_maybe_thread_fn(
                        lambda: parse_responses_response(
                            _create_responses_with_effort_fallback(),
                            core=core,
                            provider=provider,
                        )
                    )
                    (
                        assistant_text,
                        reasoning_content,
                        tool_calls_list,
                        _resp_rid,
                        _resp_output_items,
                    ) = _resp_result
                    # Auto mode uses the non-streaming Responses path. When the
                    # response requests tools, the final-answer renderer will
                    # not run for this turn, so render its summary here.
                    if reasoning_content and tool_calls_list:
                        render_tool_call_reasoning(
                            reasoning_content,
                            provider=provider.capitalize(),
                            core=core,
                        )
                    if core is not None:
                        try:
                            setattr(
                                core, "_last_responses_output_items", _resp_output_items
                            )
                        except Exception:
                            pass
                    if (
                        _should_track_rid
                        and _resp_rid
                        and isinstance(responses_state, dict)
                    ):
                        responses_state["previous_response_id"] = _resp_rid
                        from .core import _save_responses_state, set_active_response

                        set_active_response(_resp_rid, status="completed")

                        _save_responses_state()

                    # Auto retry (non-streaming only): if output looks unusable, retry once with higher effort.
                    if (
                        _reasoning == "auto"
                        and _effort_used
                        in ("minimal", "low", "medium", "high", "xhigh")
                        and not tool_calls_list
                        and _auto_low_quality(_auto_user_text, assistant_text)
                    ):
                        _next_effort = _bump_effort(_effort_used)
                        if _next_effort in (
                            "minimal",
                            "low",
                            "medium",
                            "high",
                            "xhigh",
                        ):
                            try:
                                core.set_status(True, f"LLM:auto->{_next_effort}")
                            except Exception:
                                pass
                            _rk2 = resp_kwargs.get("reasoning")
                            _rk2 = dict(_rk2) if isinstance(_rk2, dict) else {}
                            _rk2["effort"] = _next_effort
                            resp_kwargs["reasoning"] = _rk2
                            resp = call_maybe_thread_fn(
                                lambda: create_vllm_responses(
                                    client, resp_kwargs, provider=provider
                                )
                            )
                            (
                                assistant_text,
                                reasoning_content,
                                tool_calls_list,
                                _retry_rid,
                                _retry_output_items,
                            ) = parse_responses_response(
                                resp,
                                core=core,
                                provider=provider,
                            )
                            if core is not None:
                                try:
                                    setattr(
                                        core,
                                        "_last_responses_output_items",
                                        _retry_output_items,
                                    )
                                except Exception:
                                    pass
                            if (
                                _should_track_rid
                                and _retry_rid
                                and isinstance(responses_state, dict)
                            ):
                                responses_state["previous_response_id"] = _retry_rid
                                from .core import (
                                    _save_responses_state,
                                    set_active_response,
                                )

                                set_active_response(_retry_rid, status="completed")

                                _save_responses_state()

                    # A successful Responses API request (including a retry)
                    # means the stale marker is no longer needed.
                    _clear_stale_rid_after_success()
            else:
                context_tool_specs = getattr(core, "context_tool_specs", None)
                req_tools = (
                    context_tool_specs
                    if send_tools_this_round and context_tool_specs is not None
                    else (tools.get_tool_specs() if send_tools_this_round else None)
                )
                if send_tools_this_round:
                    if provider == "sarashina":
                        if round_count <= 1:
                            req_tools = _initial_sarashina_chat_completion_tools(
                                req_tools
                            )
                        else:
                            req_tools = _limit_chat_completion_tools(
                                req_tools, call_messages
                            )
                    elif provider in ("openai", "azure"):
                        if round_count <= 1:
                            req_tools = _initial_chat_completion_tools(req_tools)
                        else:
                            req_tools = _limit_chat_completion_tools(
                                req_tools, call_messages
                            )
                    tools.log_tools_being_sent(req_tools, where="chatcompletions")
                    if tool_discovery_debug_enabled():
                        record_tool_discovery_debug(
                            resolve_tool_discovery(
                                provider=provider,
                                depname=depname,
                                use_responses_api=False,
                            ),
                            provider=provider,
                            depname=depname,
                            use_responses_api=False,
                            tool_names=tools.format_tool_names_for_log(req_tools),
                            where="chatcompletions",
                            session_id=str(getattr(core, "SESSION_ID", "") or ""),
                        )
                if provider == "sarashina" and req_tools is not None:
                    from .providers.openai_projection_policy import (
                        sanitize_sarashina_tool_specs,
                    )

                    req_tools = sanitize_sarashina_tool_specs(req_tools)
                    # Sarashina treats tools as optional; an empty array may be
                    # rejected, so omit both tools and tool_choice when disabled.
                    if not req_tools:
                        req_tools = None

                # Resolve temperature (Inception requires 0.5..1.0; use its
                # documented default rather than the generic tool-use default).
                default_temp = 0.75 if provider == "inception" else 0.2
                temp_env_name = temperature_env_name(provider)
                temp_env = env_get(temp_env_name) if temp_env_name else ""
                if not temp_env:
                    temp_env = env_get("UAGENT_TEMPERATURE") or ""

                resolved_temp = default_temp
                if temp_env.strip():
                    try:
                        resolved_temp = float(temp_env.strip())
                    except ValueError:
                        pass
                if provider == "inception":
                    # Mercury accepts temperatures in the inclusive range
                    # 0.5..1.0.
                    resolved_temp = min(1.0, max(0.5, resolved_temp))

                chat_messages = _normalize_chat_image_content(call_messages)
                if provider in {"llama_cpp", "vllm"}:
                    chat_messages = normalize_llama_cpp_messages(chat_messages)
                if provider == "sarashina":
                    from .providers.openai_projection_policy import (
                        sanitize_sarashina_messages,
                    )

                    chat_messages = sanitize_sarashina_messages(chat_messages)
                if provider == "muse_inference":
                    from .providers.llm_muse_inference import (
                        normalize_muse_inference_messages,
                    )

                    chat_messages = normalize_muse_inference_messages(chat_messages)
                chat_kwargs: dict[str, Any] = {
                    "model": depname,
                    "messages": chat_messages,
                    "temperature": resolved_temp,
                }
                if provider == "sarashina":
                    from .providers.openai_projection_policy import (
                        sarashina_reasoning_effort,
                    )

                    _sarashina_effort = sarashina_reasoning_effort(
                        depname,
                        chat_messages,
                    )
                    if _sarashina_effort:
                        chat_kwargs["reasoning_effort"] = _sarashina_effort
                if provider == "muse_inference":
                    from .providers.openai_projection_policy import (
                        muse_inference_reasoning_effort,
                    )

                    _muse_effort = muse_inference_reasoning_effort(
                        depname, chat_messages
                    )
                    if _muse_effort:
                        chat_kwargs["reasoning_effort"] = _muse_effort
                if provider == "inception":
                    # Mercury exposes reasoning control through the
                    # Chat Completions `reasoning_effort` field. Prefer the
                    # model-specific values published by llmcapa.
                    _reasoning = (
                        (env_get("UAGENT_REASONING", "medium") or "medium")
                        .strip()
                        .lower()
                    )
                    _valid_efforts: list[str] = []
                    try:
                        from .llmcapa_util import get_capability

                        _cap = get_capability(depname, provider)
                        if _cap is not None and getattr(
                            _cap, "supports_reasoning_effort", False
                        ):
                            _valid_efforts = [
                                str(v).lower()
                                for v in (_cap.get_reasoning_effort_values() or [])
                                if str(v).strip()
                            ]
                    except Exception:
                        pass
                    if not _valid_efforts:
                        _valid_efforts = ["low", "medium", "high"]
                    _requested_effort = {
                        "minimal": "low",
                        "off": "low",
                        "auto": "medium",
                    }.get(_reasoning, _reasoning)
                    if _requested_effort in _valid_efforts:
                        _inception_effort = _requested_effort
                    elif "medium" in _valid_efforts:
                        _inception_effort = "medium"
                    else:
                        _inception_effort = _valid_efforts[0]
                    chat_kwargs["reasoning_effort"] = _inception_effort
                    _diffusing = stream_responses and (
                        env_get("UAGENT_INCEPTION_DIFFUSING", "1") or ""
                    ).strip().lower() in ("1", "true", "yes", "on")
                    if _diffusing:
                        chat_kwargs["extra_body"] = {"diffusing": True}
                if provider == "llama_cpp":
                    _apply_llama_cpp_reasoning_kwargs(chat_kwargs)
                # OpenAI Fast mode is intentionally not applied to Azure or
                # other OpenAI-compatible providers.
                if provider == "openai" and _openai_fast_mode_enabled():
                    chat_kwargs["service_tier"] = "fast"
                # Use one verbosity-linked output budget across chat providers.
                from .llmcapa_util import (
                    apply_shared_max_tokens,
                    openai_uses_max_completion_tokens,
                )

                _chat_token_key = (
                    "max_completion_tokens"
                    if provider in {"inception", "sarashina"}
                    or openai_uses_max_completion_tokens(depname, provider)
                    else "max_tokens"
                )
                apply_shared_max_tokens(
                    chat_kwargs,
                    model_id=depname,
                    provider=provider,
                    key=_chat_token_key,
                )
                if provider == "sarashina" and _chat_token_key in chat_kwargs:
                    chat_kwargs[_chat_token_key] = min(
                        int(chat_kwargs[_chat_token_key]), 8000
                    )
                top_p_env = (env_get("UAGENT_TOP_P") or "").strip()
                if top_p_env:
                    try:
                        chat_kwargs["top_p"] = float(top_p_env)
                    except ValueError:
                        pass
                if send_tools_this_round and req_tools is not None:
                    chat_kwargs["tools"] = req_tools
                    chat_kwargs["tool_choice"] = "auto"
                    if provider == "llama_cpp":
                        # llama-server and the uagent executor both support
                        # parallel calls; unsafe tools are still serialized by
                        # _execute_tool_calls based on their safety policy.
                        chat_kwargs["parallel_tool_calls"] = True

                apply_openai_chat_structured_output(
                    chat_kwargs,
                    provider=provider,
                    messages=call_messages,
                    model_id=depname,
                )

                # OpenRouter provider routing / extensions (optional)
                apply_openrouter_extra_body(chat_kwargs, provider=provider)

                # Ollama provider routing / extensions (optional)
                apply_ollama_extra_body(
                    chat_kwargs, provider=provider, messages=call_messages
                )

                # llama-server sampling extensions (optional)
                apply_llama_cpp_extra_body(
                    chat_kwargs, provider=provider, messages=call_messages
                )

                # OpenRouter/Azure-proxy tool schema compatibility workarounds
                apply_openrouter_tool_schema_compat(chat_kwargs, provider=provider)

                # Final OpenRouter/Azure-proxy compatibility sync
                finalize_tool_schema_sync(chat_kwargs, provider=provider)

                # OpenRouter-specific fallback models support (does not affect other providers)
                apply_openrouter_fallback_models(
                    chat_kwargs, provider=provider, depname=depname
                )

                # OpenAI/Azure Chat Completions require an explicit
                # non-reasoning effort when function tools are used with
                # models whose default reasoning mode is enabled.
                if provider in ("openai", "azure") and send_tools_this_round:
                    chat_kwargs.pop("reasoning", None)
                    chat_kwargs["reasoning_effort"] = "none"

                if provider == "lmstudio":
                    from .providers.llm_lmstudio import apply_lmstudio_transport

                    apply_lmstudio_transport(chat_kwargs, responses=False)

                if provider == "foundry_local":
                    from .providers.llm_foundry_local import debug_foundry_local_runtime

                    _foundry_specs = chat_kwargs.get("tools") or ()
                    _foundry_tool_names = []
                    for _spec in _foundry_specs:
                        if not isinstance(_spec, dict):
                            continue
                        _function = _spec.get("function") or {}
                        _name = (
                            _function.get("name") if isinstance(_function, dict) else ""
                        )
                        if isinstance(_name, str) and _name:
                            _foundry_tool_names.append(_name)
                    debug_foundry_local_runtime(
                        "request",
                        model=depname,
                        transport="chat_completions",
                        streaming=False,
                        message_count=len(chat_kwargs.get("messages") or ()),
                        tool_count=len(_foundry_specs),
                        tool_names=_foundry_tool_names,
                    )

                if provider == "sarashina" and (
                    (env_get("UAGENT_DEBUG_OPENAI_RUNTIME", "") or "").strip().lower()
                    in {"1", "true", "yes", "on"}
                ):
                    from .providers.openai_projection_policy import (
                        sarashina_message_shapes,
                        sarashina_tool_schema_field_names,
                        sarashina_tool_schema_fields_by_tool,
                    )

                    _debug_tools = chat_kwargs.get("tools") or ()
                    _debug_tool_names = []
                    for _debug_tool in _debug_tools:
                        if not isinstance(_debug_tool, dict):
                            continue
                        _debug_function = _debug_tool.get("function") or {}
                        _debug_name = (
                            _debug_function.get("name")
                            if isinstance(_debug_function, dict)
                            else ""
                        )
                        if isinstance(_debug_name, str) and _debug_name:
                            _debug_tool_names.append(_debug_name)
                    print(
                        "[SARASHINA_DEBUG] request shape: "
                        + json.dumps(
                            {
                                "request_fields": sorted(set(chat_kwargs) | {"stream"}),
                                "message_shapes": sarashina_message_shapes(
                                    chat_kwargs.get("messages") or ()
                                ),
                                "stream": bool(stream_responses),
                                "tool_count": len(chat_kwargs.get("tools") or ()),
                                "tool_names": _debug_tool_names,
                                "tool_schema_fields": sarashina_tool_schema_field_names(
                                    chat_kwargs.get("tools") or ()
                                ),
                                "tool_schema_fields_by_tool": sarashina_tool_schema_fields_by_tool(
                                    chat_kwargs.get("tools") or ()
                                ),
                            },
                            ensure_ascii=False,
                            sort_keys=True,
                        )
                    )

                if (
                    provider == "lmstudio"
                    and stream_responses
                    and (env_get("UAGENT_LMSTUDIO_TRANSPORT", "") or "").strip().lower()
                    == "sdk"
                ):
                    from .runtime.legacy_lmstudio_sdk_stream import (
                        collect_lmstudio_sdk_stream,
                    )

                    resp = call_maybe_thread_fn(
                        lambda: collect_lmstudio_sdk_stream(
                            client.chat.completions.create(**chat_kwargs, stream=True),
                            core=core,
                        )
                    )
                elif provider == "inception" and stream_responses:
                    inception_stream_usage: list[dict[str, int]] = []

                    # Inception exposes streaming on Chat Completions rather
                    # than the Responses API. Reuse the OpenAI-compatible
                    # tool/reasoning delta parser.
                    def _legacy_inception_stream() -> Any:
                        return _render_inception_stream(
                            client.chat.completions.create(**chat_kwargs, stream=True),
                            diffusing=_diffusing,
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
                            usage_sink=inception_stream_usage,
                        )

                    # The Inception fallback span ends inside the traced
                    # waiter, before this caller resumes. Expose its local
                    # usage sink so the waiter can publish on successful
                    # return while the span is still open.
                    _legacy_inception_stream._uag_inception_usage_sink = (
                        inception_stream_usage
                    )

                    use_orchestrator = (
                        _inception_registry_enabled()
                        if provider == "inception"
                        else _env_default_on("UAGENT_ROUND_ORCHESTRATOR")
                    )
                    if use_orchestrator:
                        try:
                            from .runtime.context_plan_builder import build_context_plan
                            from .providers.runtime_registry import (
                                build_provider_runtime_registry,
                            )
                            from .runtime.round_identity import (
                                CredentialStoreWorkspaceKeyProvider,
                                RoundIdentityFactory,
                            )
                            from .runtime.round_orchestrator import RoundOrchestrator

                            stream_id = "inception-" + uuid.uuid4().hex
                            identifiers = RoundIdentifiers(
                                turn_id=stream_id,
                                round_id=stream_id,
                                attempt_id=stream_id,
                                request_id=stream_id,
                                stream_id=stream_id,
                                session_generation=_responses_session_generation(core),
                            )
                            workspace_id = str(getattr(core, "workdir", "") or ".")
                            identity_factory = RoundIdentityFactory(
                                workspace_id,
                                CredentialStoreWorkspaceKeyProvider(),
                            )
                            plan = build_context_plan(
                                workspace_id=workspace_id,
                                messages=call_messages,
                                tool_specs=req_tools or (),
                                policy={"provider": provider, "model": depname},
                            )
                            options = dict(chat_kwargs)
                            for key in ("model", "messages", "tools", "tool_choice"):
                                options.pop(key, None)
                            registry = build_provider_runtime_registry(
                                provider="inception",
                                client=client,
                                model=depname,
                                identifiers=identifiers,
                                options=options,
                            )
                            cancellation = getattr(core, "cancellation_token", None)
                            if cancellation is None:
                                cancellation = type(
                                    "NoCancellation",
                                    (),
                                    {"is_cancelled": lambda self: False},
                                )()
                            orchestrated = RoundOrchestrator(registry).run(
                                plan,
                                provider="inception",
                                session={"identity_factory": identity_factory},
                                cancellation=cancellation,
                            )
                            assistant_text, reasoning_content, tool_calls_list = (
                                render_inception_stream_events(
                                    iter(orchestrated.events),
                                    diffusing=_diffusing,
                                    print_delta_fn=getattr(
                                        core, "print_stream_delta", None
                                    ),
                                    core=core,
                                    callbacks=build_inception_stream_callbacks(
                                        print_delta_fn=getattr(
                                            core, "print_stream_delta", None
                                        ),
                                        core=core,
                                    ),
                                )
                            )
                        except Exception:
                            assistant_text, reasoning_content, tool_calls_list = (
                                call_maybe_thread_fn(_legacy_inception_stream)
                            )
                    else:
                        assistant_text, reasoning_content, tool_calls_list = (
                            call_maybe_thread_fn(_legacy_inception_stream)
                        )
                    # Only the owning waiter publishes completed legacy
                    # streaming usage; abandoned workers cannot update core.
                    if inception_stream_usage and core is not None:
                        core._last_responses_usage = inception_stream_usage[-1]
                    resp = None
                else:
                    resp = call_maybe_thread_fn(
                        lambda: client.chat.completions.create(**chat_kwargs)
                    )
            break
        except Exception as e:
            # Clear previous_response_id on any error (may be stale)
            if isinstance(responses_state, dict):
                responses_state.pop("previous_response_id", None)
                from .core import _save_responses_state

                _save_responses_state()

            # NOTE: i18n function _ is a global import, but some exception paths
            # previously triggered UnboundLocalError: '_' due to local-scope issues.
            # Use a safe fallback translator to avoid crashing while reporting errors.
            def _t(s: str) -> str:
                return s

            try:
                _t = _
            except Exception:
                pass

            # Handle OpenAI's structured context_length_exceeded code as well
            # as older SDK error messages that only mention the context window.
            from .runtime.llm_error_classifier import is_context_overflow_error

            if is_context_overflow_error(e):
                _record_request_error(e)
                if not _context_overflow_retried:
                    try:
                        retry_messages = list(call_messages)
                        rollback = _rollback_largest_recent_history(
                            retry_messages, preserve_latest_user=True
                        )
                    except Exception:
                        rollback = None
                        retry_messages = None
                    if (
                        rollback is not None
                        and retry_messages is not None
                        and rollback.get("removed", 0) > 0
                        and rollback.get("size", 0) > 512
                        and _authorize_retry(
                            "context_overflow", f"{provider}:{depname}"
                        )
                    ):
                        _context_overflow_retried = True
                        call_messages = _normalize_surrogates(retry_messages)
                        stop_round_spinner()
                        print(
                            error_prefix
                            + _t(
                                "Context limit exceeded; retrying once with older "
                                "history reduced and the latest user request kept."
                            )
                        )
                        continue
                print(error_prefix + _t("Input exceeds the context window."))
                _maybe_print_certifi_where(e)
                print(exception_text(e))
                return False, client, "", "", []

            def _err_text_of(exc: BaseException) -> str:
                parts = [str(exc)]
                body = getattr(exc, "body", None)
                if body is not None:
                    parts.append(str(body))
                raw = getattr(exc, "response", None)
                if raw is not None:
                    try:
                        parts.append(str(getattr(raw, "text", "") or ""))
                    except Exception:
                        pass
                return "\n".join(parts).lower()

            def _is_stale_previous_response_error(exc: BaseException) -> bool:
                err_text = _err_text_of(exc)
                markers = (
                    "no tool call found",
                    "no tool output found",
                    "previous_response_id",
                    "invalid_prompt",
                    "expected null, received string",
                    # Meta may report an expired Responses continuation without
                    # naming previous_response_id explicitly.
                    "referenced response not found",
                    "response not found or expired",
                )
                return any(m in err_text for m in markers) or (
                    "response with id" in err_text and "not found" in err_text
                )

            def _retry_without_previous_response_id(exc: BaseException) -> bool:
                """One-shot full-history retry after a bad previous_response_id."""
                nonlocal _stale_rid_retried
                if _stale_rid_retried:
                    stop_round_spinner()
                    print(
                        error_prefix
                        + _(
                            "The Responses API rejected the full-history "
                            "retry; starting a new session is required."
                        )
                    )
                    try:
                        from .core import clear_responses_continuation

                        clear_responses_continuation()
                    except Exception:
                        if isinstance(responses_state, dict):
                            responses_state.pop("previous_response_id", None)
                            responses_state["_stale_rid_occurred"] = True
                    return False
                if not _authorize_retry("stale_continuation", str(exc)):
                    return False
                _stale_rid_retried = True
                if isinstance(responses_state, dict):
                    responses_state.pop("previous_response_id", None)
                    responses_state["_stale_rid_occurred"] = True
                    from .core import _save_responses_state

                    _save_responses_state()
                # Clear the spinner line first (no-op when disabled).
                stop_round_spinner()
                _used_rid = bool(_prev_rid) if "_prev_rid" in locals() else True
                if _used_rid:
                    print(
                        error_prefix
                        + _(
                            "Stale previous_response_id. "
                            "Retrying with full history..."
                        )
                    )
                else:
                    print(
                        error_prefix
                        + _(
                            "Responses tool chain rejected. "
                            "Retrying with sanitized full history..."
                        )
                    )
                return True

            _is_bad_request = is_openai_error(e, "BadRequestError")
            if (
                use_responses_api
                and not _responses_proxy_retried
                and _is_zscaler_responses_block(e)
            ):
                if not _authorize_retry("transport", "responses proxy block"):
                    return False, client, "", "", []
                _responses_proxy_retried = True
                stop_round_spinner()
                print(
                    error_prefix
                    + "Responses API request was blocked by the proxy; "
                    + "retrying once..."
                )
                continue
            _is_resp_validation = is_openai_error(e, "APIResponseValidationError")
            _has_previous_response_id = (
                bool(_prev_rid) if "_prev_rid" in locals() else False
            )
            _is_vllm_previous_response_not_found = (
                provider.strip().lower() == "vllm"
                and _has_previous_response_id
                and getattr(e, "status_code", None) == 404
                and _is_stale_previous_response_error(e)
            )
            if (
                _is_bad_request
                or _is_resp_validation
                or _is_vllm_previous_response_not_found
            ):
                err_text = _err_text_of(e)
                if (
                    _is_bad_request
                    and "does not support tools" in err_text
                    and _authorize_retry("feature_fallback", "tools unsupported")
                ):
                    print(
                        error_prefix
                        + _(
                            "Model does not support tools. "
                            "Auto-disabling tools and retrying..."
                        )
                    )
                    from . import core as _core_module

                    _core_module.tools_enabled = False
                    send_tools_this_round = False
                    # Without tools the skill catalog only points at a tool
                    # the model cannot call; later rounds drop it from the
                    # history too.
                    from .runtime.skills_catalog import without_catalog

                    call_messages = without_catalog(call_messages)
                    continue
                if (
                    _is_bad_request
                    and "does not support thinking" in err_text
                    and _authorize_retry("feature_fallback", "thinking unsupported")
                ):
                    print(
                        error_prefix
                        + _(
                            "Model does not support thinking. "
                            "Disabling thinking and retrying..."
                        )
                    )
                    _thinking_disabled = True
                    resp_kwargs.pop("reasoning", None)
                    continue
                # A Responses continuation can fail when the stored
                # previous_response_id is stale, incomplete, or unsupported
                # (e.g. OpenRouter expects null and may return invalid_prompt
                # with a non-integer error.code that surfaces as
                # APIResponseValidationError).
                if _is_stale_previous_response_error(e):
                    if _retry_without_previous_response_id(e):
                        continue
                    stop_round_spinner()
                    _record_request_error(e)
                    return False, client, "", "", []
                stop_round_spinner()
                _record_request_error(e)
                print(error_prefix + _("400 BadRequest"))
                print(
                    error_prefix
                    + _("Error code: %(code)s - %(err)s")
                    % {
                        "code": getattr(e, "status_code", 400) or 400,
                        "err": exception_text(e),
                    }
                )
                return False, client, "", "", []
            if is_openai_error(e, "APIConnectionError"):
                from .providers.util_providers import (
                    is_ssl_cert_error,
                    set_ssl_verify_disabled,
                )

                if is_ssl_cert_error(e):
                    if not _authorize_retry("client_recreate", "ssl verification"):
                        _record_request_error(e)
                        return False, client, "", "", []
                    print(
                        error_prefix
                        + _t(
                            "SSL certificate verification failed. Auto-disabling SSL verify and retrying..."
                        )
                    )
                    _maybe_print_certifi_where(e)
                    set_ssl_verify_disabled(True)
                    new_client = make_client_fn(core)[1]
                    if new_client is not None:
                        client = new_client
                    continue
                stop_round_spinner()
                print(error_prefix + _t("Connection error"))
                _maybe_print_certifi_where(e)
                print(exception_text(e))
                _record_request_error(e)
                return False, client, "", "", []
            if isinstance(e, URLError):
                stop_round_spinner()
                print(_("[Network Error]"))
                _maybe_print_certifi_where(e)
                print(exception_text(e))
                _record_request_error(e)
                return False, client, "", "", []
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
                if not _authorize_retry("transport", exception_text(e)):
                    action = "give_up"
            if action == "retry":
                if new_client is not None:
                    client = new_client
                continue
            if action == "give_up":
                print(
                    error_prefix
                    + _("429 retry limit (%(max_retries)s) reached.")
                    % {"max_retries": max_retries_429}
                )
                _maybe_print_certifi_where(e)
                print(exception_text(e))
                _record_request_error(e)
                return False, client, "", "", []
            stop_round_spinner()
            print(
                "[LLM Error] " + _t("Unexpected exception.") + " " + exception_text(e)
            )
            _maybe_print_certifi_where(e)
            _record_request_error(e)
            return False, client, "", "", []
        finally:
            if video_file_ids:
                from .providers.openai_video import delete_uploaded_video_files

                delete_uploaded_video_files(client, video_file_ids)

    try:
        if use_responses_api:
            # Responses API: assistant_text/tool_calls_list are already parsed above
            # - streaming: parse_responses_stream(resp)
            # - non-streaming: parse_responses_response(resp, core=core)
            pass
        else:
            if provider == "inception" and stream_responses and resp is None:
                return True, client, assistant_text, reasoning_content, tool_calls_list
            if resp is None:
                print("[ERROR] " + _("Response error: resp is None."))
                return False, client, "", "", []
            if resp.choices is None or len(resp.choices) == 0:
                print("[ERROR] " + _("Response error: resp.choices is None or empty."))
                return False, client, "", "", []
            choice = resp.choices[0]
            msg = choice.message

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
                        "function": {
                            "name": fn_name,
                            "arguments": fn_args,
                        },
                    }
                )

            raw_content = getattr(msg, "content", "")
            if isinstance(raw_content, str):
                assistant_text = raw_content
            elif raw_content is None:
                assistant_text = ""
            elif isinstance(raw_content, list):
                parts = []
                for item in raw_content:
                    if isinstance(item, str):
                        parts.append(item)
                    elif isinstance(item, dict):
                        if isinstance(item.get("text"), str):
                            parts.append(item["text"])
                        elif isinstance(item.get("content"), str):
                            parts.append(item["content"])
                        elif isinstance(item.get("value"), str):
                            parts.append(item["value"])
                    else:
                        txt = getattr(item, "text", None)
                        if isinstance(txt, str):
                            parts.append(txt)
                assistant_text = "".join(parts)
            else:
                assistant_text = str(raw_content)

            # Extract reasoning_content if present (e.g. o1/o3, OpenRouter reasoning models)
            # Official OpenRouter SDK returns reasoning in `reasoning` (not `reasoning_content`).
            _rc = getattr(msg, "reasoning_content", None)
            if not (isinstance(_rc, str) and _rc):
                _rc = getattr(msg, "reasoning", None)
            if isinstance(_rc, str) and _rc:
                reasoning_content = _rc

            if not tool_calls_list:
                assistant_text, recovered_tool_calls = parse_assistant_text_tool_calls(
                    assistant_text
                )
                if recovered_tool_calls:
                    tool_calls_list = recovered_tool_calls

            # For a normal non-streaming answer, the common final-answer path
            # displays reasoning_content. Display it here only for a tool-call
            # turn, which does not go through that final-answer path.
            if reasoning_content and tool_calls_list:
                render_tool_call_reasoning(
                    reasoning_content,
                    provider=provider.capitalize(),
                    core=core,
                )
            if provider == "foundry_local":
                from .providers.llm_foundry_local import debug_foundry_local_runtime

                debug_foundry_local_runtime(
                    "response",
                    model=depname,
                    finish_reason=getattr(choice, "finish_reason", None),
                    tool_call_count=len(tool_calls_list),
                    assistant_chars=len(assistant_text),
                )

    except Exception as e:
        _record_request_error(e)
        print("[ERROR] " + _("Error while parsing response: %(err)s") % {"err": e})
        traceback.print_exc()
        return False, client, "", "", []

    if provider == "vllm":
        from .providers.llm_vllm_usage import publish_vllm_legacy_usage

        if use_responses_api and stream_responses:
            raw_usage = vllm_stream_usage[-1] if vllm_stream_usage else None
        elif use_responses_api:
            raw_usage = getattr(core, "_last_responses_usage", None)
        else:
            raw_usage = getattr(resp, "usage", None)
        # A missing/aborted response must not relabel old usage as fresh.
        if raw_usage is not legacy_usage_before:
            publish_vllm_legacy_usage(
                core,
                raw_usage,
                responses=use_responses_api,
                response=None if use_responses_api else resp,
            )

    if not use_responses_api and provider != "vllm":
        # All other OpenAI-compatible Chat fallbacks share this response path.
        # vLLM has its own dedicated publisher above.
        from .runtime.provider_usage import openai_compatible_usage_to_dict

        measured_usage = openai_compatible_usage_to_dict(
            getattr(resp, "usage", None), responses=False, provider=provider
        )
        if measured_usage:
            from .runtime.observability.runtime import response_metadata_snapshot

            measured_usage.update(response_metadata_snapshot(resp))
        if measured_usage and core is not None:
            try:
                core._last_responses_usage = measured_usage
            except (AttributeError, TypeError):
                pass

    _record_legacy_usage_telemetry(
        core=core,
        provider=provider,
        model=depname,
        before=legacy_usage_before,
    )
    return True, client, assistant_text, reasoning_content, tool_calls_list


def _call_deepseek_round(
    *,
    client: Any,
    depname: str,
    call_messages: list[dict[str, Any]],
    core: Any,
    make_client_fn: Any,
    call_maybe_thread_fn: Any,
    send_tools_this_round: bool,
    max_retries_429: int,
    retry_base: float,
    retry_cap: float,
    provider: str = "deepseek",
) -> tuple[bool, Any, str, str, list[dict[str, Any]]]:
    """Thin wrapper: delegates to providers/llm_deepseek.py (DeepSeek/MiMo).

    Returns ``(ok, client, assistant_text, reasoning_content, tool_calls_list)``.
    """
    stream = _env_default_true("UAGENT_STREAMING", default=True)
    return deepseek_chat_with_tools(
        client,
        depname,
        call_messages,
        core=core,
        make_client_fn=make_client_fn,
        call_maybe_thread_fn=call_maybe_thread_fn,
        send_tools_this_round=send_tools_this_round,
        max_retries_429=max_retries_429,
        retry_base=retry_base,
        retry_cap=retry_cap,
        stream=stream,
        provider=provider,
        callbacks=build_stream_callbacks(
            print_delta_fn=(
                None
                if bool(getattr(core, "_is_web", False))
                else (
                    getattr(core, "print_stream_delta", None)
                    or (lambda s: print(s, end="", flush=True) if s else None)
                )
            ),
            core=core,
        ),
    )


def _call_zai_round(
    *,
    client: Any,
    depname: str,
    call_messages: list[dict[str, Any]],
    core: Any,
    make_client_fn: Any,
    call_maybe_thread_fn: Any,
    send_tools_this_round: bool,
    max_retries_429: int,
    retry_base: float,
    retry_cap: float,
) -> tuple[bool, Any, str, str, list[dict[str, Any]]]:
    """Thin wrapper: delegates to providers/llm_zai.py (Z.AI / zai-sdk).

    Returns ``(ok, client, assistant_text, reasoning_content, tool_calls_list)``.
    """
    from .providers.llm_zai import zai_chat_with_tools

    stream = _env_default_true("UAGENT_STREAMING", default=True)
    return zai_chat_with_tools(
        client,
        depname,
        call_messages,
        core=core,
        make_client_fn=make_client_fn,
        call_maybe_thread_fn=call_maybe_thread_fn,
        send_tools_this_round=send_tools_this_round,
        max_retries_429=max_retries_429,
        retry_base=retry_base,
        retry_cap=retry_cap,
        stream=stream,
        callbacks=build_stream_callbacks(
            print_delta_fn=(
                None
                if bool(getattr(core, "_is_web", False))
                else (
                    getattr(core, "print_stream_delta", None)
                    or (lambda s: print(s, end="", flush=True) if s else None)
                )
            ),
            core=core,
        ),
    )


def _call_vercel_round(
    *,
    client: Any,
    depname: str,
    call_messages: list[dict[str, Any]],
    core: Any,
    make_client_fn: Any,
    call_maybe_thread_fn: Any,
    send_tools_this_round: bool,
    max_retries_429: int,
    retry_base: float,
    retry_cap: float,
) -> tuple[bool, Any, str, str, list[dict[str, Any]]]:
    """Thin wrapper: delegates to providers/llm_vercel.py (Vercel AI Gateway).

    Returns ``(ok, client, assistant_text, reasoning_content, tool_calls_list)``.
    """
    stream = _env_default_true("UAGENT_STREAMING", default=True)
    return vercel_chat_with_tools(
        client,
        depname,
        call_messages,
        core=core,
        make_client_fn=make_client_fn,
        call_maybe_thread_fn=call_maybe_thread_fn,
        send_tools_this_round=send_tools_this_round,
        max_retries_429=max_retries_429,
        retry_base=retry_base,
        retry_cap=retry_cap,
        stream=stream,
        callbacks=build_stream_callbacks(
            print_delta_fn=(
                None
                if bool(getattr(core, "_is_web", False))
                else (
                    getattr(core, "print_stream_delta", None)
                    or (lambda s: print(s, end="", flush=True) if s else None)
                )
            ),
            core=core,
        ),
    )


def _call_together_round(
    *,
    client: Any,
    depname: str,
    call_messages: list[dict[str, Any]],
    core: Any,
    make_client_fn: Any,
    call_maybe_thread_fn: Any,
    send_tools_this_round: bool,
    max_retries_429: int,
    retry_base: float,
    retry_cap: float,
) -> tuple[bool, Any, str, str, list[dict[str, Any]]]:
    """Thin wrapper: delegates to providers/llm_together.py (Together AI).

    Returns ``(ok, client, assistant_text, reasoning_content, tool_calls_list)``.
    """
    stream = _env_default_true("UAGENT_STREAMING", default=True)
    return together_chat_with_tools(
        client,
        depname,
        call_messages,
        core=core,
        make_client_fn=make_client_fn,
        call_maybe_thread_fn=call_maybe_thread_fn,
        send_tools_this_round=send_tools_this_round,
        max_retries_429=max_retries_429,
        retry_base=retry_base,
        retry_cap=retry_cap,
        stream=stream,
        callbacks=build_stream_callbacks(
            print_delta_fn=(
                None
                if bool(getattr(core, "_is_web", False))
                else (
                    getattr(core, "print_stream_delta", None)
                    or (lambda s: print(s, end="", flush=True) if s else None)
                )
            ),
            core=core,
        ),
    )


def _call_novita_round(
    *,
    client: Any,
    depname: str,
    call_messages: list[dict[str, Any]],
    core: Any,
    make_client_fn: Any,
    call_maybe_thread_fn: Any,
    send_tools_this_round: bool,
    max_retries_429: int,
    retry_base: float,
    retry_cap: float,
) -> tuple[bool, Any, str, str, list[dict[str, Any]]]:
    """Thin wrapper: delegates to providers/llm_novita.py (Novita AI).

    Returns ``(ok, client, assistant_text, reasoning_content, tool_calls_list)``.
    """
    stream = _env_default_true("UAGENT_STREAMING", default=True)
    return novita_chat_with_tools(
        client,
        depname,
        call_messages,
        core=core,
        make_client_fn=make_client_fn,
        call_maybe_thread_fn=call_maybe_thread_fn,
        send_tools_this_round=send_tools_this_round,
        max_retries_429=max_retries_429,
        retry_base=retry_base,
        retry_cap=retry_cap,
        stream=stream,
        callbacks=build_stream_callbacks(
            print_delta_fn=(
                None
                if bool(getattr(core, "_is_web", False))
                else (
                    getattr(core, "print_stream_delta", None)
                    or (lambda s: print(s, end="", flush=True) if s else None)
                )
            ),
            core=core,
        ),
    )
