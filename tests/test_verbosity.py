"""Verbosity is an instruction about style and never limits the output."""

from __future__ import annotations

import pytest

from uagent.i18n import reset_contextvar_locale, set_contextvar_locale
from uagent.providers.openai_projection_policy import build_openai_projection
from uagent.runtime.verbosity import verbosity_instruction, with_verbosity_instruction

LOW = "Verbosity=low: be concise; avoid extra explanation unless asked."
MESSAGES = [{"role": "system", "content": "rules"}, {"role": "user", "content": "hi"}]


@pytest.fixture(autouse=True)
def _low(monkeypatch):
    token = set_contextvar_locale("en")
    monkeypatch.setenv("UAGENT_VERBOSITY", "low")
    monkeypatch.delenv("UAGENT_MAX_TOKENS", raising=False)
    yield
    reset_contextvar_locale(token)


@pytest.mark.parametrize("transport", ["responses", "chat_completions"])
def test_no_output_limit_is_sent(transport) -> None:
    options = build_openai_projection(
        provider="openai",
        model="gpt-6-luna",
        transport=transport,
        messages=MESSAGES,
        send_tools=True,
        compaction_threshold=1000,
    ).options

    assert not [key for key in options if key.startswith("max_")]
    if transport == "responses":
        assert options["text"] == {"verbosity": "low"}


@pytest.mark.parametrize(
    ("provider", "responses", "told"),
    [
        ("openai", True, False),
        ("openai", False, True),
        ("claude", False, True),
        ("vllm", True, True),
        ("perplexity", True, True),
        ("gemini", False, False),
    ],
)
def test_the_level_is_told_where_the_api_has_no_field(
    provider, responses, told
) -> None:
    sent = with_verbosity_instruction(
        MESSAGES, provider=provider, use_responses_api=responses
    )

    assert sent[0]["content"] == (f"rules\n\n{LOW}" if told else "rules")
    assert sent[1:] == MESSAGES[1:]
    assert MESSAGES[0]["content"] == "rules"


def test_it_needs_no_system_prompt_and_can_be_off(monkeypatch) -> None:
    user = MESSAGES[1:]
    sent = with_verbosity_instruction(user, provider="claude", use_responses_api=False)
    assert sent == [{"role": "system", "content": LOW}, *user]

    monkeypatch.setenv("UAGENT_VERBOSITY", "off")
    assert (
        with_verbosity_instruction(user, provider="claude", use_responses_api=False)
        is user
    )


def test_the_instruction_is_in_the_users_language() -> None:
    token = set_contextvar_locale("ja")
    try:
        text = verbosity_instruction()
    finally:
        reset_contextvar_locale(token)

    assert text.startswith("Verbosity=low: ")
    assert "簡潔に" in text
