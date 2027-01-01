"""Messages that the user sends during a turn and that join it."""

from __future__ import annotations

import threading
from types import SimpleNamespace
from typing import Any

import pytest

import uagent.uagent_llm as llm
from uagent.providers.llm_openai_responses import build_responses_request
from uagent.runtime.steering import SteeringInbox, add_steering_messages


def _plain(text: str, _messages: list[dict[str, Any]]) -> dict[str, Any]:
    return {"role": "user", "content": text}


def _core(**extra: Any) -> SimpleNamespace:
    logged: list[dict[str, Any]] = []
    return SimpleNamespace(
        responses_state={},
        set_status=lambda *_args, **_kwargs: None,
        memory_projection_snapshot=None,
        logged=logged,
        log_message=logged.append,
        **extra,
    )


def test_the_inbox_takes_messages_only_during_a_turn() -> None:
    inbox = SteeringInbox()
    assert inbox.offer("early") is None
    with inbox.turn(_plain):
        assert inbox.offer("in time") is not None
    assert inbox.offer("late") is None


def test_messages_are_added_in_order_and_reported_once() -> None:
    inbox = SteeringInbox()
    events: list[tuple[str, str]] = []
    callbacks = {
        "on_taken": lambda item: events.append(("taken", item.text)),
        "on_returned": lambda item: events.append(("returned", item.text)),
    }
    core = _core()
    messages: list[dict[str, Any]] = []
    with inbox.turn(_plain):
        inbox.offer("one", **callbacks)
        inbox.offer("two", **callbacks)
        assert add_steering_messages(messages, core) == 2
        assert add_steering_messages(messages, core) == 0
        inbox.offer("three", **callbacks)
    assert [m["content"] for m in messages] == ["one", "two"]
    assert core.logged == messages
    assert events == [("taken", "one"), ("taken", "two"), ("returned", "three")]


def test_a_withdrawn_message_is_not_added() -> None:
    inbox = SteeringInbox()
    messages: list[dict[str, Any]] = []
    with inbox.turn(_plain):
        item = inbox.offer("never mind")
        assert inbox.withdraw(item) is True
        assert inbox.withdraw(item) is False
        assert add_steering_messages(messages, _core()) == 0
    assert messages == []


def test_a_rejected_message_is_left_out_and_a_failure_keeps_the_text() -> None:
    def prepare(text: str, _messages: list[dict[str, Any]]) -> dict[str, Any] | None:
        if text == "blocked":
            return None
        raise OSError("no clock")

    inbox = SteeringInbox()
    messages: list[dict[str, Any]] = []
    with inbox.turn(prepare):
        inbox.offer("blocked")
        inbox.offer("kept")
        assert add_steering_messages(messages, _core()) == 1
    assert messages == [{"role": "user", "content": "kept"}]


def test_another_turn_in_the_process_does_not_take_the_messages() -> None:
    inbox = SteeringInbox()
    other: list[dict[str, Any]] = []
    with inbox.turn(_plain):
        inbox.offer("mine")
        # A new thread has its own context, like the turn of an A2A task.
        thread = threading.Thread(target=add_steering_messages, args=(other, _core()))
        thread.start()
        thread.join()
        assert other == []
        mine: list[dict[str, Any]] = []
        assert add_steering_messages(mine, _core()) == 1


@pytest.fixture
def rounds(monkeypatch):
    """Run the real loop around rounds that the test supplies."""
    monkeypatch.setattr(llm, "_prepare_turn_context", lambda *_a: None)
    monkeypatch.setattr(llm, "memory_projection_access_is_current", lambda *_a: True)
    monkeypatch.setattr(llm, "_refresh_context_tool_specs", lambda *_a: None)
    monkeypatch.setattr(llm, "_init_gemini_cache", lambda **_k: (None, None))
    monkeypatch.setattr(llm._core_module, "interrupt_requested", False)

    def run(core, messages, steps) -> None:
        pending = iter(steps)

        def one_round(**kwargs):
            return llm._RoundOutcome(
                status=next(pending)(kwargs["messages"]),
                client=kwargs["client"],
                gemini_cache_name=None,
                empty_no_tool_rounds=0,
                assistant_text="",
            )

        monkeypatch.setattr(llm, "_run_one_round", one_round)
        llm.run_llm_rounds(
            "openai",
            object(),
            "test-model",
            messages,
            core=core,
            make_client_fn=lambda *_a: None,
            append_result_to_outfile_fn=lambda *_a, **_k: None,
            try_open_images_from_text_fn=lambda *_a, **_k: None,
        )

    return run


