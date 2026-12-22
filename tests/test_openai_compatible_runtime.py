from __future__ import annotations

from types import SimpleNamespace

import pytest

from uagent.providers.openai_compatible_runtime import OpenAICompatibleRuntime
from uagent.runtime.context_plan_builder import build_context_plan
from uagent.runtime.round_contracts import RoundIdentifiers, validate_stream_events
from uagent.runtime.round_identity import (
    DeterministicTestWorkspaceKeyProvider,
    RoundIdentityFactory,
)


class _Cancellation:
    def __init__(self, cancelled: bool = False) -> None:
        self.cancelled = cancelled

    def is_cancelled(self) -> bool:
        return self.cancelled


class _Chat:
    def __init__(self, chunks) -> None:
        self.chunks = chunks
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return iter(self.chunks) if kwargs.get("stream") else self.chunks


class _Responses:
    def __init__(self, events) -> None:
        self.events = events
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return iter(self.events) if kwargs.get("stream") else self.events


class _Client:
    def __init__(self, *, chunks=(), events=()) -> None:
        self.chat = SimpleNamespace(completions=_Chat(chunks))
        self.responses = _Responses(events)


def _identifiers() -> RoundIdentifiers:
    return RoundIdentifiers("turn", "round", "attempt", "request", "stream", 1)


def _plan() -> object:
    return build_context_plan(
        workspace_id="test-workspace",
        messages=[
            {
                "role": "user",
                "content": "hello",
                "_uagent_internal": "remove",
            }
        ],
        policy={"provider": "openai", "model": "gpt-test"},
        key_provider=DeterministicTestWorkspaceKeyProvider(),
    )


def test_chat_runtime_projects_and_normalizes_events() -> None:
    chunk = SimpleNamespace(
        choices=[SimpleNamespace(delta=SimpleNamespace(content="hello", tool_calls=[]))]
    )
    client = _Client(chunks=[chunk])
    runtime = OpenAICompatibleRuntime(
        client=client,
        provider="openai",
        model="gpt-test",
        identifiers=_identifiers(),
    )
    plan = _plan()
    projection = runtime.project(
        plan,
        {
            "identity_factory": RoundIdentityFactory(
                "test-workspace", DeterministicTestWorkspaceKeyProvider()
            )
        },
    )
    request = runtime.serialize(projection)
    events = list(runtime.run(request, _Cancellation()))

    validate_stream_events(events)
    assert [event.type for event in events] == [
        "ResponseStarted",
        "TextDelta",
        "ResponseCompleted",
    ]
    assert "_uagent_internal" not in request.payload["messages"][0]
    assert client.chat.completions.calls[0]["model"] == "gpt-test"


def test_vllm_chat_runtime_puts_all_system_messages_at_the_front() -> None:
    plan = build_context_plan(
        workspace_id="test-workspace",
        messages=[
            {"role": "user", "content": "question"},
            {"role": "system", "content": "base prompt"},
            {"role": "assistant", "content": "previous answer"},
            {"role": "system", "content": "late memory context"},
        ],
        policy={"provider": "vllm", "model": "qwen3.8:flash-next"},
        key_provider=DeterministicTestWorkspaceKeyProvider(),
    )
    runtime = OpenAICompatibleRuntime(
        client=_Client(),
        provider="vllm",
        model="qwen3.8:flash-next",
        identifiers=_identifiers(),
    )
    factory = RoundIdentityFactory(
        "test-workspace", DeterministicTestWorkspaceKeyProvider()
    )

    request = runtime.serialize(runtime.project(plan, {"identity_factory": factory}))

    assert [message["role"] for message in request.payload["messages"]] == [
        "system",
        "user",
        "assistant",
    ]
    assert request.payload["messages"][0]["content"] == (
        "base prompt\n\nlate memory context"
    )


@pytest.mark.parametrize("provider", ["openai", "nvidia", "moonshot", "lmstudio"])
def test_chat_runtime_normalizes_tool_call_fragments(provider: str) -> None:
    first = SimpleNamespace(
        choices=[
            SimpleNamespace(
                delta=SimpleNamespace(
                    content=None,
                    tool_calls=[
                        SimpleNamespace(
                            index=0,
                            id="call-1",
                            function=SimpleNamespace(name="read_file", arguments='{"p'),
                        )
                    ],
                )
            )
        ]
    )
    second = SimpleNamespace(
        choices=[
            SimpleNamespace(
                delta=SimpleNamespace(
                    content=None,
                    tool_calls=[
                        SimpleNamespace(
                            index=0,
                            id=None,
                            function=SimpleNamespace(name="", arguments='ath":"a"}'),
                        )
                    ],
                )
            )
        ]
    )
    client = _Client(chunks=[first, second])
    runtime = OpenAICompatibleRuntime(
        client=client,
        provider=provider,
        model="gpt-test",
        identifiers=_identifiers(),
    )
    plan = _plan()
    factory = RoundIdentityFactory(
        "test-workspace", DeterministicTestWorkspaceKeyProvider()
    )
    request = runtime.serialize(runtime.project(plan, {"identity_factory": factory}))
    normalized = list(runtime.run(request, _Cancellation()))

    validate_stream_events(normalized)
    assert normalized[-2].type == "ToolCallCompleted"
    assert normalized[-2].data["tool_call_id"] == "call-1"
    assert normalized[-2].data["validated_arguments"] == {"path": "a"}


