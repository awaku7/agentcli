"""Inception adapter for the provider-neutral round runtime."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Iterator, Mapping

if TYPE_CHECKING:
    from ..runtime.capability_resolver import CapabilityResolverPort

from ..runtime.provider_context import (
    apply_recovery_projection,
    project_messages_for_provider,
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
from ..llm_helpers import _env_default_on
from .llm_inception import inception_stream_events
from .stream_reader import read_until_cancelled


class InceptionProviderRuntime:
    """Translate a plan into Mercury Chat Completions and normalized events."""

    # See OpenAICompatibleRuntime.last_error.
    last_error: BaseException | None = None

    def __init__(
        self,
        *,
        client: Any,
        model: str,
        identifiers: RoundIdentifiers,
        options: Mapping[str, Any] | None = None,
        capability_resolver: CapabilityResolverPort | None = None,
        call_maybe_thread_fn: Any = None,
    ) -> None:
        # See OpenAICompatibleRuntime: Stop does not wait for the provider.
        self._call_maybe_thread = call_maybe_thread_fn or (lambda fn: fn())
        self._reads_in_thread = call_maybe_thread_fn is not None and _env_default_on(
            "UAGENT_LLM_IN_THREAD"
        )
        self._client = client
        self._model = model
        resolver = capability_resolver
        if resolver is None:
            from ..runtime.capability_resolver import CapabilityResolver

            resolver = CapabilityResolver()
        self.capabilities = resolver.resolve(
            "inception", self._model, "chat_completions"
        )
        self._identifiers = identifiers
        self._options = dict(options or {})

    def project(
        self, plan: ContextPlan, session: Mapping[str, Any]
    ) -> ProviderProjection:
        from ..runtime.message_transform import MessageTransformPipeline

        source_messages = apply_recovery_projection(
            plan.messages,
            session.get("recovery_hint"),
        )
        transformed = MessageTransformPipeline().apply(
            source_messages,
            translator=session.get("translator"),
        )
        messages = project_messages_for_provider(
            [dict(message) for message in transformed.messages],
            provider="inception",
            model=self._model,
        )
        identity_factory = session.get("identity_factory")
        make_projection_id = getattr(identity_factory, "projection_id", None)
        if not callable(make_projection_id):
            raise ValueError(
                "session must provide an identity_factory for projection IDs"
            )
        projection_id = make_projection_id(
            canonical_json(
                {
                    "plan_id": plan.plan_id,
                    "provider": "inception",
                    "model": self._model,
                    "messages": messages,
                    "transforms": transformed.applied,
                }
            )
        )
        return ProviderProjection(
            plan_id=plan.plan_id,
            projection_id=projection_id,
            provider="inception",
            model=self._model,
            transport="chat_completions",
            messages=tuple(messages),
            tool_specs=plan.tool_specs,
            options=self._options,
            metadata={"transforms": transformed.applied},
        )

    def serialize(self, projection: ProviderProjection) -> SerializedRequest:
        payload = {
            "model": projection.model,
            "messages": list(projection.messages),
            **projection.options,
        }
        if projection.tool_specs:
            payload["tools"] = list(projection.tool_specs)
            payload["tool_choice"] = "auto"
        return SerializedRequest(
            identifiers=self._identifiers,
            plan_id=projection.plan_id,
            projection_id=projection.projection_id,
            provider="inception",
            model=projection.model,
            payload=payload,
        )

    def run(
        self, request: SerializedRequest, cancellation: CancellationToken
    ) -> Iterator[StreamEvent]:
        try:
            stream = self._call_maybe_thread(
                lambda: self._client.chat.completions.create(
                    **request.payload, stream=True
                )
            )
            if self._reads_in_thread:
                stream = read_until_cancelled(stream, cancellation)
            extra_body = request.payload.get("extra_body")
            yield from inception_stream_events(
                stream,
                identifiers=request.identifiers,
                diffusing=bool(
                    isinstance(extra_body, Mapping)
                    and extra_body.get("diffusing", False)
                ),
                cancellation=cancellation,
            )
        except Exception as exc:
            self.last_error = exc
            raise
