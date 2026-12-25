"""Bedrock Converse route: the default Bedrock route.

Covers route resolution (unset means Converse), message conversion,
toolConfig building, stream assembly, the client factory (lazy boto3,
endpoint override, Bedrock API key bearer auth), and startup
validation. Everything runs against fake boto3 clients: no network
and no AWS credentials.
"""

from __future__ import annotations

import base64
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_BEDROCK_ENV = (
    "UAGENT_BEDROCK_API",
    "UAGENT_BEDROCK_TOOL_SEARCH",
    "UAGENT_BEDROCK_REGION",
    "UAGENT_BEDROCK_BASE_URL",
    "UAGENT_BEDROCK_API_KEY",
    "UAGENT_BEDROCK_DEPNAME",
    "UAGENT_BEDROCK_TEMPERATURE",
    "UAGENT_BEDROCK_PROMPT_CACHE",
    "UAGENT_BEDROCK_CACHE_TTL",
    "UAGENT_TEMPERATURE",
    "UAGENT_LLM_TIMEOUT_READ_SEC",
    "UAGENT_LLM_TIMEOUT_CONNECT_SEC",
    "AWS_REGION",
    "AWS_DEFAULT_REGION",
    "AWS_PROFILE",
    "AWS_DEFAULT_PROFILE",
    "AWS_CONFIG_FILE",
    "AWS_SHARED_CREDENTIALS_FILE",
    "AWS_BEARER_TOKEN_BEDROCK",
)


def _clear_bedrock_env(monkeypatch) -> None:
    for name in _BEDROCK_ENV:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _reset_bedrock_cache_memory():
    # The provider remembers cache-point rejections per model for the
    # process; keep that memory from leaking between tests.
    from uagent.providers import llm_bedrock_converse

    llm_bedrock_converse._MODELS_WITHOUT_LONG_CACHE_TTL.clear()
    llm_bedrock_converse._MODELS_WITHOUT_CACHE_POINTS.clear()
    yield
    llm_bedrock_converse._MODELS_WITHOUT_LONG_CACHE_TTL.clear()
    llm_bedrock_converse._MODELS_WITHOUT_CACHE_POINTS.clear()


def _spec(name: str) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": f"Description for {name}",
            "parameters": {
                "type": "object",
                "properties": {"value": {"type": "string"}},
                "required": ["value"],
            },
        },
    }


# ── Route resolution ──────────────────────────────────────────────────


def test_normalize_converse_endpoint() -> None:
    from uagent.providers.llm_bedrock_converse import _normalize_converse_endpoint

    host = "https://bedrock-runtime.us-east-1.amazonaws.com"
    # A bare endpoint is used as-is, as is an unrelated proxy path.
    assert _normalize_converse_endpoint(host) == host
    assert _normalize_converse_endpoint(host + "/") == host
    assert _normalize_converse_endpoint("https://proxy.example.com/bedrock") == (
        "https://proxy.example.com/bedrock"
    )
    # A gateway-style OpenAI suffix is stripped.
    assert _normalize_converse_endpoint(host + "/openai/v1") == host
    # A full request URL (the shape the AWS console and docs show) is
    # reduced to the endpoint: botocore appends the model path itself,
    # and keeping it doubles the path and masks the service's real
    # error behind an event-stream checksum mismatch.
    assert (
        _normalize_converse_endpoint(host + "/model/global.openai.gpt-6-luna/converse")
        == host
    )
    assert (
        _normalize_converse_endpoint(
            host + "/model/global.openai.gpt-6-luna/converse-stream"
        )
        == host
    )
    assert _normalize_converse_endpoint(host + "/converse-stream") == host
    # A copied full request URL still reduces when it carries a query
    # or sits behind a proxy path prefix (the prefix is kept).
    assert (
        _normalize_converse_endpoint(
            host + "/model/global.openai.gpt-6-luna/converse?foo=bar"
        )
        == host
    )
    assert (
        _normalize_converse_endpoint(
            "https://proxy.example.com/bedrock"
            "/model/global.openai.gpt-6-luna/converse-stream"
        )
        == "https://proxy.example.com/bedrock"
    )
    assert (
        _normalize_converse_endpoint("https://proxy.example.com/bedrock/converse")
        == "https://proxy.example.com/bedrock"
    )
    assert (
        _normalize_converse_endpoint(
            host + "/openai/v1/model/global.openai.gpt-6-luna/converse"
        )
        == host
    )
    # Empty input means "no override".
    assert _normalize_converse_endpoint("") is None
    assert _normalize_converse_endpoint(None) is None


def test_bedrock_api_mode_resolution(monkeypatch) -> None:
    from uagent.providers.bedrock_api_mode import bedrock_api_mode

    _clear_bedrock_env(monkeypatch)
    # Unset: Converse is the default route.
    assert bedrock_api_mode() == "converse"

    monkeypatch.setenv("UAGENT_BEDROCK_API", "converse")
    assert bedrock_api_mode() == "converse"

    for value in ("messages", "anthropic", "anthropic_messages"):
        monkeypatch.setenv("UAGENT_BEDROCK_API", value)
        assert bedrock_api_mode() == "messages"

    for value in ("gateway", "responses", "openai", "chat", "chat_completions"):
        monkeypatch.setenv("UAGENT_BEDROCK_API", value)
        assert bedrock_api_mode() == "gateway"

    # Unknown values fall back to Converse (validation warns about them).
    monkeypatch.setenv("UAGENT_BEDROCK_API", "mesages")
    assert bedrock_api_mode() == "converse"


def test_converse_gate_follows_the_route(monkeypatch) -> None:
    from uagent.runtime.tool_discovery import (
        provider_converse_api_enabled,
        provider_messages_api_enabled,
    )

    _clear_bedrock_env(monkeypatch)
    assert provider_converse_api_enabled("bedrock") is True
    assert provider_messages_api_enabled("bedrock") is False

    monkeypatch.setenv("UAGENT_BEDROCK_API", "messages")
    assert provider_converse_api_enabled("bedrock") is False
    assert provider_messages_api_enabled("bedrock") is True

    monkeypatch.setenv("UAGENT_BEDROCK_API", "gateway")
    assert provider_converse_api_enabled("bedrock") is False
    assert provider_messages_api_enabled("bedrock") is False

    # Converse is a Bedrock-only route.
    assert provider_converse_api_enabled("claude") is False
    assert provider_converse_api_enabled(None) is False


def test_responses_tool_search_gate_stays_closed_on_converse(monkeypatch) -> None:
    # Even on an official endpoint with positive llmcapa evidence, the
    # Responses client-search gate describes the gateway route only.
    from uagent.runtime.tool_discovery import bedrock_responses_tool_search_enabled

    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_BEDROCK_API", "converse")
    monkeypatch.setenv(
        "UAGENT_BEDROCK_BASE_URL",
        "https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1",
    )
    monkeypatch.setattr(
        "uagent.llmcapa_util.supports_feature",
        lambda feature, model, provider, default=None: True,
    )
    monkeypatch.setattr(
        "uagent.llmcapa_util.get_capability",
        lambda model, provider: SimpleNamespace(
            tool_search=SimpleNamespace(
                execution=("client",), api_surfaces=("responses",)
            ),
            supports_responses_api=True,
        ),
    )
    assert (
        bedrock_responses_tool_search_enabled("bedrock", "openai.gpt-5.6-sol") is False
    )


# ── Message conversion ────────────────────────────────────────────────


def test_messages_to_converse_extracts_system_and_text() -> None:
    from uagent.providers.llm_bedrock_converse import messages_to_converse

    system_blocks, converse_messages = messages_to_converse(
        [
            {"role": "system", "content": "You are helpful."},
            {"role": "user", "content": "Hello"},
            {"role": "assistant", "content": "Hi there"},
            {"role": "user", "content": "Tell me more"},
        ]
    )

    assert system_blocks == [{"text": "You are helpful."}]
    assert converse_messages == [
        {"role": "user", "content": [{"text": "Hello"}]},
        {"role": "assistant", "content": [{"text": "Hi there"}]},
        {"role": "user", "content": [{"text": "Tell me more"}]},
    ]


def test_messages_to_converse_merges_consecutive_same_role() -> None:
    from uagent.providers.llm_bedrock_converse import messages_to_converse

    _system, converse_messages = messages_to_converse(
        [
            {"role": "user", "content": "one"},
            {"role": "user", "content": "two"},
        ]
    )
    assert converse_messages == [
        {"role": "user", "content": [{"text": "one"}, {"text": "two"}]}
    ]


def test_messages_to_converse_tool_use_and_tool_result() -> None:
    from uagent.providers.llm_bedrock_converse import messages_to_converse

    _system, converse_messages = messages_to_converse(
        [
            {"role": "user", "content": "Read it"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "tooluse_1",
                        "type": "function",
                        "function": {
                            "name": "read_file",
                            "arguments": '{"path": "/tmp/x"}',
                        },
                    }
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "tooluse_1",
                "content": "file contents",
            },
            {
                "role": "tool",
                "tool_call_id": "tooluse_2",
                "content": "it broke",
                "is_error": True,
            },
        ]
    )

    assert converse_messages[1] == {
        "role": "assistant",
        "content": [
            {
                "toolUse": {
                    "toolUseId": "tooluse_1",
                    "name": "read_file",
                    "input": {"path": "/tmp/x"},
                }
            }
        ],
    }
    # Both tool results land in one merged user message, IDs preserved.
    assert converse_messages[2] == {
        "role": "user",
        "content": [
            {
                "toolResult": {
                    "toolUseId": "tooluse_1",
                    "content": [{"text": "file contents"}],
                }
            },
            {
                "toolResult": {
                    "toolUseId": "tooluse_2",
                    "content": [{"text": "it broke"}],
                    "status": "error",
                }
            },
        ],
    }


def _tool_history() -> list:
    return [
        {"role": "user", "content": "Read it"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "tooluse_1",
                    "type": "function",
                    "function": {
                        "name": "read_file",
                        "arguments": '{"path": "/tmp/x"}',
                    },
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "tooluse_1",
            "content": "file contents",
        },
        {
            "role": "tool",
            "tool_call_id": "tooluse_2",
            "content": "it broke",
            "is_error": True,
        },
    ]


