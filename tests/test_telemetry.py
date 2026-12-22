from __future__ import annotations

from types import SimpleNamespace

from uagent.runtime.telemetry import (
    estimate_context_components,
    reconcile_usage,
)
from uagent.runtime.provider_usage import (
    anthropic_usage_to_dict,
    gemini_usage_to_dict,
    provider_cache_usage,
    xai_usage_to_dict,
)
from uagent.providers.responses_common import responses_usage_to_dict


def test_reconcile_usage_returns_known_token_deltas_only() -> None:
    assert reconcile_usage(
        {"input_tokens": 10, "output_tokens": 2},
        {"input_tokens": 15, "output_tokens": 5, "total_tokens": 20},
    ) == {
        "input_tokens_delta": 5,
        "output_tokens_delta": 3,
        "total_tokens_delta": 20,
    }


def test_reconcile_usage_omits_unavailable_provider_fields() -> None:
    assert reconcile_usage({}, {"input_tokens": "unknown"}) == {}


def test_cache_read_usage_is_a_subset_not_a_second_input_total() -> None:
    assert provider_cache_usage(
        {"input_tokens_details": {"cached_tokens": 27}}, responses=True
    ) == {"cache_read_input_tokens": 27}
    assert provider_cache_usage(
        {"prompt_tokens_details": {"cached_tokens": 9}}, responses=False
    ) == {"cache_read_input_tokens": 9}
    assert (
        provider_cache_usage(
            {"input_tokens_details": {"cached_tokens": "unknown"}}, responses=True
        )
        == {}
    )
    assert reconcile_usage(
        None, {"input_tokens": 50, "cache_read_input_tokens": 27}
    ) == {
        "input_tokens_delta": 50,
        "cache_read_input_tokens_delta": 27,
    }


def test_responses_usage_flattens_cached_input_tokens_without_double_counting() -> None:
    usage = SimpleNamespace(
        input_tokens=100,
        output_tokens=20,
        total_tokens=120,
        input_tokens_details=SimpleNamespace(cached_tokens=35),
    )

    normalized = responses_usage_to_dict(usage)

    assert normalized["input_tokens"] == 100
    assert normalized["cache_read_input_tokens"] == 35
    assert normalized["total_tokens"] == 120
    assert reconcile_usage(None, normalized) == {
        "input_tokens_delta": 100,
        "cache_read_input_tokens_delta": 35,
        "output_tokens_delta": 20,
        "total_tokens_delta": 120,
    }

    sdk_usage = SimpleNamespace(
        model_dump=lambda: {
            "input_tokens": 100,
            "output_tokens": 20,
            "total_tokens": 120,
            "input_tokens_details": {"cached_tokens": 35},
        }
    )
    assert responses_usage_to_dict(sdk_usage)["cache_read_input_tokens"] == 35


def test_context_breakdown_does_not_expose_message_bodies() -> None:
    result = estimate_context_components(
        {
            "messages": [
                {"role": "system", "content": "PRIVATE_SYSTEM"},
                {"role": "user", "content": "PRIVATE_USER"},
                {"role": "assistant", "content": "old answer"},
            ],
            "tools": [{"type": "function", "name": "read_file"}],
        },
    )
    assert all(type(v) is int and v > 0 for v in result.values())
    assert set(result) == {
        "uag.tokens.context.instructions",
        "uag.tokens.context.messages",
        "uag.tokens.context.tools",
    }
    assert "PRIVATE_USER" not in str(result)
    assert estimate_context_components({}, provider="openai") == {}


def test_anthropic_usage_includes_cache_read_and_write_in_total_input() -> None:
    usage = SimpleNamespace(
        input_tokens=12,
        output_tokens=7,
        cache_read_input_tokens=80,
        cache_creation_input_tokens=25,
    )
    assert anthropic_usage_to_dict(usage) == {
        "input_tokens": 117,
        "output_tokens": 7,
        "total_tokens": 124,
        "cache_read_input_tokens": 80,
        "cache_write_input_tokens": 25,
    }


