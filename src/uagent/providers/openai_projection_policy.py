"""Provider projection policy for OpenAI-compatible registry requests.

This module owns translation from UAGENT request policy to the native request
fields consumed by the OpenAI/Azure runtime adapter.  It deliberately does not
call an SDK or mutate messages; transport-specific serialization remains inside
the provider runtime.
"""

from __future__ import annotations

import warnings
from dataclasses import dataclass
from functools import partial
from typing import Any, Mapping

from .. import llmcapa_util
from ..env_utils import env_get
from ..llm_helpers import (
    _choose_auto_effort,
    _extract_latest_user_text,
    _is_thinking_task,
)
from ..runtime.capability_resolver import (
    native_structured_output_request_for_runtime,
)
from ..runtime.tool_discovery import native_message_api
from .gemini_round import GEMINI_PROVIDERS
from .llm_muse_inference import muse_inference_effort
from .provider_caps import (
    COLLECTED_CHAT_PROVIDERS,
    REASONING_CHAT_PROVIDERS,
    temperature_env_name,
)
from .responses_manager import is_server_side_compaction_enabled


@dataclass(frozen=True)
class OpenAIProjection:
    """Typed policy output used to build one OpenAI-compatible request."""

    options: dict[str, Any]
    reasoning: str
    auto_user_text: str
    effort_used: str | None


def _verified_vllm_reasoning_efforts(model: str) -> set[str]:
    """Only accept effort values explicitly verified for this vLLM model.

    llmcapa's provider defaults are not evidence that a particular vLLM
    deployment/model accepts the same levels. Never borrow another provider's
    model row or assume the generic low/medium/high fallback.
    """
    cap = llmcapa_util.get_capability(model, "vllm", scoped_only=True)
    if cap is None or getattr(cap, "supports_reasoning_effort", None) is not True:
        return set()
    values = getattr(cap, "reasoning_effort_values", None)
    if not isinstance(values, (list, tuple)):
        return set()
    return {
        value.strip().lower()
        for value in values
        if isinstance(value, str) and value.strip()
    }


_VLLM_REASONING_BUDGETS = {
    "minimal": 128,
    "low": 512,
    "medium": 2048,
    "high": 4096,
    "xhigh": 8192,
}
_VLLM_FINAL_ANSWER_TOKEN_RESERVE = 1024

_REASONING_EFFORT_ORDER = ("minimal", "low", "medium", "high", "xhigh", "max")


def sarashina_reasoning_effort(
    model: str,
    messages: Any,
    *,
    reasoning: str | None = None,
) -> str | None:
    """Resolve Sarashina's effort from the active llmcapa capability."""
    try:
        capability = llmcapa_util.get_capability(model, "sarashina")
        if (
            capability is None
            or getattr(capability, "supports_reasoning_effort", None) is False
        ):
            return None
        advertised = llmcapa_util.get_reasoning_effort_values(model, "sarashina")
    except Exception:
        return None
    if not advertised:
        return None
    supported = list(
        dict.fromkeys(
            value.strip().lower()
            for value in advertised
            if isinstance(value, str) and value.strip()
        )
    )
    if not supported:
        return None

    requested = (
        (env_get("UAGENT_REASONING", "") or "") if reasoning is None else reasoning
    )
    requested = str(requested or "").strip().lower()
    if requested in {"", "off", "false", "none"}:
        return None
    if requested == "auto":
        user_text = _extract_latest_user_text(messages)
        if not _is_thinking_task(user_text):
            return None
        requested = _choose_auto_effort(user_text)
    if requested in supported:
        return requested
    if requested not in _REASONING_EFFORT_ORDER:
        return None
    requested_rank = _REASONING_EFFORT_ORDER.index(requested)
    ranked_supported = [
        (
            abs(_REASONING_EFFORT_ORDER.index(value) - requested_rank),
            _REASONING_EFFORT_ORDER.index(value),
            value,
        )
        for value in supported
        if value in _REASONING_EFFORT_ORDER
    ]
    return min(ranked_supported)[2] if ranked_supported else None


