"""Regression tests for provider-reported Z.AI SDK usage."""

from __future__ import annotations

from types import SimpleNamespace

from uagent.runtime.stream_renderer import StreamCallbacks
from uagent.runtime.provider_usage import zai_chat_usage_to_dict


def _usage(*, cached=30, reasoning=15):
    return SimpleNamespace(
        prompt_tokens=100,
        completion_tokens=35,
        total_tokens=135,
        prompt_tokens_details=SimpleNamespace(cached_tokens=cached),
        completion_tokens_details=SimpleNamespace(reasoning_tokens=reasoning),
    )


def _expected():
    return {
        "input_tokens": 100,
        "output_tokens": 35,
        "total_tokens": 135,
        "cache_read_input_tokens": 30,
        "reasoning_output_tokens": 15,
    }


def _chunk(*, content=None, usage=None):
    delta = SimpleNamespace(
        content=content,
        reasoning_content=None,
        tool_calls=[],
    )
    choices = [SimpleNamespace(delta=delta)] if content is not None else []
    return SimpleNamespace(choices=choices, usage=usage)


def _callbacks():
    return StreamCallbacks(
        on_delta=lambda _text: None,
        on_reasoning=lambda _text: None,
    )


def test_zai_normalizes_reported_cache_and_optional_reasoning_subsets() -> None:
    assert zai_chat_usage_to_dict(_usage()) == _expected()
    assert zai_chat_usage_to_dict({"prompt_tokens": 14, "completion_tokens": 5}) == {
        "input_tokens": 14,
        "output_tokens": 5,
        "total_tokens": 19,
    }
    assert zai_chat_usage_to_dict(
        {
            "prompt_tokens": 12,
            "completion_tokens": 0,
            "prompt_tokens_details": {"cached_tokens": 0},
        }
    ) == {
        "input_tokens": 12,
        "output_tokens": 0,
        "total_tokens": 12,
        "cache_read_input_tokens": 0,
    }


def test_zai_invalid_usage_is_never_fabricated() -> None:
    assert zai_chat_usage_to_dict(None) == {}
    assert zai_chat_usage_to_dict(
        {
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "prompt_tokens_details": {"cached_tokens": 11},
        }
    ) == {"output_tokens": 5}
    assert (
        zai_chat_usage_to_dict(
            {
                "prompt_tokens": True,
                "completion_tokens": 5,
                "completion_tokens_details": {"reasoning_tokens": 6},
            }
        )
        == {}
    )
    assert zai_chat_usage_to_dict(
        {
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "completion_tokens_details": {"reasoning_tokens": -1},
        }
    ) == {"input_tokens": 10}
    assert zai_chat_usage_to_dict(
        {"prompt_tokens": 10**12, "completion_tokens": 2}
    ) == {
        "input_tokens": 10**12,
        "output_tokens": 2,
    }
