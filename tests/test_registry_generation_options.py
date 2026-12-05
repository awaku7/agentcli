from __future__ import annotations

from types import SimpleNamespace

from uagent.providers.openai_projection_policy import build_openai_projection
from uagent.runtime.round_contracts import ContextPlan
from uagent.runtime.round_identity import DeterministicTestWorkspaceKeyProvider
from uagent.uagent_llm import (
    _begin_responses_runtime,
    _try_registry_simple_chat_round,
)


def _patch_identity(monkeypatch) -> None:
    monkeypatch.setattr(
        "uagent.runtime.round_identity.CredentialStoreWorkspaceKeyProvider",
        lambda: DeterministicTestWorkspaceKeyProvider(),
    )
    monkeypatch.setattr("uagent.llmcapa_util.clamp_max_tokens", lambda *args: 321)
    monkeypatch.setattr(
        "uagent.llm_registry_round._get_shrink_max_tokens", lambda _: 654
    )


def test_registry_projects_chat_generation_options(monkeypatch, tmp_path) -> None:
    class Chat:
        def __init__(self) -> None:
            self.calls = []

        def create(self, **kwargs):
            self.calls.append(kwargs)
            return iter(
                [
                    SimpleNamespace(
                        choices=[
                            SimpleNamespace(
                                delta=SimpleNamespace(content="ok", tool_calls=[])
                            )
                        ]
                    )
                ]
            )

    chat = Chat()
    _patch_identity(monkeypatch)
    monkeypatch.setenv("UAGENT_REASONING", "high")
    monkeypatch.setenv("UAGENT_MAX_TOKENS", "999")
    monkeypatch.setenv("UAGENT_TOP_P", "0.3")
    monkeypatch.setenv("UAGENT_OPENAI_FAST_MODE", "1")
    core = SimpleNamespace(
        workdir=str(tmp_path),
        cancellation_token=None,
        context_tool_specs=({"type": "function", "function": {"name": "read_file"}},),
    )

    result = _try_registry_simple_chat_round(
        provider="openai",
        client=SimpleNamespace(chat=SimpleNamespace(completions=chat)),
        depname="gpt-test",
        call_messages=[{"role": "user", "content": "hello"}],
        core=core,
        use_responses_api=False,
        stream_responses=True,
        send_tools_this_round=True,
        round_count=1,
    )

    assert result == (True, "ok", "", [])
    payload = chat.calls[0]
    assert payload["max_tokens"] == 321
    assert payload["top_p"] == 0.3
    assert payload["service_tier"] == "fast"
    assert payload["tool_choice"] == "auto"
    assert payload["reasoning_effort"] == "none"


def test_lmstudio_responses_projection_includes_required_text_format(monkeypatch):
    monkeypatch.setenv("UAGENT_VERBOSITY", "low")
    projection = build_openai_projection(
        provider="lmstudio",
        model="rakutenai-2.0-mini-instruct",
        transport="responses",
        messages=[{"role": "user", "content": "今日の天気"}],
        send_tools=True,
        compaction_threshold=4096,
    )

    assert projection.options["text"] == {
        "format": {"type": "text"},
        "verbosity": "low",
    }


def test_registry_projects_azure_chat_structured_output(monkeypatch, tmp_path) -> None:
    class Chat:
        def __init__(self) -> None:
            self.calls = []

        def create(self, **kwargs):
            self.calls.append(kwargs)
            return iter(
                [
                    SimpleNamespace(
                        choices=[
                            SimpleNamespace(
                                delta=SimpleNamespace(content="{}", tool_calls=[])
                            )
                        ]
                    )
                ]
            )

    chat = Chat()
    _patch_identity(monkeypatch)
    monkeypatch.setenv("UAGENT_STRUCTURED_OUTPUT", "1")
    monkeypatch.setattr("uagent.llmcapa_util.supports_json_schema", lambda *args: True)
    core = SimpleNamespace(workdir=str(tmp_path), cancellation_token=None)
    messages = [
        {
            "role": "system",
            "content": (
                "response_mode: json\n\nresponse_schema:\n"
                '{"type":"object","properties":{"ok":{"type":"boolean"}}}'
            ),
        },
        {"role": "user", "content": "return JSON"},
    ]

    result = _try_registry_simple_chat_round(
        provider="azure",
        client=SimpleNamespace(chat=SimpleNamespace(completions=chat)),
        depname="gpt-test",
        call_messages=messages,
        core=core,
        use_responses_api=False,
        stream_responses=True,
        send_tools_this_round=False,
        round_count=1,
    )

    assert result == (True, "{}", "", [])
    assert chat.calls[0]["response_format"]["type"] == "json_schema"