def test_responses_runtime_flattens_chat_tool_specs() -> None:
    plan = build_context_plan(
        workspace_id="test-workspace",
        messages=[{"role": "user", "content": "read a file"}],
        tool_specs=(
            {
                "type": "function",
                "function": {
                    "name": "read_file",
                    "description": "Read a file",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
        ),
        policy={"provider": "openai", "model": "gpt-test"},
        key_provider=DeterministicTestWorkspaceKeyProvider(),
    )
    runtime = OpenAICompatibleRuntime(
        client=_Client(),
        provider="openai",
        model="gpt-test",
        identifiers=_identifiers(),
        transport="responses",
    )
    factory = RoundIdentityFactory(
        "test-workspace", DeterministicTestWorkspaceKeyProvider()
    )

    request = runtime.serialize(runtime.project(plan, {"identity_factory": factory}))

    assert request.payload["tools"] == [
        {
            "type": "function",
            "name": "read_file",
            "description": "Read a file",
            "parameters": {"type": "object", "properties": {}},
        }
    ]


def test_bedrock_responses_runtime_uses_flattened_transcript() -> None:
    plan = build_context_plan(
        workspace_id="test-workspace",
        messages=[
            {"role": "system", "content": "You are helpful."},
            {"role": "user", "content": "read a file"},
        ],
        tool_specs=(
            {
                "type": "function",
                "function": {
                    "name": "read_file",
                    "description": "Read a file",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
        ),
        policy={"provider": "bedrock", "model": "gpt-test"},
        key_provider=DeterministicTestWorkspaceKeyProvider(),
    )
    runtime = OpenAICompatibleRuntime(
        client=_Client(),
        provider="bedrock",
        model="gpt-test",
        identifiers=_identifiers(),
        transport="responses",
    )
    factory = RoundIdentityFactory(
        "test-workspace", DeterministicTestWorkspaceKeyProvider()
    )

    request = runtime.serialize(runtime.project(plan, {"identity_factory": factory}))

    assert request.payload["input"] == (
        "[system]\nYou are helpful.\n[user]\nread a file"
    )
    assert request.payload["tools"][0]["name"] == "read_file"
    assert request.payload["tool_choice"] == "auto"


def test_ollama_chat_runtime_applies_extra_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("UAGENT_OLLAMA_KEEP_ALIVE", "10m")
    monkeypatch.setenv("UAGENT_OLLAMA_NUM_CTX", "4096")
    plan = _plan()
    runtime = OpenAICompatibleRuntime(
        client=_Client(),
        provider="ollama",
        model="llama3.1",
        identifiers=_identifiers(),
    )
    factory = RoundIdentityFactory(
        "test-workspace", DeterministicTestWorkspaceKeyProvider()
    )

    request = runtime.serialize(runtime.project(plan, {"identity_factory": factory}))

    assert request.payload["extra_body"]["keep_alive"] == "10m"
    assert request.payload["extra_body"]["options"]["num_ctx"] == 4096


def test_lmstudio_responses_runtime_applies_transport_compatibility() -> None:
    plan = _plan()
    runtime = OpenAICompatibleRuntime(
        client=_Client(),
        provider="lmstudio",
        model="local-model",
        identifiers=_identifiers(),
        transport="responses",
        options={"max_tokens": 128, "instructions": "be concise"},
    )
    factory = RoundIdentityFactory(
        "test-workspace", DeterministicTestWorkspaceKeyProvider()
    )

    request = runtime.serialize(runtime.project(plan, {"identity_factory": factory}))

    assert "_lmstudio_transport" not in request.payload
    assert "max_tokens" not in request.payload
    assert request.payload["instructions"] == "be concise"


def test_meta_responses_runtime_requests_reasoning_summary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("UAGENT_REASONING", "medium")
    plan = _plan()
    runtime = OpenAICompatibleRuntime(
        client=_Client(),
        provider="meta",
        model="muse-spark-1.3",
        identifiers=_identifiers(),
        transport="responses",
        options={"reasoning": {"effort": "medium"}},
    )
    factory = RoundIdentityFactory(
        "test-workspace", DeterministicTestWorkspaceKeyProvider()
    )

    request = runtime.serialize(runtime.project(plan, {"identity_factory": factory}))

    assert request.payload["reasoning"]["summary"] == "auto"


@pytest.mark.parametrize("provider", ["openai", "azure"])
def test_openai_and_azure_responses_runtime_request_reasoning_summary(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    provider: str,
) -> None:
    monkeypatch.setenv("UAGENT_REASONING", "medium")
    monkeypatch.setenv("UAGENT_RESPONSES_REASONING_DEBUG", "1")
    plan = _plan()
    runtime = OpenAICompatibleRuntime(
        client=_Client(),
        provider=provider,
        model="gpt-test",
        identifiers=_identifiers(),
        transport="responses",
        options={"reasoning": {"effort": "medium"}},
    )
    factory = RoundIdentityFactory(
        "test-workspace", DeterministicTestWorkspaceKeyProvider()
    )

    request = runtime.serialize(runtime.project(plan, {"identity_factory": factory}))

    assert request.payload["reasoning"] == {"effort": "medium", "summary": "auto"}
    debug_output = capsys.readouterr().err
    assert f"[Responses debug] request: provider={provider}" in debug_output


def test_openrouter_chat_runtime_applies_request_compatibility(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("UAGENT_REASONING", "high")
    plan = build_context_plan(
        workspace_id="test-workspace",
        messages=[{"role": "user", "content": "read a file"}],
        tool_specs=(
            {
                "type": "function",
                "function": {
                    "name": "read_file",
                    "description": "Read a file",
                    "parameters": {
                        "type": "object",
                        "properties": {"path": {"type": "string"}},
                    },
                },
            },
        ),
        policy={"provider": "openrouter", "model": "gpt-test"},
        key_provider=DeterministicTestWorkspaceKeyProvider(),
    )
    runtime = OpenAICompatibleRuntime(
        client=_Client(),
        provider="openrouter",
        model="gpt-test",
        identifiers=_identifiers(),
    )
    factory = RoundIdentityFactory(
        "test-workspace", DeterministicTestWorkspaceKeyProvider()
    )

    request = runtime.serialize(runtime.project(plan, {"identity_factory": factory}))

    assert request.payload["extra_body"]["reasoning"] == {
        "enabled": True,
        "effort": "high",
    }
    tool = request.payload["tools"][0]
    assert tool["parameters"] == tool["function"]["parameters"]
    assert tool["function"]["parameters"]["required"] == ["path"]
    assert tool["function"]["parameters"]["additionalProperties"] is False


def test_openrouter_responses_runtime_applies_request_compatibility() -> None:
    plan = build_context_plan(
        workspace_id="test-workspace",
        messages=[{"role": "user", "content": "read a file"}],
        tool_specs=(
            {
                "type": "function",
                "function": {
                    "name": "read_file",
                    "description": "Read a file",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
        ),
        policy={"provider": "openrouter", "model": "gpt-test"},
        key_provider=DeterministicTestWorkspaceKeyProvider(),
    )
    runtime = OpenAICompatibleRuntime(
        client=_Client(),
        provider="openrouter",
        model="gpt-test",
        identifiers=_identifiers(),
        transport="responses",
        options={
            "context_management": [{"type": "compaction"}],
            "previous_response_id": "resp_1",
            "tool_choice": "auto",
        },
    )
    factory = RoundIdentityFactory(
        "test-workspace", DeterministicTestWorkspaceKeyProvider()
    )

    request = runtime.serialize(runtime.project(plan, {"identity_factory": factory}))

    assert isinstance(request.payload["input"], str)
    assert "context_management" not in request.payload
    assert "previous_response_id" not in request.payload
    assert "tool_choice" not in request.payload
    assert request.payload["tools"][0]["type"] == "function"
    assert request.payload["tools"][0]["name"] == "read_file"


def test_responses_runtime_uses_provider_input_for_tool_continuation() -> None:
    plan = build_context_plan(
        workspace_id="test-workspace",
        messages=[
            {"role": "user", "content": "read a file"},
            {
                "role": "assistant",
                "content": "",
                "response_id": "resp_1",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {
                            "name": "read_file",
                            "arguments": '{"path":"a"}',
                        },
                    }
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "call_1",
                "name": "read_file",
                "content": "ok",
            },
        ],
        policy={"provider": "openai", "model": "gpt-test"},
        key_provider=DeterministicTestWorkspaceKeyProvider(),
    )
    runtime = OpenAICompatibleRuntime(
        client=_Client(),
        provider="openai",
        model="gpt-test",
        identifiers=_identifiers(),
        transport="responses",
        options={"previous_response_id": "resp_1"},
    )
    factory = RoundIdentityFactory(
        "test-workspace", DeterministicTestWorkspaceKeyProvider()
    )

    request = runtime.serialize(runtime.project(plan, {"identity_factory": factory}))

    assert not any("tool_calls" in item for item in request.payload["input"])
    assert not any("response_id" in item for item in request.payload["input"])
    assert any(
        item.get("type") == "function_call_output" for item in request.payload["input"]
    )


@pytest.mark.parametrize(
    "provider",
    [
        "azure",
        "openrouter",
        "alibaba",
        "sakana",
        "bedrock",
        "ollama",
        "lmstudio",
        "meta",
    ],
)
def test_responses_runtime_normalizes_text_and_completion(provider: str) -> None:
    events = [
        SimpleNamespace(type="response.output_text.delta", delta="hello"),
        SimpleNamespace(
            type="response.completed", response=SimpleNamespace(id="resp_1")
        ),
    ]
    client = _Client(events=events)
    runtime = OpenAICompatibleRuntime(
        client=client,
        provider=provider,
        model="gpt-test",
        identifiers=_identifiers(),
        transport="responses",
    )
    plan = _plan()
    factory = RoundIdentityFactory(
        "test-workspace", DeterministicTestWorkspaceKeyProvider()
    )
    request = runtime.serialize(runtime.project(plan, {"identity_factory": factory}))
    normalized = list(runtime.run(request, _Cancellation()))

    validate_stream_events(normalized)
    assert [event.type for event in normalized] == [
        "ResponseStarted",
        "TextDelta",
        "ResponseCompleted",
    ]
    assert client.responses.calls[0]["model"] == "gpt-test"
    assert "input" in client.responses.calls[0]
    assert "messages" not in client.responses.calls[0]
    assert normalized[-1].data["response_id"] == "resp_1"


def test_responses_runtime_recovers_text_from_completed_response() -> None:
    events = [
        SimpleNamespace(
            type="response.completed",
            response=SimpleNamespace(id="resp_1", output_text="hello"),
        )
    ]
    client = _Client(events=events)
    runtime = OpenAICompatibleRuntime(
        client=client,
        provider="openai",
        model="gpt-test",
        identifiers=_identifiers(),
        transport="responses",
    )
    factory = RoundIdentityFactory(
        "test-workspace", DeterministicTestWorkspaceKeyProvider()
    )

    normalized = list(
        runtime.run(
            runtime.serialize(runtime.project(_plan(), {"identity_factory": factory})),
            _Cancellation(),
        )
    )

    validate_stream_events(normalized)
    assert [event.type for event in normalized] == [
        "ResponseStarted",
        "TextDelta",
        "ResponseCompleted",
    ]
    assert normalized[1].data["text"] == "hello"


@pytest.mark.parametrize("provider", ["openai", "azure"])
def test_responses_runtime_recovers_final_summary_and_debug_texts(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], provider: str
) -> None:
    monkeypatch.setenv("UAGENT_RESPONSES_REASONING_DEBUG", "1")
    reasoning_item = SimpleNamespace(
        type="reasoning",
        summary=[SimpleNamespace(type="summary_text", text="Short summary")],
        content=[SimpleNamespace(type="reasoning_text", text="Long raw reasoning")],
    )
    client = _Client(
        events=[
            SimpleNamespace(
                type="response.completed",
                response=SimpleNamespace(
                    id="resp_1", output=[reasoning_item], output_text="answer"
                ),
            )
        ]
    )
    runtime = OpenAICompatibleRuntime(
        client=client,
        provider=provider,
        model="gpt-test",
        identifiers=_identifiers(),
        transport="responses",
    )
    factory = RoundIdentityFactory(
        "test-workspace", DeterministicTestWorkspaceKeyProvider()
    )

    events = list(
        runtime.run(
            runtime.serialize(runtime.project(_plan(), {"identity_factory": factory})),
            _Cancellation(),
        )
    )

    reasoning_events = [event for event in events if event.type == "ReasoningDelta"]
    assert [event.data["text"] for event in reasoning_events] == ["Short summary"]
    debug_output = capsys.readouterr().err
    assert "[Responses debug] reasoning_text:" in debug_output
    assert "Long raw reasoning" in debug_output
    assert "[Responses debug] summary_text:" in debug_output
    assert "Short summary" in debug_output


def test_responses_runtime_debug_is_opt_in_and_metadata_only(
    monkeypatch, capsys
) -> None:
    monkeypatch.setenv("UAGENT_DEBUG_OPENAI_RUNTIME", "1")
    events = [
        SimpleNamespace(
            type="response.completed",
            response=SimpleNamespace(id="resp_1", output_text="secret answer"),
        )
    ]
    client = _Client(events=events)
    runtime = OpenAICompatibleRuntime(
        client=client,
        provider="openai",
        model="gpt-test",
        identifiers=_identifiers(),
        transport="responses",
    )
    factory = RoundIdentityFactory(
        "test-workspace", DeterministicTestWorkspaceKeyProvider()
    )

    list(
        runtime.run(
            runtime.serialize(runtime.project(_plan(), {"identity_factory": factory})),
            _Cancellation(),
        )
    )

    debug_output = capsys.readouterr().err
    assert "[OPENAI_RUNTIME] request" in debug_output
    assert "[OPENAI_RUNTIME] event" in debug_output
    assert "[OPENAI_RUNTIME] completed" in debug_output
    assert "secret answer" not in debug_output
    assert "resp_1" not in debug_output


def test_responses_runtime_completes_tool_call_from_output_item_done() -> None:
    events = [
        SimpleNamespace(
            type="response.function_call_arguments.delta",
            item_id="fc_1",
            delta='{"path":"a"}',
        ),
        SimpleNamespace(
            type="response.output_item.done",
            item=SimpleNamespace(
                type="function_call",
                id="fc_1",
                call_id="call_1",
                name="read_file",
                arguments='{"path":"a"}',
            ),
        ),
        SimpleNamespace(
            type="response.completed",
            response=SimpleNamespace(id="resp_1"),
        ),
    ]
    client = _Client(events=events)
    runtime = OpenAICompatibleRuntime(
        client=client,
        provider="openai",
        model="gpt-test",
        identifiers=_identifiers(),
        transport="responses",
    )
    factory = RoundIdentityFactory(
        "test-workspace", DeterministicTestWorkspaceKeyProvider()
    )

    normalized = list(
        runtime.run(
            runtime.serialize(runtime.project(_plan(), {"identity_factory": factory})),
            _Cancellation(),
        )
    )

    validate_stream_events(normalized)
    completed = next(event for event in normalized if event.type == "ToolCallCompleted")
    assert completed.data["tool_call_id"] == "call_1"
    assert completed.data["name"] == "read_file"
    assert completed.data["validated_arguments"] == {"path": "a"}


def test_chat_runtime_normalizes_non_streaming_completion() -> None:
    completion = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content="complete",
                    tool_calls=[
                        SimpleNamespace(
                            id="call_1",
                            function=SimpleNamespace(
                                name="read_file", arguments='{"path":"a"}'
                            ),
                        )
                    ],
                )
            )
        ]
    )
    client = _Client(chunks=completion)
    runtime = OpenAICompatibleRuntime(
        client=client,
        provider="openai",
        model="gpt-test",
        identifiers=_identifiers(),
        streaming=False,
    )
    factory = RoundIdentityFactory(
        "test-workspace", DeterministicTestWorkspaceKeyProvider()
    )

    events = list(
        runtime.run(
            runtime.serialize(runtime.project(_plan(), {"identity_factory": factory})),
            _Cancellation(),
        )
    )

    validate_stream_events(events)
    assert [event.type for event in events] == [
        "ResponseStarted",
        "TextDelta",
        "ToolCallDelta",
        "ToolCallCompleted",
        "ResponseCompleted",
    ]
    assert client.chat.completions.calls[0]["stream"] is False


def test_responses_runtime_normalizes_non_streaming_completion() -> None:
    response = SimpleNamespace(
        id="resp_1",
        output_text="complete",
        output=[
            SimpleNamespace(
                type="function_call",
                id="fc_1",
                call_id="call_1",
                name="read_file",
                arguments={"path": "a"},
            )
        ],
    )
    client = _Client(events=response)
    runtime = OpenAICompatibleRuntime(
        client=client,
        provider="openai",
        model="gpt-test",
        identifiers=_identifiers(),
        transport="responses",
        streaming=False,
    )
    factory = RoundIdentityFactory(
        "test-workspace", DeterministicTestWorkspaceKeyProvider()
    )

    events = list(
        runtime.run(
            runtime.serialize(runtime.project(_plan(), {"identity_factory": factory})),
            _Cancellation(),
        )
    )

    validate_stream_events(events)
    assert events[-1].data["response_id"] == "resp_1"
    assert events[-2].data["validated_arguments"] == {"path": "a"}
    assert client.responses.calls[0]["stream"] is False


def test_chat_serialization_preserves_advanced_generation_options() -> None:
    runtime = OpenAICompatibleRuntime(
        client=_Client(),
        provider="openai",
        model="gpt-test",
        identifiers=_identifiers(),
        options={
            "reasoning_effort": "low",
            "response_format": {"type": "json_object"},
        },
    )
    factory = RoundIdentityFactory(
        "test-workspace", DeterministicTestWorkspaceKeyProvider()
    )

    request = runtime.serialize(runtime.project(_plan(), {"identity_factory": factory}))

    assert request.payload["reasoning_effort"] == "low"
    assert request.payload["response_format"] == {"type": "json_object"}
    assert "messages" in request.payload
    assert "input" not in request.payload


def test_responses_serialization_preserves_native_generation_options() -> None:
    runtime = OpenAICompatibleRuntime(
        client=_Client(),
        provider="openai",
        model="gpt-test",
        identifiers=_identifiers(),
        transport="responses",
        options={
            "reasoning": {"effort": "low"},
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "result",
                    "strict": True,
                    "schema": {"type": "object"},
                }
            },
        },
    )
    factory = RoundIdentityFactory(
        "test-workspace", DeterministicTestWorkspaceKeyProvider()
    )

    request = runtime.serialize(runtime.project(_plan(), {"identity_factory": factory}))

    assert request.payload["reasoning"] == {"effort": "low", "summary": "auto"}
    assert request.payload["text"]["format"]["type"] == "json_schema"
    assert "input" in request.payload
    assert "messages" not in request.payload


