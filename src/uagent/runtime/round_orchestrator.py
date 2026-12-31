"""Provider-neutral orchestration of the three-stage LLM round contract."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from .context_tokens import estimate_tokens
from .telemetry import estimate_context_components, reconcile_usage
from .token_ledger import estimate_added_tokens

from .round_contracts import (
    CancellationToken,
    ContextPlan,
    ProviderRuntimeRegistry,
    RoundResult,
    RoundSummary,
    SerializedRequest,
    StreamEvent,
)
from .round_runtime import StreamEventValidator
from .stream_renderer import CollectingStreamRenderer
from .logging_setup import log_event
from .observability.api import ObservabilitySpan
from .observability.bootstrap import get_observability_backend
from .observability.runtime import (
    canonical_chat_diagnostic_scope,
    current_conversation_id,
    provider_sdk_diagnostic_span,
)


def _json_size(value: Any) -> int:
    try:
        return len(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str))
    except Exception:
        return len(str(value or ""))


@dataclass(frozen=True)
class OrchestratedRound:
    request: SerializedRequest
    events: tuple[StreamEvent, ...]
    result: RoundResult


class RoundOrchestrator:
    """Execute ``ContextPlan → Projection → Request → StreamEvent`` once.

    It owns no provider SDK calls. Those remain behind the registered runtime,
    so the existing LLM loop can adopt this class behind a feature flag.
    """

    def __init__(self, registry: ProviderRuntimeRegistry) -> None:
        self._registry = registry

    def run(
        self,
        plan: ContextPlan,
        *,
        provider: str,
        session: Mapping[str, Any],
        cancellation: CancellationToken,
        on_event: Callable[[StreamEvent], None] | None = None,
    ) -> OrchestratedRound:
        backend = get_observability_backend()
        started = time.perf_counter()
        try:
            runtime = self._registry.resolve(provider)
            projection = runtime.project(plan, session)
            request = runtime.serialize(projection)
        except BaseException as exc:
            # A model may not be known until serialization succeeds. Preserve the
            # model-aware canonical span on successful rounds while still recording
            # preparation failures as a short error chat span.
            try:
                preparation_attributes = {
                    "uag.llm.provider": provider,
                    "uag.llm.phase": "prepare",
                }
                conversation_id = current_conversation_id()
                if conversation_id:
                    preparation_attributes["gen_ai.conversation.id"] = conversation_id
                with backend.start_span(
                    "chat",
                    attributes=preparation_attributes,
                ) as preparation_span:
                    preparation_span.set_attribute("uag.status", "failed")
                    preparation_span.record_exception(exc)
                    preparation_span.set_status("error", type(exc).__name__)
            except Exception:
                pass
            raise

        chat_attributes = {
            "uag.llm.provider": request.provider,
            "uag.llm.model": request.model,
        }
        conversation_id = current_conversation_id()
        if conversation_id:
            chat_attributes["gen_ai.conversation.id"] = conversation_id
        with backend.start_span(
            "chat",
            attributes=chat_attributes,
        ) as observability_span:
            with canonical_chat_diagnostic_scope(
                observability_span,
                backend,
                request.provider,
            ):
                return self._run_observed(
                    plan,
                    runtime=runtime,
                    projection=projection,
                    request=request,
                    session=session,
                    cancellation=cancellation,
                    observability_span=observability_span,
                    started=started,
                    on_event=on_event,
                )

    def _run_observed(
        self,
        plan: ContextPlan,
        *,
        runtime: Any,
        projection: Any,
        request: SerializedRequest,
        session: Mapping[str, Any],
        cancellation: CancellationToken,
        observability_span: ObservabilitySpan,
        started: float,
        on_event: Callable[[StreamEvent], None] | None,
    ) -> OrchestratedRound:
        validator = StreamEventValidator()
        events: list[StreamEvent] = []
        renderer = CollectingStreamRenderer()
        terminal: StreamEvent | None = None
        with provider_sdk_diagnostic_span(request.provider) as provider_diagnostic:
            for event in runtime.run(request, cancellation):
                validator.accept(event)
                if on_event is not None:
                    try:
                        on_event(event)
                    except Exception:
                        # A host-side progress observer must not break an LLM
                        # round or change the provider's stream contract.
                        pass
                events.append(event)
                renderer.on_event(event)
                if (
                    event.type.startswith("Response")
                    and event.type != "ResponseStarted"
                ):
                    terminal = event
            validator.require_terminal()
            assert terminal is not None
            if terminal.type == "ResponseCompleted":
                provider_diagnostic.set_status("ok")
            elif terminal.type == "ResponseCancelled":
                provider_diagnostic.set_status("unset")
            else:
                provider_diagnostic.set_status("error")

        rendered = renderer.result()
        status_by_event = {
            "ResponseCompleted": "completed",
            "ResponseFailed": "failed",
            "ResponseCancelled": "cancelled",
            "ResponseTimedOut": "timed_out",
            "ResponseInterrupted": "interrupted",
        }
        status = status_by_event[terminal.type]
        continuation_update = {}
        if terminal.type == "ResponseCompleted":
            # Only a Responses-transport ID can continue a server-side
            # conversation. Chat Completions IDs also reach the terminal
            # event as telemetry (uag.llm.response_id on the span), and
            # treating one as a continuation ID would suppress local
            # compaction on later rounds.
            response_id = terminal.data.get("response_id")
            if response_id and getattr(projection, "transport", None) == "responses":
                continuation_update["response_id"] = str(response_id)
        recovery_hint = dict(session.get("recovery_hint") or {})
        plan_telemetry = dict(plan.telemetry or {})
        request_input = request.payload.get(
            "input", request.payload.get("messages", projection.messages)
        )
        # Tokenizing the whole request every round is only worth it for an
        # exporter; the round log gets the cheap estimate.
        request_tokens = (
            estimate_tokens(
                request_input,
                provider=request.provider,
                model=request.model,
            )
            if getattr(get_observability_backend(), "enabled", False)
            else estimate_added_tokens(request_input)
        )
        projection_size = _json_size(
            {
                "messages": projection.messages,
                "tool_specs": projection.tool_specs,
                "options": projection.options,
            }
        )
        tool_schema_size = _json_size(
            request.payload.get("tools", projection.tool_specs)
        )
        # Runtime terminal usage is scoped to this single API request, not a
        # cumulative counter. Do not subtract any previous request's usage.
        reported_usage = terminal.data.get("usage")
        if isinstance(reported_usage, Mapping):
            usage_delta = reconcile_usage(None, reported_usage)
        else:
            # Older integrations may explicitly supply cumulative snapshots.
            usage_delta = reconcile_usage(
                session.get("usage_before"),
                session.get("usage_after"),
            )
        summary = RoundSummary(
            status=status,  # type: ignore[arg-type]
            duration_ms=(time.perf_counter() - started) * 1000.0,
            event_count=len(events),
            tool_call_count=len(rendered.tool_calls),
            assistant_chars=len(rendered.assistant_text),
            reasoning_chars=len(rendered.reasoning_text),
            request_tokens=request_tokens,
            tool_schema_size=tool_schema_size,
            projection_size=projection_size,
            recovery_strategy=str(recovery_hint.get("strategy", "")),
            fallback_count=int(plan_telemetry.get("fallback_count", 0) or 0),
            duplicate_event_count=validator.duplicate_events,
            out_of_order_event_count=validator.out_of_order_events,
            usage_delta=usage_delta,
        )
        result = RoundResult(
            identifiers=request.identifiers,
            plan_id=plan.plan_id,
            projection_id=projection.projection_id,
            status=status,  # type: ignore[arg-type]
            assistant_text=rendered.assistant_text,
            partial_text=rendered.partial_text,
            reasoning_text=rendered.reasoning_text,
            tool_calls=rendered.tool_calls,
            continuation_update=continuation_update,
            provider_metadata=(
                {"incomplete_reason": terminal.data["incomplete_reason"]}
                if terminal.data.get("incomplete_reason")
                else {}
            ),
            error=dict(terminal.data) if status == "failed" else None,
            recovery_hint=recovery_hint,
            summary=summary,
        )
        observability_span.set_attribute("uag.status", status)
        observability_span.set_attribute("uag.duration_ms", summary.duration_ms)
        observability_span.set_attribute(
            "uag.tokens.estimate.input", summary.request_tokens
        )
        if getattr(get_observability_backend(), "enabled", False):
            for key, value in estimate_context_components(
                request.payload,
                provider=request.provider,
                model=request.model,
            ).items():
                observability_span.set_attribute(key, value)
        reported_names = {
            "input_tokens_delta": "uag.tokens.reported.input",
            "output_tokens_delta": "uag.tokens.reported.output",
            "total_tokens_delta": "uag.tokens.reported.total",
            "cache_read_input_tokens_delta": "gen_ai.usage.cache_read.input_tokens",
            "cache_write_input_tokens_delta": "gen_ai.usage.cache_write.input_tokens",
        }
        for key, attribute_name in reported_names.items():
            if key in usage_delta:
                observability_span.set_attribute(attribute_name, usage_delta[key])
        # Response metadata the runtime reported on the terminal event
        # (gen_ai.response.* at export). Absent keys stay absent: the
        # conventions record what the provider reported, nothing inferred.
        response_id_value = terminal.data.get("response_id")
        if isinstance(response_id_value, str) and response_id_value.strip():
            observability_span.set_attribute(
                "uag.llm.response_id", response_id_value.strip()
            )
        response_model_value = terminal.data.get("response_model")
        if isinstance(response_model_value, str) and response_model_value.strip():
            observability_span.set_attribute(
                "uag.llm.response_model", response_model_value.strip()
            )
        finish_reasons_value = terminal.data.get("finish_reasons")
        if isinstance(finish_reasons_value, (list, tuple)) and finish_reasons_value:
            observability_span.set_attribute(
                "uag.llm.finish_reasons",
                [str(reason) for reason in finish_reasons_value],
            )
        # Reasoning tokens are part of output, not an additional usage total.
        if status == "completed" and isinstance(reported_usage, Mapping):
            reasoning = reported_usage.get("reasoning_output_tokens")
            output = reported_usage.get("output_tokens")
            if (
                type(reasoning) is int
                and type(output) is int
                and 0 <= reasoning <= output <= 10**12
            ):
                observability_span.set_attribute(
                    "gen_ai.usage.reasoning.output_tokens", reasoning
                )
        # Estimated usage is UAG-specific; never export it via GenAI usage.
        # The collector selects a measured value first, then this fallback.
        if status == "completed" and "output_tokens_delta" not in usage_delta:
            generated = rendered.assistant_text + rendered.reasoning_text
            if rendered.tool_calls:
                generated += "".join(
                    str(call.get("name") or "") + str(call.get("arguments") or "")
                    for call in rendered.tool_calls
                )
            if generated:
                observability_span.set_attribute(
                    "uag.tokens.estimate.output",
                    estimate_tokens(
                        generated, provider=request.provider, model=request.model
                    ),
                )

        # The provider response is not the end of the logical round. Responses
        # continuation/session synchronization is part of the canonical boundary,
        # so do not mark the span OK until this post-processing has succeeded.
        if continuation_update:
            responses_runtime = session.get("responses_runtime")
            sync_completed = getattr(responses_runtime, "sync_completed_response", None)
            if callable(sync_completed):
                sync_completed(
                    continuation_update["response_id"],
                    tool_calls=list(rendered.tool_calls),
                )
        else:
            responses_runtime = session.get("responses_runtime")
            terminal_transition = {
                "cancelled": "cancel",
                "timed_out": "timeout",
                "interrupted": "interrupt",
                "failed": "fail",
            }.get(status)
            if terminal_transition is not None:
                transition = getattr(responses_runtime, terminal_transition, None)
                if callable(transition):
                    transition()

        if status == "completed":
            observability_span.set_status("ok")
        elif status in {"failed", "timed_out", "interrupted"}:
            error_type = str((result.error or {}).get("error_type") or status)
            observability_span.set_status("error", error_type)
        observability_span.add_event(
            "llm.round.completed",
            {
                "uag.status": status,
                "uag.tool_call_count": summary.tool_call_count,
            },
        )
        log_event(
            "llm.round.completed",
            provider=request.provider,
            model=request.model,
            **summary.to_dict(),
            **usage_delta,
        )
        return OrchestratedRound(
            request=request,
            events=tuple(events),
            result=result,
        )
