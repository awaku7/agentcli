"""Novita usage telemetry and stream ownership regression tests."""

from __future__ import annotations

from types import SimpleNamespace

from uagent.runtime.provider_usage import novita_chat_usage_to_dict


def _usage():
    return SimpleNamespace(
        prompt_tokens=90,
        completion_tokens=25,
        total_tokens=115,
        prompt_tokens_details=SimpleNamespace(cached_tokens=20, cache_write_tokens=10),
        completion_tokens_details=SimpleNamespace(reasoning_tokens=7),
    )


def _expected():
    return {
        "input_tokens": 90,
        "output_tokens": 25,
        "total_tokens": 115,
        "cache_read_input_tokens": 20,
        "cache_write_input_tokens": 10,
        "reasoning_output_tokens": 7,
    }


def test_novita_native_openai_sdk_accepts_stream_options() -> None:
    from inspect import signature

    from openai.resources.chat.completions import Completions

    assert "stream_options" in signature(Completions.create).parameters


def test_novita_measured_counts_and_subsets() -> None:
    assert novita_chat_usage_to_dict(_usage()) == _expected()
    assert novita_chat_usage_to_dict({"prompt_tokens": 12, "completion_tokens": 5}) == {
        "input_tokens": 12,
        "output_tokens": 5,
        "total_tokens": 17,
    }
    assert novita_chat_usage_to_dict(
        {
            "prompt_tokens": 4,
            "completion_tokens": 0,
            "prompt_tokens_details": {
                "cached_tokens": 0,
                "cache_write_tokens": 0,
            },
            "completion_tokens_details": {"reasoning_tokens": 0},
        }
    ) == {
        "input_tokens": 4,
        "output_tokens": 0,
        "total_tokens": 4,
        "cache_read_input_tokens": 0,
        "cache_write_input_tokens": 0,
        "reasoning_output_tokens": 0,
    }


def test_novita_missing_invalid_and_inconsistent_values() -> None:
    assert novita_chat_usage_to_dict(None) == {}
    assert novita_chat_usage_to_dict({"completion_tokens": 3}) == {"output_tokens": 3}
    assert novita_chat_usage_to_dict(
        {
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "total_tokens": 999,
            "prompt_tokens_details": {
                "cached_tokens": 11,
                "cache_write_tokens": 20,
            },
            "completion_tokens_details": {"reasoning_tokens": 6},
        }
    ) == {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}
    assert (
        novita_chat_usage_to_dict({"prompt_tokens": True, "completion_tokens": -1})
        == {}
    )
    assert novita_chat_usage_to_dict(
        {"prompt_tokens": 10**12, "completion_tokens": 2}
    ) == {"input_tokens": 10**12, "output_tokens": 2}