def test_runtime_cancellation_is_terminal() -> None:
    client = _Client(chunks=[])
    runtime = OpenAICompatibleRuntime(
        client=client,
        provider="openai",
        model="gpt-test",
        identifiers=_identifiers(),
    )
    plan = _plan()
    factory = RoundIdentityFactory(
        "test-workspace", DeterministicTestWorkspaceKeyProvider()
    )
    request = runtime.serialize(runtime.project(plan, {"identity_factory": factory}))
    normalized = list(runtime.run(request, _Cancellation(cancelled=True)))

    validate_stream_events(normalized)
    assert normalized[-1].type == "ResponseCancelled"


@pytest.mark.parametrize(
    "provider",
    [
        "openai",
        "azure",
        "openrouter",
        "ollama",
        "lmstudio",
        "nvidia",
        "alibaba",
        "moonshot",
        "meta",
        "perplexity",
        "bedrock",
    ],
)
def test_registry_chat_usage_is_reported_once(
    provider: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    if provider == "azure":
        monkeypatch.setenv("UAGENT_AZURE_API_VERSION", "2024-10-21")
    chunk = SimpleNamespace(
        choices=[
            SimpleNamespace(delta=SimpleNamespace(content="answer", tool_calls=[]))
        ],
        usage=None,
    )
    final = SimpleNamespace(
        choices=[],
        usage=SimpleNamespace(prompt_tokens=31, completion_tokens=7, total_tokens=38),
    )
    client = _Client(chunks=[chunk, final])
    runtime = OpenAICompatibleRuntime(
        client=client,
        provider=provider,
        model="test-model",
        identifiers=_identifiers(),
        streaming=True,
    )
    factory = RoundIdentityFactory(
        "test-workspace", DeterministicTestWorkspaceKeyProvider()
    )
    request = runtime.serialize(runtime.project(_plan(), {"identity_factory": factory}))
    events = list(runtime.run(request, _Cancellation()))

    validate_stream_events(events)
    assert [event.type for event in events] == [
        "ResponseStarted",
        "TextDelta",
        "ResponseCompleted",
    ]
    assert events[-1].data["usage"] == {
        "input_tokens": 31,
        "output_tokens": 7,
        "total_tokens": 38,
    }
    kwargs = client.chat.completions.calls[0]
    if provider in {
        "openai",
        "azure",
        "openrouter",
        "lmstudio",
        "ollama",
        "nvidia",
        "alibaba",
        "moonshot",
        "meta",
        "perplexity",
        "bedrock",
    }:
        assert kwargs["stream_options"]["include_usage"] is True
    else:
        assert "stream_options" not in kwargs


@pytest.mark.parametrize("provider", ["perplexity", "bedrock"])
def test_gateway_chat_stream_respects_explicit_usage_opt_out(provider: str) -> None:
    client = _Client(chunks=[])
    runtime = OpenAICompatibleRuntime(
        client=client,
        provider=provider,
        model="test-model",
        identifiers=_identifiers(),
        options={"stream_options": {"include_usage": False}},
    )
    factory = RoundIdentityFactory(
        "test-workspace", DeterministicTestWorkspaceKeyProvider()
    )
    request = runtime.serialize(runtime.project(_plan(), {"identity_factory": factory}))
    events = list(runtime.run(request, _Cancellation()))
    validate_stream_events(events)
    assert client.chat.completions.calls[0]["stream_options"] == {
        "include_usage": False
    }
    assert "usage" not in events[-1].data


@pytest.mark.parametrize(
    ("model", "include_usage"),
    [("fugu", True), ("fugu-ultra-v2.0", True), ("sakana-namazu", False)],
)
def test_sakana_chat_usage_option_respects_model_support(
    model: str, include_usage: bool
) -> None:
    chunk = SimpleNamespace(
        choices=[
            SimpleNamespace(delta=SimpleNamespace(content="answer", tool_calls=[]))
        ],
        usage=None,
    )
    final = SimpleNamespace(
        choices=[],
        usage=SimpleNamespace(prompt_tokens=42, completion_tokens=6, total_tokens=48),
    )
    client = _Client(chunks=[chunk, final])
    runtime = OpenAICompatibleRuntime(
        client=client,
        provider="sakana",
        model=model,
        identifiers=_identifiers(),
        streaming=True,
    )
    factory = RoundIdentityFactory(
        "test-workspace", DeterministicTestWorkspaceKeyProvider()
    )
    request = runtime.serialize(runtime.project(_plan(), {"identity_factory": factory}))
    events = list(runtime.run(request, _Cancellation()))
    validate_stream_events(events)
    assert events[-1].data["usage"] == {
        "input_tokens": 42,
        "output_tokens": 6,
        "total_tokens": 48,
    }
    options = client.chat.completions.calls[0].get("stream_options", {})
    assert options.get("include_usage", False) is include_usage


def test_moonshot_stream_reports_terminal_usage_and_cache_once() -> None:
    first = SimpleNamespace(
        choices=[
            SimpleNamespace(delta=SimpleNamespace(content="hello", tool_calls=[]))
        ],
        usage=None,
    )
    terminal = SimpleNamespace(
        choices=[],
        usage=SimpleNamespace(
            prompt_tokens=80,
            completion_tokens=20,
            total_tokens=100,
            cached_tokens=25,
            completion_tokens_details=SimpleNamespace(reasoning_tokens=6),
        ),
    )
    client = _Client(chunks=[first, terminal])
    runtime = OpenAICompatibleRuntime(
        client=client,
        provider="moonshot",
        model="kimi-test",
        identifiers=_identifiers(),
        streaming=True,
    )
    factory = RoundIdentityFactory(
        "test-workspace", DeterministicTestWorkspaceKeyProvider()
    )
    request = runtime.serialize(runtime.project(_plan(), {"identity_factory": factory}))
    events = list(runtime.run(request, _Cancellation()))
    validate_stream_events(events)
    assert [event.type for event in events] == [
        "ResponseStarted",
        "TextDelta",
        "ResponseCompleted",
    ]
    assert events[-1].data["usage"] == {
        "input_tokens": 80,
        "output_tokens": 20,
        "total_tokens": 100,
        "cache_read_input_tokens": 25,
        "reasoning_output_tokens": 6,
    }
    assert client.chat.completions.calls[0]["stream_options"]["include_usage"] is True


@pytest.mark.parametrize(
    "provider",
    [
        "openai",
        "lmstudio",
        "ollama",
        "nvidia",
        "alibaba",
        "moonshot",
        "meta",
        "perplexity",
        "bedrock",
    ],
)
def test_registry_chat_nonstream_usage_from_mapping(provider: str) -> None:
    response = SimpleNamespace(
        choices=[
            SimpleNamespace(message=SimpleNamespace(content="answer", tool_calls=[]))
        ],
        usage={"prompt_tokens": 14, "completion_tokens": 4, "total_tokens": 18},
    )
    runtime = OpenAICompatibleRuntime(
        client=_Client(chunks=response),
        provider=provider,
        model="test-model",
        identifiers=_identifiers(),
        streaming=False,
    )
    factory = RoundIdentityFactory(
        "test-workspace", DeterministicTestWorkspaceKeyProvider()
    )
    events = list(
        runtime.run(
            runtime.serialize(runtime.project(_plan(), {"identity_factory": factory})),
            _Cancellation(),
        )
    )
    assert events[-1].data["usage"] == {
        "input_tokens": 14,
        "output_tokens": 4,
        "total_tokens": 18,
    }


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize(
    "provider",
    ["openai", "lmstudio", "ollama", "meta", "sakana", "perplexity", "bedrock"],
)
def test_registry_responses_usage_from_terminal_response(
    streaming: bool, provider: str
) -> None:
    response = SimpleNamespace(
        id="resp_1",
        output_text="answer",
        output=[],
        usage=SimpleNamespace(input_tokens=23, output_tokens=8, total_tokens=31),
    )
    stream = [SimpleNamespace(type="response.completed", response=response)]
    runtime = OpenAICompatibleRuntime(
        client=_Client(events=stream if streaming else response),
        provider=provider,
        model="test-model",
        identifiers=_identifiers(),
        transport="responses",
        streaming=streaming,
    )
    factory = RoundIdentityFactory(
        "test-workspace", DeterministicTestWorkspaceKeyProvider()
    )
    events = list(
        runtime.run(
            runtime.serialize(runtime.project(_plan(), {"identity_factory": factory})),
            _Cancellation(),
        )
    )
    validate_stream_events(events)
    assert events[-1].data == {
        "response_id": "resp_1",
        "usage": {"input_tokens": 23, "output_tokens": 8, "total_tokens": 31},
    }


def test_perplexity_responses_omits_unsupported_stateful_request_fields() -> None:
    plan = build_context_plan(
        workspace_id="test-workspace",
        messages=[
            {"role": "user", "content": "first question"},
            {"role": "assistant", "content": "first answer"},
            {"role": "user", "content": "second question"},
        ],
        policy={"provider": "perplexity", "model": "perplexity/kimi-k3"},
        key_provider=DeterministicTestWorkspaceKeyProvider(),
    )
    runtime = OpenAICompatibleRuntime(
        client=_Client(),
        provider="perplexity",
        model="perplexity/kimi-k3",
        identifiers=_identifiers(),
        transport="responses",
        options={
            "previous_response_id": "resp_previous",
            "store": True,
            "background": True,
            "max_tool_calls": 2,
            "top_logprobs": 1,
            "stream_options": {"include_usage": True},
            "context_management": [{"type": "compaction"}],
            "truncation": "auto",
            "presence_penalty": 0.5,
            "frequency_penalty": 0.5,
            "text": {
                "verbosity": "medium",
                "format": {"type": "text"},
            },
            "temperature": 0.2,
            "prompt_cache_key": "cache-key",
        },
    )
    factory = RoundIdentityFactory(
        "test-workspace", DeterministicTestWorkspaceKeyProvider()
    )
    request = runtime.serialize(runtime.project(plan, {"identity_factory": factory}))
    for field in (
        "previous_response_id",
        "store",
        "background",
        "max_tool_calls",
        "top_logprobs",
        "stream_options",
        "context_management",
        "truncation",
        "presence_penalty",
        "frequency_penalty",
    ):
        assert field not in request.payload
    assert request.payload["text"] == {"format": {"type": "text"}}
    assert request.payload["temperature"] == 0.2
    assert request.payload["prompt_cache_key"] == "cache-key"
    assert "first question" in str(request.payload["input"])
    assert "second question" in str(request.payload["input"])


@pytest.mark.parametrize("streaming", [False, True])
def test_perplexity_responses_reports_measured_cache_and_reasoning(
    streaming: bool,
) -> None:
    response = SimpleNamespace(
        id="resp_perplexity",
        output_text="answer",
        output=[],
        usage=SimpleNamespace(
            input_tokens=120,
            output_tokens=40,
            total_tokens=160,
            input_tokens_details=SimpleNamespace(
                cached_tokens=30, cache_write_tokens=15
            ),
            output_tokens_details=SimpleNamespace(reasoning_tokens=12),
        ),
    )
    client = _Client(
        events=(
            [SimpleNamespace(type="response.completed", response=response)]
            if streaming
            else response
        )
    )
    runtime = OpenAICompatibleRuntime(
        client=client,
        provider="perplexity",
        model="perplexity/kimi-k3",
        identifiers=_identifiers(),
        transport="responses",
        streaming=streaming,
    )
    factory = RoundIdentityFactory(
        "test-workspace", DeterministicTestWorkspaceKeyProvider()
    )
    request = runtime.serialize(runtime.project(_plan(), {"identity_factory": factory}))
    events = list(runtime.run(request, _Cancellation()))
    validate_stream_events(events)
    assert events[-1].data["usage"] == {
        "input_tokens": 120,
        "output_tokens": 40,
        "total_tokens": 160,
        "cache_read_input_tokens": 30,
        "cache_write_input_tokens": 15,
        "reasoning_output_tokens": 12,
    }
    assert "stream_options" not in client.responses.calls[0]


def test_perplexity_responses_rejects_invalid_usage_subsets() -> None:
    from uagent.runtime.provider_usage import openai_compatible_usage_to_dict

    usage = {
        "input_tokens": 10,
        "output_tokens": 5,
        "input_tokens_details": {
            "cached_tokens": 6,
            "cache_write_tokens": 11,
        },
        "output_tokens_details": {"reasoning_tokens": 7},
    }
    assert openai_compatible_usage_to_dict(
        usage, responses=True, provider="perplexity"
    ) == {
        "input_tokens": 10,
        "output_tokens": 5,
        "cache_read_input_tokens": 6,
    }


@pytest.mark.parametrize("streaming", [False, True])
def test_meta_responses_usage_includes_measured_cache_and_reasoning(
    streaming: bool,
) -> None:
    response = SimpleNamespace(
        id="resp_meta",
        output_text="answer",
        output=[],
        usage=SimpleNamespace(
            input_tokens=120,
            output_tokens=40,
            total_tokens=160,
            input_tokens_details=SimpleNamespace(cached_tokens=30),
            output_tokens_details=SimpleNamespace(reasoning_tokens=16),
        ),
    )
    stream = [SimpleNamespace(type="response.completed", response=response)]
    client = _Client(events=stream if streaming else response)
    runtime = OpenAICompatibleRuntime(
        client=client,
        provider="meta",
        model="muse-spark-1.3",
        identifiers=_identifiers(),
        transport="responses",
        streaming=streaming,
    )
    factory = RoundIdentityFactory(
        "test-workspace", DeterministicTestWorkspaceKeyProvider()
    )
    request = runtime.serialize(runtime.project(_plan(), {"identity_factory": factory}))
    events = list(runtime.run(request, _Cancellation()))
    validate_stream_events(events)
    assert events[-1].data["usage"] == {
        "input_tokens": 120,
        "output_tokens": 40,
        "total_tokens": 160,
        "cache_read_input_tokens": 30,
        "reasoning_output_tokens": 16,
    }
    assert "stream_options" not in client.responses.calls[0]


def test_meta_responses_rejects_invalid_reasoning_count() -> None:
    from uagent.runtime.provider_usage import openai_compatible_usage_to_dict

    usage = {
        "input_tokens": 10,
        "output_tokens": 5,
        "output_tokens_details": {"reasoning_tokens": 7},
    }
    assert openai_compatible_usage_to_dict(usage, responses=True, provider="meta") == {
        "input_tokens": 10,
        "output_tokens": 5,
    }


@pytest.mark.parametrize(
    ("usage", "expected"),
    [
        (None, {}),
        ({"prompt_tokens": True, "completion_tokens": -1}, {}),
        ({"prompt_tokens": 3.2, "completion_tokens": "5"}, {}),
        ({"prompt_tokens": 12}, {"input_tokens": 12}),
        ({"prompt_tokens": 1_000_000_000_001}, {}),
    ],
)
def test_registry_never_invents_missing_or_invalid_chat_usage(usage, expected) -> None:
    from uagent.providers.openai_compatible_runtime import _terminal_usage

    payload = _terminal_usage(usage, responses=False)
    assert payload == ({"usage": expected} if expected else {})


@pytest.mark.parametrize(
    "provider",
    [
        "openai",
        "lmstudio",
        "ollama",
        "nvidia",
        "alibaba",
        "moonshot",
        "meta",
        "perplexity",
        "bedrock",
    ],
)
def test_stream_without_final_usage_does_not_invent_counts(provider: str) -> None:
    client = _Client(
        chunks=[
            SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        delta=SimpleNamespace(content="hello", tool_calls=[])
                    )
                ],
                usage=None,
            )
        ]
    )
    runtime = OpenAICompatibleRuntime(
        client=client,
        provider=provider,
        model="test-model",
        identifiers=_identifiers(),
    )
    factory = RoundIdentityFactory(
        "test-workspace", DeterministicTestWorkspaceKeyProvider()
    )
    events = list(
        runtime.run(
            runtime.serialize(runtime.project(_plan(), {"identity_factory": factory})),
            _Cancellation(),
        )
    )
    assert "usage" not in events[-1].data


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("2024-05-01-preview", False),
        ("2024-06-01", False),
        ("2024-08-01-preview", True),
        ("2024-10-21", True),
        ("not-a-version", False),
    ],
)
def test_azure_streaming_usage_option_requires_supported_api_version(
    monkeypatch: pytest.MonkeyPatch, version: str, expected: bool
) -> None:
    monkeypatch.setenv("UAGENT_AZURE_API_VERSION", version)
    client = _Client(chunks=[])
    runtime = OpenAICompatibleRuntime(
        client=client,
        provider="azure",
        model="test-model",
        identifiers=_identifiers(),
        streaming=True,
    )
    factory = RoundIdentityFactory(
        "test-workspace", DeterministicTestWorkspaceKeyProvider()
    )
    events = list(
        runtime.run(
            runtime.serialize(runtime.project(_plan(), {"identity_factory": factory})),
            _Cancellation(),
        )
    )
    assert events[-1].type == "ResponseCompleted"
    options = client.chat.completions.calls[0].get("stream_options", {})
    assert options.get("include_usage", False) is expected