def _verified_vllm_budget_control(model: str) -> dict[str, Any] | None:
    """Only model-scoped verified vLLM numeric-budget controls are usable."""
    cap = llmcapa_util.get_capability(model, "vllm", scoped_only=True)
    if cap is None or getattr(cap, "supports_thinking_budget", None) is not True:
        return None
    control = cap.get_thinking_control()
    if (
        not isinstance(control, dict)
        or control.get("kind") != "budget"
        or control.get("parameter") != "thinking_token_budget"
        or control.get("type") != "token_range"
    ):
        return None
    return control


def _vllm_budget_for_reasoning(level: str, control: dict[str, Any]) -> int | None:
    """Map UAG effort to vLLM budget, respecting llmcapa bounds if supplied."""
    target = _VLLM_REASONING_BUDGETS.get(level)
    if target is None:
        return None
    minimum = control.get("min", 1)
    maximum = control.get("max")
    if not isinstance(minimum, int) or isinstance(minimum, bool) or minimum < 1:
        return None
    if maximum is not None and (
        not isinstance(maximum, int) or isinstance(maximum, bool) or maximum < minimum
    ):
        return None
    target = max(minimum, target)
    return min(target, maximum) if maximum is not None else target


def _fit_vllm_reasoning_budget(
    budget: int,
    control: dict[str, Any],
    output_token_limit: int | None,
) -> int | None:
    """Keep numeric reasoning within the output cap and reserve final-answer room."""
    if output_token_limit is None:
        return budget

    minimum = control.get("min", 1)
    maximum = control.get("max")
    if (
        not isinstance(minimum, int)
        or isinstance(minimum, bool)
        or minimum < 1
        or (
            maximum is not None
            and (
                not isinstance(maximum, int)
                or isinstance(maximum, bool)
                or maximum < minimum
            )
        )
    ):
        return None

    reasoning_limit = max(0, output_token_limit - _VLLM_FINAL_ANSWER_TOKEN_RESERVE)
    if maximum is not None:
        reasoning_limit = min(reasoning_limit, maximum)
    if reasoning_limit < minimum:
        warnings.warn(
            "vLLM output-token limit leaves too little room for the model's "
            "minimum verified thinking_token_budget; omitting the numeric "
            "reasoning budget",
            RuntimeWarning,
            stacklevel=2,
        )
        return None
    if budget > reasoning_limit:
        warnings.warn(
            f"Reducing vLLM thinking_token_budget from {budget} to "
            f"{reasoning_limit} to fit the output-token limit and reserve "
            f"{_VLLM_FINAL_ANSWER_TOKEN_RESERVE} tokens for the final answer",
            RuntimeWarning,
            stacklevel=2,
        )
        return reasoning_limit
    return budget


def sanitize_sarashina_tool_specs(tool_specs: Any) -> list[dict[str, Any]]:
    """Strip tool-schema keywords outside Sarashina's documented subset."""

    def sanitize(value: Any) -> Any:
        if isinstance(value, Mapping):
            return {
                key: sanitize(item)
                for key, item in value.items()
                if key
                not in {
                    "additionalProperties",
                    "default",
                    "description",
                    "maximum",
                    "minimum",
                }
                and not (key == "required" and item == [])
            }
        if isinstance(value, list):
            return [sanitize(item) for item in value]
        return value

    normalized: list[dict[str, Any]] = []
    for spec in tool_specs or ():
        if not isinstance(spec, Mapping):
            continue
        item = dict(spec)
        function = item.get("function")
        if isinstance(function, Mapping):
            function_item = dict(function)
            parameters = function_item.get("parameters")
            if isinstance(parameters, Mapping):
                projected_parameters = sanitize(parameters)
                if function_item.get("name") == "tool_load":
                    properties = projected_parameters.get("properties")
                    if isinstance(properties, dict):
                        properties.pop("names", None)
                    projected_parameters["required"] = ["name"]
                    function_item["description"] = (
                        "Load one or more tools by name after tool_catalog identifies "
                        "them. Put multiple comma- or whitespace-separated tool names "
                        "in the name string."
                    )
                function_item["parameters"] = projected_parameters
            item["function"] = function_item
        normalized.append(item)
    return normalized


