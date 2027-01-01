"""Z.AI requests through the OpenAI SDK, used when zai-sdk is not installed."""

from __future__ import annotations

from types import SimpleNamespace

from uagent.providers.reasoning_chat_runtime import ReasoningChatRuntime
from uagent.runtime.round_contracts import ProviderProjection, RoundIdentifiers


def _payload(create):
    runtime = ReasoningChatRuntime(
        client=SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=create))
        ),
        provider="zai",
        model="glm-test",
        identifiers=RoundIdentifiers(
            "turn", "round", "attempt", "request", "stream", 1
        ),
    )
    projection = ProviderProjection(
        plan_id="plan",
        projection_id="projection",
        provider="zai",
        model="glm-test",
        transport="chat_completions",
        messages=({"role": "user", "content": "hi"},),
        tool_specs=(),
        options={
            "thinking": {"type": "enabled"},
            "extra_body": {"reasoning_effort": "high"},
        },
        metadata={},
    )
    return runtime.serialize(projection).payload


def test_openai_client_gets_thinking_in_extra_body() -> None:
    def create(*, model, messages, stream=False, extra_body=None):
        """The OpenAI SDK refuses keywords that it does not know."""

    payload = _payload(create)

    assert "thinking" not in payload
    assert payload["extra_body"] == {
        "reasoning_effort": "high",
        "thinking": {"type": "enabled"},
    }


def test_zai_client_gets_thinking_as_a_parameter() -> None:
    def create(*, model, messages, stream=False, extra_body=None, thinking=None):
        """zai-sdk."""

    payload = _payload(create)

    assert payload["thinking"] == {"type": "enabled"}
    assert payload["extra_body"] == {"reasoning_effort": "high"}