def test_messages_to_converse_without_tools_converts_tool_blocks() -> None:
    from uagent.providers.llm_bedrock_converse import messages_to_converse

    _system, converse_messages = messages_to_converse(_tool_history(), send_tools=False)

    # No toolUse/toolResult blocks survive: Converse requires a
    # toolConfig whenever those blocks are present.
    assert converse_messages[1] == {
        "role": "assistant",
        "content": [{"text": '[Tool call: read_file({"path": "/tmp/x"})]'}],
    }
    assert converse_messages[2] == {
        "role": "user",
        "content": [
            {"text": "[Tool result: file contents]"},
            {"text": "[Tool result (error): it broke]"},
        ],
    }


def test_messages_to_converse_image_parts() -> None:
    from uagent.providers.llm_bedrock_converse import messages_to_converse

    png_bytes = b"\x89PNG\r\n\x1a\n"
    data_url = "data:image/png;base64," + base64.b64encode(png_bytes).decode()

    _system, converse_messages = messages_to_converse(
        [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "look"},
                    {"type": "image_url", "image_url": {"url": data_url}},
                    {
                        "type": "image_url",
                        "image_url": {"url": "https://example.com/x.png"},
                    },
                ],
            }
        ]
    )

    blocks = converse_messages[0]["content"]
    assert blocks[0] == {"text": "look"}
    assert blocks[1] == {"image": {"format": "png", "source": {"bytes": png_bytes}}}
    # Remote URLs cannot be fetched by Converse; they become a note.
    assert blocks[2] == {"text": "[Image URL: https://example.com/x.png]"}


def _pdf_message(name: str) -> list:
    data_url = "data:application/pdf;base64," + base64.b64encode(b"%PDF-1.4 x").decode()
    return [
        {
            "role": "user",
            "content": "read this",
            "attachments": [
                {
                    "name": name,
                    "mime": "application/pdf",
                    "data_url": data_url,
                    "pages": 1,
                }
            ],
        }
    ]


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        # The extension is removed before sanitizing, so its period
        # does not become a separator and no underscore survives.
        ("report.pdf", "report"),
        ("my_report.pdf", "my report"),
        ("Q1  report (final) [v2].PDF", "Q1 report (final) [v2]"),
        ("a/b:c.pdf", "a b c"),
        (".pdf", "document"),
        ("", "document"),
    ],
)
def test_converse_document_name_sanitization(filename, expected) -> None:
    from uagent.providers.llm_bedrock_converse import messages_to_converse

    _system, converse_messages = messages_to_converse(_pdf_message(filename))

    document = converse_messages[0]["content"][0]["document"]
    assert document["format"] == "pdf"
    assert document["name"] == expected


class _FakeBotoThrottlingError(Exception):
    """botocore ClientError shape: metadata lives in a dict response."""

    def __init__(self) -> None:
        self.response = {
            "Error": {
                "Code": "ThrottlingException",
                "Message": "Too many tokens, please wait before trying again.",
            },
            "ResponseMetadata": {"HTTPStatusCode": 429, "HTTPHeaders": {}},
        }
        super().__init__("request failed")


def test_boto_throttling_error_is_rate_limit() -> None:
    from uagent.llm_errors import (
        _extract_status_code_from_exception,
        _is_rate_limit_error,
    )

    error = _FakeBotoThrottlingError()

    assert _is_rate_limit_error(error) is True
    assert _extract_status_code_from_exception(error) == 429


def test_converse_adapter_retries_boto_throttling_error() -> None:
    from uagent.runtime.legacy_converse_adapter import _call_converse_round

    attempts = []

    def flaky_round(*_args, **_kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            raise _FakeBotoThrottlingError()
        return "recovered", []

    ok, _client, text, tool_calls = _call_converse_round(
        client=object(),
        depname="openai.gpt-oss-120b-1:0",
        call_messages=[{"role": "user", "content": "hi"}],
        core=SimpleNamespace(),
        make_client_fn=lambda core: (None, object(), None),
        call_maybe_thread_fn=lambda fn: fn(),
        max_retries_429=1,
        retry_base=0.0,
        retry_cap=0.0,
        converse_chat_fn=flaky_round,
    )

    assert ok is True
    assert text == "recovered"
    assert tool_calls == []
    assert len(attempts) == 2


# ── Tool configuration ────────────────────────────────────────────────


def test_build_converse_tool_config() -> None:
    from uagent.providers.llm_bedrock_converse import build_converse_tool_config

    config = build_converse_tool_config(
        send_tools=True, core=None, tool_specs=[_spec("read_file")]
    )
    assert config == {
        "tools": [
            {
                "toolSpec": {
                    "name": "read_file",
                    "description": "Description for read_file",
                    "inputSchema": {
                        "json": {
                            "type": "object",
                            "properties": {"value": {"type": "string"}},
                            "required": ["value"],
                        }
                    },
                }
            }
        ],
        "toolChoice": {"auto": {}},
    }

    assert build_converse_tool_config(send_tools=False, tool_specs=[_spec("x")]) is None
    assert build_converse_tool_config(send_tools=True, tool_specs=[]) is None


def test_build_converse_tool_config_omits_empty_description() -> None:
    from uagent.providers.llm_bedrock_converse import build_converse_tool_config

    spec = _spec("client_tool")
    spec["function"]["description"] = ""
    config = build_converse_tool_config(send_tools=True, core=None, tool_specs=[spec])
    # Converse requires description, when present, to be non-empty.
    assert config is not None
    tool_spec = config["tools"][0]["toolSpec"]
    assert tool_spec["name"] == "client_tool"
    assert "description" not in tool_spec

    spec["function"].pop("description")
    config = build_converse_tool_config(send_tools=True, core=None, tool_specs=[spec])
    assert config is not None
    assert "description" not in config["tools"][0]["toolSpec"]


def test_build_converse_request_shape(monkeypatch) -> None:
    from uagent.providers.llm_bedrock_converse import build_converse_request

    _clear_bedrock_env(monkeypatch)
    request = build_converse_request(
        "openai.gpt-oss-120b-1:0",
        [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "hi"},
        ],
        tool_specs=[_spec("read_file")],
        max_tokens=2048,
        temperature=0.5,
    )

    assert request["modelId"] == "openai.gpt-oss-120b-1:0"
    assert request["system"] == [
        {"text": "sys"},
        {"cachePoint": {"type": "default", "ttl": "1h"}},
    ]
    assert request["messages"] == [
        {
            "role": "user",
            "content": [{"text": "hi"}, {"cachePoint": {"type": "default"}}],
        }
    ]
    assert request["inferenceConfig"] == {"maxTokens": 2048, "temperature": 0.5}
    assert request["toolConfig"]["tools"][0]["toolSpec"]["name"] == "read_file"
    assert request["toolConfig"]["tools"][-1] == {
        "cachePoint": {"type": "default", "ttl": "1h"}
    }
    # No gateway/Messages-only fields leak into a Converse request.
    assert "additionalModelRequestFields" not in request


def test_build_converse_request_tools_off_converts_history(monkeypatch) -> None:
    from uagent.providers.llm_bedrock_converse import build_converse_request

    _clear_bedrock_env(monkeypatch)
    request = build_converse_request(
        "openai.gpt-oss-120b-1:0",
        _tool_history(),
        send_tools=False,
        tool_specs=[_spec("read_file")],
    )

    assert "toolConfig" not in request
    blocks = [block for message in request["messages"] for block in message["content"]]
    assert blocks
    assert all("toolUse" not in block and "toolResult" not in block for block in blocks)
    texts = [block["text"] for block in blocks if "text" in block]
    assert any("read_file" in text for text in texts)
    assert any("file contents" in text for text in texts)


def test_build_converse_request_no_tool_specs_converts_history(
    monkeypatch,
) -> None:
    from uagent.providers.llm_bedrock_converse import build_converse_request

    _clear_bedrock_env(monkeypatch)
    # send_tools=True but no specs selected means no toolConfig is
    # sent either, so the same conversion must apply.
    request = build_converse_request(
        "openai.gpt-oss-120b-1:0",
        _tool_history(),
        send_tools=True,
        tool_specs=[],
    )

    assert "toolConfig" not in request
    blocks = [block for message in request["messages"] for block in message["content"]]
    assert all("toolUse" not in block and "toolResult" not in block for block in blocks)


# ── Stream assembly through the round function ────────────────────────


class _FakeStreamClient:
    def __init__(self, events) -> None:
        self.events = events
        self.requests = []

    def converse_stream(self, **request):
        self.requests.append(request)
        return {"stream": iter(self.events)}


class _FakeConverseClient:
    def __init__(self, response) -> None:
        self.response = response
        self.requests = []

    def converse(self, **request):
        self.requests.append(request)
        return self.response