def test_provider_usage_reports_cached_input_without_double_counting() -> None:
    from uagent.runtime.provider_usage import openai_compatible_usage_to_dict

    responses = {
        "input_tokens": 200,
        "output_tokens": 15,
        "input_tokens_details": {"cached_tokens": 160},
    }
    assert openai_compatible_usage_to_dict(responses, responses=True) == {
        "input_tokens": 200,
        "output_tokens": 15,
        "cache_read_input_tokens": 160,
    }
    completion = SimpleNamespace(
        prompt_tokens=90,
        completion_tokens=8,
        prompt_tokens_details=SimpleNamespace(cached_tokens=32),
    )
    assert openai_compatible_usage_to_dict(completion, responses=False) == {
        "input_tokens": 90,
        "output_tokens": 8,
        "cache_read_input_tokens": 32,
    }


def _openrouter_function_spec(name: str) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": name,
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
            },
        },
    }


def test_openrouter_responses_native_tool_search_preserves_typed_input_and_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uagent.runtime import tool_discovery

    monkeypatch.setattr(
        tool_discovery,
        "openrouter_responses_tool_search_variant",
        lambda *_args, **_kwargs: "regex",
    )
    output_item = SimpleNamespace(
        id="fc_item_1",
        type="function_call",
        call_id="call_1",
        name="read_file",
        arguments='{"filename":"README.md"}',
        status="completed",
    )
    response = SimpleNamespace(
        id="resp_openrouter_1",
        output=[output_item],
        output_text="",
        usage={"input_tokens": 12, "output_tokens": 3},
    )
    client = _Client(events=response)
    specs = [
        _openrouter_function_spec(name)
        for name in (
            "human_ask",
            "calculator",
            "fetch_url",
            "search_web",
            "python_exec",
            "read_file",
            "tool_catalog",
            "tool_load",
            "unload_tool",
        )
    ]
    plan = build_context_plan(
        workspace_id="test-workspace",
        messages=[{"role": "user", "content": "Read README"}],
        tool_specs=specs,
        policy={"provider": "openrouter", "model": "test-model"},
        key_provider=DeterministicTestWorkspaceKeyProvider(),
    )
    runtime = OpenAICompatibleRuntime(
        client=client,
        provider="openrouter",
        model="test-model",
        identifiers=_identifiers(),
        transport="responses",
        streaming=False,
    )
    factory = RoundIdentityFactory(
        "test-workspace", DeterministicTestWorkspaceKeyProvider()
    )
    request = runtime.serialize(runtime.project(plan, {"identity_factory": factory}))

    assert isinstance(request.payload["input"], list)
    tools = request.payload["tools"]
    assert {tool["type"] for tool in tools} >= {
        "openrouter:tool_search",
        "function",
    }
    functions = {tool["name"]: tool for tool in tools if tool["type"] == "function"}
    assert functions["read_file"]["defer_loading"] is True
    assert all(
        "defer_loading" not in functions[name]
        for name in (
            "human_ask",
            "calculator",
            "fetch_url",
            "search_web",
            "python_exec",
        )
    )
    assert not {"tool_catalog", "tool_load", "unload_tool"} & set(functions)

    events = list(runtime.run(request, _Cancellation()))
    completed = events[-1]
    assert completed.type == "ResponseCompleted"
    assert completed.data["_responses_output_items"] == [
        {
            "id": "fc_item_1",
            "type": "function_call",
            "call_id": "call_1",
            "name": "read_file",
            "arguments": '{"filename":"README.md"}',
            "status": "completed",
        }
    ]
    from uagent.llm_registry_round import _registry_stream_event_observer

    core = SimpleNamespace()
    observer = _registry_stream_event_observer(core, streaming=False)
    observer(completed)
    assert (
        core._last_responses_output_items == completed.data["_responses_output_items"]
    )