def test_anthropic_usage_preserves_explicit_zero_and_unreported_fields() -> None:
    assert anthropic_usage_to_dict({"input_tokens": 14, "output_tokens": 2}) == {
        "input_tokens": 14,
        "output_tokens": 2,
        "total_tokens": 16,
    }
    assert anthropic_usage_to_dict(
        {"input_tokens": 6, "cache_read_input_tokens": 0}
    ) == {"input_tokens": 6, "cache_read_input_tokens": 0}
    assert anthropic_usage_to_dict(
        {
            "input_tokens": 14,
            "output_tokens": 2,
            "cache_read_input_tokens": None,
            "cache_creation_input_tokens": None,
        }
    ) == {"input_tokens": 14, "output_tokens": 2, "total_tokens": 16}
    assert anthropic_usage_to_dict(None) == {}


def test_anthropic_usage_rejects_invalid_counts_without_fabricating_totals() -> None:
    assert (
        anthropic_usage_to_dict(
            {
                "input_tokens": 10,
                "output_tokens": True,
                "cache_read_input_tokens": -1,
                "cache_creation_input_tokens": "unknown",
            }
        )
        == {}
    )
    assert anthropic_usage_to_dict(
        {
            "input_tokens": 10,
            "output_tokens": 2,
            "cache_read_input_tokens": 10**12 + 1,
        }
    ) == {"output_tokens": 2}
    assert anthropic_usage_to_dict(
        {
            "input_tokens": 10,
            "output_tokens": 2,
            "cache_creation_input_tokens": False,
        }
    ) == {"output_tokens": 2}
    assert anthropic_usage_to_dict(
        {
            "input_tokens": 10**12,
            "cache_read_input_tokens": 1,
            "output_tokens": 2,
        }
    ) == {"output_tokens": 2}
    assert anthropic_usage_to_dict({"output_tokens": 9}) == {"output_tokens": 9}


def test_normalized_provider_cache_usage_includes_cache_write() -> None:
    usage = anthropic_usage_to_dict(
        {
            "input_tokens": 15,
            "cache_read_input_tokens": 20,
            "cache_creation_input_tokens": 30,
            "output_tokens": 4,
        }
    )
    assert provider_cache_usage(usage, responses=True) == {
        "cache_read_input_tokens": 20,
        "cache_write_input_tokens": 30,
    }
    assert reconcile_usage(None, usage) == {
        "input_tokens_delta": 65,
        "output_tokens_delta": 4,
        "total_tokens_delta": 69,
        "cache_read_input_tokens_delta": 20,
        "cache_write_input_tokens_delta": 30,
    }


def test_gemini_usage_counts_cached_prompt_only_once() -> None:
    usage = SimpleNamespace(
        prompt_token_count=100,
        tool_use_prompt_token_count=12,
        candidates_token_count=20,
        thoughts_token_count=30,
        cached_content_token_count=75,
        total_token_count=162,
    )
    assert gemini_usage_to_dict(usage) == {
        "input_tokens": 112,
        "output_tokens": 50,
        "total_tokens": 162,
        "cache_read_input_tokens": 75,
        "reasoning_output_tokens": 30,
    }


def test_vertex_usage_preserves_missing_fields_without_inventing_zeroes() -> None:
    assert gemini_usage_to_dict(
        {"prompt_token_count": 14, "candidates_token_count": 4}
    ) == {"input_tokens": 14, "output_tokens": 4, "total_tokens": 18}
    assert gemini_usage_to_dict(
        {"prompt_token_count": 14, "cached_content_token_count": 0}
    ) == {"input_tokens": 14, "cache_read_input_tokens": 0}
    assert gemini_usage_to_dict(None) == {}