def _tool_use_events():
    return [
        {"messageStart": {"role": "assistant"}},
        {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": "Hello "}}},
        {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": "world"}}},
        {"contentBlockStop": {"contentBlockIndex": 0}},
        {
            "contentBlockStart": {
                "contentBlockIndex": 1,
                "start": {"toolUse": {"toolUseId": "tooluse_1", "name": "read_file"}},
            }
        },
        {
            "contentBlockDelta": {
                "contentBlockIndex": 1,
                "delta": {"toolUse": {"input": '{"path":'}},
            }
        },
        {
            "contentBlockDelta": {
                "contentBlockIndex": 1,
                "delta": {"toolUse": {"input": ' "/tmp/x"}'}},
            }
        },
        {"contentBlockStop": {"contentBlockIndex": 1}},
        {"messageStop": {"stopReason": "tool_use"}},
        {
            "metadata": {
                "usage": {"inputTokens": 10, "outputTokens": 5, "totalTokens": 15}
            }
        },
    ]


def test_converse_round_streams_text_tools_and_usage(monkeypatch) -> None:
    from uagent.providers.llm_bedrock_converse import bedrock_converse_chat_with_tools

    _clear_bedrock_env(monkeypatch)
    client = _FakeStreamClient(_tool_use_events())
    core = SimpleNamespace(
        context_tool_specs=[_spec("read_file")], _last_responses_usage=None
    )

    text, tool_calls = bedrock_converse_chat_with_tools(
        client,
        "openai.gpt-oss-120b-1:0",
        [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "Read it"},
        ],
        core=core,
    )

    assert text == "Hello world"
    assert tool_calls == [
        {
            "id": "tooluse_1",
            "type": "function",
            "function": {
                "name": "read_file",
                "arguments": '{"path": "/tmp/x"}',
            },
        }
    ]
    assert core._last_responses_usage == {
        "input_tokens": 10,
        "output_tokens": 5,
        "total_tokens": 15,
    }
    request = client.requests[0]
    assert request["modelId"] == "openai.gpt-oss-120b-1:0"
    assert request["system"] == [
        {"text": "sys"},
        {"cachePoint": {"type": "default", "ttl": "1h"}},
    ]
    assert "toolConfig" in request


def test_converse_round_stopped_stream_skips_usage_and_closes(
    monkeypatch,
) -> None:
    from threading import Lock

    from uagent.providers.llm_bedrock_converse import bedrock_converse_chat_with_tools

    _clear_bedrock_env(monkeypatch)
    previous = {"input_tokens": 9999}
    core = SimpleNamespace(
        context_tool_specs=[_spec("read_file")],
        interrupt_lock=Lock(),
        interrupt_requested=False,
        _last_responses_usage=previous,
    )
    closed = []

    def stopped_events():
        try:
            yield {
                "contentBlockDelta": {
                    "contentBlockIndex": 0,
                    "delta": {"text": "a"},
                }
            }
            yield {"contentBlockStop": {"contentBlockIndex": 0}}
            core.interrupt_requested = True
            yield {
                "metadata": {
                    "usage": {
                        "inputTokens": 100,
                        "outputTokens": 50,
                        "totalTokens": 150,
                    }
                }
            }
            yield {
                "contentBlockDelta": {
                    "contentBlockIndex": 0,
                    "delta": {"text": "b"},
                }
            }
        finally:
            closed.append(True)

    client = _FakeStreamClient(stopped_events())

    text, tool_calls = bedrock_converse_chat_with_tools(
        client,
        "openai.gpt-oss-120b-1:0",
        [{"role": "user", "content": "Read it"}],
        core=core,
    )

    # Only the events before the Stop were consumed, the stream was
    # closed, and the partial usage never overwrote the core snapshot.
    assert text == "a"
    assert tool_calls == []
    assert closed == [True]
    assert core._last_responses_usage is previous


def test_converse_round_max_tokens_notice(monkeypatch) -> None:
    from uagent.providers.llm_bedrock_converse import bedrock_converse_chat_with_tools

    _clear_bedrock_env(monkeypatch)
    events = [
        {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": "cut"}}},
        {"contentBlockStop": {"contentBlockIndex": 0}},
        {"messageStop": {"stopReason": "max_tokens"}},
    ]
    client = _FakeStreamClient(events)
    notices = []

    text, tool_calls = bedrock_converse_chat_with_tools(
        client,
        "openai.gpt-oss-120b-1:0",
        [{"role": "user", "content": "hi"}],
        send_tools=False,
        on_output_config_fallback=notices.append,
    )

    assert text == "cut"
    assert tool_calls == []
    assert notices and "output truncated (stop_reason=max_tokens)" in notices[0]


def test_converse_round_non_streaming_fallback(monkeypatch) -> None:
    from uagent.providers.llm_bedrock_converse import bedrock_converse_chat_with_tools

    _clear_bedrock_env(monkeypatch)
    response = {
        "output": {
            "message": {
                "role": "assistant",
                "content": [
                    {"text": "plain answer"},
                    {
                        "toolUse": {
                            "toolUseId": "tooluse_9",
                            "name": "run_cmd",
                            "input": {"cmd": "ls"},
                        }
                    },
                ],
            }
        },
        "stopReason": "tool_use",
        "usage": {"inputTokens": 3, "outputTokens": 7},
    }
    client = _FakeConverseClient(response)
    core = SimpleNamespace(context_tool_specs=None, _last_responses_usage=None)

    text, tool_calls = bedrock_converse_chat_with_tools(
        client,
        "openai.gpt-oss-120b-1:0",
        [{"role": "user", "content": "hi"}],
        core=core,
        send_tools=False,
    )

    assert text == "plain answer"
    assert tool_calls == [
        {
            "id": "tooluse_9",
            "type": "function",
            "function": {"name": "run_cmd", "arguments": '{"cmd": "ls"}'},
        }
    ]
    assert core._last_responses_usage == {
        "input_tokens": 3,
        "output_tokens": 7,
        "total_tokens": 10,
    }


def test_converse_simple_text(monkeypatch) -> None:
    from uagent.providers.llm_bedrock_converse import bedrock_converse_simple_text

    _clear_bedrock_env(monkeypatch)
    client = _FakeConverseClient(
        {
            "output": {
                "message": {
                    "role": "assistant",
                    "content": [{"text": "summary"}],
                }
            },
            "stopReason": "end_turn",
            "usage": {"inputTokens": 4, "outputTokens": 2, "totalTokens": 6},
        }
    )

    text, usage = bedrock_converse_simple_text(
        client,
        "openai.gpt-oss-120b-1:0",
        system_prompt="sys",
        user_prompt="user",
        max_tokens=512,
        temperature=0.2,
    )

    assert text == "summary"
    assert usage == {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6}
    request = client.requests[0]
    assert request["system"] == [{"text": "sys"}]
    assert request["inferenceConfig"] == {"maxTokens": 512, "temperature": 0.2}


_SIGNED_REASONING_BLOCK = {
    "reasoningContent": {
        "reasoningText": {"text": "deep thought", "signature": "sig-9"}
    }
}
_TOOL_USE_BLOCK = {
    "toolUse": {
        "toolUseId": "tooluse_1",
        "name": "read_file",
        "input": {"path": "/tmp/x"},
    }
}


def test_converse_round_non_streaming_preserves_signed_reasoning(
    monkeypatch, capsys
) -> None:
    from uagent.providers.llm_bedrock_converse import (
        bedrock_converse_chat_with_tools,
        messages_to_converse,
    )

    _clear_bedrock_env(monkeypatch)
    response = {
        "output": {
            "message": {
                "role": "assistant",
                "content": [
                    _SIGNED_REASONING_BLOCK,
                    {"text": "final"},
                    _TOOL_USE_BLOCK,
                ],
            }
        },
        "stopReason": "tool_use",
        "usage": {"inputTokens": 3, "outputTokens": 7},
    }
    client = _FakeConverseClient(response)
    core = SimpleNamespace(
        context_tool_specs=[_spec("read_file")], _last_responses_usage=None
    )

    text, tool_calls = bedrock_converse_chat_with_tools(
        client,
        "openai.gpt-oss-120b-1:0",
        [{"role": "user", "content": "hi"}],
        core=core,
    )

    # The reasoning is shown, but it is not part of the answer.
    assert text == "final"
    assert "[Bedrock Reasoning] deep thought" in capsys.readouterr().out
    assert tool_calls and tool_calls[0]["id"] == "tooluse_1"
    # The native blocks (signature included) are published for history.
    assert core._last_converse_content_blocks == [
        _SIGNED_REASONING_BLOCK,
        {"text": "final"},
        _TOOL_USE_BLOCK,
    ]

    # Replaying the history message emits the blocks verbatim.
    _system, converse_messages = messages_to_converse(
        [
            {"role": "user", "content": "hi"},
            {
                "role": "assistant",
                "content": text,
                "tool_calls": tool_calls,
                "_converse_content_blocks": core._last_converse_content_blocks,
            },
            {"role": "tool", "tool_call_id": "tooluse_1", "content": "contents"},
        ]
    )
    assert converse_messages[1] == {
        "role": "assistant",
        "content": [
            _SIGNED_REASONING_BLOCK,
            {"text": "final"},
            _TOOL_USE_BLOCK,
        ],
    }

    # With tools off, only the toolUse block changes shape; the
    # signed reasoning block is still replayed verbatim.
    _system, converse_messages = messages_to_converse(
        [
            {
                "role": "assistant",
                "content": text,
                "_converse_content_blocks": core._last_converse_content_blocks,
            }
        ],
        send_tools=False,
    )
    blocks = converse_messages[0]["content"]
    assert blocks[0] == _SIGNED_REASONING_BLOCK
    assert blocks[1] == {"text": "final"}
    assert blocks[2] == {"text": '[Tool call: read_file({"path": "/tmp/x"})]'}

    # A later round without signed reasoning clears the stash.
    plain = _FakeConverseClient(
        {
            "output": {
                "message": {"role": "assistant", "content": [{"text": "plain"}]}
            },
            "stopReason": "end_turn",
            "usage": {},
        }
    )
    bedrock_converse_chat_with_tools(
        plain,
        "openai.gpt-oss-120b-1:0",
        [{"role": "user", "content": "hi"}],
        core=core,
    )
    assert core._last_converse_content_blocks is None


def test_converse_round_non_streaming_encodes_redacted_reasoning(
    monkeypatch,
) -> None:
    from uagent.providers.llm_bedrock_converse import (
        bedrock_converse_chat_with_tools,
        messages_to_converse,
    )

    _clear_bedrock_env(monkeypatch)
    response = {
        "output": {
            "message": {
                "role": "assistant",
                "content": [
                    {"reasoningContent": {"redactedContent": b"\x00\xffraw"}},
                    {"text": "final"},
                    _TOOL_USE_BLOCK,
                ],
            }
        },
        "stopReason": "tool_use",
        "usage": {},
    }
    client = _FakeConverseClient(response)
    core = SimpleNamespace(
        context_tool_specs=[_spec("read_file")], _last_responses_usage=None
    )

    text, tool_calls = bedrock_converse_chat_with_tools(
        client,
        "openai.gpt-oss-120b-1:0",
        [{"role": "user", "content": "hi"}],
        core=core,
    )

    assert text == "final"
    assert tool_calls and tool_calls[0]["id"] == "tooluse_1"
    # The whole history payload (blocks plus tool calls) must be
    # JSON-serializable, or the session store drops both.
    history_message = {
        "role": "assistant",
        "content": text,
        "tool_calls": tool_calls,
        "_converse_content_blocks": core._last_converse_content_blocks,
    }
    restored = json.loads(json.dumps(history_message))
    assert restored["tool_calls"] == tool_calls
    assert restored["_converse_content_blocks"][0] == {
        "reasoningContent": {
            "redactedContent": {
                "__uagent_b64__": base64.b64encode(b"\x00\xffraw").decode("ascii")
            }
        }
    }

    _system, converse_messages = messages_to_converse([restored])
    assert converse_messages[0]["content"][0] == {
        "reasoningContent": {"redactedContent": b"\x00\xffraw"}
    }


def test_history_bytes_codec_round_trips_marker_shaped_dicts() -> None:
    from uagent.providers.llm_bedrock_converse import (
        _decode_bytes_from_history,
        _encode_bytes_for_history,
    )

    # A plain dict that merely looks like the tagged bytes form (a
    # tool input can legitimately contain one) must survive the
    # history round trip unchanged instead of turning into bytes.
    samples = [
        {"__uagent_b64__": "aGVsbG8="},
        {"payload": {"__uagent_b64__": "aGVsbG8="}, "path": "/tmp/x"},
        {"__uagent_b64__": "not base64!!"},
        {"__uagent_dict__": {"nested": 1}},
        {"blob": b"\x00\xffraw"},
        {"__uagent_b64__": b"\x00\xffraw"},
        [{"__uagent_b64__": "aGk="}, b"ab"],
    ]
    for sample in samples:
        encoded = _encode_bytes_for_history(sample)
        json.dumps(encoded)  # the encoded form stays JSON-safe
        restored = json.loads(json.dumps(encoded))
        assert _decode_bytes_from_history(restored) == sample


def test_history_decode_keeps_legacy_dict_marker_shapes() -> None:
    from uagent.providers.llm_bedrock_converse import _decode_bytes_from_history

    # History written before the dict marker existed stores a plain
    # dict whose only key is "__uagent_dict__" unchanged (the old
    # encoder had no such marker). Unless the inner dict is itself
    # marker-shaped -- the only form the new encoder wraps -- that
    # stored shape is not an escape and must replay intact.
    legacy_samples = [
        {"__uagent_dict__": {"nested": 1}},
        {"payload": {"__uagent_dict__": {"nested": 1}}},
        {"__uagent_dict__": {}},
    ]
    for sample in legacy_samples:
        restored = json.loads(json.dumps(sample))
        assert _decode_bytes_from_history(restored) == sample
    # Real tagged bytes in legacy history still decode to bytes.
    assert _decode_bytes_from_history({"__uagent_b64__": "aGVsbG8="}) == b"hello"


def test_converse_replay_keeps_legacy_dict_marker_tool_input() -> None:
    from uagent.providers.llm_bedrock_converse import messages_to_converse

    # Blocks as the pre-fix encoder wrote them: the redacted Blob is
    # tagged, while the tool input's plain "__uagent_dict__" dict is
    # stored unchanged.
    tool_input = {"payload": {"__uagent_dict__": {"nested": 1}}}
    restored = json.loads(
        json.dumps(
            [
                {
                    "reasoningContent": {
                        "redactedContent": {
                            "__uagent_b64__": base64.b64encode(b"\x00\xffraw").decode(
                                "ascii"
                            )
                        }
                    }
                },
                {
                    "toolUse": {
                        "toolUseId": "tooluse_1",
                        "name": "read_file",
                        "input": tool_input,
                    }
                },
            ]
        )
    )
    _system, converse_messages = messages_to_converse(
        [
            {
                "role": "assistant",
                "content": "done",
                "_converse_content_blocks": restored,
            }
        ]
    )
    assert converse_messages[0]["content"][0] == {
        "reasoningContent": {"redactedContent": b"\x00\xffraw"}
    }
    assert converse_messages[0]["content"][1] == {
        "toolUse": {
            "toolUseId": "tooluse_1",
            "name": "read_file",
            "input": tool_input,
        }
    }


def test_converse_replay_keeps_marker_shaped_tool_input() -> None:
    from uagent.providers.llm_bedrock_converse import (
        _preserved_converse_blocks,
        messages_to_converse,
    )

    tool_input = {"payload": {"__uagent_b64__": "aGVsbG8="}}
    blocks = [
        {"reasoningContent": {"redactedContent": b"\x00\xffraw"}},
        {
            "toolUse": {
                "toolUseId": "tooluse_1",
                "name": "read_file",
                "input": tool_input,
            }
        },
    ]
    restored = json.loads(json.dumps(_preserved_converse_blocks(blocks)))
    _system, converse_messages = messages_to_converse(
        [
            {
                "role": "assistant",
                "content": "done",
                "tool_calls": [
                    {
                        "id": "tooluse_1",
                        "type": "function",
                        "function": {"name": "read_file", "arguments": "{}"},
                    }
                ],
                "_converse_content_blocks": restored,
            }
        ]
    )
    # The real Blob still decodes back to bytes, while the tool input
    # that only looks like the tagged form stays a plain dict.
    assert converse_messages[0]["content"][0] == {
        "reasoningContent": {"redactedContent": b"\x00\xffraw"}
    }
    assert converse_messages[0]["content"][1] == {
        "toolUse": {
            "toolUseId": "tooluse_1",
            "name": "read_file",
            "input": tool_input,
        }
    }


def test_converse_round_streaming_preserves_signed_reasoning(
    monkeypatch, capsys
) -> None:
    from uagent.providers.llm_bedrock_converse import bedrock_converse_chat_with_tools

    _clear_bedrock_env(monkeypatch)
    events = [
        {
            "contentBlockDelta": {
                "contentBlockIndex": 0,
                "delta": {"reasoningContent": {"text": "think "}},
            }
        },
        {
            "contentBlockDelta": {
                "contentBlockIndex": 0,
                "delta": {"reasoningContent": {"text": "hard"}},
            }
        },
        {
            "contentBlockDelta": {
                "contentBlockIndex": 0,
                "delta": {"reasoningContent": {"signature": "sig-1"}},
            }
        },
        {"contentBlockStop": {"contentBlockIndex": 0}},
        {
            "contentBlockDelta": {
                "contentBlockIndex": 1,
                "delta": {"reasoningContent": {"redactedContent": b"ab"}},
            }
        },
        {
            "contentBlockDelta": {
                "contentBlockIndex": 1,
                "delta": {"reasoningContent": {"redactedContent": b"cd"}},
            }
        },
        {"contentBlockStop": {"contentBlockIndex": 1}},
        {"contentBlockDelta": {"contentBlockIndex": 2, "delta": {"text": "answer"}}},
        {"contentBlockStop": {"contentBlockIndex": 2}},
        {
            "contentBlockStart": {
                "contentBlockIndex": 3,
                "start": {"toolUse": {"toolUseId": "tooluse_1", "name": "read_file"}},
            }
        },
        {
            "contentBlockDelta": {
                "contentBlockIndex": 3,
                "delta": {"toolUse": {"input": '{"path": "/tmp/x"}'}},
            }
        },
        {"contentBlockStop": {"contentBlockIndex": 3}},
        {"messageStop": {"stopReason": "tool_use"}},
        {
            "metadata": {
                "usage": {"inputTokens": 10, "outputTokens": 5, "totalTokens": 15}
            }
        },
    ]
    client = _FakeStreamClient(events)
    core = SimpleNamespace(
        context_tool_specs=[_spec("read_file")], _last_responses_usage=None
    )

    text, tool_calls = bedrock_converse_chat_with_tools(
        client,
        "openai.gpt-oss-120b-1:0",
        [{"role": "user", "content": "Read it"}],
        core=core,
    )

    assert text == "answer"
    assert "[Bedrock Reasoning] think hard" in capsys.readouterr().out
    assert tool_calls and tool_calls[0]["id"] == "tooluse_1"
    # Redacted reasoning arrives as raw bytes (a boto3 Blob); the
    # preserved history form is JSON-safe, with the bytes held as a
    # base64-tagged dict so session persistence cannot drop them.
    encoded_redacted = {
        "reasoningContent": {
            "redactedContent": {
                "__uagent_b64__": base64.b64encode(b"abcd").decode("ascii")
            }
        }
    }
    assert core._last_converse_content_blocks == [
        {
            "reasoningContent": {
                "reasoningText": {"text": "think hard", "signature": "sig-1"}
            }
        },
        encoded_redacted,
        {"text": "answer"},
        _TOOL_USE_BLOCK,
    ]
    json.dumps(core._last_converse_content_blocks)

    # After a JSON round trip (the session-store shape), replaying
    # the history restores the redacted content as the original bytes.
    from uagent.providers.llm_bedrock_converse import messages_to_converse

    restored_blocks = json.loads(json.dumps(core._last_converse_content_blocks))
    _system, converse_messages = messages_to_converse(
        [
            {
                "role": "assistant",
                "content": text,
                "tool_calls": tool_calls,
                "_converse_content_blocks": restored_blocks,
            }
        ]
    )
    assert converse_messages[0]["content"][1] == {
        "reasoningContent": {"redactedContent": b"abcd"}
    }


def test_append_assistant_message_stores_converse_blocks() -> None:
    from uagent.llm_flow_helpers import _append_assistant_message

    messages: list = []
    core = SimpleNamespace(log_message=lambda _msg: None)
    blocks = [_SIGNED_REASONING_BLOCK, {"text": "final"}]

    _append_assistant_message(
        messages=messages,
        core=core,
        assistant_text="final",
        tool_calls_list=[],
        converse_content_blocks=blocks,
    )

    assert messages[0]["_converse_content_blocks"] == blocks


def test_provider_context_keeps_converse_blocks_only_on_converse_route(
    monkeypatch,
) -> None:
    from uagent.runtime.provider_context import project_messages_for_provider

    _clear_bedrock_env(monkeypatch)
    messages = [
        {
            "role": "assistant",
            "content": "final",
            "_converse_content_blocks": [_SIGNED_REASONING_BLOCK],
        }
    ]

    projected = project_messages_for_provider(messages, provider="bedrock")
    assert projected[0]["_converse_content_blocks"] == [_SIGNED_REASONING_BLOCK]

    monkeypatch.setenv("UAGENT_BEDROCK_API", "gateway")
    projected = project_messages_for_provider(messages, provider="bedrock")
    assert "_converse_content_blocks" not in projected[0]

    projected = project_messages_for_provider(messages, provider="openai")
    assert "_converse_content_blocks" not in projected[0]


# ── Round dispatch ────────────────────────────────────────────────────


def _legacy_round_kwargs(**overrides):
    kwargs = {
        "client": object(),
        "depname": "openai.gpt-oss-120b-1:0",
        "call_messages": [{"role": "user", "content": "hi"}],
        "messages": [],
        "gemini_cache_name": None,
        "core": SimpleNamespace(_last_claude_content_blocks=None),
        "make_client_fn": lambda core: (None, None, None),
        "call_maybe_thread_fn": lambda fn: fn(),
        "append_result_to_outfile_fn": lambda *_a, **_k: None,
        "try_open_images_from_text_fn": lambda *_a, **_k: None,
        "empty_no_tool_rounds": 0,
        "empty_no_tool_max": 3,
        "tr_cfg": None,
        "use_responses_api": False,
        "stream_responses": False,
        "send_tools_this_round": True,
        "max_retries_429": 0,
        "retry_base": 0.0,
        "retry_cap": 0.0,
        "judgment_mode": False,
        "interrupt_cleanup_fn": lambda _core: None,
        "translate_assistant_fn": lambda *, assistant_text, **_k: assistant_text,
        "should_keep_assistant_message_fn": lambda _text, _calls: False,
        "append_assistant_message_fn": lambda **_k: None,
        "handle_empty_no_tool_fn": lambda **_k: ("break", 0),
        "emit_final_answer_fn": lambda **_k: None,
    }
    kwargs.update(overrides)
    return kwargs


def test_legacy_registry_dispatches_bedrock_to_converse_by_default(
    monkeypatch,
) -> None:
    from uagent.runtime import legacy_converse_round
    from uagent.runtime.legacy_round_registry import run_legacy_provider_round

    _clear_bedrock_env(monkeypatch)
    dispatched = []

    def _fake_call(**kwargs):
        dispatched.append(kwargs)
        return True, kwargs["client"], "converse-done", []

    monkeypatch.setattr(legacy_converse_round, "call_legacy_converse_round", _fake_call)
    result = run_legacy_provider_round(provider="bedrock", **_legacy_round_kwargs())

    assert dispatched and dispatched[0]["provider"] == "bedrock"
    assert result is not None
    assert result[0] == "break"
    assert result[4] == "converse-done"


def test_legacy_converse_round_gate_rejects_other_routes(monkeypatch) -> None:
    from uagent.runtime import legacy_converse_round

    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_BEDROCK_API", "gateway")
    assert (
        legacy_converse_round.run_legacy_converse_round(
            provider="bedrock", **_legacy_round_kwargs()
        )
        is None
    )
    assert (
        legacy_converse_round.run_legacy_converse_round(
            provider="claude", **_legacy_round_kwargs()
        )
        is None
    )


# ── Client factory: lazy boto3, endpoint, API key ─────────────────────


class _FakeTokenChain:
    def __init__(self) -> None:
        self.inserted = []

    def insert_before(self, name, provider) -> None:
        self.inserted.append((name, provider))


class _FakeBotocoreSession:
    def __init__(self, chain) -> None:
        self._components = SimpleNamespace(
            get_component=lambda _name: chain,
        )


class _FakeBotoSession:
    def __init__(self, chain) -> None:
        self._session = _FakeBotocoreSession(chain)
        self.client_calls = []

    def client(self, service, **kwargs):
        self.client_calls.append((service, kwargs))
        return "fake-bedrock-client"


class _FakeScopedEnvTokenProvider:
    def __init__(self, session, environ=None) -> None:
        self.session = session
        self.environ = environ


def _install_fake_boto3(monkeypatch):
    chain = _FakeTokenChain()
    session = _FakeBotoSession(chain)
    fake_boto3 = SimpleNamespace(
        session=SimpleNamespace(Session=lambda: session),
        client=lambda *_a, **_k: (_ for _ in ()).throw(
            AssertionError("module-level boto3.client must not be used")
        ),
    )
    fake_botocore = SimpleNamespace()
    fake_tokens = SimpleNamespace(ScopedEnvTokenProvider=_FakeScopedEnvTokenProvider)
    monkeypatch.setitem(sys.modules, "boto3", fake_boto3)
    monkeypatch.setitem(sys.modules, "botocore", fake_botocore)
    monkeypatch.setitem(sys.modules, "botocore.tokens", fake_tokens)
    return session, chain


def test_make_converse_client_uses_session_and_region(monkeypatch) -> None:
    from uagent.providers.llm_bedrock_converse import make_bedrock_converse_client

    _clear_bedrock_env(monkeypatch)
    session, chain = _install_fake_boto3(monkeypatch)

    client = make_bedrock_converse_client(region="ap-northeast-1")

    assert client == "fake-bedrock-client"
    assert session.client_calls == [
        ("bedrock-runtime", {"region_name": "ap-northeast-1"})
    ]
    assert chain.inserted == []


class _FakeBotocoreConfig:
    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs


def test_make_converse_client_applies_shared_timeouts(monkeypatch) -> None:
    from uagent.providers.llm_bedrock_converse import make_bedrock_converse_client

    _clear_bedrock_env(monkeypatch)
    session, _chain = _install_fake_boto3(monkeypatch)
    monkeypatch.setitem(
        sys.modules,
        "botocore.config",
        SimpleNamespace(Config=_FakeBotocoreConfig),
    )

    # Defaults match make_httpx_client: connect 10s, read 300s
    # (botocore's own default read timeout is only 60s).
    make_bedrock_converse_client(region="us-east-1")
    config = session.client_calls[-1][1]["config"]
    assert config.kwargs == {"connect_timeout": 10.0, "read_timeout": 300.0}

    monkeypatch.setenv("UAGENT_LLM_TIMEOUT_READ_SEC", "45")
    monkeypatch.setenv("UAGENT_LLM_TIMEOUT_CONNECT_SEC", "3")
    make_bedrock_converse_client(region="us-east-1")
    config = session.client_calls[-1][1]["config"]
    assert config.kwargs == {"connect_timeout": 3.0, "read_timeout": 45.0}


def test_make_converse_client_endpoint_override(monkeypatch) -> None:
    from uagent.providers.llm_bedrock_converse import make_bedrock_converse_client

    _clear_bedrock_env(monkeypatch)
    session, _chain = _install_fake_boto3(monkeypatch)

    make_bedrock_converse_client(
        region="us-east-1", endpoint_url="https://vpce.example.com/"
    )
    assert session.client_calls[-1] == (
        "bedrock-runtime",
        {"region_name": "us-east-1", "endpoint_url": "https://vpce.example.com"},
    )

    # A gateway-style OpenAI path suffix is not part of the endpoint.
    make_bedrock_converse_client(
        region="us-east-1",
        endpoint_url="https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1",
    )
    assert session.client_calls[-1][1]["endpoint_url"] == (
        "https://bedrock-runtime.us-east-1.amazonaws.com"
    )


def test_make_converse_client_api_key_is_scoped_to_the_session(
    monkeypatch,
) -> None:
    from uagent.providers.llm_bedrock_converse import make_bedrock_converse_client

    _clear_bedrock_env(monkeypatch)
    session, chain = _install_fake_boto3(monkeypatch)
    monkeypatch.setitem(
        sys.modules,
        "botocore.config",
        SimpleNamespace(Config=_FakeBotocoreConfig),
    )

    make_bedrock_converse_client(region="us-east-1", api_key="bedrock-api-key-1")

    # The key is registered on this session's token provider chain,
    # backed by a private environ mapping — never the process
    # environment, where it would leak into every later client.
    import os

    assert "AWS_BEARER_TOKEN_BEDROCK" not in os.environ
    assert len(chain.inserted) == 1
    before, provider = chain.inserted[0]
    assert before == "env"
    assert provider.environ == {"AWS_BEARER_TOKEN_BEDROCK": "bedrock-api-key-1"}
    # The client config pins the bearer signer: botocore's bearer
    # preference check reads os.environ only, so without the pin the
    # session-scoped token would be ignored whenever AWS credentials
    # are in the chain.
    config = session.client_calls[-1][1]["config"]
    assert config.kwargs["signature_version"] == "bearer"

    # A later client built without a key registers nothing and leaves
    # the environment untouched, so it uses the AWS credential chain.
    make_bedrock_converse_client(region="us-east-1")
    assert len(chain.inserted) == 1
    assert "AWS_BEARER_TOKEN_BEDROCK" not in os.environ
    config = session.client_calls[-1][1]["config"]
    assert "signature_version" not in config.kwargs


def test_make_client_bedrock_default_route_builds_converse(monkeypatch) -> None:
    from uagent.providers import llm_bedrock_converse, util_providers

    _clear_bedrock_env(monkeypatch)
    monkeypatch.setattr(util_providers, "detect_provider", lambda: "bedrock")
    monkeypatch.setattr(
        util_providers, "get_model_name", lambda: "openai.gpt-oss-120b-1:0"
    )
    monkeypatch.setattr(util_providers, "_ensure_provider_dependency", lambda _p: None)
    monkeypatch.setattr(
        util_providers, "_provider_api_key", lambda _core, _provider: "key-9"
    )
    constructed = []
    monkeypatch.setattr(
        llm_bedrock_converse,
        "make_bedrock_converse_client",
        lambda **kwargs: constructed.append(kwargs) or "converse-client",
    )
    monkeypatch.setenv("UAGENT_BEDROCK_REGION", "ap-northeast-1")
    core = SimpleNamespace(
        get_env_url=lambda name, default=None: (
            "https://proxy.example/openai/v1"
            if name == "UAGENT_BEDROCK_BASE_URL"
            else default
        )
    )

    provider, client, model = util_providers.make_client(core)

    assert (provider, client, model) == (
        "bedrock",
        "converse-client",
        "openai.gpt-oss-120b-1:0",
    )
    assert constructed == [
        {
            "region": "ap-northeast-1",
            "endpoint_url": "https://proxy.example/openai/v1",
            "api_key": "key-9",
        }
    ]


def test_module_import_and_factory_without_boto3(monkeypatch) -> None:
    # The test venv has no boto3 installed. Importing the module must
    # still work, and the factory must fail with a clear error instead
    # of an import-time crash.
    from uagent.providers import llm_bedrock_converse

    monkeypatch.setitem(sys.modules, "boto3", None)
    with pytest.raises(RuntimeError):
        llm_bedrock_converse.make_bedrock_converse_client(region="us-east-1")


def test_module_imports_in_fresh_interpreter_without_boto3() -> None:
    import os

    src_dir = Path(__file__).resolve().parents[1] / "src"
    code = (
        "import sys\n"
        "sys.modules['boto3'] = None\n"
        "import uagent.providers.llm_bedrock_converse as m\n"
        "import uagent.providers.util_providers as u\n"
        "assert u.provider_sdk_module('bedrock') == 'boto3'\n"
        "print('ok')\n"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(src_dir)
    env.pop("UAGENT_BEDROCK_API", None)
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout


# ── Startup env validation ────────────────────────────────────────────


def test_env_validate_converse_requires_region_only(monkeypatch) -> None:
    from uagent.env_validate import validate_startup_env

    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_PROVIDER", "bedrock")

    _provider, missing, warnings = validate_startup_env()
    names = {item.name for item in missing}
    assert "UAGENT_BEDROCK_REGION" in names
    assert "UAGENT_BEDROCK_BASE_URL" not in names
    assert "UAGENT_BEDROCK_API_KEY" not in names
    assert not warnings

    # A resolvable region satisfies the Converse route completely;
    # BASE_URL and API_KEY stay optional overrides.
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    _provider, missing, _warnings = validate_startup_env()
    assert not any(item.name.startswith("UAGENT_BEDROCK") for item in missing)


def test_env_validate_converse_ignores_gateway_settings(monkeypatch) -> None:
    from uagent.env_validate import validate_startup_env

    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_PROVIDER", "bedrock")
    monkeypatch.setenv("UAGENT_BEDROCK_API", "converse")
    monkeypatch.setenv("UAGENT_BEDROCK_REGION", "eu-west-1")
    monkeypatch.setenv("UAGENT_BEDROCK_BASE_URL", "https://vpce.example.com")
    monkeypatch.setenv("UAGENT_BEDROCK_API_KEY", "bedrock-api-key-1")

    _provider, missing, warnings = validate_startup_env()
    assert not any(item.name.startswith("UAGENT_BEDROCK") for item in missing)
    assert not warnings


# ── Prompt caching (cachePoint) ───────────────────────────────────────

_CACHE_POINT = {"cachePoint": {"type": "default"}}
_CACHE_POINT_1H = {"cachePoint": {"type": "default", "ttl": "1h"}}


def _request_blocks(request) -> list:
    blocks = list(request.get("system") or [])
    blocks += (request.get("toolConfig") or {}).get("tools") or []
    for message in request.get("messages") or []:
        blocks += message["content"]
    return blocks


def _cache_points(request) -> list:
    return [block for block in _request_blocks(request) if "cachePoint" in block]


def _stub_prompt_cache_record(monkeypatch, record) -> None:
    """Pin the llmcapa prompt-cache record the Converse route consults.

    ``record`` is what ``bedrock_prompt_cache_record`` returns: a dict
    for a recorded model, or None to exercise the no-record behavior
    regardless of the installed catalog.
    """
    monkeypatch.setattr(
        "uagent.llmcapa_util.bedrock_prompt_cache_record",
        lambda model_id, provider=None: record,
    )


def test_build_converse_request_prompt_cache_layout(monkeypatch) -> None:
    from uagent.providers.llm_bedrock_converse import build_converse_request

    _clear_bedrock_env(monkeypatch)
    request = build_converse_request(
        "openai.gpt-oss-120b-1:0",
        [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "hi"},
        ],
        tool_specs=[_spec("read_file")],
    )

    # Stable breakpoints after the system blocks and the tool
    # definitions carry the one-hour TTL; the moving breakpoint at
    # the end of the last message keeps the default TTL: three cache
    # points in total.
    assert request["system"] == [{"text": "sys"}, _CACHE_POINT_1H]
    assert request["toolConfig"]["tools"][-1] == _CACHE_POINT_1H
    assert request["messages"][-1]["content"][-1] == _CACHE_POINT
    assert len(_cache_points(request)) == 3


def test_build_converse_request_cache_ttl_5m_env(monkeypatch) -> None:
    from uagent.providers.llm_bedrock_converse import build_converse_request

    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_BEDROCK_CACHE_TTL", "5m")
    request = build_converse_request(
        "openai.gpt-oss-120b-1:0",
        [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "hi"},
        ],
        tool_specs=[_spec("read_file")],
    )

    # UAGENT_BEDROCK_CACHE_TTL=5m: no ttl field is sent anywhere, so
    # every checkpoint uses Bedrock's five-minute default.
    assert request["system"] == [{"text": "sys"}, _CACHE_POINT]
    assert request["toolConfig"]["tools"][-1] == _CACHE_POINT
    assert request["messages"][-1]["content"][-1] == _CACHE_POINT
    assert len(_cache_points(request)) == 3


def test_build_converse_request_nova_skips_tool_cache_point(monkeypatch) -> None:
    from uagent.providers.llm_bedrock_converse import build_converse_request

    _clear_bedrock_env(monkeypatch)
    # No llmcapa record: the name-based Nova fallback is what this
    # test covers (record-driven Nova placement has its own test).
    _stub_prompt_cache_record(monkeypatch, None)
    for model_name in ("amazon.nova-pro-v1:0", "us.amazon.nova-lite-v1:0"):
        request = build_converse_request(
            model_name,
            [
                {"role": "system", "content": "sys"},
                {"role": "user", "content": "hi"},
            ],
            tool_specs=[_spec("read_file")],
        )

        # Nova permits cache points only in system and messages, not
        # in toolConfig.tools: the tools checkpoint is skipped while
        # the supported system/message checkpoints are kept.
        assert request["system"] == [{"text": "sys"}, _CACHE_POINT_1H]
        assert request["toolConfig"]["tools"][-1] != _CACHE_POINT
        assert all("cachePoint" not in tool for tool in request["toolConfig"]["tools"])
        assert request["messages"][-1]["content"][-1] == _CACHE_POINT
        assert len(_cache_points(request)) == 2


def test_build_converse_request_tool_result_skips_moving_cache_point(
    monkeypatch,
) -> None:
    from uagent.providers.llm_bedrock_converse import build_converse_request

    _clear_bedrock_env(monkeypatch)
    # Placement after toolResult blocks, independent of any llmcapa
    # prompt-cache record.
    _stub_prompt_cache_record(monkeypatch, None)
    messages = [{"role": "system", "content": "sys"}, *_tool_history()]

    # The tool continuation ends the last message with toolResult
    # blocks. A conversation checkpoint is placed only directly after
    # a text block, for every model: Nova rejects one after any other
    # block kind, and OpenAI models reject one after toolResult ("Cache
    # point cannot be inserted after the preceding content block").
    # The moving checkpoint is omitted; the stable checkpoints are
    # kept (the tools checkpoint is still skipped for Nova, as above).
    for model_name, expected_points in (
        ("amazon.nova-pro-v1:0", 1),
        ("global.openai.gpt-6-luna", 2),
    ):
        request = build_converse_request(
            model_name, messages, tool_specs=[_spec("read_file")]
        )
        assert request["messages"][-1]["content"][-1].keys() == {"toolResult"}
        message_blocks = [
            block for message in request["messages"] for block in message["content"]
        ]
        assert all("cachePoint" not in block for block in message_blocks)
        assert request["system"] == [{"text": "sys"}, _CACHE_POINT_1H]
        assert len(_cache_points(request)) == expected_points

    # A text-ending history keeps its moving checkpoint.
    request = build_converse_request(
        "global.openai.gpt-6-luna",
        [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "hi"},
        ],
        tool_specs=[_spec("read_file")],
    )
    assert request["messages"][-1]["content"][-1] == _CACHE_POINT