def test_openrouter_native_tool_search_replays_raw_output_and_matching_tool_result() -> (
    None
):
    from uagent.providers.llm_openai_responses import build_responses_request

    raw_output = [
        {
            "id": "fc_item_1",
            "type": "function_call",
            "call_id": "call_1",
            "name": "read_file",
            "arguments": '{"filename":"README.md"}',
        },
        {
            "id": "reasoning_1",
            "type": "reasoning",
            "summary": [{"type": "summary_text", "text": "Inspect file."}],
        },
    ]
    _instructions, input_items, response_tools = build_responses_request(
        [
            {"role": "user", "content": "Read README"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {
                            "name": "read_file",
                            "arguments": '{"filename":"README.md"}',
                        },
                    }
                ],
                "_responses_output_items": raw_output,
            },
            {
                "role": "tool",
                "tool_call_id": "call_1",
                "name": "read_file",
                "content": "README content",
            },
        ],
        send_tools_this_round=True,
        provider="openrouter",
        model_name="test-model",
        openrouter_tool_search_variant="regex",
        tool_specs=[_openrouter_function_spec("read_file")],
    )

    assert input_items[1:4] == raw_output + [
        {
            "type": "function_call_output",
            "call_id": "call_1",
            "output": "README content",
        }
    ]
    assert response_tools is not None
    assert {tool["type"] for tool in response_tools} == {
        "openrouter:tool_search",
        "function",
    }


