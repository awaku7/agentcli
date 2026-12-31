"""Provider-neutral OpenAI/Azure-compatible round adapters.

This is the first non-Inception registry adapter. It deliberately owns only
SDK calls and wire/event conversion; routing policy and host rendering remain
outside this module.
"""

from __future__ import annotations

import json
import re
import sys
import time
import uuid
from typing import TYPE_CHECKING, Any, Callable, Iterator, Mapping

from ..env_utils import env_get
from ..llm_helpers import _env_default_on
from ..runtime.provider_usage import openai_compatible_usage_to_dict
from .responses_common import (
    parse_computer_call,
    show_output_item,
    show_stream_event,
)
from .stream_reader import close_stream, read_until_cancelled
from .llm_vllm_usage import request_vllm_chat_stream_usage
from .llm_openrouter_usage import request_openrouter_stream_usage
from .llm_nvidia_usage import create_nvidia_chat_completion

if TYPE_CHECKING:
    from ..runtime.capability_resolver import CapabilityResolverPort

from ..runtime.provider_context import (
    apply_recovery_projection,
    project_messages_for_provider,
)
from .openai_projection_policy import (
    sanitize_sarashina_messages,
    sanitize_sarashina_tool_specs,
    sarashina_message_shapes,
    sarashina_tool_schema_field_names,
    sarashina_tool_schema_fields_by_tool,
)
from ..runtime.round_contracts import (
    CancellationToken,
    ContextPlan,
    ProviderProjection,
    RoundIdentifiers,
    SerializedRequest,
    StreamEvent,
)
from ..runtime.round_identity import canonical_json
from ..runtime.tool_discovery import note_client_tool_search


def _debug_enabled() -> bool:
    value = (env_get("UAGENT_DEBUG_OPENAI_RUNTIME", "") or "").strip().lower()
    return value in {"1", "true", "yes", "on"}


def _debug_runtime(event: str, **fields: Any) -> None:
    """Emit opt-in, metadata-only diagnostics for provider stream debugging."""
    if not _debug_enabled():
        return
    rendered = " ".join(f"{key}={value!r}" for key, value in fields.items())
    print(f"[OPENAI_RUNTIME] {event} {rendered}".rstrip(), file=sys.stderr)


def _mapping_value(value: Any, key: str) -> Any:
    if isinstance(value, Mapping):
        return value.get(key)
    return getattr(value, key, None)


def _terminal_usage(
    usage: Any, *, responses: bool, provider: str = ""
) -> dict[str, Any]:
    reported = openai_compatible_usage_to_dict(
        usage, responses=responses, provider=provider
    )
    return {"usage": reported} if reported else {}


def _azure_stream_usage_supported() -> bool:
    """Do not add unsupported options to older Azure OpenAI API versions."""
    version = (env_get("UAGENT_AZURE_API_VERSION", "") or "").strip().lower()
    match = re.fullmatch(r"(\d{4}-\d{2}-\d{2})(-preview)?", version)
    if match is None:
        return False
    date, preview = match.groups()
    return date >= ("2024-08-01" if preview else "2024-10-21")


def _reasoning_text(value: Any) -> str:
    """Return optional reasoning text from an OpenAI-compatible response."""
    for key in ("reasoning_content", "reasoning"):
        candidate = _mapping_value(value, key)
        if isinstance(candidate, str) and candidate:
            return candidate
    return ""


def _responses_tool_specs(
    tool_specs: tuple[Mapping[str, Any], ...],
) -> list[dict[str, Any]]:
    """Convert Chat tool envelopes to the flattened Responses shape."""
    normalized: list[dict[str, Any]] = []
    for spec in tool_specs:
        item = dict(spec)
        function = item.get("function")
        if item.get("type") == "function" and isinstance(function, Mapping):
            item.pop("function", None)
            item["name"] = function.get("name", "")
            item["description"] = function.get("description", "")
            item["parameters"] = function.get(
                "parameters", {"type": "object", "properties": {}}
            )
        normalized.append(item)
    return normalized


def _extract_response_text(response: Any) -> str:
    """The answer of a complete reply, also without the SDK's ``output_text``."""
    direct = _mapping_value(response, "output_text")
    if isinstance(direct, str) and direct:
        return direct
    output = _mapping_value(response, "output") or ()
    parts: list[str] = []
    for item in output:
        if _mapping_value(item, "type") != "message":
            continue
        for content in _mapping_value(item, "content") or ():
            # A refusal is an answer as well: without it the turn ends in silence.
            field = {"output_text": "text", "refusal": "refusal"}.get(
                str(_mapping_value(content, "type") or "")
            )
            if field is None:
                continue
            text = _mapping_value(content, field)
            if isinstance(text, str) and text:
                parts.append(text)
    return "".join(parts)


def _reply_facts(response: Any) -> dict[str, Any]:
    """What a reply consisted of and why it ended early, as terminal event data."""
    facts: dict[str, Any] = {}
    kinds = [
        str(_mapping_value(item, "type") or "unknown")
        for item in _mapping_value(response, "output") or ()
    ]
    if kinds:
        facts["output_types"] = list(dict.fromkeys(kinds))
    if _mapping_value(response, "status") == "incomplete":
        details = _mapping_value(response, "incomplete_details")
        reason = _mapping_value(details, "reason")
        facts["incomplete_reason"] = str(reason or "incomplete")
    return facts


