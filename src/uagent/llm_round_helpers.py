"""Decisions and small steps around one LLM round."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .runtime.capability_resolver import CapabilityResolverPort

from .env_utils import env_get
from .i18n import _
from .llm_helpers import _env_default_true
from .runtime.spinner import paused as _spinner_paused
from .translate import translate_text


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