def test_openrouter_native_search_marks_history_immutable(monkeypatch) -> None:
    from uagent.providers.llm_openai_responses import build_responses_request

    monkeypatch.setenv("UAGENT_OPENROUTER_TOOL_SEARCH", "native")
    core = SimpleNamespace()

    build_responses_request(
        [{"role": "user", "content": "Today's weather"}],
        send_tools_this_round=True,
        provider="openrouter",
        tool_specs=[_openrouter_function_spec("get_weather")],
        core=core,
        model_name="openrouter/free",
        openrouter_tool_search_variant="regex",
    )

    assert core._responses_tool_search_history_provider == "openrouter"


def test_deepseek_responses_tool_search_uses_client_call_and_replays_definitions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uagent import tools
    from uagent.providers.llm_openai_responses import build_responses_request

    monkeypatch.setenv("UAGENT_DEEPSEEK_TOOL_SEARCH", "native")
    specs = [
        _openrouter_function_spec(name)
        for name in (
            "human_ask",
            "calculator",
            "fetch_url",
            "search_web",
            "python_exec",
            "read_file",
            "tool_catalog",
            "tool_load",
            "unload_tool",
        )
    ]
    monkeypatch.setattr(
        tools,
        "get_tool_catalog",
        lambda **_kwargs: [{"name": "read_file"}],
    )
    response = SimpleNamespace(
        id="resp_deepseek_1",
        output=[
            SimpleNamespace(
                type="tool_search_call",
                id="tsc_1",
                call_id="call_search_1",
                execution="client",
                status="completed",
                arguments={"query": "read a file"},
            ),
            SimpleNamespace(
                type="reasoning",
                id="rsn_search_1",
                summary=[{"type": "summary_text", "text": "Find a file tool."}],
            ),
        ],
        output_text="",
        usage=None,
    )
    runtime = OpenAICompatibleRuntime(
        client=_Client(events=response),
        provider="deepseek",
        model="deepseek-flash",
        identifiers=_identifiers(),
        transport="responses",
        streaming=False,
        options={"previous_response_id": "resp_previous"},
    )
    plan = build_context_plan(
        workspace_id="test-workspace",
        messages=[{"role": "user", "content": "Read the file"}],
        tool_specs=specs,
        policy={"provider": "deepseek", "model": "deepseek-flash"},
        key_provider=DeterministicTestWorkspaceKeyProvider(),
    )
    factory = RoundIdentityFactory(
        "test-workspace", DeterministicTestWorkspaceKeyProvider()
    )
    request = runtime.serialize(runtime.project(plan, {"identity_factory": factory}))

    assert {tool["type"] for tool in request.payload["tools"]} == {
        "tool_search",
        "function",
    }
    search_tool = next(
        tool for tool in request.payload["tools"] if tool["type"] == "tool_search"
    )
    assert search_tool["execution"] == "client"
    assert search_tool["parameters"]["required"] == ["query"]
    assert "previous_response_id" not in request.payload
    names = {
        tool["name"]
        for tool in request.payload["tools"]
        if tool.get("type") == "function"
    }
    assert "read_file" not in names
    assert "tool_catalog" not in names
    assert {
        "human_ask",
        "calculator",
        "fetch_url",
        "search_web",
        "python_exec",
    } <= names

    events = list(runtime.run(request, _Cancellation()))
    search_call = next(event for event in events if event.type == "ToolCallCompleted")
    assert search_call.data["name"] == "tool_catalog"
    assert search_call.data["validated_arguments"] == {"query": "read a file"}
    completed = events[-1]
    assert completed.data["_responses_output_items"][0]["type"] == "tool_search_call"

    _instructions, replayed_input, _response_tools = build_responses_request(
        [
            {"role": "user", "content": "Read the file"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_search_1",
                        "type": "function",
                        "function": {
                            "name": "tool_catalog",
                            "arguments": '{"query":"read a file"}',
                        },
                    }
                ],
                "_responses_output_items": completed.data["_responses_output_items"],
            },
            {
                "role": "tool",
                "tool_call_id": "call_search_1",
                "name": "tool_catalog",
                "content": '{"ok":true,"tools":[{"name":"read_file"}]}',
            },
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_file_1",
                        "type": "function",
                        "function": {
                            "name": "read_file",
                            "arguments": '{"filename":"README.md"}',
                        },
                    }
                ],
                "_responses_output_items": [
                    {
                        "type": "function_call",
                        "call_id": "call_file_1",
                        "name": "read_file",
                        "arguments": '{"filename":"README.md"}',
                    }
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "call_file_1",
                "name": "read_file",
                "content": "README contents",
            },
        ],
        send_tools_this_round=True,
        provider="deepseek",
        model_name="deepseek-flash",
        deepseek_tool_search_enabled=True,
        tool_specs=specs,
    )
    assert replayed_input[1] == {
        "type": "tool_search_call",
        "call_id": "call_search_1",
        "execution": "client",
        "arguments": {"query": "read a file"},
    }
    assert replayed_input[2] == {
        "type": "reasoning",
        "id": "rsn_search_1",
        "summary": [{"type": "summary_text", "text": "Find a file tool."}],
    }
    assert replayed_input[3] == {
        "type": "tool_search_output",
        "call_id": "call_search_1",
        "execution": "client",
        "tools": [
            {
                "type": "function",
                "name": "read_file",
                "description": "read_file",
                "parameters": {
                    "type": "object",
                    "properties": {},
                    "required": [],
                },
            }
        ],
    }
    function_call_index = next(
        index
        for index, item in enumerate(replayed_input)
        if isinstance(item, dict) and item.get("type") == "function_call"
    )
    assert replayed_input[function_call_index] == {
        "type": "function_call",
        "call_id": "call_file_1",
        "name": "read_file",
        "arguments": '{"filename":"README.md"}',
    }
    assert replayed_input[function_call_index + 1] == {
        "type": "function_call_output",
        "call_id": "call_file_1",
        "output": "README contents",
    }