def sanitize_sarashina_messages(messages: Any) -> list[dict[str, Any]]:
    """Project messages to the roles and keys documented by Sarashina."""
    normalized: list[dict[str, Any]] = []
    allowed_roles = {"system", "user", "assistant", "tool"}
    for message in messages or ():
        if not isinstance(message, Mapping):
            continue
        role = str(message.get("role") or "").strip().lower()
        if role == "developer":
            role = "system"
        if role not in allowed_roles:
            raise ValueError(
                f"Sarashina Chat Completions does not support role {role!r}"
            )
        item: dict[str, Any] = {"role": role}
        if "content" in message:
            content = message.get("content")
            if content is None or isinstance(content, str):
                item["content"] = content
            else:
                raise ValueError(
                    "Sarashina Chat Completions currently accepts text-only message content"
                )
        if role == "assistant":
            # Sarashina returns an opaque, encrypted Base64 string in
            # ``reasoning`` and requires it to be replayed unchanged when
            # continuing a tool-call turn. Older internal history uses the
            # OpenAI-compatible ``reasoning_content`` key, so accept that as
            # an input alias but emit only Sarashina's documented field.
            reasoning = message.get("reasoning")
            if not (isinstance(reasoning, str) and reasoning):
                reasoning = message.get("reasoning_content")
            if isinstance(reasoning, str) and reasoning:
                item["reasoning"] = reasoning
            tool_calls = message.get("tool_calls")
            if isinstance(tool_calls, list):
                item["tool_calls"] = [
                    {
                        "id": str(call.get("id") or ""),
                        "type": "function",
                        "function": {
                            "name": str((call.get("function") or {}).get("name") or ""),
                            "arguments": str(
                                (call.get("function") or {}).get("arguments") or "{}"
                            ),
                        },
                    }
                    for call in tool_calls
                    if isinstance(call, Mapping)
                    and isinstance(call.get("function"), Mapping)
                ]
        elif role == "tool" and message.get("tool_call_id") is not None:
            item["tool_call_id"] = str(message.get("tool_call_id"))
        normalized.append(item)
    return normalized


def sarashina_message_shapes(messages: Any) -> list[dict[str, Any]]:
    """Describe Sarashina message roles/keys without logging message values."""
    shapes: list[dict[str, Any]] = []
    for message in messages or ():
        if not isinstance(message, Mapping):
            continue
        content = message.get("content")
        content_type = "null" if content is None else type(content).__name__
        shapes.append(
            {
                "role": str(message.get("role") or ""),
                "fields": sorted(str(key) for key in message),
                "content_type": content_type,
            }
        )
    return shapes


def muse_inference_reasoning_effort(
    model: str,
    messages: Any,
    *,
    reasoning: str | None = None,
) -> str | None:
    """Resolve the shared reasoning setting to a muse-inference effort."""
    requested = (
        (env_get("UAGENT_REASONING", "") or "") if reasoning is None else reasoning
    )
    requested = str(requested or "").strip().lower()
    if requested == "auto":
        user_text = _extract_latest_user_text(messages)
        if not _is_thinking_task(user_text):
            return None
        requested = _choose_auto_effort(user_text)
    return muse_inference_effort(model, requested)