def test_gemini_usage_rejects_invalid_components_independently() -> None:
    assert gemini_usage_to_dict(
        {
            "prompt_token_count": 50,
            "tool_use_prompt_token_count": "invalid",
            "candidates_token_count": 10,
        }
    ) == {"output_tokens": 10}
    assert gemini_usage_to_dict(
        {
            "prompt_token_count": 30,
            "cached_content_token_count": 40,
            "candidates_token_count": 4,
        }
    ) == {"output_tokens": 4}
    assert gemini_usage_to_dict(
        {
            "prompt_token_count": 30,
            "tool_use_prompt_token_count": 20,
            "cached_content_token_count": 40,
            "candidates_token_count": 4,
        }
    ) == {"output_tokens": 4}
    assert gemini_usage_to_dict(
        {
            "prompt_token_count": 20,
            "candidates_token_count": 10,
            "thoughts_token_count": -1,
        }
    ) == {"input_tokens": 20}
    assert gemini_usage_to_dict(
        {"prompt_token_count": True, "candidates_token_count": 5}
    ) == {"output_tokens": 5}
    assert (
        gemini_usage_to_dict(
            {"prompt_token_count": 10**12, "tool_use_prompt_token_count": 1}
        )
        == {}
    )
    assert gemini_usage_to_dict(
        {"prompt_token_count": 7, "total_token_count": 10000}
    ) == {"input_tokens": 7}


def test_gemini_reasoning_and_cache_are_non_additive_subsets() -> None:
    usage = gemini_usage_to_dict(
        {
            "prompt_token_count": 100,
            "cached_content_token_count": 30,
            "candidates_token_count": 5,
            "thoughts_token_count": 15,
        }
    )
    assert provider_cache_usage(usage, responses=True) == {
        "cache_read_input_tokens": 30
    }
    assert reconcile_usage(None, usage) == {
        "input_tokens_delta": 100,
        "output_tokens_delta": 20,
        "total_tokens_delta": 120,
        "cache_read_input_tokens_delta": 30,
        "reasoning_output_tokens_delta": 15,
    }


def test_xai_native_usage_adds_reasoning_without_double_counting_cache() -> None:
    usage = SimpleNamespace(
        prompt_tokens=110,
        prompt_text_tokens=100,
        prompt_image_tokens=10,
        cached_prompt_text_tokens=40,
        completion_tokens=12,
        reasoning_tokens=23,
        total_tokens=145,
    )
    assert xai_usage_to_dict(usage) == {
        "input_tokens": 110,
        "cache_read_input_tokens": 40,
        "output_tokens": 35,
        "reasoning_output_tokens": 23,
        "total_tokens": 145,
    }


def test_xai_native_usage_preserves_absence_and_valid_zeroes() -> None:
    assert xai_usage_to_dict(None) == {}
    assert xai_usage_to_dict({"prompt_tokens": 14}) == {"input_tokens": 14}
    assert xai_usage_to_dict({"completion_tokens": 3}) == {"output_tokens": 3}
    assert xai_usage_to_dict(
        {
            "prompt_tokens": 15,
            "cached_prompt_text_tokens": 0,
            "completion_tokens": 4,
            "reasoning_tokens": 0,
        }
    ) == {
        "input_tokens": 15,
        "cache_read_input_tokens": 0,
        "output_tokens": 4,
        "reasoning_output_tokens": 0,
        "total_tokens": 19,
    }


def test_xai_native_usage_rejects_malformed_components_independently() -> None:
    assert xai_usage_to_dict(
        {
            "prompt_tokens": 30,
            "cached_prompt_text_tokens": 40,
            "completion_tokens": 4,
        }
    ) == {"output_tokens": 4}
    assert (
        xai_usage_to_dict(
            {
                "prompt_tokens": True,
                "completion_tokens": 4,
                "reasoning_tokens": -1,
            }
        )
        == {}
    )
    assert xai_usage_to_dict(
        {
            "prompt_tokens": 20,
            "completion_tokens": 4,
            "reasoning_tokens": "invalid",
        }
    ) == {"input_tokens": 20}
    assert xai_usage_to_dict(
        {
            "prompt_tokens": 10**12,
            "completion_tokens": 1,
            "reasoning_tokens": 1,
        }
    ) == {"input_tokens": 10**12, "output_tokens": 2, "reasoning_output_tokens": 1}
    assert (
        xai_usage_to_dict(
            {"prompt_tokens": 10**12, "cached_prompt_text_tokens": 10**12 + 1}
        )
        == {}
    )
    assert xai_usage_to_dict({"completion_tokens": 10**12, "reasoning_tokens": 1}) == {}