def test_build_converse_request_prompt_cache_opt_outs(monkeypatch) -> None:
    from uagent.providers.llm_bedrock_converse import build_converse_request

    _clear_bedrock_env(monkeypatch)
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "hi"},
    ]
    monkeypatch.setenv("UAGENT_BEDROCK_PROMPT_CACHE", "0")
    request = build_converse_request(
        "openai.gpt-oss-120b-1:0", messages, tool_specs=[_spec("read_file")]
    )
    assert _cache_points(request) == []

    monkeypatch.delenv("UAGENT_BEDROCK_PROMPT_CACHE")
    request = build_converse_request(
        "openai.gpt-oss-120b-1:0",
        messages,
        tool_specs=[_spec("read_file")],
        prompt_cache=False,
    )
    assert _cache_points(request) == []


def test_build_converse_request_tools_off_caches_system_only(monkeypatch) -> None:
    from uagent.providers.llm_bedrock_converse import build_converse_request

    _clear_bedrock_env(monkeypatch)
    request = build_converse_request(
        "openai.gpt-oss-120b-1:0",
        [{"role": "system", "content": "sys"}, *_tool_history()],
        send_tools=False,
        tool_specs=[_spec("read_file")],
    )

    # Auxiliary (summary) calls keep the stable system breakpoint only:
    # no toolConfig, and no moving breakpoint on the conversation.
    assert "toolConfig" not in request
    assert request["system"] == [{"text": "sys"}, _CACHE_POINT_1H]
    message_blocks = [
        block for message in request["messages"] for block in message["content"]
    ]
    assert all("cachePoint" not in block for block in message_blocks)


