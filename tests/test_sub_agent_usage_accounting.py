from __future__ import annotations

import sys
from types import SimpleNamespace

from uagent.tools.sub_agent_tool import SubAgentRunner


def _usage(prompt: int, completion: int) -> dict[str, int]:
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": prompt + completion,
    }


def test_usage_accumulates_per_model_and_in_total() -> None:
    runner = SubAgentRunner()
    runner._accumulate_usage(_usage(10, 5), provider="openai", model_name="model-a")
    runner._accumulate_usage(_usage(3, 2), provider="openai", model_name="model-a")
    runner._accumulate_usage(_usage(100, 50), provider="claude", model_name="model-b")

    assert runner.get_total_usage() == _usage(113, 57)
    by_model = runner.get_usage_by_model()
    assert by_model[("openai", "model-a")] == _usage(13, 7)
    assert by_model[("claude", "model-b")] == _usage(100, 50)

    runner.reset_usage()
    assert runner.get_total_usage() == _usage(0, 0)
    assert runner.get_usage_by_model() == {}


def test_cost_estimate_prices_each_model_at_its_own_rates(monkeypatch) -> None:
    def fake_estimate_cost(prompt, completion, model_name, provider):
        rate = 10 if model_name == "model-a" else 1
        return {"cost": (prompt + completion) * rate, "currency": "USD"}

    monkeypatch.setattr("uagent.llmcapa_util.estimate_cost", fake_estimate_cost)
    runner = SubAgentRunner()
    runner._accumulate_usage(_usage(10, 5), provider="openai", model_name="model-a")
    runner._accumulate_usage(_usage(100, 50), provider="claude", model_name="model-b")

    total = runner.get_total_cost_estimate()
    assert total == {"cost": 15 * 10 + 150 * 1, "currency": "USD"}

    only_a = runner.get_total_cost_estimate(model_name="model-a")
    assert only_a == {"cost": 15 * 10, "currency": "USD"}

    # A filter that matches no bucket must not price other models'
    # usage at the requested model's rates.
    assert runner.get_total_cost_estimate(model_name="model-unused") is None
    assert runner.get_total_cost_estimate(provider="unused-provider") is None
    assert (
        runner.get_total_cost_estimate(provider="claude", model_name="model-a") is None
    )


def test_grok_single_round_uses_the_xai_sdk_client(monkeypatch) -> None:
    """The xAI SDK client has chat.create(...).sample(), not chat.completions."""
    monkeypatch.setattr(
        "uagent.providers.llm_grok.build_xai_messages",
        lambda messages: (None, messages),
    )
    calls: list[dict] = []
    response = SimpleNamespace(
        content="ok",
        usage=SimpleNamespace(
            prompt_tokens=10,
            cached_prompt_text_tokens=4,
            completion_tokens=5,
            reasoning_tokens=3,
        ),
    )

    class _Chat:
        def create(self, *, model, messages, temperature, max_tokens=None):
            calls.append({"model": model, "messages": messages})
            return SimpleNamespace(sample=lambda: response)

    text, usage = SubAgentRunner()._call_llm_single_round(
        "grok", SimpleNamespace(chat=_Chat()), "grok-test", "sys", "user", 30
    )

    assert text == "ok"
    assert usage == {**_usage(10, 8), "cached_tokens": 4}
    assert calls == [
        {
            "model": "grok-test",
            "messages": [
                {"role": "system", "content": "sys"},
                {"role": "user", "content": "user"},
            ],
        }
    ]


def test_gemini_single_round_counts_thoughts_tokens(monkeypatch) -> None:
    class _Config:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    types_module = SimpleNamespace(
        GenerateContentConfig=_Config,
        AutomaticFunctionCallingConfig=None,
    )
    genai_module = SimpleNamespace(types=types_module)
    google_module = SimpleNamespace(genai=genai_module)
    monkeypatch.setitem(sys.modules, "google", google_module)
    monkeypatch.setitem(sys.modules, "google.genai", genai_module)
    monkeypatch.setitem(sys.modules, "google.genai.types", types_module)

    runner = SubAgentRunner()
    response = SimpleNamespace(
        text="ok",
        usage_metadata=SimpleNamespace(
            prompt_token_count=10,
            candidates_token_count=5,
            thoughts_token_count=3,
            total_token_count=18,
            cached_content_token_count=4,
        ),
    )
    client = SimpleNamespace(
        models=SimpleNamespace(generate_content=lambda **kwargs: response)
    )

    text, usage = runner._call_llm_single_round(
        "gemini", client, "gemini-test", "sys", "user", 0
    )

    assert text == "ok"
    assert usage == {
        "prompt_tokens": 10,
        "completion_tokens": 8,
        "total_tokens": 18,
        "cached_tokens": 4,
    }


def test_claude_single_round_counts_cache_tokens() -> None:
    runner = SubAgentRunner()
    response = SimpleNamespace(
        content=[SimpleNamespace(text="ok")],
        usage=SimpleNamespace(
            input_tokens=10,
            output_tokens=5,
            cache_read_input_tokens=100,
            cache_creation_input_tokens=20,
        ),
    )
    client = SimpleNamespace(messages=SimpleNamespace(create=lambda **kwargs: response))

    text, usage = runner._call_llm_single_round(
        "claude", client, "claude-test", "sys", "user", 0
    )

    assert text == "ok"
    assert usage == {
        "prompt_tokens": 130,
        "completion_tokens": 5,
        "total_tokens": 135,
        "cached_tokens": 100,
    }


def test_a_cached_part_that_is_not_reported_stays_unknown(monkeypatch) -> None:
    """The totals show "cached 0" only if a provider said so."""
    from uagent import core
    from uagent.runtime.token_ledger import TokenLedger

    reports = [
        {"prompt_tokens": 7, "completion_tokens": 1, "total_tokens": 8},
        {
            "prompt_tokens": 9,
            "completion_tokens": 1,
            "total_tokens": 10,
            "prompt_tokens_details": SimpleNamespace(cached_tokens=6),
        },
    ]
    message = SimpleNamespace(content="ok")
    client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(
                create=lambda **_kwargs: SimpleNamespace(
                    choices=[SimpleNamespace(message=message)],
                    usage=SimpleNamespace(**reports.pop(0)),
                )
            )
        )
    )
    monkeypatch.setattr(core, "token_ledger", TokenLedger(), raising=False)
    runner = SubAgentRunner()

    def ask() -> dict[str, int]:
        return runner._call_with_retry(
            "openai", client, "m", "sys", "user", 0, 0, "text"
        )[2]

    assert "cached_tokens" not in ask()
    assert core.token_ledger.usage([]).totals == {"input_tokens": 7, "output_tokens": 1}
    assert ask()["cached_tokens"] == 6
    assert core.token_ledger.usage([]).totals == {
        "input_tokens": 16,
        "cache_read_input_tokens": 6,
        "output_tokens": 2,
    }