def test_deepseek_responses_stream_tool_search_call_is_emitted_and_preserved() -> None:
    item = SimpleNamespace(
        type="tool_search_call",
        id="tsc_stream_1",
        call_id="call_stream_1",
        execution="client",
        arguments={"query": "read a file"},
    )
    response = SimpleNamespace(
        id="resp_stream_1",
        output=[item],
        output_text="",
        usage=None,
    )
    runtime = OpenAICompatibleRuntime(
        client=_Client(),
        provider="deepseek",
        model="deepseek-flash",
        identifiers=_identifiers(),
        transport="responses",
        streaming=True,
    )
    events = list(
        runtime._responses_events(
            [
                SimpleNamespace(type="response.output_item.added", item=item),
                SimpleNamespace(type="response.output_item.done", item=item),
                SimpleNamespace(type="response.completed", response=response),
            ],
            _Cancellation(),
            preserve_output_items=True,
        )
    )

    tool_call = next(event for event in events if event.type == "ToolCallCompleted")
    assert tool_call.data["name"] == "tool_catalog"
    assert tool_call.data["validated_arguments"] == {"query": "read a file"}
    assert events[-1].data["_responses_output_items"][0]["type"] == "tool_search_call"


def test_deepseek_native_search_preserves_output_items_at_provider_boundary() -> None:
    from uagent.runtime.provider_context import project_messages_for_provider

    output_items = [
        {
            "type": "tool_search_call",
            "call_id": "call_search_1",
            "execution": "client",
            "arguments": {"query": "read a file"},
        }
    ]
    message = {
        "role": "assistant",
        "content": "",
        "_responses_output_items": output_items,
    }

    projected = project_messages_for_provider(
        [message], provider="deepseek", preserve_responses_output_items=True
    )
    stripped = project_messages_for_provider([message], provider="deepseek")

    assert projected[0]["_responses_output_items"] == output_items
    assert "_responses_output_items" not in stripped[0]