def test_build_converse_request_record_without_explicit_places_no_points(
    monkeypatch,
) -> None:
    from uagent.providers.llm_bedrock_converse import build_converse_request

    _clear_bedrock_env(monkeypatch)
    # The llmcapa 0.6.23 record for models such as openai.gpt-5.4:
    # explicit caching is not offered, only automatic caching.
    _stub_prompt_cache_record(
        monkeypatch,
        {
            "explicit": False,
            "implicit": True,
            "ttls": None,
            "fields": None,
            "explicit_apis": None,
        },
    )
    request = build_converse_request(
        "openai.gpt-5.4",
        [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "hi"},
        ],
        tool_specs=[_spec("read_file")],
    )
    assert _cache_points(request) == []


def test_build_converse_request_record_scoped_to_other_apis_places_no_points(
    monkeypatch,
) -> None:
    from uagent.providers.llm_bedrock_converse import build_converse_request

    _clear_bedrock_env(monkeypatch)
    # The default model's record (openai.gpt-6-luna): explicit support
    # is scoped to the Chat Completions and Responses APIs; on
    # Converse only the automatic caching applies, so no cachePoint
    # blocks are sent (previously every round paid a rejected 1h
    # request first).
    _stub_prompt_cache_record(
        monkeypatch,
        {
            "explicit": True,
            "implicit": True,
            "ttls": ("30m",),
            "fields": None,
            "explicit_apis": ("chat_completions", "responses"),
        },
    )
    request = build_converse_request(
        "global.openai.gpt-6-luna",
        [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "hi"},
        ],
        tool_specs=[_spec("read_file")],
    )
    assert _cache_points(request) == []