def test_registry_projects_azure_responses_structured_output(
    monkeypatch, tmp_path
) -> None:
    class Responses:
        def __init__(self) -> None:
            self.calls = []

        def create(self, **kwargs):
            self.calls.append(kwargs)
            return iter(
                [
                    SimpleNamespace(type="response.output_text.delta", delta="{}"),
                    SimpleNamespace(
                        type="response.completed",
                        response=SimpleNamespace(id="resp_structured"),
                    ),
                ]
            )

    responses = Responses()
    _patch_identity(monkeypatch)
    monkeypatch.setenv("UAGENT_STRUCTURED_OUTPUT", "1")
    monkeypatch.setattr("uagent.llmcapa_util.supports_json_schema", lambda *args: True)
    core = SimpleNamespace(
        workdir=str(tmp_path), cancellation_token=None, responses_state={}
    )
    messages = [
        {
            "role": "system",
            "content": (
                "response_mode: json\n\nresponse_schema:\n"
                '{"type":"object","properties":{"ok":{"type":"boolean"}}}'
            ),
        },
        {"role": "user", "content": "return JSON"},
    ]

    result = _try_registry_simple_chat_round(
        provider="azure",
        client=SimpleNamespace(responses=responses),
        depname="gpt-test",
        call_messages=messages,
        core=core,
        use_responses_api=True,
        stream_responses=True,
        send_tools_this_round=False,
        round_count=1,
    )

    assert result == (True, "{}", "", [])
    assert responses.calls[0]["text"]["format"]["type"] == "json_schema"


def test_registry_azure_responses_tool_continuation_preserves_call_id(
    monkeypatch, tmp_path
) -> None:
    class Responses:
        def __init__(self) -> None:
            self.calls = []

        def create(self, **kwargs):
            self.calls.append(kwargs)
            return iter(
                [
                    SimpleNamespace(
                        type="response.output_item.added",
                        item=SimpleNamespace(
                            type="function_call",
                            id="item-1",
                            call_id="call-1",
                            name="read_file",
                        ),
                    ),
                    SimpleNamespace(
                        type="response.function_call_arguments.delta",
                        item_id="item-1",
                        delta='{"path":"a"}',
                    ),
                    SimpleNamespace(
                        type="response.completed",
                        response=SimpleNamespace(id="resp_next"),
                    ),
                ]
            )

    responses = Responses()
    _patch_identity(monkeypatch)
    monkeypatch.setenv("UAGENT_REASONING", "off")
    monkeypatch.setenv("UAGENT_PROVIDER_REGISTRY_TOOLS", "1")
    monkeypatch.setenv("UAGENT_PROVIDER_REGISTRY_RESPONSES", "1")
    core = SimpleNamespace(
        workdir=str(tmp_path),
        cancellation_token=None,
        responses_state={"previous_response_id": "resp_prev"},
        context_tool_specs=({"type": "function", "function": {"name": "read_file"}},),
    )

    result = _try_registry_simple_chat_round(
        provider="azure",
        client=SimpleNamespace(responses=responses),
        depname="gpt-test",
        call_messages=[{"role": "user", "content": "read a"}],
        core=core,
        use_responses_api=True,
        stream_responses=True,
        send_tools_this_round=True,
        round_count=1,
    )

    assert result is not None
    assert result[3][0]["tool_call_id"] == "call-1"
    assert responses.calls[0]["previous_response_id"] == "resp_prev"
    assert core.responses_state["previous_response_id"] == "resp_next"