def sarashina_tool_schema_field_names(tool_specs: Any) -> list[str]:
    """Return schema keyword names only; never include tool values or arguments."""
    names: set[str] = set()

    def visit(schema: Any) -> None:
        if not isinstance(schema, Mapping):
            return
        for key, value in schema.items():
            names.add(str(key))
            if key == "properties" and isinstance(value, Mapping):
                for child_schema in value.values():
                    visit(child_schema)
            elif key == "items":
                visit(value)
            elif key in {"anyOf", "oneOf", "allOf"} and isinstance(value, list):
                for child_schema in value:
                    visit(child_schema)

    for spec in tool_specs or ():
        if not isinstance(spec, Mapping):
            continue
        function = spec.get("function")
        parameters = (
            function.get("parameters") if isinstance(function, Mapping) else None
        )
        visit(parameters)
    return sorted(names)


def sarashina_tool_schema_fields_by_tool(tool_specs: Any) -> dict[str, list[str]]:
    """Report schema keyword names per function, without exposing values."""
    fields: dict[str, list[str]] = {}
    for spec in tool_specs or ():
        if not isinstance(spec, Mapping):
            continue
        function = spec.get("function")
        if not isinstance(function, Mapping):
            continue
        name = str(function.get("name") or "")
        if name:
            fields[name] = sarashina_tool_schema_field_names([spec])
    return dict(sorted(fields.items()))


def _reasoning_chat_builder(provider: str) -> Any:
    """The provider adapter's request builder."""
    if provider in {"deepseek", "mimo"}:
        from .llm_deepseek import build_deepseek_chat_kwargs

        return partial(build_deepseek_chat_kwargs, provider=provider)
    if provider == "zai":
        from .llm_zai import build_zai_chat_kwargs

        return build_zai_chat_kwargs
    if provider == "novita":
        from .llm_novita import build_novita_chat_kwargs

        return build_novita_chat_kwargs
    if provider == "together":
        from .llm_together import build_together_chat_kwargs

        return build_together_chat_kwargs
    from .llm_vercel import build_vercel_chat_kwargs

    return build_vercel_chat_kwargs


def build_reasoning_chat_projection(
    *,
    provider: str,
    model: str,
    messages: list[dict[str, Any]],
    send_tools: bool,
    disable_reasoning: bool = False,
) -> OpenAIProjection:
    """Take the request options from the provider's own request builder."""
    reasoning = (env_get("UAGENT_REASONING", "") or "").strip().lower()
    if disable_reasoning:
        reasoning = "off"
    auto_user_text = _extract_latest_user_text(messages) if reasoning == "auto" else ""
    request, effort_used = _reasoning_chat_builder(provider)(
        depname=model,
        # The runtime adds the messages and the tools; a placeholder tool makes
        # the builder add the options that go with them.
        call_messages=[],
        send_tools=send_tools,
        req_tools=[{}],
        reasoning=reasoning,
        auto_user_text=auto_user_text,
    )
    options = {
        key: value
        for key, value in request.items()
        if key not in {"model", "messages", "tools"}
    }
    output_format = native_structured_output_request_for_runtime(
        messages, model_id=model, provider=provider
    )
    if output_format is not None and provider in {"deepseek", "mimo", "zai"}:
        # They document JSON mode only; the system prompt carries the schema.
        options["response_format"] = {"type": "json_object"}
    return OpenAIProjection(
        options=options,
        reasoning=reasoning,
        auto_user_text=auto_user_text,
        effort_used=effort_used,
    )


