"""One place that turns provider-reported usage into UAG's usage keys.

Every provider names its counts differently and disagrees on what they
include. The functions here return the same keys for all of them:

- ``input_tokens``: the whole input, cached parts included
- ``cache_read_input_tokens`` / ``cache_write_input_tokens``: subsets of it
- ``output_tokens``: the whole output, reasoning included
- ``reasoning_output_tokens``: subset of it
- ``total_tokens``: input plus output
- ``context_tokens``: only when the counts above add up several model calls or
  orchestration work. This is the last call's prompt plus its answer, which is
  what fills the context window after the response.

Counts are only ever read, never estimated: an absent or implausible count
stays absent.
"""

from __future__ import annotations

from typing import Any, Mapping

_MAX_TOKENS = 10**12

# Where a provider reports each count. A tuple is a path into nested details;
# a list holds alternatives, first present wins.
_CHAT = {
    "input": "prompt_tokens",
    "output": "completion_tokens",
    "cached": ("prompt_tokens_details", "cached_tokens"),
    "reasoning": ("completion_tokens_details", "reasoning_tokens"),
}
_RESPONSES = {
    "input": "input_tokens",
    "output": "output_tokens",
    "cached": ("input_tokens_details", "cached_tokens"),
    "written": ("input_tokens_details", "cache_write_tokens"),
    "reasoning": ("output_tokens_details", "reasoning_tokens"),
}
_TOP_LEVEL_CACHED = ["cached_tokens", _CHAT["cached"]]
_CHAT_CACHE_WRITE = ("prompt_tokens_details", "cache_write_tokens")


def usage_field(value: Any, name: str) -> Any:
    return value.get(name) if isinstance(value, Mapping) else getattr(value, name, None)


def _valid(value: Any) -> bool:
    return type(value) is int and 0 <= value <= _MAX_TOKENS


def _read(usage: Any, where: Any) -> Any:
    if where is None:
        return None
    if isinstance(where, list):
        for candidate in where:
            value = _read(usage, candidate)
            if value is not None:
                return value
        return None
    for name in (where,) if isinstance(where, str) else where:
        usage = usage_field(usage, name)
    return usage


def _add_total(result: dict[str, int]) -> dict[str, int]:
    if "input_tokens" in result and "output_tokens" in result:
        total = result["input_tokens"] + result["output_tokens"]
        if total <= _MAX_TOKENS:
            result["total_tokens"] = total
    return result


def _inclusive_usage(
    usage: Any, shape: Mapping[str, Any], *, strict: bool = False
) -> dict[str, int]:
    """Read totals that already include their cached and reasoning parts.

    A part that is malformed or larger than its total is dropped; with
    ``strict`` it discredits the total too.
    """
    if usage is None:
        return {}
    result: dict[str, int] = {}
    for total_key, source, parts in (
        (
            "input_tokens",
            "input",
            (
                ("cache_read_input_tokens", "cached"),
                ("cache_write_input_tokens", "written"),
            ),
        ),
        ("output_tokens", "output", (("reasoning_output_tokens", "reasoning"),)),
    ):
        total = _read(usage, shape[source])
        if not _valid(total):
            continue
        reported = {key: _read(usage, shape.get(part)) for key, part in parts}
        plausible = {
            key: value
            for key, value in reported.items()
            if _valid(value) and value <= total
        }
        if strict and any(
            value is not None and key not in plausible
            for key, value in reported.items()
        ):
            continue
        result[total_key] = total
        result.update(plausible)
    return _add_total(result)


# -- OpenAI-compatible Chat Completions and Responses ------------------------


def deepseek_chat_usage_to_dict(usage: Any) -> dict[str, int]:
    """DeepSeek Chat: cache hits also come as a top-level hit/miss pair."""
    hit = usage_field(usage, "prompt_cache_hit_tokens")
    miss = usage_field(usage, "prompt_cache_miss_tokens")
    details = _read(usage, _CHAT["cached"])
    result = _inclusive_usage(
        usage,
        {**_CHAT, "cached": ["prompt_cache_hit_tokens", _CHAT["cached"]]},
        strict=True,
    )
    prompt = result.get("input_tokens")
    if prompt is not None:
        cached = result.get("cache_read_input_tokens")
        if (
            (miss is not None and not (_valid(miss) and miss <= prompt))
            or (hit is not None and details is not None and hit != details)
            or (cached is not None and miss is not None and cached + miss != prompt)
        ):
            for key in ("input_tokens", "cache_read_input_tokens", "total_tokens"):
                result.pop(key, None)
    return result