def test_registry_azure_responses_runtime_tracks_tool_call_generation(
    monkeypatch, tmp_path
) -> None:
    class Responses:
        def create(self, **kwargs):
            return iter(
                [
                    SimpleNamespace(
                        type="response.output_item.added",
                        item=SimpleNamespace(
                            type="function_call",
                            id="item-1",
                            call_id="call-1",
                            name="read_file",
                        ),
                    ),
                    SimpleNamespace(
                        type="response.function_call_arguments.delta",
                        item_id="item-1",
                        delta='{"path":"a"}',
                    ),
                    SimpleNamespace(
                        type="response.completed",
                        response=SimpleNamespace(id="resp_next"),
                    ),
                ]
            )

    _patch_identity(monkeypatch)
    monkeypatch.setenv("UAGENT_REASONING", "off")
    monkeypatch.setenv("UAGENT_PROVIDER_REGISTRY_TOOLS", "1")
    monkeypatch.setenv("UAGENT_PROVIDER_REGISTRY_RESPONSES", "1")
    core = SimpleNamespace(
        workdir=str(tmp_path),
        cancellation_token=None,
        responses_state={"previous_response_id": "resp_prev"},
        context_tool_specs=({"type": "function", "function": {"name": "read_file"}},),
    )
    runtime = _begin_responses_runtime(
        core=core, provider="azure", model="gpt-test", enabled=True
    )
    assert runtime is not None

    result = _try_registry_simple_chat_round(
        provider="azure",
        client=SimpleNamespace(responses=Responses()),
        depname="gpt-test",
        call_messages=[{"role": "user", "content": "read a"}],
        core=core,
        use_responses_api=True,
        stream_responses=True,
        send_tools_this_round=True,
        round_count=1,
    )

    assert result is not None
    assert runtime.previous_response_id == "resp_next"
    assert runtime.state == "AwaitingToolOutput"
    assert [key.tool_call_id for key in runtime.pending_tool_calls] == ["call-1"]
    assert (
        runtime.pending_tool_calls[0].session_generation == runtime.session_generation
    )


def test_registry_projects_responses_generation_options(monkeypatch, tmp_path) -> None:
    class Responses:
        def __init__(self) -> None:
            self.calls = []

        def create(self, **kwargs):
            self.calls.append(kwargs)
            return iter(
                [
                    SimpleNamespace(type="response.output_text.delta", delta="ok"),
                    SimpleNamespace(
                        type="response.completed",
                        response=SimpleNamespace(id="resp_1"),
                    ),
                ]
            )

    responses = Responses()
    _patch_identity(monkeypatch)
    monkeypatch.setenv("UAGENT_REASONING", "high")
    monkeypatch.setenv("UAGENT_VERBOSITY", "low")
    monkeypatch.setenv("UAGENT_MAX_TOKENS", "999")
    monkeypatch.setenv("UAGENT_OPENAI_FAST_MODE", "1")
    monkeypatch.setattr("uagent.util_tools.get_display_reasoning", lambda: True)
    core = SimpleNamespace(
        workdir=str(tmp_path), cancellation_token=None, responses_state={}
    )

    result = _try_registry_simple_chat_round(
        provider="azure",
        client=SimpleNamespace(responses=responses),
        depname="gpt-test",
        call_messages=[{"role": "user", "content": "hello"}],
        core=core,
        use_responses_api=True,
        stream_responses=True,
        send_tools_this_round=False,
        round_count=1,
    )

    assert result == (True, "ok", "", [])
    payload = responses.calls[0]
    assert payload["reasoning"] == {"effort": "high", "summary": "auto"}
    assert payload["text"] == {"verbosity": "low"}
    assert payload["max_output_tokens"] == 321
    assert payload["context_management"] == [
        {"type": "compaction", "compact_threshold": 654}
    ]
    assert "service_tier" not in payload


