"""Management operations for OpenAI-compatible Responses APIs.

The normal Responses request/streaming path lives in ``llm_round_helpers``.
This module isolates lifecycle operations so provider capability checks and
fallback behavior do not leak into the generation loop.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


class UnsupportedResponsesOperation(RuntimeError):
    """Raised when a provider does not advertise a management operation."""

    def __init__(self, operation: str, provider: str) -> None:
        self.operation = operation
        self.provider = provider
        super().__init__(
            f"Responses API operation '{operation}' is not supported by "
            f"provider '{provider}'"
        )


@dataclass(frozen=True)
class ResponsesCapabilities:
    create: bool = False
    streaming: bool = False
    retrieve: bool = False
    cancel: bool = False
    delete: bool = False
    list_input_items: bool = False
    count_input_tokens: bool = False
    compact: bool = False
    previous_response_id: bool = False
    server_side_compaction: bool = False


# Keep management operations conservative unless the provider documents them.
#
# ``previous_response_id`` is the only capability driven by documented provider
# behaviour rather than by the OpenAI SDK surface.  Verification status:
#   - openai / azure : stateful (OpenAI Responses API reference; Azure guide)
#   - lmstudio       : stateful; stateful chats documented at
#                      https://lmstudio.ai/docs/developer/rest/stateful-chats
#   - meta           : enabled here; vendor documentation yet to be located
#   - deepseek       : stateless.  "previous_response_id: Not supported
#                      (stateless API)" —
#                      https://api-docs.deepseek.com/guides/responses_api/
#   - openrouter     : stateless.  A non-null previous_response_id is rejected
#                      with HTTP 400 —
#                      https://openrouter.ai/docs/api_reference/responses/overview
#   - ollama         : "Only the non-stateful flavor is supported" —
#                      https://docs.ollama.com/api/openai-compatibility
#   - bedrock        : the vendor does support stateful chats (store defaults to
#                      true, stored responses live 30 days), but uag flattens
#                      ``input`` into a single transcript string, so continuation
#                      stays disabled —
#                      https://docs.aws.amazon.com/bedrock/latest/userguide/bedrock-mantle.html
#   - alibaba        : the vendor documents previous_response_id with a 7-day
#                      TTL, but this integration has not been verified against
#                      /compatible-mode/v1/responses
#   - sakana         : the Responses API is supported, but previous_response_id
#                      support is not confirmed by vendor documentation
#   - foundry_local  : UAG has the generic OpenAI-compatible create/streaming
#                      transport; model-level availability is decided by llmcapa
#   - vllm           : OpenAI-compatible create/streaming; continuation is
#                      deliberately stateless. Reusing previous_response_id
#                      caused repeated tool calls on the tested endpoint, so
#                      each round sends full history instead.
_CAPABILITIES: dict[str, ResponsesCapabilities] = {
    "openai": ResponsesCapabilities(
        create=True,
        streaming=True,
        retrieve=True,
        cancel=True,
        delete=True,
        list_input_items=True,
        count_input_tokens=True,
        compact=True,
        server_side_compaction=True,
        previous_response_id=True,
    ),
    "azure": ResponsesCapabilities(
        create=True,
        streaming=True,
        retrieve=True,
        cancel=True,
        delete=True,
        list_input_items=True,
        count_input_tokens=True,
        compact=True,
        server_side_compaction=True,
        previous_response_id=True,
    ),
    "openrouter": ResponsesCapabilities(create=True, streaming=True),
    "perplexity": ResponsesCapabilities(create=True, streaming=True),
    "meta": ResponsesCapabilities(
        create=True, streaming=True, previous_response_id=True
    ),
    "deepseek": ResponsesCapabilities(create=True, streaming=True),
    "bedrock": ResponsesCapabilities(create=True, streaming=True),
    "ollama": ResponsesCapabilities(create=True, streaming=True),
    "alibaba": ResponsesCapabilities(create=True, streaming=True),
    "lmstudio": ResponsesCapabilities(
        create=True,
        streaming=True,
        previous_response_id=True,
    ),
    "foundry_local": ResponsesCapabilities(create=True, streaming=True),
    "sakana": ResponsesCapabilities(create=True, streaming=True),
    "vllm": ResponsesCapabilities(
        create=True,
        streaming=True,
    ),
}


def get_responses_capabilities(provider: str) -> ResponsesCapabilities:
    """Return conservative Responses capabilities for a provider."""
    return _CAPABILITIES.get((provider or "").strip().lower(), ResponsesCapabilities())


def is_server_side_compaction_enabled(
    provider: str,
    *,
    use_responses_api: bool,
    compact_threshold: int,
    model: str | None = None,
) -> bool:
    """Whether this request will actually delegate compaction to the server.

    The provider table says whether UAG's transport for the provider
    sends ``context_management`` compaction at all; only those
    providers can compact on the server. Within them, llmcapa decides
    per model when it knows the model (its ``server_compaction_forms``
    must contain ``"threshold"``, the form this request uses). For a
    model llmcapa has no compaction data for — e.g. an Azure
    deployment under its own name — the provider table's answer
    stands, as before. llmcapa can therefore turn compaction off for a
    model, never on for a provider whose transport lacks it.

    Every caller deciding about the same request must pass the same
    ``model``, so request gating and the local auto-shrink skip stay
    in sync.
    """
    if not (
        use_responses_api
        and compact_threshold > 0
        and get_responses_capabilities(provider).server_side_compaction
    ):
        return False
    if model:
        from ..llmcapa_util import server_compaction_forms

        forms = server_compaction_forms(model, provider)
        if forms is not None:
            return "threshold" in forms
    return True


def cancel_active_response(core: Any) -> bool:
    """Best-effort cancellation of the Response currently tracked on ``core``.

    Returns True only when the provider accepted the cancel request. Missing
    state, unsupported providers, and API errors are deliberately non-fatal;
    the caller still performs the existing local interrupt flow.
    """
    state = getattr(core, "responses_state", None)
    response_id = state.get("active_response_id") if isinstance(state, dict) else None
    client = getattr(core, "_responses_client", None)
    provider = getattr(core, "_responses_provider", "")
    model = getattr(core, "_responses_model", "")
    if not response_id or client is None:
        return False
    try:
        ResponsesManager(client, provider=provider, model=model).cancel(response_id)
    except Exception:
        return False
    try:
        core.clear_responses_continuation()
    except Exception:
        pass
    return True


class ResponsesManager:
    """Provider-neutral wrapper around ``client.responses`` management APIs."""

    def __init__(self, client: Any, *, provider: str, model: str = "") -> None:
        self.client = client
        self.provider = (provider or "").strip().lower()
        self.model = model or ""
        self.capabilities = get_responses_capabilities(self.provider)

    def _require(self, operation: str) -> Any:
        if not getattr(self.capabilities, operation, False):
            raise UnsupportedResponsesOperation(operation, self.provider)
        responses = getattr(self.client, "responses", None)
        if responses is None:
            raise UnsupportedResponsesOperation(operation, self.provider)
        return responses

    def retrieve(self, response_id: str) -> Any:
        return self._require("retrieve").retrieve(response_id)

    def cancel(self, response_id: str) -> Any:
        return self._require("cancel").cancel(response_id)

    def delete(self, response_id: str) -> Any:
        return self._require("delete").delete(response_id)

    def list_input_items(self, response_id: str, *, limit: int | None = None) -> Any:
        responses = self._require("list_input_items")
        kwargs = {} if limit is None else {"limit": limit}
        return responses.input_items.list(response_id, **kwargs)

    def count_input_tokens(
        self,
        *,
        input: Any,
        tools: list[dict[str, Any]] | None = None,
        instructions: str | None = None,
        previous_response_id: str | None = None,
        model: str | None = None,
    ) -> Any:
        responses = self._require("count_input_tokens")
        # The input-token count endpoint requires ``input``.  Keep it in
        # the request even when the caller supplies an empty value so the SDK
        # does not silently omit the required parameter.
        kwargs: dict[str, Any] = {
            "model": model or self.model,
            "input": input if input is not None else "",
        }
        if previous_response_id:
            kwargs["previous_response_id"] = previous_response_id
        if tools is not None:
            kwargs["tools"] = tools
        if instructions is not None:
            kwargs["instructions"] = instructions
        return responses.input_tokens.count(**kwargs)

    def compact(self, response_id: str, *, input: Any = None) -> Any:
        try:
            from ..hooks_engine import fire_pre_compact

            fire_pre_compact()
        except Exception:
            # The PreCompact hook must never block or break compaction.
            pass
        responses = self._require("compact")
        kwargs: dict[str, Any] = {"response_id": response_id}
        if input is not None:
            kwargs["input"] = input
        compact_fn = getattr(responses, "compact", None)
        if not callable(compact_fn):
            raise UnsupportedResponsesOperation("compact", self.provider)
        return compact_fn(**kwargs)
