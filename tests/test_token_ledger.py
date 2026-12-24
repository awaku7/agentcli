"""The status line and ``:tokens`` share one ledger of measured usage."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import uagent.core as core
from uagent import llm_message_helpers
from uagent.core_impl import display
from uagent.providers.responses_common import responses_usage_to_dict
from uagent.runtime.provider_usage import (
    add_side_request_usage,
    anthropic_usage_to_dict,
    openai_compatible_usage_to_dict,
)
from uagent.runtime.token_ledger import TokenLedger, estimate_added_tokens
from uagent.util_cmd_session import _handle_cmd_tokens

MODEL = "model-a"


def _history(*replies: str) -> list[dict]:
    messages: list[dict] = [{"role": "system", "content": "s"}]
    for reply in replies:
        messages.append({"role": "user", "content": "q"})
        messages.append({"role": "assistant", "content": reply})
    return messages


def _usage(**counts: int) -> dict:
    return {"input_tokens": 1000, "output_tokens": 50, **counts}


def test_measured_context_is_shown_without_an_estimate_mark():
    ledger = TokenLedger()
    messages = _history("a")
    ledger.record(
        _usage(cache_read_input_tokens=800), messages, model=MODEL, session_id="s"
    )

    full, narrow = ledger.lines(messages, model=MODEL, session_id="s", window=200_000)

    # Cached input still fills the window, so it is part of the context.
    assert full == "ctx 1,050/200k (1%) | Session: in 1,000 / cached 800 / out 50"
    assert narrow == "ctx 1,050/200k (1%)"


def test_only_added_messages_are_estimated_until_the_next_response():
    ledger = TokenLedger()
    messages = _history("a")
    ledger.record(_usage(), messages, model=MODEL)
    added = {"role": "tool", "tool_call_id": "c", "content": "x" * 1000}
    messages.append(added)

    size = ledger.context(messages, model=MODEL)
    assert size.tokens == 1050 + estimate_added_tokens([added])
    assert size.measured is False
    assert ledger.lines(messages, model=MODEL)[0].startswith("ctx ~1,")

    messages.append({"role": "assistant", "content": "b"})
    ledger.record(_usage(input_tokens=1400), messages, model=MODEL)
    assert ledger.context(messages, model=MODEL).tokens == 1450


def test_session_totals_add_up_while_the_context_does_not():
    ledger = TokenLedger()
    for reply in ("a", "b"):
        messages = _history(reply)
        ledger.record(_usage(), messages, model=MODEL, session_id="s")
    full, _narrow = ledger.lines(messages, model=MODEL, session_id="s")
    assert full == "ctx 1,050 | Session: in 2,000 / out 100"

    ledger.record(_usage(), messages, model=MODEL, session_id="other")
    full, _narrow = ledger.lines(messages, model=MODEL, session_id="other")
    assert "Session: in 1,000 / out 50" in full


def test_reasoning_does_not_stay_in_the_context():
    ledger = TokenLedger()
    messages = _history("a")
    ledger.record(_usage(reasoning_output_tokens=40), messages, model=MODEL)
    assert ledger.context(messages, model=MODEL).tokens == 1010


@pytest.mark.parametrize("responses", [False, True])
def test_openai_reasoning_is_left_out_of_the_context(responses):
    # Reported inside the output by both OpenAI-compatible APIs.
    names = (
        ("input_tokens", "output_tokens", "output_tokens_details")
        if responses
        else ("prompt_tokens", "completion_tokens", "completion_tokens_details")
    )
    raw = dict(zip(names, (100, 8_000, {"reasoning_tokens": 7_900})))
    converted = [
        openai_compatible_usage_to_dict(raw, responses=responses, provider="openai")
    ]
    if responses:
        converted.append(responses_usage_to_dict(SimpleNamespace(**raw)))
    for usage in converted:
        ledger = TokenLedger()
        messages = _history("a")
        ledger.record(usage, messages, model=MODEL)
        full, _narrow = ledger.lines(messages, model=MODEL)
        assert full == "ctx 200 | Session: in 100 / out 8,000"


@pytest.mark.parametrize("change", ["model", "session", "compressed", "replaced"])
def test_balance_is_dropped_when_it_no_longer_describes_the_history(change):
    ledger = TokenLedger()
    messages = _history("a", "b")
    ledger.record(_usage(), messages, model=MODEL, session_id="s")
    query = {"model": MODEL, "session_id": "s"}
    if change == "model":
        query["model"] = "model-b"
    elif change == "session":
        query["session_id"] = "other"
    elif change == "compressed":
        messages = [messages[0], *messages[-2:]]
    else:
        messages = _history("a", "b")
    assert ledger.context(messages, **query) is None
    assert ledger.lines(messages, **query, estimate=lambda: 7)[0].startswith("ctx ~7")


def test_claude_tool_search_uses_the_last_model_run_as_the_context():
    # Server-side tools run the model several times in one response and the
    # top-level counts add those runs up.
    usage = anthropic_usage_to_dict(
        {
            "input_tokens": 300,
            "cache_read_input_tokens": 9_000,
            "output_tokens": 60,
            "iterations": [
                {
                    "type": "message",
                    "input_tokens": 100,
                    "cache_read_input_tokens": 4_000,
                    "output_tokens": 40,
                },
                {
                    "type": "message",
                    "input_tokens": 200,
                    "cache_read_input_tokens": 5_000,
                    "output_tokens": 20,
                },
            ],
        }
    )
    assert usage["input_tokens"] == 9_300
    assert usage["context_tokens"] == 5_220

    ledger = TokenLedger()
    messages = _history("a")
    ledger.record(usage, messages, model=MODEL)
    full, _narrow = ledger.lines(messages, model=MODEL)
    assert full == "ctx 5,220 | Session: in 9,300 / cached 9,000 / out 60"


@pytest.mark.parametrize("where", ["message", "output_items"])
def test_hosted_tools_without_a_breakdown_keep_the_older_balance(where):
    ledger = TokenLedger()
    messages = _history("a")
    ledger.record(_usage(), messages, model=MODEL)
    hosted = [{"type": "tool_search_call", "execution": "server"}]
    messages += _history("b")[1:]
    if where == "message":
        messages[-1]["_responses_output_items"] = hosted
    ledger.record(
        _usage(input_tokens=5000),
        messages,
        model=MODEL,
        output_items=hosted if where == "output_items" else None,
    )
    size = ledger.context(messages, model=MODEL)
    assert size.measured is False
    assert 1050 < size.tokens < 1200


def test_client_executed_tool_search_is_a_normal_response():
    ledger = TokenLedger()
    messages = _history("a")
    ledger.record(
        _usage(),
        messages,
        model=MODEL,
        output_items=[{"type": "tool_search_call", "execution": "client"}],
    )
    assert ledger.context(messages, model=MODEL).measured is True


def test_compaction_requests_do_not_grow_the_context():
    usage = add_side_request_usage(
        {"input_tokens": 100, "output_tokens": 10},
        {"input_tokens": 5_000, "output_tokens": 200},
    )
    ledger = TokenLedger()
    messages = _history("a")
    ledger.record(usage, messages, model=MODEL)
    full, _narrow = ledger.lines(messages, model=MODEL)
    assert full == "ctx 110 | Session: in 5,100 / out 210"


@pytest.mark.parametrize(
    "part",
    [
        {"image_url": {"url": "data:image/png;base64," + "A" * 400_000}},
        {"source": {"type": "base64", "data": "A" * 400_000}},
    ],
)
def test_image_data_is_not_counted_as_text(part):
    assert estimate_added_tokens([{"content": [part]}]) < 2_000


@pytest.mark.parametrize("text", ["hello world " * 10_000, "a" * 120_000])
def test_long_plain_text_is_not_mistaken_for_an_image(text):
    assert estimate_added_tokens([{"role": "tool", "content": text}]) > 30_000


@pytest.fixture
def cli(monkeypatch):
    shown: list[tuple[str, ...]] = []
    view = SimpleNamespace(set_usage_text=lambda *lines: shown.append(lines))
    monkeypatch.setattr(display, "_active_console_view", lambda: view)
    monkeypatch.setattr(core, "token_ledger", TokenLedger(), raising=False)
    monkeypatch.setattr(core, "_session_store_active_id", "session", raising=False)
    monkeypatch.setattr(core, "_last_responses_output_items", None, raising=False)
    monkeypatch.setattr(
        "uagent.llmcapa_util.get_context_window", lambda *_args: 200_000
    )
    monkeypatch.delenv("UAGENT_SHOW_USAGE", raising=False)
    return shown


def test_tokens_command_prints_the_status_line(cli, capsys):
    messages = _history("a")
    assert display.record_token_usage(_usage(), messages, model=MODEL) is True
    _handle_cmd_tokens(messages, core=core, depname=MODEL)

    printed = capsys.readouterr().out.strip()
    assert printed == "ctx 1,050/200k (1%) | Session: in 1,000 / out 50"
    assert [lines[0] for lines in cli] == [printed, printed]


def test_missing_usage_keeps_the_totals(cli):
    messages = _history("a")
    display.record_token_usage(_usage(), messages, model=MODEL)
    messages.append({"role": "user", "content": "next"})
    display.record_token_usage(None, messages, model=MODEL)
    assert cli[-1][0].startswith("ctx ~1,")
    assert "Session: in 1,000 / out 50" in cli[-1][0]


def test_a_tool_loop_shows_the_reported_size(cli):
    messages = [{"role": "user", "content": "go"}]
    for call, size in enumerate((1_000, 3_000)):
        messages += [
            {"role": "assistant", "content": "", "tool_calls": [{"id": f"c{call}"}]},
            {"role": "tool", "tool_call_id": f"c{call}", "content": "x" * 5_000},
        ]
        display.record_token_usage(_usage(input_tokens=size), messages, model=MODEL)
    assert [lines[0].split("/")[0] for lines in cli] == ["ctx 1,050", "ctx 3,050"]

    # A turn that stops here has tool results no response has counted yet.
    display.record_token_usage(None, messages, model=MODEL)
    assert cli[-1][0].startswith("ctx ~4,5")


def test_status_line_can_be_hidden_but_tokens_still_answers(cli, monkeypatch, capsys):
    monkeypatch.setenv("UAGENT_SHOW_USAGE", "0")
    messages = _history("a")
    assert display.record_token_usage(_usage(), messages, model=MODEL) is False
    _handle_cmd_tokens(messages, core=core, depname=MODEL)
    assert set(cli) == {("",)}
    assert capsys.readouterr().out.startswith("ctx 1,050/200k")


def test_first_estimate_skips_schemas_the_provider_defers(monkeypatch):
    from uagent import tools

    schema = {"function": {"name": "t", "description": "d" * 30_000}}
    monkeypatch.setattr(tools, "get_tool_specs", lambda: [schema])
    messages = [{"role": "user", "content": "hi"}]
    stub = SimpleNamespace(tools_enabled=True, responses_state={})

    monkeypatch.setattr(tools, "_should_preload_lazy_specs", lambda: False)
    assert llm_message_helpers.estimate_request_tokens(messages, core=stub) > 5_000
    monkeypatch.setattr(tools, "_should_preload_lazy_specs", lambda: True)
    assert llm_message_helpers.estimate_request_tokens(messages, core=stub) < 100


def test_history_copies_are_counted_once(monkeypatch):
    import copy

    counted: list[int] = []

    def count(chunk, *_args):
        counted.append(len(chunk))
        return 3 + 10 * len(chunk)

    monkeypatch.setattr("uagent.llmcapa_util.count_messages_tokens", count)
    monkeypatch.setattr(llm_message_helpers, "_token_count_cache", {})
    history = _history("a", "b", "c")
    first = llm_message_helpers._count_messages_tokens(history, MODEL)
    assert first == 3 + 10 * len(history)

    counted.clear()
    for turn in range(50):
        history = copy.deepcopy(history)
        history.append({"role": "user", "content": f"turn {turn}"})
        total = llm_message_helpers._count_messages_tokens(history, MODEL)
        # The same number a full count gives, from the new message alone.
        assert total == 3 + 10 * len(history)
    assert max(counted) == 1
    assert len(llm_message_helpers._token_count_cache) <= 8