def build_openai_projection(
    *,
    provider: str,
    model: str,
    transport: str,
    messages: list[dict[str, Any]],
    send_tools: bool,
    compaction_threshold: int,
    disable_reasoning: bool = False,
) -> OpenAIProjection:
    """Project environment and semantic request policy into native options.

    The returned mapping is provider-adapter input only.  This function has no
    network side effects and never changes ``messages``.
    """
    use_responses_api = (transport or "").strip().lower() == "responses"
    provider_key = (provider or "").strip().lower()
    message_api = "" if use_responses_api else native_message_api(provider_key)
    if message_api == "converse" or provider_key in GEMINI_PROVIDERS:
        # Their adapters choose every option.
        return OpenAIProjection(
            options={}, reasoning="", auto_user_text="", effort_used=None
        )
    if message_api == "messages":
        from .claude_runtime import build_claude_output_config

        output_config, reasoning, effort_used = build_claude_output_config(
            provider=provider_key,
            model=model,
            messages=messages,
            disable_reasoning=disable_reasoning,
        )
        return OpenAIProjection(
            options={"output_config": output_config} if output_config else {},
            reasoning=reasoning,
            auto_user_text="",
            effort_used=effort_used,
        )
    if provider_key in REASONING_CHAT_PROVIDERS and not use_responses_api:
        return build_reasoning_chat_projection(
            provider=provider_key,
            model=model,
            messages=messages,
            send_tools=send_tools,
            disable_reasoning=disable_reasoning,
        )
    vllm_budget_text = (
        (env_get("UAGENT_VLLM_THINKING_TOKEN_BUDGET", "") or "").strip()
        if provider_key == "vllm"
        else ""
    )
    options: dict[str, Any] = {}
    reasoning = (env_get("UAGENT_REASONING", "") or "").strip().lower()
    auto_user_text = ""
    effort_used: str | None = None
    if reasoning == "auto":
        auto_user_text = _extract_latest_user_text(messages)
        if _is_thinking_task(auto_user_text):
            effort_used = _choose_auto_effort(auto_user_text)
    elif reasoning and reasoning not in {"off", "false", "none"}:
        effort_used = reasoning

    vllm_budget_control = (
        _verified_vllm_budget_control(model) if provider_key == "vllm" else None
    )
    vllm_auto_budget = (
        _vllm_budget_for_reasoning(effort_used, vllm_budget_control)
        if vllm_budget_control is not None and effort_used is not None
        else None
    )
    if provider_key == "vllm" and (vllm_budget_text or vllm_auto_budget is not None):
        # Explicit numeric budget > derived numeric budget > effort.
        # Both reasoning controls must never appear in one request.
        effort_used = None
    elif provider_key == "vllm":
        # "off" is only representable by reasoning_effort=none on models
        # explicitly verified to accept that value. Do not silently promise
        # disabled reasoning for an unknown model.
        requested = "none" if reasoning in {"off", "false", "none"} else effort_used
        if requested:
            if requested in _verified_vllm_reasoning_efforts(model):
                if use_responses_api:
                    options["reasoning"] = {"effort": requested}
                else:
                    options["reasoning_effort"] = requested
                effort_used = requested
            else:
                if reasoning != "auto":
                    warnings.warn(
                        f"vLLM model {model!r} has no verified reasoning_effort="
                        f"{requested!r}; the option was omitted, so reasoning "
                        "behavior remains model-controlled.",
                        RuntimeWarning,
                        stacklevel=2,
                    )
                effort_used = None
    elif provider_key == "sarashina":
        if not use_responses_api:
            sarashina_effort = sarashina_reasoning_effort(
                model,
                messages,
                reasoning=reasoning,
            )
            if sarashina_effort:
                options["reasoning_effort"] = sarashina_effort
            effort_used = sarashina_effort
    elif provider_key == "muse_inference":
        # Chat Completions only; the server rejects levels it does not know.
        effort_used = muse_inference_reasoning_effort(
            model, messages, reasoning=reasoning
        )
        if effort_used:
            options["reasoning_effort"] = effort_used
    elif provider_key == "deepseek" and (
        disable_reasoning or reasoning in {"off", "false", "none"}
    ):
        # Without the option DeepSeek reasons by default.
        effort_used = None
        options["reasoning"] = {"effort": "none"}
    elif effort_used:
        if provider_key == "deepseek":
            from .llm_deepseek_responses import normalize_deepseek_responses_effort

            effort_used = normalize_deepseek_responses_effort(
                effort_used, provider=provider_key, depname=model
            )
        if provider_key == "inception":
            # Mercury knows low, medium and high.
            effort_used = {"minimal": "low", "xhigh": "high", "max": "high"}.get(
                effort_used, effort_used
            )
        if use_responses_api:
            options["reasoning"] = {"effort": effort_used}
        elif provider_key in COLLECTED_CHAT_PROVIDERS:
            # No effort is sent, so there is none to raise after a weak answer.
            effort_used = None
        elif provider_key not in {"foundry_local", "sarashina"}:
            # These Chat Completions surfaces do not document reasoning_effort.
            # Let the model/runtime own reasoning rather than sending an
            # unsupported request field.
            options["reasoning_effort"] = effort_used

    response_format = native_structured_output_request_for_runtime(
        messages, model_id=model, provider=provider
    )
    if provider_key == "muse_inference":
        # The model supports JSON output, but this server rejects the field.
        response_format = None
    if provider_key in COLLECTED_CHAT_PROVIDERS:
        # llama.cpp takes it in extra_body; the others have no wire for it.
        response_format = None
    if response_format is not None:
        if use_responses_api:
            if response_format.get("type") == "json_schema":
                schema = response_format["json_schema"]
                options["text"] = {
                    "format": {
                        "type": "json_schema",
                        "name": schema["name"],
                        "strict": (
                            True if provider_key == "perplexity" else schema["strict"]
                        ),
                        "schema": schema["schema"],
                    }
                }
            elif provider_key == "perplexity":
                # Router Responses accepts JSON Schema but rejects json_object.
                options["text"] = {
                    "format": {
                        "type": "json_schema",
                        "name": "json_output",
                        "strict": True,
                        "schema": {"type": "object"},
                    }
                }
            else:
                options["text"] = {"format": {"type": "json_object"}}
        else:
            options["response_format"] = response_format

    if use_responses_api and provider_key == "lmstudio":
        # LM Studio's Responses endpoint requires text.format even for plain
        # text output, unlike the OpenAI API where it may be omitted.
        text = options.get("text")
        text = dict(text) if isinstance(text, dict) else {}
        text.setdefault("format", {"type": "text"})
        options["text"] = text

    verbosity = (env_get("UAGENT_VERBOSITY", "") or "").strip().lower()
    if (
        use_responses_api
        and provider_key != "perplexity"
        and provider_key != "vllm"
        and verbosity in {"low", "medium", "high"}
    ):
        text = options.get("text")
        text = dict(text) if isinstance(text, dict) else {}
        text["verbosity"] = verbosity
        options["text"] = text

    if use_responses_api:
        token_key = "max_output_tokens"
    elif provider_key in COLLECTED_CHAT_PROVIDERS:
        token_key = "max_tokens"
    elif provider_key == "sarashina" or str(model or "").lower().startswith(
        ("gpt-5", "o1", "o2", "o3", "o4")
    ):
        token_key = "max_completion_tokens"
    else:
        token_key = "max_tokens"
    limit = llmcapa_util.resolve_max_output_tokens(
        model,
        provider,
        default=options.get(token_key),
    )
    if limit is not None:
        if provider_key == "sarashina":
            # Sarashina currently accepts max_completion_tokens up to 8000.
            limit = min(limit, 8000)
        options[token_key] = limit

    top_p = (env_get("UAGENT_TOP_P", "") or "").strip()
    if not use_responses_api and top_p:
        try:
            options["top_p"] = float(top_p)
        except ValueError:
            pass

    if not use_responses_api:
        # Provider-specific temperature wins over the shared setting. Avoid
        # adding a generic default on the registry path: some reasoning models
        # reject any explicit temperature. vLLM and Inception retain their
        # provider-specific defaults from the legacy path.
        temp_name = temperature_env_name(provider_key)
        temperature = (env_get(temp_name) if temp_name else "") or ""
        if not temperature.strip():
            temperature = env_get("UAGENT_TEMPERATURE", "") or ""
        default_temperature = 0.75 if provider_key == "inception" else 0.2
        provider_has_default = (
            provider_key in {"inception", "vllm"}
            or provider_key in COLLECTED_CHAT_PROVIDERS
        )
        resolved_temperature: float | None = None
        if temperature.strip():
            try:
                resolved_temperature = float(temperature.strip())
            except ValueError:
                if provider_has_default:
                    resolved_temperature = default_temperature
        elif provider_has_default:
            resolved_temperature = default_temperature
        if resolved_temperature is not None:
            if provider_key == "inception":
                resolved_temperature = min(1.0, max(0.5, resolved_temperature))
            options["temperature"] = resolved_temperature

    if provider == "openai" and (
        env_get("UAGENT_OPENAI_FAST_MODE", "") or ""
    ).strip().lower() in {"1", "true", "yes", "on", "fast"}:
        options["service_tier"] = "fast"

    if use_responses_api:
        # Only some endpoints know this extension. The local history is not
        # shortened for a request that has it.
        if is_server_side_compaction_enabled(
            provider_key,
            use_responses_api=True,
            compact_threshold=compaction_threshold,
            model=model,
        ):
            options["context_management"] = [
                {"type": "compaction", "compact_threshold": compaction_threshold}
            ]

    if provider_key == "vllm":
        budget = vllm_auto_budget
        if vllm_budget_text:
            # Explicitly configured numeric tokens override UAG_REASONING.
            if not vllm_budget_text.isascii() or not vllm_budget_text.isdecimal():
                raise ValueError(
                    "UAGENT_VLLM_THINKING_TOKEN_BUDGET must be a positive integer"
                )
            budget = int(vllm_budget_text)
            if budget <= 0:
                raise ValueError(
                    "UAGENT_VLLM_THINKING_TOKEN_BUDGET must be a positive integer"
                )
            if use_responses_api:
                raise ValueError(
                    "thinking_token_budget is not verified for vLLM Responses API; "
                    "set UAGENT_RESPONSES=0 to use Chat Completions"
                )
            if vllm_budget_control is None:
                raise ValueError(
                    f"vLLM model {model!r} has no verified thinking_token_budget "
                    "support in llmcapa"
                )
            minimum = vllm_budget_control.get("min", 1)
            maximum = vllm_budget_control.get("max")
            if (
                isinstance(minimum, int)
                and budget < minimum
                or isinstance(maximum, int)
                and budget > maximum
            ):
                raise ValueError(
                    f"vLLM thinking_token_budget {budget} is outside the "
                    f"llmcapa model range [{minimum}, {maximum}]"
                )
        if budget is not None:
            if use_responses_api:
                raise ValueError(
                    "thinking_token_budget is not verified for vLLM Responses API; "
                    "set UAGENT_RESPONSES=0 to use Chat Completions"
                )
            if vllm_budget_control is not None:
                budget = _fit_vllm_reasoning_budget(
                    budget,
                    vllm_budget_control,
                    limit,
                )
        if budget is not None:
            options["extra_body"] = {"thinking_token_budget": budget}

    if send_tools:
        options["tool_choice"] = "auto"
        if not use_responses_api and provider_key in {"openai", "azure"}:
            options["reasoning_effort"] = "none"

    return OpenAIProjection(
        options=options,
        reasoning=reasoning,
        auto_user_text=auto_user_text,
        effort_used=effort_used,
    )


__all__ = [
    "OpenAIProjection",
    "build_openai_projection",
    "build_reasoning_chat_projection",
    "muse_inference_reasoning_effort",
    "sanitize_sarashina_messages",
    "sanitize_sarashina_tool_specs",
    "sarashina_message_shapes",
    "sarashina_tool_schema_field_names",
    "sarashina_tool_schema_fields_by_tool",
]