def _tool_round(messages: list[dict[str, Any]]) -> None:
    call = {"id": "c1", "type": "function", "function": {"name": "t", "arguments": ""}}
    messages.append({"role": "assistant", "content": "", "tool_calls": [call]})
    messages.append({"role": "tool", "tool_call_id": "c1", "content": "done"})


def test_a_message_joins_the_turn_after_the_tool_results(rounds) -> None:
    inbox = SteeringInbox()
    returned: list[str] = []
    seen: list[str] = []

    def keep(item) -> None:
        returned.append(item.text)

    def with_tools(messages):
        inbox.offer("write tests too", on_returned=keep)
        _tool_round(messages)
        return llm._RS_OK

    def final(messages):
        seen.extend(m["role"] for m in messages)
        # Nothing takes this one any more: the turn ends with this answer.
        inbox.offer("and then", on_returned=keep)
        return llm._RS_BREAK

    messages = [{"role": "user", "content": "fix it"}]
    with inbox.turn(_plain):
        rounds(_core(), messages, [with_tools, final])

    assert seen == ["user", "assistant", "tool", "user"]
    assert messages[-1]["content"] == "write tests too"
    assert returned == ["and then"]


def test_after_stop_the_message_waits_for_the_next_turn(rounds) -> None:
    inbox = SteeringInbox()
    returned: list[str] = []

    def stopped(messages):
        inbox.offer("later", on_returned=lambda item: returned.append(item.text))
        _tool_round(messages)
        llm._core_module.interrupt_requested = True
        return llm._RS_OK

    messages = [{"role": "user", "content": "go"}]
    with inbox.turn(_plain):
        rounds(_core(), messages, [stopped, lambda _m: llm._RS_BREAK])

    assert [m["role"] for m in messages] == ["user", "assistant", "tool"]
    assert returned == ["later"]


def _history(*after: dict[str, Any]) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = [{"role": "user", "content": "old"}]
    _tool_round(messages)
    return [*messages, *after]


def _input(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    _instructions, items, _tools = build_responses_request(
        messages,
        send_tools_this_round=False,
        provider="openai",
        previous_response_id="resp_1",
    )
    return items


def test_a_continued_response_gets_the_tool_output_and_then_the_message() -> None:
    """Without the output the server refuses the request."""
    items = _input(_history({"role": "user", "content": "write tests too"}))

    assert [item.get("type") or item.get("role") for item in items] == [
        "function_call_output",
        "user",
    ]
    assert items[0]["call_id"] == "c1"
    assert items[1]["content"][0]["text"] == "write tests too"


def test_a_continued_response_without_a_message_is_unchanged() -> None:
    assert [item["type"] for item in _input(_history())] == ["function_call_output"]


def test_a_new_question_after_the_answer_repeats_no_tool_output() -> None:
    items = _input(
        _history(
            {"role": "assistant", "content": "finished"},
            {"role": "user", "content": "next"},
        )
    )
    assert [item["role"] for item in items] == ["user"]


@pytest.mark.parametrize("judgment_mode", [False, True])
def test_the_text_of_a_stopped_reply_stays_in_the_history(judgment_mode) -> None:
    core = _core(_interrupted_reply_text="Half an ans")
    messages: list[dict[str, Any]] = []
    ctx = SimpleNamespace(
        core=core, messages=messages, assistant_text="", judgment_mode=judgment_mode
    )

    llm._keep_interrupted_reply(ctx)

    if judgment_mode:
        assert messages == []
        return
    assert [m["role"] for m in messages] == ["assistant"]
    assert messages[0]["content"].startswith("Half an ans\n\n[The user interrupted")
    assert "tool_calls" not in messages[0]