def test_chat_gpt54_bootstrap_sends_management_tools_only(
    monkeypatch, tmp_path
) -> None:
    class Chat:
        def __init__(self) -> None:
            self.calls = []

        def create(self, **kwargs):
            self.calls.append(kwargs)
            return iter(
                [
                    SimpleNamespace(
                        choices=[
                            SimpleNamespace(
                                delta=SimpleNamespace(content="ok", tool_calls=[])
                            )
                        ]
                    )
                ]
            )

    chat = Chat()
    _patch_identity(monkeypatch)
    monkeypatch.setenv("UAGENT_PROVIDER_REGISTRY", "openai")
    monkeypatch.delenv("UAGENT_GPT54_TOOL_SEARCH", raising=False)
    monkeypatch.setenv("UAGENT_REASONING", "off")
    core = SimpleNamespace(
        workdir=str(tmp_path),
        cancellation_token=None,
        context_tool_specs=(
            {"type": "function", "function": {"name": "tool_catalog"}},
            {"type": "function", "function": {"name": "tool_load"}},
            {"type": "function", "function": {"name": "unload_tool"}},
            {"type": "function", "function": {"name": "read_file"}},
        ),
    )

    result = _try_registry_simple_chat_round(
        provider="openai",
        client=SimpleNamespace(chat=SimpleNamespace(completions=chat)),
        depname="gpt-5.6-luna",
        call_messages=[{"role": "user", "content": "weather"}],
        core=core,
        use_responses_api=False,
        stream_responses=True,
        send_tools_this_round=True,
        round_count=1,
    )

    assert result == (True, "ok", "", [])
    names = [item["function"]["name"] for item in chat.calls[0]["tools"]]
    assert names == ["tool_catalog", "tool_load", "unload_tool"]


def test_projection_policy_is_pure_and_keeps_transport_shapes(monkeypatch) -> None:
    messages = [{"role": "user", "content": "hello"}]
    monkeypatch.setenv("UAGENT_REASONING", "high")
    monkeypatch.setenv("UAGENT_MAX_TOKENS", "999")
    monkeypatch.setenv("UAGENT_TOP_P", "0.3")
    monkeypatch.delenv("UAGENT_OPENAI_TEMPERATURE", raising=False)
    monkeypatch.delenv("UAGENT_TEMPERATURE", raising=False)
    monkeypatch.setattr("uagent.llmcapa_util.clamp_max_tokens", lambda *args: 321)

    projection = build_openai_projection(
        provider="openai",
        model="gpt-test",
        transport="chat_completions",
        messages=messages,
        send_tools=False,
        compaction_threshold=654,
    )

    assert messages == [{"role": "user", "content": "hello"}]
    assert projection.reasoning == "high"
    assert projection.effort_used == "high"
    assert projection.options == {
        "reasoning_effort": "high",
        "max_tokens": 321,
        "top_p": 0.3,
    }


def test_registry_reuses_matching_prepared_context_plan(monkeypatch, tmp_path) -> None:
    class Chat:
        def create(self, **kwargs):
            return iter(
                [
                    SimpleNamespace(
                        choices=[
                            SimpleNamespace(
                                delta=SimpleNamespace(content="ok", tool_calls=[])
                            )
                        ]
                    )
                ]
            )

    _patch_identity(monkeypatch)
    monkeypatch.setenv("UAGENT_REASONING", "off")
    monkeypatch.setattr(
        "uagent.llm_registry_round._build_round_context_plan",
        lambda **_kwargs: (_ for _ in ()).throw(
            AssertionError("matching prepared plan must be reused")
        ),
    )
    call_messages = [{"role": "user", "content": "hello"}]
    prepared = ContextPlan("prepared-plan", tuple(call_messages))
    core = SimpleNamespace(
        workdir=str(tmp_path),
        cancellation_token=None,
        context_plan=prepared,
    )

    result = _try_registry_simple_chat_round(
        provider="openai",
        client=SimpleNamespace(chat=SimpleNamespace(completions=Chat())),
        depname="gpt-test",
        call_messages=call_messages,
        core=core,
        use_responses_api=False,
        stream_responses=True,
        send_tools_this_round=False,
        round_count=1,
    )

    assert result == (True, "ok", "", [])
    assert core.context_plan is prepared