def test_build_converse_request_record_unexpressible_ttl_places_no_points(
    monkeypatch,
) -> None:
    from uagent.providers.llm_bedrock_converse import build_converse_request

    _clear_bedrock_env(monkeypatch)
    # Explicit support is not API-scoped, but the only recorded TTL
    # ("30m", e.g. openai.gpt-5.6-luna) cannot be expressed in
    # Converse, whose CacheTTL enum knows only "5m" and "1h". No
    # points are placed; the model's automatic caching still applies.
    _stub_prompt_cache_record(
        monkeypatch,
        {
            "explicit": True,
            "implicit": True,
            "ttls": ("30m",),
            "fields": None,
            "explicit_apis": None,
        },
    )
    request = build_converse_request(
        "openai.gpt-5.6-luna",
        [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "hi"},
        ],
        tool_specs=[_spec("read_file")],
    )
    assert _cache_points(request) == []


def test_build_converse_request_record_clamps_ttl_and_fields(monkeypatch) -> None:
    from uagent.providers.llm_bedrock_converse import build_converse_request

    _clear_bedrock_env(monkeypatch)
    # The Nova-shaped record: only the five-minute TTL, and no tools
    # field. A neutral model name proves the restriction comes from
    # the record, not the name-based Nova fallback.
    _stub_prompt_cache_record(
        monkeypatch,
        {
            "explicit": True,
            "implicit": True,
            "ttls": ("5m",),
            "fields": ("system", "messages"),
            "explicit_apis": None,
        },
    )
    request = build_converse_request(
        "acme.model-v1",
        [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "hi"},
        ],
        tool_specs=[_spec("read_file")],
    )

    # The 1h default is clamped to the recorded 5m (no ttl field), the
    # tools checkpoint is skipped, and the system/moving checkpoints
    # are kept.
    assert request["system"] == [{"text": "sys"}, _CACHE_POINT]
    assert all("cachePoint" not in tool for tool in request["toolConfig"]["tools"])
    assert request["messages"][-1]["content"][-1] == _CACHE_POINT
    assert len(_cache_points(request)) == 2


