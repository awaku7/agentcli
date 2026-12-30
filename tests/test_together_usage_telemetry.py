"""Tests for Together AI SDK usage accounting and stream ownership."""

from __future__ import annotations

from types import SimpleNamespace

from uagent.runtime.provider_usage import together_chat_usage_to_dict


def _usage(*, cached=20, reasoning=7):
    return SimpleNamespace(
        prompt_tokens=90,
        completion_tokens=25,
        total_tokens=115,
        prompt_tokens_details=SimpleNamespace(cached_tokens=cached),
        completion_tokens_details=SimpleNamespace(reasoning_tokens=reasoning),
    )


def _expected():
    return {
        "input_tokens": 90,
        "output_tokens": 25,
        "total_tokens": 115,
        "cache_read_input_tokens": 20,
        "reasoning_output_tokens": 7,
    }


def test_together_native_sdk_exposes_extra_body_keyword() -> None:
    """Keep the real SDK call contract covered, not just permissive mocks."""
    from inspect import signature

    from together import Together

    client = Together(api_key="unit-test-placeholder")
    assert "extra_body" in signature(client.chat.completions.create).parameters


def test_together_normalizes_reported_subset_counts() -> None:
    assert together_chat_usage_to_dict(_usage()) == _expected()
    assert together_chat_usage_to_dict(
        {"prompt_tokens": 12, "completion_tokens": 5, "cached_tokens": 4}
    ) == {
        "input_tokens": 12,
        "output_tokens": 5,
        "total_tokens": 17,
        "cache_read_input_tokens": 4,
    }
    assert together_chat_usage_to_dict(
        {
            "prompt_tokens": 5,
            "completion_tokens": 0,
            "prompt_tokens_details": {"cached_tokens": 0},
            "completion_tokens_details": {"reasoning_tokens": 0},
        }
    ) == {
        "input_tokens": 5,
        "output_tokens": 0,
        "total_tokens": 5,
        "cache_read_input_tokens": 0,
        "reasoning_output_tokens": 0,
    }


def test_together_invalid_or_missing_counts_are_not_invented() -> None:
    assert together_chat_usage_to_dict(None) == {}
    assert together_chat_usage_to_dict({"completion_tokens": 2}) == {"output_tokens": 2}
    assert together_chat_usage_to_dict(
        {
            "prompt_tokens": 10,
            "completion_tokens": 4,
            "cached_tokens": 11,
            "completion_tokens_details": {"reasoning_tokens": 8},
            "total_tokens": 999,
        }
    ) == {"input_tokens": 10, "output_tokens": 4, "total_tokens": 14}
    assert (
        together_chat_usage_to_dict({"prompt_tokens": True, "completion_tokens": -3})
        == {}
    )
    assert together_chat_usage_to_dict(
        {"prompt_tokens": 10**12, "completion_tokens": 4}
    ) == {"input_tokens": 10**12, "output_tokens": 4}