def _serializable_responses_output_items(response: Any) -> list[dict[str, Any]] | None:
    """Return complete API-shaped output items, or None if replay is unsafe."""
    output = _mapping_value(response, "output")
    if not isinstance(output, (list, tuple)) or not output:
        return None
    from .responses_common import responses_item_to_dict

    converted = [responses_item_to_dict(item) for item in output]
    if any(not isinstance(item, dict) for item in converted):
        return None
    return converted


def _stream_failure(event: Any) -> dict[str, str]:
    """The error of a ``response.failed`` event, as terminal event data."""
    error = _mapping_value(event, "error") or _mapping_value(
        _mapping_value(event, "response"), "error"
    )
    data = {"message": str(_mapping_value(error, "message") or error or "")}
    for key in ("code", "type"):
        value = _mapping_value(error, key)
        if isinstance(value, str) and value:
            data[key] = value
    return data


class OpenAICompatibleRuntime:
    """Adapt Chat Completions or Responses requests for registry execution."""

    # The exception that ended the last request. Terminal events carry only its
    # text; the round's recovery also needs its status, body and headers.
    last_error: BaseException | None = None
    # A failed request carried a server-side compaction item that the next
    # request no longer sends (xAI).
    dropped_server_compaction = False

    def __init__(
        self,
        *,
        client: Any,
        provider: str,
        model: str,
        identifiers: RoundIdentifiers,
        transport: str = "chat_completions",
        streaming: bool = True,
        options: Mapping[str, Any] | None = None,
        capability_resolver: CapabilityResolverPort | None = None,
        call_maybe_thread_fn: Callable[[Any], Any] | None = None,
    ) -> None:
        # Waits for the reply in a thread, so Stop does not have to wait for it:
        # LLMWaitInterrupted then passes through to the round loop.
        self._call_maybe_thread = call_maybe_thread_fn or (lambda fn: fn())
        threads_enabled = _env_default_on("UAGENT_LLM_IN_THREAD")
        self._reads_in_thread = threads_enabled and call_maybe_thread_fn is not None
        self._client = client
        self._provider = (provider or "").strip().lower()
        self._model = model
        resolver = capability_resolver
        if resolver is None:
            from ..runtime.capability_resolver import CapabilityResolver

            resolver = CapabilityResolver()
        self.capabilities = resolver.resolve(self._provider, self._model, transport)
        self._identifiers = identifiers
        self._transport = transport
        self._streaming = streaming
        self._options = dict(options or {})
        # The host, for the notices about a web search or a compaction.
        self._host: Any = None
        self._announced_calls: set[str] = set()

    def project(
        self, plan: ContextPlan, session: Mapping[str, Any]
    ) -> ProviderProjection:
        from ..runtime.message_transform import MessageTransformPipeline

        self._host = session.get("core")
        self._announced_calls.clear()
        source_messages = apply_recovery_projection(
            plan.messages,
            session.get("recovery_hint"),
        )
        openrouter_tool_search_variant = None
        deepseek_tool_search_enabled = False
        bedrock_tool_search_enabled = False
        if self._provider == "openrouter" and self._transport == "responses":
            from ..runtime.tool_discovery import (
                openrouter_responses_tool_search_variant,
            )

            openrouter_tool_search_variant = openrouter_responses_tool_search_variant(
                self._provider, self._model
            )
        elif self._provider == "deepseek" and self._transport == "responses":
            from ..runtime.tool_discovery import (
                deepseek_responses_tool_search_enabled,
            )

            deepseek_tool_search_enabled = deepseek_responses_tool_search_enabled(
                self._provider, self._model
            )
        elif self._provider == "bedrock" and self._transport == "responses":
            from ..runtime.tool_discovery import (
                bedrock_responses_tool_search_enabled,
            )

            bedrock_tool_search_enabled = bedrock_responses_tool_search_enabled(
                self._provider, self._model
            )
        transformed = MessageTransformPipeline().apply(
            source_messages,
            translator=session.get("translator"),
        )
        messages = project_messages_for_provider(
            [dict(message) for message in transformed.messages],
            provider=self._provider,
            model=self._model,
            preserve_responses_output_items=(
                openrouter_tool_search_variant is not None
                or self._provider == "deepseek"
                or bedrock_tool_search_enabled
            ),
            use_responses_api=self._transport == "responses",
        )
        if self._provider == "vllm" and self._transport != "responses":
            # Some hosted vLLM gateways require every system message to be
            # consolidated at the beginning of the Chat Completions history.
            from .llm_llama_cpp import normalize_llama_cpp_messages

            messages = normalize_llama_cpp_messages(messages)
        if self._provider == "sarashina" and self._transport != "responses":
            messages = sanitize_sarashina_messages(messages)
        if self._provider == "muse_inference":
            from .llm_muse_inference import normalize_muse_inference_messages

            messages = normalize_muse_inference_messages(messages)
        tool_specs = plan.tool_specs
        # A Responses round can have the provider's own tools without any of ours.
        send_tools = bool(session.get("send_tools", tool_specs))
        options = dict(self._options)
        if self._transport == "responses":
            if self._provider == "perplexity":
                # Orchestrator Responses is stateless and rejects OpenAI-only
                # continuation, storage, and background request fields.
                for key in (
                    "previous_response_id",
                    "context_management",
                    "store",
                    "background",
                    "max_tool_calls",
                    "top_logprobs",
                    "stream_options",
                    "presence_penalty",
                    "frequency_penalty",
                ):
                    options.pop(key, None)
                if options.get("truncation") == "auto":
                    options.pop("truncation")
                text_options = options.get("text")
                if isinstance(text_options, Mapping) and "verbosity" in text_options:
                    filtered_text = {
                        key: value
                        for key, value in text_options.items()
                        if key != "verbosity"
                    }
                    if filtered_text:
                        options["text"] = filtered_text
                    else:
                        options.pop("text", None)
            if self._provider == "bedrock" and not bedrock_tool_search_enabled:
                from .llm_bedrock_responses import build_bedrock_responses_request

                bedrock_request = build_bedrock_responses_request(
                    messages,
                    send_tools_this_round=send_tools,
                    tool_specs=list(tool_specs),
                )
                messages = []
                options["input"] = bedrock_request.get("input", "")
                tool_specs = tuple(bedrock_request.get("tools") or ())
                if "tool_choice" in bedrock_request:
                    options["tool_choice"] = bedrock_request["tool_choice"]
            else:
                from .llm_openai_responses import build_responses_request

                instructions, messages, response_tools = build_responses_request(
                    messages,
                    send_tools_this_round=send_tools,
                    provider=self._provider,
                    tool_specs=list(tool_specs),
                    previous_response_id=options.get("previous_response_id"),
                    core=session.get("core"),
                    model_name=self._model,
                    openrouter_tool_search_variant=openrouter_tool_search_variant,
                    deepseek_tool_search_enabled=deepseek_tool_search_enabled,
                    bedrock_tool_search_enabled=(
                        bedrock_tool_search_enabled
                        if self._provider == "bedrock"
                        else None
                    ),
                )
                tool_specs = tuple(response_tools or ())
                if instructions:
                    options.setdefault("instructions", instructions)
        self._record_sent_tools(tool_specs, session, send_tools)
        identity_factory = session.get("identity_factory")
        make_projection_id = getattr(identity_factory, "projection_id", None)
        if not callable(make_projection_id):
            raise ValueError("session must provide an identity_factory")
        projection_id = make_projection_id(
            canonical_json(
                {
                    "plan_id": plan.plan_id,
                    "provider": self._provider,
                    "model": self._model,
                    "transport": self._transport,
                    "messages": messages,
                    "options": options,
                    "tool_specs": tool_specs,
                    "transforms": transformed.applied,
                }
            )
        )
        return ProviderProjection(
            plan_id=plan.plan_id,
            projection_id=projection_id,
            provider=self._provider,
            model=self._model,
            transport=self._transport,
            messages=tuple(messages),
            tool_specs=tool_specs,
            options=options,
            metadata={
                "transforms": transformed.applied,
                "openrouter_tool_search_variant": openrouter_tool_search_variant,
                "deepseek_tool_search_enabled": deepseek_tool_search_enabled,
                "bedrock_tool_search_enabled": bedrock_tool_search_enabled,
            },
        )

    def _record_sent_tools(
        self, tool_specs: Any, session: Mapping[str, Any], send_tools: bool
    ) -> None:
        """The opt-in record of ``UAGENT_DEBUG_TOOL_DISCOVERY``."""
        from ..runtime.tool_discovery import (
            record_tool_discovery_debug,
            resolve_tool_discovery,
            tool_discovery_debug_enabled,
        )

        if not send_tools or not tool_discovery_debug_enabled():
            return
        from ..tools import format_tool_names_for_log

        responses = self._transport == "responses"
        decision = session.get("tool_discovery") if responses else None
        record_tool_discovery_debug(
            decision
            or resolve_tool_discovery(
                provider=self._provider,
                depname=self._model,
                use_responses_api=responses,
            ),
            provider=self._provider,
            depname=self._model,
            use_responses_api=responses,
            tool_names=format_tool_names_for_log(list(tool_specs)),
            where="responses" if responses else "chatcompletions",
            session_id=str(getattr(self._host, "SESSION_ID", "") or ""),
        )

    def serialize(self, projection: ProviderProjection) -> SerializedRequest:
        input_key = "input" if projection.transport == "responses" else "messages"
        payload = {
            "model": projection.model,
            input_key: list(projection.messages),
            **projection.options,
        }
        if projection.tool_specs:
            tools = (
                _responses_tool_specs(projection.tool_specs)
                if projection.transport == "responses"
                else list(projection.tool_specs)
            )
            if (
                projection.provider == "sarashina"
                and projection.transport != "responses"
            ):
                tools = sanitize_sarashina_tool_specs(tuple(tools))
            payload.setdefault("tools", tools)

        if projection.provider == "openrouter":
            if projection.transport == "responses":
                from .llm_openrouter_responses import apply_openrouter_responses_compat

                apply_openrouter_responses_compat(
                    payload,
                    provider=projection.provider,
                    depname=projection.model,
                )
            else:
                from .llm_openrouter import (
                    apply_openrouter_extra_body,
                    apply_openrouter_fallback_models,
                    apply_openrouter_tool_schema_compat,
                )

                apply_openrouter_extra_body(payload, provider=projection.provider)
                apply_openrouter_tool_schema_compat(
                    payload, provider=projection.provider
                )
                apply_openrouter_fallback_models(
                    payload,
                    provider=projection.provider,
                    depname=projection.model,
                )
        elif projection.provider == "deepseek" and projection.transport == "responses":
            from .llm_deepseek_responses import apply_deepseek_responses_compat

            apply_deepseek_responses_compat(
                payload,
                provider=projection.provider,
                depname=projection.model,
            )
        elif projection.provider == "bedrock" and projection.transport == "responses":
            from .llm_bedrock_responses import apply_bedrock_responses_compat

            apply_bedrock_responses_compat(
                payload,
                provider=projection.provider,
                depname=projection.model,
            )
        elif projection.provider == "ollama":
            if projection.transport == "responses":
                from .llm_ollama_responses import apply_ollama_responses_compat

                apply_ollama_responses_compat(
                    payload,
                    provider=projection.provider,
                    depname=projection.model,
                )
            else:
                from .llm_ollama import apply_ollama_extra_body

                apply_ollama_extra_body(
                    payload,
                    provider=projection.provider,
                    messages=payload.get("messages"),
                )
        elif projection.provider == "lmstudio":
            from .llm_lmstudio import apply_lmstudio_transport

            apply_lmstudio_transport(
                payload,
                responses=projection.transport == "responses",
            )
        elif projection.transport == "responses" and projection.provider in {
            "meta",
            "openai",
            "azure",
        }:
            from .llm_responses_reasoning import apply_responses_reasoning_summary

            apply_responses_reasoning_summary(
                payload,
                provider=projection.provider,
            )
        return SerializedRequest(
            identifiers=self._identifiers,
            plan_id=projection.plan_id,
            projection_id=projection.projection_id,
            provider=projection.provider,
            model=projection.model,
            payload=payload,
        )

    def run(
        self, request: SerializedRequest, cancellation: CancellationToken
    ) -> Iterator[StreamEvent]:
        request_tools = request.payload.get("tools") or ()
        tool_names = []
        for tool in request_tools:
            if not isinstance(tool, Mapping):
                continue
            function = tool.get("function")
            name = tool.get("name")
            if not name and isinstance(function, Mapping):
                name = function.get("name")
            if isinstance(name, str) and name:
                tool_names.append(name)
        provider_debug_fields: dict[str, Any] = {}
        if self._provider == "sarashina":
            provider_debug_fields = {
                "request_fields": sorted(set(request.payload) | {"stream"}),
                "message_shapes": sarashina_message_shapes(
                    request.payload.get("messages") or ()
                ),
                "tool_schema_fields": sarashina_tool_schema_field_names(request_tools),
                "tool_schema_fields_by_tool": sarashina_tool_schema_fields_by_tool(
                    request_tools
                ),
            }
        _debug_runtime(
            "request",
            provider=self._provider,
            transport=self._transport,
            streaming=self._streaming,
            message_count=len(
                request.payload.get("messages", request.payload.get("input", ())) or ()
            ),
            tool_count=len(request_tools),
            tool_names=tool_names,
            option_keys=sorted(
                key
                for key in request.payload
                if key not in {"model", "input", "messages", "tools"}
            ),
            **provider_debug_fields,
        )
        yield self._event("ResponseStarted", {"stream_mode": "delta"})
        stream: Any = None
        try:
            if (
                request.payload.get("transport") == "responses"
                or self._transport == "responses"
            ):
                from .llm_vllm_responses import create_vllm_responses

                payload = {
                    key: value
                    for key, value in request.payload.items()
                    if key != "transport"
                }
                stream = self._call_maybe_thread(
                    lambda: create_vllm_responses(
                        self._client,
                        payload,
                        provider=self._provider,
                        stream=self._streaming,
                    )
                )
                native_openrouter_search = bool(
                    self._provider == "openrouter"
                    and self._transport == "responses"
                    and any(
                        isinstance(tool, Mapping)
                        and tool.get("type") == "openrouter:tool_search"
                        for tool in request_tools
                    )
                )
                native_bedrock_search = bool(
                    self._provider == "bedrock"
                    and self._transport == "responses"
                    and any(
                        isinstance(tool, Mapping)
                        and tool.get("type") == "tool_search"
                        and tool.get("execution") == "client"
                        for tool in request_tools
                    )
                )
                preserve_output_items = (
                    native_openrouter_search
                    or native_bedrock_search
                    # The next request must contain DeepSeek's reasoning items.
                    or self._provider == "deepseek"
                )
                if self._streaming:
                    yield from self._responses_events(
                        stream,
                        cancellation,
                        preserve_output_items=preserve_output_items,
                    )
                else:
                    yield from self._responses_response_events(
                        stream,
                        cancellation,
                        preserve_output_items=preserve_output_items,
                    )
            else:
                chat_payload = {
                    key: value
                    for key, value in request.payload.items()
                    if key != "transport"
                }
                # Request final usage only on known-compatible endpoints.
                # Older Azure API versions reject stream_options entirely.
                if self._streaming and self._provider == "vllm":
                    request_vllm_chat_stream_usage(chat_payload)
                elif self._streaming and self._provider == "openrouter":
                    request_openrouter_stream_usage(chat_payload)
                elif self._streaming and (
                    self._provider
                    in {"openai", "deepseek", "lmstudio", "ollama", "nvidia"}
                    or self._provider in {"alibaba", "moonshot", "meta"}
                    or self._provider in {"perplexity", "bedrock", "muse_inference"}
                    or (
                        self._provider == "sakana"
                        and self._model.lower().startswith("fugu")
                    )
                    or (self._provider == "azure" and _azure_stream_usage_supported())
                ):
                    stream_options = dict(chat_payload.get("stream_options") or {})
                    stream_options.setdefault("include_usage", True)
                    chat_payload["stream_options"] = stream_options
                if self._provider == "nvidia":
                    stream = self._call_maybe_thread(
                        lambda: create_nvidia_chat_completion(
                            self._client, chat_payload, streaming=self._streaming
                        )
                    )
                else:
                    stream = self._call_maybe_thread(
                        lambda: self._client.chat.completions.create(
                            **chat_payload, stream=self._streaming
                        )
                    )
                if self._streaming:
                    chunks = stream
                    if self._reads_in_thread:
                        chunks = read_until_cancelled(stream, cancellation)
                    yield from self._chat_events(chunks, cancellation)
                else:
                    yield from self._chat_response_events(stream, cancellation)
        except TimeoutError as exc:
            self.last_error = exc
            yield self._event("ResponseTimedOut", {"reason": "timeout"})
        except Exception as exc:
            self.last_error = exc
            body = getattr(exc, "body", None)
            error_body = body.get("error") if isinstance(body, Mapping) else None
            if not isinstance(error_body, Mapping) and isinstance(body, Mapping):
                error_body = body
            error_message = _mapping_value(error_body, "message")
            if isinstance(error_message, str):
                error_message = " ".join(error_message.split())[:300]
            _debug_runtime(
                "error",
                error_class=type(exc).__name__,
                status_code=getattr(exc, "status_code", None),
                error_type=_mapping_value(error_body, "type"),
                error_code=_mapping_value(error_body, "code"),
                error_param=_mapping_value(error_body, "param"),
                error_message=error_message,
                body_keys=sorted(body) if isinstance(body, Mapping) else (),
            )
            yield self._event(
                "ResponseFailed",
                {"error_type": type(exc).__name__, "message": str(exc)},
            )
        finally:
            # After Stop a thread may still be reading it.
            close_stream(stream)

    def _chat_response_events(
        self, response: Any, cancellation: CancellationToken
    ) -> Iterator[StreamEvent]:
        if cancellation.is_cancelled():
            yield self._event("ResponseCancelled", {"reason": "cancelled"})
            return
        choices = getattr(response, "choices", None) or []
        message = getattr(choices[0], "message", None) if choices else None
        reasoning = _reasoning_text(message)
        if reasoning:
            yield self._event("ReasoningDelta", {"text": reasoning})
        content = getattr(message, "content", None) if message is not None else None
        if isinstance(content, str) and content:
            yield self._event("TextDelta", {"text": content})
        tool_calls: dict[int, dict[str, str]] = {}
        for index, item in enumerate(getattr(message, "tool_calls", None) or []):
            function = getattr(item, "function", None)
            call_id = str(getattr(item, "id", "") or f"openai-tool-{index}")
            name = str(getattr(function, "name", "") or "")
            arguments = str(getattr(function, "arguments", "") or "")
            call = {
                "id": self._unused_call_id(call_id, tool_calls),
                "name": name,
                "arguments": arguments,
            }
            tool_calls[index] = call
            yield from self._tool_delta(index, call, name, arguments)
        yield from self._complete_tools(tool_calls)
        data = _terminal_usage(
            _mapping_value(response, "usage"),
            responses=False,
            provider=self._provider,
        )
        from ..runtime.observability.runtime import response_metadata_snapshot

        data.update(response_metadata_snapshot(response))
        yield self._event("ResponseCompleted", data)

    def _responses_response_events(
        self,
        response: Any,
        cancellation: CancellationToken,
        *,
        preserve_output_items: bool = False,
    ) -> Iterator[StreamEvent]:
        if cancellation.is_cancelled():
            yield self._event("ResponseCancelled", {"reason": "cancelled"})
            return
        text = _extract_response_text(response)
        if text:
            yield self._event("TextDelta", {"text": text})
        tool_calls: dict[str, dict[str, str]] = {}
        debug_reasoning_text: list[str] = []
        debug_summary_text: list[str] = []
        for index, item in enumerate(getattr(response, "output", None) or []):
            item_type = str(getattr(item, "type", "") or "")
            if item_type == "reasoning":
                from .responses_common import _reasoning_item_debug_texts

                raw_text, summary_text = _reasoning_item_debug_texts(item)
                debug_reasoning_text.append(raw_text)
                debug_summary_text.append(summary_text)
                if summary_text:
                    yield self._event("ReasoningDelta", {"text": summary_text})
                continue
            if item_type == "tool_search_call" and self._provider in {
                "deepseek",
                "bedrock",
            }:
                if _mapping_value(item, "execution") != "client":
                    continue
                call_id = str(_mapping_value(item, "call_id") or "")
                arguments = _mapping_value(item, "arguments")
                if isinstance(arguments, dict):
                    arguments = json.dumps(arguments, ensure_ascii=False)
                if call_id:
                    note_client_tool_search(call_id)
                    tool_calls[call_id] = {
                        "id": call_id,
                        "name": "tool_catalog",
                        "arguments": str(arguments or "{}"),
                    }
                continue
            if item_type == "computer_call":
                call_id, arguments = parse_computer_call(item, self._provider)
                name = "computer"
            elif item_type == "function_call":
                call_id = str(
                    getattr(item, "call_id", "") or getattr(item, "id", "") or ""
                )
                name = str(getattr(item, "name", "") or "")
                arguments = getattr(item, "arguments", "")
            else:
                show_output_item(item, self._host)
                continue
            if not call_id:
                continue
            if isinstance(arguments, dict):
                arguments = json.dumps(arguments, ensure_ascii=False)
            arguments = str(arguments or "")
            tool_calls[call_id] = {
                "id": call_id,
                "name": name,
                "arguments": arguments,
            }
            yield from self._tool_delta(index, tool_calls[call_id], name, arguments)
        from .responses_common import _emit_responses_reasoning_debug

        _emit_responses_reasoning_debug(
            self._provider,
            reasoning_text="".join(debug_reasoning_text),
            summary_text="".join(debug_summary_text),
        )
        yield from self._complete_tools(tool_calls)
        response_id = getattr(response, "id", None)
        data = {"response_id": str(response_id)} if response_id else {}
        data.update(_reply_facts(response))
        data.update(
            _terminal_usage(
                _mapping_value(response, "usage"),
                responses=True,
                provider=self._provider,
            )
        )
        from ..runtime.observability.runtime import response_metadata_snapshot

        data.update(response_metadata_snapshot(response))
        if preserve_output_items:
            output_items = _serializable_responses_output_items(response)
            if output_items is not None:
                data["_responses_output_items"] = output_items
        yield self._event("ResponseCompleted", data)

    def _event(self, event_type: str, data: Mapping[str, Any]) -> StreamEvent:
        sequence = getattr(self, "_sequence", 0)
        self._sequence = sequence + 1
        if event_type == "ToolCallDelta":
            self._announced_calls.add(str(data.get("tool_call_id") or ""))
        return StreamEvent(
            type=event_type,
            identifiers=self._identifiers,
            sequence_number=sequence,
            timestamp=time.time(),
            data=dict(data),
        )

    @staticmethod
    def _unused_call_id(call_id: str, calls: Mapping[Any, Mapping[str, str]]) -> str:
        """A new ID when another call of the reply already has this one."""
        if any(call["id"] == call_id for call in calls.values()):
            return uuid.uuid4().hex[:12]
        return call_id

    def _tool_delta(
        self, index: Any, call: Mapping[str, str], name: str, arguments: str
    ) -> Iterator[StreamEvent]:
        """Announce a part of a call, or nothing while the call has no name.

        An announced call must be completed, and a call without a name cannot
        be. The parts that came before the name are announced with it.
        """
        if not call["name"]:
            return
        if call["id"] not in self._announced_calls:
            name, arguments = call["name"], call["arguments"]
        yield self._event(
            "ToolCallDelta",
            {
                "index": index,
                "tool_call_id": call["id"],
                "name_fragment": name,
                "arguments_fragment": arguments,
            },
        )

    def _chat_events(
        self, stream: Any, cancellation: CancellationToken
    ) -> Iterator[StreamEvent]:
        from ..runtime.observability.runtime import response_metadata_snapshot

        tool_calls: dict[int, dict[str, str]] = {}
        usage: dict[str, int] = {}
        metadata: dict[str, Any] = {}
        if cancellation.is_cancelled():
            yield self._event("ResponseCancelled", {"reason": "cancelled"})
            return
        for chunk in stream:
            if cancellation.is_cancelled():
                yield self._event("ResponseCancelled", {"reason": "cancelled"})
                return
            reported = openai_compatible_usage_to_dict(
                _mapping_value(chunk, "usage"),
                responses=False,
                provider=self._provider,
            )
            if reported:
                usage = reported
            chunk_metadata = response_metadata_snapshot(chunk)
            if chunk_metadata:
                metadata.update(chunk_metadata)
            choices = getattr(chunk, "choices", None) or []
            delta = getattr(choices[0], "delta", None) if choices else None
            if delta is None:
                continue
            reasoning = _reasoning_text(delta)
            if reasoning:
                yield self._event("ReasoningDelta", {"text": reasoning})
            content = getattr(delta, "content", None)
            if isinstance(content, str) and content:
                yield self._event("TextDelta", {"text": content})
            for item in getattr(delta, "tool_calls", None) or []:
                index = int(getattr(item, "index", 0) or 0)
                call = tool_calls.setdefault(
                    index, {"id": "", "name": "", "arguments": ""}
                )
                item_id = getattr(item, "id", None)
                if isinstance(item_id, str) and item_id and not call["id"]:
                    call["id"] = self._unused_call_id(item_id, tool_calls)
                call["id"] = call["id"] or f"openai-tool-{index}"
                function = getattr(item, "function", None)
                name = getattr(function, "name", "") if function else ""
                arguments = getattr(function, "arguments", "") if function else ""
                name = name if isinstance(name, str) else ""
                arguments = arguments if isinstance(arguments, str) else ""
                call["name"] += name
                call["arguments"] += arguments
                yield from self._tool_delta(index, call, name, arguments)
        yield from self._complete_tools(tool_calls)
        data = {"usage": usage} if usage else {}
        data.update(metadata)
        yield self._event("ResponseCompleted", data)

    def _responses_events(
        self,
        stream: Any,
        cancellation: CancellationToken,
        *,
        preserve_output_items: bool = False,
    ) -> Iterator[StreamEvent]:
        tool_calls: dict[str, dict[str, str]] = {}
        item_to_call: dict[str, str] = {}
        pending_tool_deltas: dict[str, list[str]] = {}
        # Calls whose name and final ID are known. An announced call must be
        # completed under the same ID.
        identified: set[str] = set()
        reasoning_text_deltas: list[str] = []
        summary_text_deltas: list[str] = []
        summary_delta_seen = False
        text_delta_seen = False

        def ensure_call(call_id: str) -> dict[str, str]:
            return tool_calls.setdefault(
                call_id, {"id": call_id, "name": "", "arguments": ""}
            )

        def bind_item(item_id: str, call_id: str) -> dict[str, str]:
            """Associate SDK output-item IDs with stable function call IDs."""
            item_to_call[item_id] = call_id
            call = ensure_call(call_id)
            provisional = tool_calls.pop(item_id, None)
            if provisional is not None and provisional is not call:
                if not call["name"]:
                    call["name"] = provisional["name"]
                if provisional["arguments"]:
                    call["arguments"] += provisional["arguments"]
            return call

        def record_function_item(
            item: Any, *, final: bool
        ) -> tuple[str, list[str]] | None:
            item_type = str(_mapping_value(item, "type") or "")
            if item_type == "computer_call":
                if not final:
                    # The actions are only complete at the end.
                    return None
                call_id, actions = parse_computer_call(item, self._provider)
                ensure_call(call_id).update(
                    name="computer", arguments=json.dumps(actions, ensure_ascii=False)
                )
                return call_id, []
            # Client-executed tool_search_call items are fulfilled locally
            # for DeepSeek and Bedrock alike (see responses_common's
            # _CLIENT_TOOL_SEARCH_PROVIDERS and the non-streaming parser
            # above); ignoring Bedrock here would drop its search calls
            # from streaming output-item and response.completed events.
            client_search_call = item_type == "tool_search_call" and self._provider in {
                "deepseek",
                "bedrock",
            }
            if item_type != "function_call" and not (
                client_search_call and _mapping_value(item, "execution") == "client"
            ):
                return None
            item_id = str(_mapping_value(item, "id") or "")
            call_id = str(_mapping_value(item, "call_id") or item_id)
            if not call_id:
                return None
            call = bind_item(item_id, call_id) if item_id else ensure_call(call_id)
            if client_search_call:
                note_client_tool_search(call_id)
            name = (
                "tool_catalog"
                if client_search_call
                else str(_mapping_value(item, "name") or "")
            )
            if name:
                call["name"] = name
            arguments = _mapping_value(item, "arguments")
            if isinstance(arguments, dict):
                arguments = json.dumps(arguments, ensure_ascii=False)
            if isinstance(arguments, str) and arguments:
                if final:
                    call["arguments"] = arguments
                elif not call["arguments"]:
                    call["arguments"] = arguments
            pending = pending_tool_deltas.pop(item_id, [])
            if not call["name"] or not _mapping_value(item, "call_id"):
                return call_id, []
            identified.add(call_id)
            return call_id, pending

        if cancellation.is_cancelled():
            yield self._event("ResponseCancelled", {"reason": "cancelled"})
            return
        events = stream.iter_events() if hasattr(stream, "iter_events") else stream
        if self._reads_in_thread:
            events = read_until_cancelled(events, cancellation)
        for event in events:
            if cancellation.is_cancelled():
                yield self._event("ResponseCancelled", {"reason": "cancelled"})
                return
            event_type = str(getattr(event, "type", "") or "")
            show_stream_event(event, self._host)
            _debug_runtime(
                "event",
                event_type=event_type,
                has_response=getattr(event, "response", None) is not None,
                delta_len=len(str(getattr(event, "delta", "") or "")),
                item_type=str(
                    _mapping_value(getattr(event, "item", None), "type") or ""
                ),
            )
            if event_type == "response.output_text.delta":
                delta = str(getattr(event, "delta", "") or "")
                if delta:
                    text_delta_seen = True
                    yield self._event("TextDelta", {"text": delta})
            elif event_type == "response.output_text.done":
                if not text_delta_seen:
                    text = str(getattr(event, "text", "") or "")
                    if text:
                        text_delta_seen = True
                        yield self._event("TextDelta", {"text": text})
            elif event_type in {
                "response.reasoning_summary_text.delta",
                "response.reasoning_text.delta",
            }:
                delta = getattr(event, "delta", None)
                if isinstance(delta, str) and delta:
                    if event_type == "response.reasoning_summary_text.delta":
                        summary_delta_seen = True
                        summary_text_deltas.append(delta)
                        yield self._event("ReasoningDelta", {"text": delta})
                    else:
                        reasoning_text_deltas.append(delta)
                        if (self._provider or "").strip().lower() not in {
                            "openai",
                            "azure",
                        }:
                            yield self._event("ReasoningDelta", {"text": delta})
            elif event_type == "response.function_call_arguments.delta":
                event_id = str(
                    getattr(event, "item_id", "") or getattr(event, "call_id", "") or ""
                )
                if not event_id:
                    continue
                fragment = str(getattr(event, "delta", "") or "")
                if event_id not in item_to_call:
                    ensure_call(event_id)["arguments"] += fragment
                    pending_tool_deltas.setdefault(event_id, []).append(fragment)
                    continue
                call_id = item_to_call[event_id]
                call = ensure_call(call_id)
                call["arguments"] += fragment
                if call_id not in identified:
                    continue
                yield self._event(
                    "ToolCallDelta",
                    {
                        "tool_call_id": call_id,
                        "arguments_fragment": fragment,
                        "name_fragment": "",
                    },
                )
            elif event_type == "response.output_item.added":
                bound = record_function_item(getattr(event, "item", None), final=False)
                if bound is not None:
                    call_id, pending = bound
                    for fragment in pending:
                        yield self._event(
                            "ToolCallDelta",
                            {
                                "tool_call_id": call_id,
                                "arguments_fragment": fragment,
                                "name_fragment": "",
                            },
                        )
            elif event_type == "response.output_item.done":
                bound = record_function_item(getattr(event, "item", None), final=True)
                if bound is not None:
                    call_id, pending = bound
                    for fragment in pending:
                        yield self._event(
                            "ToolCallDelta",
                            {
                                "tool_call_id": call_id,
                                "arguments_fragment": fragment,
                                "name_fragment": "",
                            },
                        )
            elif event_type == "response.function_call_arguments.done":
                event_id = str(
                    getattr(event, "item_id", "") or getattr(event, "call_id", "") or ""
                )
                call_id = item_to_call.get(event_id, event_id)
                arguments = getattr(event, "arguments", None)
                if call_id and isinstance(arguments, str):
                    ensure_call(call_id)["arguments"] = arguments
            elif event_type in {"response.completed", "response.incomplete"}:
                response = getattr(event, "response", None)
                response_output = _mapping_value(response, "output") or ()
                final_reasoning_text: list[str] = []
                final_summary_text: list[str] = []
                from .responses_common import (
                    _emit_responses_reasoning_debug,
                    _reasoning_item_debug_texts,
                )

                ordered_calls: dict[str, dict[str, str]] = {}
                for output_item in response_output:
                    recorded = record_function_item(output_item, final=True)
                    if recorded is not None:
                        ordered_calls[recorded[0]] = tool_calls[recorded[0]]
                    if _mapping_value(output_item, "type") != "reasoning":
                        continue
                    raw_text, summary_text = _reasoning_item_debug_texts(output_item)
                    if raw_text:
                        final_reasoning_text.append(raw_text)
                    if summary_text:
                        final_summary_text.append(summary_text)
                completed_summary = "".join(final_summary_text)
                if completed_summary and not summary_delta_seen:
                    yield self._event("ReasoningDelta", {"text": completed_summary})
                _emit_responses_reasoning_debug(
                    self._provider,
                    reasoning_text="".join(reasoning_text_deltas)
                    or "".join(final_reasoning_text),
                    summary_text="".join(summary_text_deltas) or completed_summary,
                )
                fallback_text = ""
                if not text_delta_seen and response is not None:
                    fallback_text = _extract_response_text(response)
                    if fallback_text:
                        text_delta_seen = True
                        yield self._event("TextDelta", {"text": fallback_text})
                _debug_runtime(
                    "completed",
                    fallback_text_len=len(fallback_text),
                    output_count=(
                        len(_mapping_value(response, "output") or ())
                        if response is not None
                        else 0
                    ),
                    has_output_text=(
                        bool(_mapping_value(response, "output_text"))
                        if response is not None
                        else False
                    ),
                )
                yield from self._complete_tools({**ordered_calls, **tool_calls})
                response_id = getattr(response, "id", None) if response else None
                data = {"response_id": str(response_id)} if response_id else {}
                data.update(_reply_facts(response))
                data.update(
                    _terminal_usage(
                        _mapping_value(response, "usage"),
                        responses=True,
                        provider=self._provider,
                    )
                )
                if response is not None:
                    from ..runtime.observability.runtime import (
                        response_metadata_snapshot,
                    )

                    data.update(response_metadata_snapshot(response))
                if preserve_output_items:
                    output_items = _serializable_responses_output_items(response)
                    if output_items is not None:
                        data["_responses_output_items"] = output_items
                yield self._event("ResponseCompleted", data)
                return
            elif event_type == "response.failed":
                yield self._event("ResponseFailed", _stream_failure(event))
                return
        yield from self._complete_tools(tool_calls)
        yield self._event("ResponseCompleted", {})

    def _complete_tools(
        self, tool_calls: Mapping[Any, Mapping[str, str]]
    ) -> Iterator[StreamEvent]:
        # Chat Completions numbers its calls; the others keep the model's order.
        numbered = all(isinstance(key, int) for key in tool_calls)
        calls = sorted(tool_calls.items()) if numbered else list(tool_calls.items())
        for index, call in calls:
            name = str(call.get("name") or "")
            arguments = str(call.get("arguments") or "")
            if not name:
                continue
            try:
                validated = json.loads(arguments) if arguments else {}
            except (TypeError, ValueError):
                validated = None
            # Malformed arguments are passed on: the executor reports them to
            # the model, which can then correct the call.
            call_id = str(call.get("id") or index)
            if call_id not in self._announced_calls:
                # A search or computer call arrives in one piece.
                yield self._event(
                    "ToolCallDelta",
                    {
                        "index": index,
                        "tool_call_id": call_id,
                        "name_fragment": name,
                        "arguments_fragment": arguments,
                    },
                )
            yield self._event(
                "ToolCallCompleted",
                {
                    "index": index,
                    "tool_call_id": call_id,
                    "name": name,
                    "arguments": arguments,
                    "validated_arguments": validated,
                },
            )


__all__ = ["OpenAICompatibleRuntime"]