def zai_chat_usage_to_dict(usage: Any) -> dict[str, int]:
    return _inclusive_usage(usage, _CHAT, strict=True)


def together_chat_usage_to_dict(usage: Any) -> dict[str, int]:
    """Together: cached tokens may sit in the details or at the top level."""
    return _inclusive_usage(
        usage, {**_CHAT, "cached": [_CHAT["cached"], "cached_tokens"]}
    )


def moonshot_chat_usage_to_dict(usage: Any) -> dict[str, int]:
    return _inclusive_usage(usage, {**_CHAT, "cached": _TOP_LEVEL_CACHED})


def novita_chat_usage_to_dict(usage: Any) -> dict[str, int]:
    return _inclusive_usage(usage, {**_CHAT, "written": _CHAT_CACHE_WRITE})


def openrouter_usage_to_dict(usage: Any, *, responses: bool) -> dict[str, int]:
    return _inclusive_usage(
        usage, _RESPONSES if responses else {**_CHAT, "written": _CHAT_CACHE_WRITE}
    )


def vllm_usage_to_dict(usage: Any, *, responses: bool) -> dict[str, int]:
    """vLLM: cache and reasoning details vary by version and startup flags."""
    written = ("prompt_tokens_details", "created_cache_tokens")
    return _inclusive_usage(
        usage, _RESPONSES if responses else {**_CHAT, "written": written}
    )


def sakana_responses_usage_to_dict(usage: Any) -> dict[str, int]:
    """Sakana: orchestration tokens are reported outside input/output.

    They are added only when every component is present and reconciles
    exactly with the provider's total; otherwise the raw counts stand.
    """
    if usage is None:
        return {}
    result = _inclusive_usage(
        usage, {key: _RESPONSES[key] for key in ("input", "output", "cached")}
    )
    total = usage_field(usage, "total_tokens")
    result.pop("total_tokens", None)
    if _valid(total):
        result["total_tokens"] = total
    more_input = _read(usage, ("input_tokens_details", "orchestration_input_tokens"))
    more_output = _read(usage, ("output_tokens_details", "orchestration_output_tokens"))
    prompt, completion = result.get("input_tokens"), result.get("output_tokens")
    if (
        prompt is None
        or completion is None
        or not (_valid(total) and _valid(more_input) and _valid(more_output))
        or prompt + more_input + completion + more_output != total
    ):
        return result
    result["input_tokens"] = prompt + more_input
    result["output_tokens"] = completion + more_output
    if more_input or more_output:
        result["context_tokens"] = prompt + completion
    more_cached = _read(
        usage, ("input_tokens_details", "orchestration_input_cached_tokens")
    )
    if _valid(more_cached) and more_cached <= more_input:
        result["cache_read_input_tokens"] = (
            result.get("cache_read_input_tokens", 0) + more_cached
        )
    return result


def provider_cache_usage(usage: Any, *, responses: bool) -> dict[str, int]:
    """Read cache subset counts from a generic OpenAI-style usage object."""
    result: dict[str, int] = {}
    for key in ("cache_read_input_tokens", "cache_write_input_tokens"):
        value = usage_field(usage, key)
        if _valid(value):
            result[key] = value
    cached = _read(usage, (_RESPONSES if responses else _CHAT)["cached"])
    if "cache_read_input_tokens" not in result and _valid(cached):
        result["cache_read_input_tokens"] = cached
    return result