def test_build_converse_request_record_full_support_keeps_layout(
    monkeypatch,
) -> None:
    from uagent.providers.llm_bedrock_converse import build_converse_request

    _clear_bedrock_env(monkeypatch)
    # The Claude-shaped record: both TTLs and every field, so the
    # standard layout is unchanged.
    _stub_prompt_cache_record(
        monkeypatch,
        {
            "explicit": True,
            "implicit": False,
            "ttls": ("5m", "1h"),
            "fields": ("system", "messages", "tools"),
            "explicit_apis": None,
        },
    )
    request = build_converse_request(
        "anthropic.claude-sonnet-4-6",
        [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "hi"},
        ],
        tool_specs=[_spec("read_file")],
    )
    assert request["system"] == [{"text": "sys"}, _CACHE_POINT_1H]
    assert request["toolConfig"]["tools"][-1] == _CACHE_POINT_1H
    assert request["messages"][-1]["content"][-1] == _CACHE_POINT
    assert len(_cache_points(request)) == 3


def test_build_converse_request_record_silent_on_explicit_keeps_layout(
    monkeypatch,
) -> None:
    from uagent.providers.llm_bedrock_converse import build_converse_request

    _clear_bedrock_env(monkeypatch)
    # A record that states only automatic caching (explicit unstated)
    # gives no guidance: the standard layout and the rejection ladder
    # apply, exactly as for a model with no record.
    _stub_prompt_cache_record(
        monkeypatch,
        {
            "explicit": None,
            "implicit": True,
            "ttls": None,
            "fields": None,
            "explicit_apis": None,
        },
    )
    request = build_converse_request(
        "xai.grok-4.6",
        [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "hi"},
        ],
        tool_specs=[_spec("read_file")],
    )
    assert request["system"] == [{"text": "sys"}, _CACHE_POINT_1H]
    assert len(_cache_points(request)) == 3


def test_usage_from_converse_maps_cache_tokens() -> None:
    from uagent.runtime.provider_usage import converse_usage_to_dict

    # Converse inputTokens is only the uncached portion: the
    # normalized input_tokens adds the cache read/write portions.
    usage = converse_usage_to_dict(
        {
            "inputTokens": 100,
            "outputTokens": 5,
            "totalTokens": 205,
            "cacheReadInputTokens": 80,
            "cacheWriteInputTokens": 20,
        }
    )
    assert usage == {
        "input_tokens": 200,
        "output_tokens": 5,
        "total_tokens": 205,
        "cache_read_input_tokens": 80,
        "cache_write_input_tokens": 20,
    }
    # A missing total is derived from the normalized input count.
    assert converse_usage_to_dict(
        {
            "inputTokens": 100,
            "outputTokens": 5,
            "cacheReadInputTokens": 80,
            "cacheWriteInputTokens": 20,
        }
    ) == {
        "input_tokens": 200,
        "output_tokens": 5,
        "total_tokens": 205,
        "cache_read_input_tokens": 80,
        "cache_write_input_tokens": 20,
    }
    assert converse_usage_to_dict({"inputTokens": 3}) == {"input_tokens": 3}


_CACHE_REJECTION = "ValidationException: cachePoint is not supported for this model"


class _RejectingConverseClient:
    """Fails the first ``failures`` calls with a cachePoint rejection."""

    def __init__(self, response, error=_CACHE_REJECTION, failures=1) -> None:
        self.response = response
        self.error = error
        self.failures = failures
        self.requests = []

    def converse(self, **request):
        self.requests.append(request)
        if len(self.requests) <= self.failures:
            raise Exception(self.error)
        return self.response


class _SequenceRejectingConverseClient:
    """Raises each error in ``errors`` in order, then responds."""

    def __init__(self, response, errors) -> None:
        self.response = response
        self.errors = list(errors)
        self.requests = []

    def converse(self, **request):
        self.requests.append(request)
        if self.errors:
            raise Exception(self.errors.pop(0))
        return self.response


class _RejectingStreamClient:
    def __init__(self, events, error=_CACHE_REJECTION) -> None:
        self.events = events
        self.error = error
        self.requests = []

    def converse_stream(self, **request):
        self.requests.append(request)
        if len(self.requests) == 1:
            raise Exception(self.error)
        return {"stream": iter(self.events)}


_TEXT_RESPONSE = {
    "output": {
        "message": {"role": "assistant", "content": [{"text": "done"}]},
    },
    "stopReason": "end_turn",
    "usage": {"inputTokens": 4, "outputTokens": 2, "totalTokens": 6},
}


def _round_messages() -> list:
    return [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "hi"},
    ]


def _points_with_ttl(request) -> list:
    return [
        block
        for block in _cache_points(request)
        if block["cachePoint"].get("ttl") == "1h"
    ]


def test_converse_round_retries_with_default_ttl(monkeypatch) -> None:
    from uagent.providers.llm_bedrock_converse import bedrock_converse_chat_with_tools

    _clear_bedrock_env(monkeypatch)
    client = _RejectingConverseClient(_TEXT_RESPONSE)
    core = SimpleNamespace(
        context_tool_specs=[_spec("read_file")], _last_responses_usage=None
    )
    notices: list = []

    text, tool_calls = bedrock_converse_chat_with_tools(
        client,
        "openai.gpt-oss-120b-1:0",
        _round_messages(),
        core=core,
        on_output_config_fallback=notices.append,
    )

    assert text == "done"
    assert tool_calls == []
    assert len(client.requests) == 2
    # First attempt carries the one-hour TTL on the stable points; the
    # retry keeps cache points but drops back to the default TTL, and
    # no fallback notice is shown (caching is still active).
    assert _points_with_ttl(client.requests[0])
    assert _cache_points(client.requests[1])
    assert _points_with_ttl(client.requests[1]) == []
    assert notices == []


def test_converse_round_retries_with_default_ttl_on_native_cache_control_error(
    monkeypatch,
) -> None:
    from uagent.providers.llm_bedrock_converse import bedrock_converse_chat_with_tools

    _clear_bedrock_env(monkeypatch)
    # Older Bedrock Claude models reject the one-hour TTL through the
    # native cache_control validation, without naming cachePoint.
    client = _RejectingConverseClient(
        _TEXT_RESPONSE,
        error=(
            "ValidationException: system.0.cache_control.ttl: "
            "Extra inputs are not permitted"
        ),
    )
    core = SimpleNamespace(
        context_tool_specs=[_spec("read_file")], _last_responses_usage=None
    )
    notices: list = []

    text, tool_calls = bedrock_converse_chat_with_tools(
        client,
        "openai.gpt-oss-120b-1:0",
        _round_messages(),
        core=core,
        on_output_config_fallback=notices.append,
    )

    assert text == "done"
    assert tool_calls == []
    assert len(client.requests) == 2
    assert _points_with_ttl(client.requests[0])
    assert _cache_points(client.requests[1])
    assert _points_with_ttl(client.requests[1]) == []
    assert notices == []


def test_converse_round_retries_without_cache_points_after_ttl(monkeypatch) -> None:
    from uagent.providers.llm_bedrock_converse import bedrock_converse_chat_with_tools

    _clear_bedrock_env(monkeypatch)
    client = _RejectingConverseClient(_TEXT_RESPONSE, failures=2)
    core = SimpleNamespace(
        context_tool_specs=[_spec("read_file")], _last_responses_usage=None
    )
    notices: list = []

    text, tool_calls = bedrock_converse_chat_with_tools(
        client,
        "openai.gpt-oss-120b-1:0",
        _round_messages(),
        core=core,
        on_output_config_fallback=notices.append,
    )

    assert text == "done"
    assert tool_calls == []
    assert len(client.requests) == 3
    assert _points_with_ttl(client.requests[0])
    assert _cache_points(client.requests[1])
    assert _points_with_ttl(client.requests[1]) == []
    assert _cache_points(client.requests[2]) == []
    assert notices and "cachePoint rejected" in notices[0]