def openai_compatible_usage_to_dict(
    usage: Any, *, responses: bool, provider: str = ""
) -> dict[str, int]:
    """Read one request's usage from any OpenAI-compatible provider."""
    if provider in {"deepseek", "mimo"} and not responses:
        return deepseek_chat_usage_to_dict(usage)
    if provider == "vllm":
        return vllm_usage_to_dict(usage, responses=responses)
    if provider == "openrouter":
        return openrouter_usage_to_dict(usage, responses=responses)
    if provider == "moonshot" and not responses:
        return moonshot_chat_usage_to_dict(usage)
    if provider == "sakana" and responses:
        return sakana_responses_usage_to_dict(usage)
    if provider == "novita" and not responses:
        return novita_chat_usage_to_dict(usage)
    if provider == "together" and not responses:
        return together_chat_usage_to_dict(usage)
    if provider == "zai" and not responses:
        return zai_chat_usage_to_dict(usage)
    shape = _RESPONSES if responses else _CHAT
    result: dict[str, int] = {}
    for target, source in (
        ("input_tokens", shape["input"]),
        ("output_tokens", shape["output"]),
        ("total_tokens", "total_tokens"),
        ("context_tokens", "context_tokens"),
    ):
        value = usage_field(usage, source)
        if _valid(value):
            result[target] = value
    result.update(provider_cache_usage(usage, responses=responses))
    parts = _inclusive_usage(usage, shape)
    if "reasoning_output_tokens" in parts:
        result["reasoning_output_tokens"] = parts["reasoning_output_tokens"]
    if responses and provider == "perplexity" and "cache_write_input_tokens" in parts:
        result["cache_write_input_tokens"] = parts["cache_write_input_tokens"]
    if (
        responses
        and provider == "deepseek"
        and result.get("cache_read_input_tokens", 0)
        > result.get("input_tokens", _MAX_TOKENS)
    ):
        del result["cache_read_input_tokens"]
    return result


# -- Providers with their own counting rules ---------------------------------


def _claude_input(usage: Any) -> tuple[int | None, dict[str, int]]:
    """Claude: uncached input, cache reads and cache writes are disjoint."""
    parts: dict[str, int] = {}
    for name in (
        "input_tokens",
        "cache_read_input_tokens",
        "cache_creation_input_tokens",
    ):
        value = usage_field(usage, name)
        if value is None:
            continue
        if not _valid(value):
            # A malformed part cannot silently count as zero in the total.
            return None, {}
        parts[name] = value
    if "input_tokens" not in parts or sum(parts.values()) > _MAX_TOKENS:
        return None, {}
    return sum(parts.values()), parts


def anthropic_usage_to_dict(usage: Any) -> dict[str, int]:
    """Normalize Claude usage; missing cache fields remain unreported.

    When server-side tools (tool search, web search) make the model run
    several times inside one response, the top-level counts add those runs
    up. ``usage.iterations`` lists them, and the last model run is what
    actually fills the context window.
    """
    if usage is None:
        return {}
    result: dict[str, int] = {}
    output = usage_field(usage, "output_tokens")
    if _valid(output):
        result["output_tokens"] = output
    total_input, parts = _claude_input(usage)
    if total_input is not None:
        result["input_tokens"] = total_input
        for source, target in (
            ("cache_read_input_tokens", "cache_read_input_tokens"),
            ("cache_creation_input_tokens", "cache_write_input_tokens"),
        ):
            if source in parts:
                result[target] = parts[source]
    iterations = usage_field(usage, "iterations")
    if isinstance(iterations, (list, tuple)):
        for item in reversed(iterations):
            if usage_field(item, "type") not in (None, "message"):
                continue
            context, _parts = _claude_input(item)
            answer = usage_field(item, "output_tokens")
            if context is not None and _valid(answer):
                result["context_tokens"] = context + answer
            break
    return _add_total(result)


def gemini_usage_to_dict(usage: Any) -> dict[str, int]:
    """Gemini/Vertex: cache is inside the prompt; tool use and thoughts are not."""
    if usage is None:
        return {}
    prompt = usage_field(usage, "prompt_token_count")
    tool_use = usage_field(usage, "tool_use_prompt_token_count")
    cache = usage_field(usage, "cached_content_token_count")
    candidates = usage_field(usage, "candidates_token_count")
    thoughts = usage_field(usage, "thoughts_token_count")
    result: dict[str, int] = {}
    if (
        _valid(prompt)
        and (tool_use is None or _valid(tool_use))
        and (cache is None or (_valid(cache) and cache <= prompt))
        and _valid(prompt + (tool_use or 0))
    ):
        result["input_tokens"] = prompt + (tool_use or 0)
        if cache is not None:
            result["cache_read_input_tokens"] = cache
    if (
        _valid(candidates)
        and (thoughts is None or _valid(thoughts))
        and _valid(candidates + (thoughts or 0))
    ):
        result["output_tokens"] = candidates + (thoughts or 0)
        if thoughts is not None:
            result["reasoning_output_tokens"] = thoughts
    return _add_total(result)