def test_converse_round_retries_on_cache_point_placement_error(monkeypatch) -> None:
    from uagent.providers.llm_bedrock_converse import bedrock_converse_chat_with_tools

    _clear_bedrock_env(monkeypatch)
    # Pin the no-record plan: this test exercises the rejection ladder,
    # and gpt-6-luna's real llmcapa record disables checkpoints, which
    # would leave the request with no cache points to reject.
    _stub_prompt_cache_record(monkeypatch, None)
    # The exact wording a real gpt-6-luna run returned for a cache
    # point placed after a toolResult block: "cache point" with a
    # space matches none of "cachepoint" / "cache_point", so the
    # rejection went unrecognised and the turn failed outright.
    client = _RejectingConverseClient(
        _TEXT_RESPONSE,
        error=(
            "An error occurred (ValidationException) when calling the "
            "ConverseStream operation: Cache point cannot be inserted "
            "after the preceding content block for this model. Please "
            "remove the invalid cache point and try again."
        ),
        failures=2,
    )
    core = SimpleNamespace(
        context_tool_specs=[_spec("read_file")], _last_responses_usage=None
    )
    notices: list = []

    text, tool_calls = bedrock_converse_chat_with_tools(
        client,
        "global.openai.gpt-6-luna",
        _round_messages(),
        core=core,
        on_output_config_fallback=notices.append,
    )

    assert text == "done"
    assert tool_calls == []
    assert len(client.requests) == 3
    assert _cache_points(client.requests[2]) == []
    assert notices and "cachePoint rejected" in notices[0]


def test_converse_round_remembers_long_ttl_rejection(monkeypatch) -> None:
    from uagent.providers.llm_bedrock_converse import bedrock_converse_chat_with_tools

    _clear_bedrock_env(monkeypatch)
    core = SimpleNamespace(
        context_tool_specs=[_spec("read_file")], _last_responses_usage=None
    )
    model = "test.model-ttl-memory"

    # First round: the one-hour TTL is rejected and the default-TTL
    # retry succeeds (two requests).
    client = _RejectingConverseClient(_TEXT_RESPONSE, failures=1)
    text, _ = bedrock_converse_chat_with_tools(
        client,
        model,
        _round_messages(),
        core=core,
        on_output_config_fallback=lambda _: None,
    )
    assert text == "done"
    assert len(client.requests) == 2

    # Second round: built at the default TTL from the start, so one
    # request suffices and it still carries cache points.
    client = _RejectingConverseClient(_TEXT_RESPONSE, failures=0)
    text, _ = bedrock_converse_chat_with_tools(
        client,
        model,
        _round_messages(),
        core=core,
        on_output_config_fallback=lambda _: None,
    )
    assert text == "done"
    assert len(client.requests) == 1
    assert _cache_points(client.requests[0])
    assert _points_with_ttl(client.requests[0]) == []

    # Another model is unaffected: its first request still uses 1h.
    client = _RejectingConverseClient(_TEXT_RESPONSE, failures=0)
    bedrock_converse_chat_with_tools(
        client,
        "test.model-ttl-other",
        _round_messages(),
        core=core,
        on_output_config_fallback=lambda _: None,
    )
    assert _points_with_ttl(client.requests[0])


def test_converse_round_remembers_cache_point_rejection(monkeypatch) -> None:
    from uagent.providers.llm_bedrock_converse import bedrock_converse_chat_with_tools

    _clear_bedrock_env(monkeypatch)
    core = SimpleNamespace(
        context_tool_specs=[_spec("read_file")], _last_responses_usage=None
    )
    model = "test.model-nocache-memory"

    # First round: both TTL variants are rejected and the no-cache
    # retry succeeds (three requests).
    client = _RejectingConverseClient(_TEXT_RESPONSE, failures=2)
    text, _ = bedrock_converse_chat_with_tools(
        client,
        model,
        _round_messages(),
        core=core,
        on_output_config_fallback=lambda _: None,
    )
    assert text == "done"
    assert len(client.requests) == 3

    # Second round: built without cache points from the start.
    client = _RejectingConverseClient(_TEXT_RESPONSE, failures=0)
    text, _ = bedrock_converse_chat_with_tools(
        client,
        model,
        _round_messages(),
        core=core,
        on_output_config_fallback=lambda _: None,
    )
    assert text == "done"
    assert len(client.requests) == 1
    assert _cache_points(client.requests[0]) == []


def test_converse_round_does_not_remember_rejection_when_fallbacks_fail(
    monkeypatch,
) -> None:
    from uagent.providers import llm_bedrock_converse
    from uagent.providers.llm_bedrock_converse import bedrock_converse_chat_with_tools

    _clear_bedrock_env(monkeypatch)
    core = SimpleNamespace(
        context_tool_specs=[_spec("read_file")], _last_responses_usage=None
    )
    model = "test.model-failed-fallback-memory"

    # Every attempt fails with the cache rejection: the round raises
    # and nothing may be remembered, because no fallback ever proved
    # that dropping cache points fixes the request.
    client = _RejectingConverseClient(_TEXT_RESPONSE, failures=99)
    with pytest.raises(Exception, match="cachePoint"):
        bedrock_converse_chat_with_tools(
            client,
            model,
            _round_messages(),
            core=core,
            on_output_config_fallback=lambda _: None,
        )
    assert len(client.requests) == 3
    assert model not in llm_bedrock_converse._MODELS_WITHOUT_LONG_CACHE_TTL
    assert model not in llm_bedrock_converse._MODELS_WITHOUT_CACHE_POINTS

    # The next round therefore still starts from the one-hour TTL.
    client = _RejectingConverseClient(_TEXT_RESPONSE, failures=0)
    text, _ = bedrock_converse_chat_with_tools(
        client,
        model,
        _round_messages(),
        core=core,
        on_output_config_fallback=lambda _: None,
    )
    assert text == "done"
    assert len(client.requests) == 1
    assert _points_with_ttl(client.requests[0])


def test_converse_round_does_not_remember_ttl_downgrade_when_retry_fails(
    monkeypatch,
) -> None:
    from uagent.providers import llm_bedrock_converse
    from uagent.providers.llm_bedrock_converse import bedrock_converse_chat_with_tools

    _clear_bedrock_env(monkeypatch)
    core = SimpleNamespace(
        context_tool_specs=[_spec("read_file")], _last_responses_usage=None
    )
    model = "test.model-failed-ttl-retry-memory"

    # The one-hour TTL is rejected, but the default-TTL retry fails
    # with an unrelated error: that error surfaces and the TTL
    # downgrade is not remembered.
    client = _SequenceRejectingConverseClient(
        _TEXT_RESPONSE, errors=[_CACHE_REJECTION, "boom: unrelated"]
    )
    with pytest.raises(Exception, match="unrelated"):
        bedrock_converse_chat_with_tools(
            client,
            model,
            _round_messages(),
            core=core,
            on_output_config_fallback=lambda _: None,
        )
    assert len(client.requests) == 2
    assert model not in llm_bedrock_converse._MODELS_WITHOUT_LONG_CACHE_TTL
    assert model not in llm_bedrock_converse._MODELS_WITHOUT_CACHE_POINTS


def test_converse_round_unrelated_extra_input_error_does_not_retry(
    monkeypatch,
) -> None:
    from uagent.providers import llm_bedrock_converse
    from uagent.providers.llm_bedrock_converse import bedrock_converse_chat_with_tools

    _clear_bedrock_env(monkeypatch)
    # "Extra inputs are not permitted" naming an unrelated field,
    # with no cache reference, is not a cache-point rejection.
    client = _RejectingConverseClient(
        _TEXT_RESPONSE,
        error=(
            "ValidationException: toolConfig.tools.0.toolSpec.name: "
            "Extra inputs are not permitted"
        ),
    )
    core = SimpleNamespace(
        context_tool_specs=[_spec("read_file")], _last_responses_usage=None
    )
    model = "test.model-extra-input-memory"

    with pytest.raises(Exception, match="Extra inputs"):
        bedrock_converse_chat_with_tools(
            client,
            model,
            _round_messages(),
            core=core,
            on_output_config_fallback=lambda _: None,
        )
    assert len(client.requests) == 1
    assert model not in llm_bedrock_converse._MODELS_WITHOUT_LONG_CACHE_TTL
    assert model not in llm_bedrock_converse._MODELS_WITHOUT_CACHE_POINTS


def test_converse_round_stream_retries_with_default_ttl(monkeypatch) -> None:
    from uagent.providers.llm_bedrock_converse import bedrock_converse_chat_with_tools

    _clear_bedrock_env(monkeypatch)
    client = _RejectingStreamClient(_tool_use_events())
    core = SimpleNamespace(
        context_tool_specs=[_spec("read_file")], _last_responses_usage=None
    )

    text, tool_calls = bedrock_converse_chat_with_tools(
        client,
        "openai.gpt-oss-120b-1:0",
        _round_messages(),
        core=core,
    )

    assert text == "Hello world"
    assert len(tool_calls) == 1
    assert len(client.requests) == 2
    assert _points_with_ttl(client.requests[0])
    assert _cache_points(client.requests[1])
    assert _points_with_ttl(client.requests[1]) == []


def test_converse_round_other_errors_do_not_retry(monkeypatch) -> None:
    from uagent.providers.llm_bedrock_converse import bedrock_converse_chat_with_tools

    _clear_bedrock_env(monkeypatch)
    client = _RejectingConverseClient(_TEXT_RESPONSE, error="boom: unrelated")
    core = SimpleNamespace(
        context_tool_specs=[_spec("read_file")], _last_responses_usage=None
    )

    with pytest.raises(Exception, match="unrelated"):
        bedrock_converse_chat_with_tools(
            client,
            "openai.gpt-oss-120b-1:0",
            _round_messages(),
            core=core,
        )
    assert len(client.requests) == 1


def test_converse_round_cache_error_without_cache_points_does_not_retry(
    monkeypatch,
) -> None:
    from uagent.providers.llm_bedrock_converse import bedrock_converse_chat_with_tools

    _clear_bedrock_env(monkeypatch)
    monkeypatch.setenv("UAGENT_BEDROCK_PROMPT_CACHE", "0")
    client = _RejectingConverseClient(_TEXT_RESPONSE)
    core = SimpleNamespace(
        context_tool_specs=[_spec("read_file")], _last_responses_usage=None
    )

    with pytest.raises(Exception, match="cachePoint"):
        bedrock_converse_chat_with_tools(
            client,
            "openai.gpt-oss-120b-1:0",
            _round_messages(),
            core=core,
        )
    assert len(client.requests) == 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))