def gemini_interactions_usage_to_dict(usage: Any) -> dict[str, int]:
    """Gemini Interactions: every count is reported under its own total."""
    result: dict[str, int] = {}
    for target, source in (
        ("input_tokens", "total_input_tokens"),
        ("output_tokens", "total_output_tokens"),
        ("total_tokens", "total_tokens"),
        ("cache_read_input_tokens", "total_cached_tokens"),
        ("reasoning_output_tokens", "total_thought_tokens"),
    ):
        value = usage_field(usage, source)
        if isinstance(value, (int, float)) and value >= 0:
            result[target] = int(value)
    return result


def xai_usage_to_dict(usage: Any) -> dict[str, int]:
    """Native xAI gRPC: completion_tokens excludes reasoning_tokens."""
    if usage is None:
        return {}
    prompt = usage_field(usage, "prompt_tokens")
    cached = usage_field(usage, "cached_prompt_text_tokens")
    completion = usage_field(usage, "completion_tokens")
    reasoning = usage_field(usage, "reasoning_tokens")
    result: dict[str, int] = {}
    if _valid(prompt) and (cached is None or (_valid(cached) and cached <= prompt)):
        result["input_tokens"] = prompt
        if cached is not None:
            result["cache_read_input_tokens"] = cached
    if (
        _valid(completion)
        and (reasoning is None or _valid(reasoning))
        and _valid(completion + (reasoning or 0))
    ):
        result["output_tokens"] = completion + (reasoning or 0)
        if reasoning is not None:
            result["reasoning_output_tokens"] = reasoning
    return _add_total(result)


def converse_usage_to_dict(usage: Any) -> dict[str, int]:
    """Bedrock Converse: ``inputTokens`` is only the uncached part."""
    if not isinstance(usage, dict):
        return {}
    result: dict[str, int] = {}
    for target, source in (
        ("cache_read_input_tokens", "cacheReadInputTokens"),
        ("cache_write_input_tokens", "cacheWriteInputTokens"),
        ("output_tokens", "outputTokens"),
    ):
        if isinstance(usage.get(source), int):
            result[target] = usage[source]
    if isinstance(usage.get("inputTokens"), int):
        result["input_tokens"] = (
            usage["inputTokens"]
            + result.get("cache_read_input_tokens", 0)
            + result.get("cache_write_input_tokens", 0)
        )
    if isinstance(usage.get("totalTokens"), int):
        result["total_tokens"] = usage["totalTokens"]
    elif "input_tokens" in result and "output_tokens" in result:
        result["total_tokens"] = result["input_tokens"] + result["output_tokens"]
    return result


# -- Combining requests ------------------------------------------------------


def context_after_response(usage: Mapping[str, Any]) -> int | None:
    """Context size once a response was added, from its normalized usage.

    The answer becomes input next time; its reasoning does not.
    """
    if _valid(usage.get("context_tokens")):
        return usage["context_tokens"]
    prompt = usage.get("input_tokens")
    if not _valid(prompt):
        return None
    counts = [
        value if _valid(value := usage.get(key)) else 0
        for key in ("output_tokens", "reasoning_output_tokens")
    ]
    return prompt + max(0, counts[0] - counts[1])


def add_side_request_usage(
    usage: dict[str, Any], extra: Mapping[str, Any] | None
) -> dict[str, Any]:
    """Add a compaction request's usage to the turn it was made for.

    It is billed like any other request, but neither its prompt nor its
    summary adds to the turn's context, so the turn's own size is kept.
    """
    if not extra:
        return usage
    merged = dict(usage)
    if "input_tokens" in usage:
        merged.setdefault("context_tokens", context_after_response(usage))
    for key, value in extra.items():
        if type(value) is int and key != "context_tokens":
            merged[key] = int(merged.get(key, 0) or 0) + value
    return merged


__all__ = [
    "add_side_request_usage",
    "anthropic_usage_to_dict",
    "context_after_response",
    "converse_usage_to_dict",
    "deepseek_chat_usage_to_dict",
    "gemini_interactions_usage_to_dict",
    "gemini_usage_to_dict",
    "moonshot_chat_usage_to_dict",
    "novita_chat_usage_to_dict",
    "openai_compatible_usage_to_dict",
    "openrouter_usage_to_dict",
    "provider_cache_usage",
    "sakana_responses_usage_to_dict",
    "together_chat_usage_to_dict",
    "usage_field",
    "vllm_usage_to_dict",
    "xai_usage_to_dict",
    "zai_chat_usage_to_dict",
]
