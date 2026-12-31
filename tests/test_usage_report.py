"""Token counts sent to the Web, GUI, and SDK-facing outputs."""

from __future__ import annotations

import asyncio
import copy
import json
import pickle
import threading
from pathlib import Path

import pytest

from uagent import core
from uagent.core_impl import display
from uagent.runtime.identity_context import RunScope
from uagent.runtime.token_ledger import TokenLedger
from uagent.runtime.usage_report import UsageReport, bind_usage_report

MODEL = "test-model"
USAGE = {"input_tokens": 1_000, "cache_read_input_tokens": 400, "output_tokens": 50}
COUNTS = {
    "context": {"tokens": 1_050, "estimated": False, "window": 200_000},
    "usage": USAGE,
}
LINE = "ctx 1,050/200k (1%) | Session: in 1,000 / cached 400 / out 50"


def _history(text: str = "hello") -> list[dict]:
    return [
        {"role": "user", "content": text},
        {"role": "assistant", "content": "answer"},
    ]


@pytest.fixture(autouse=True)
def fixed_window(monkeypatch):
    monkeypatch.setattr(
        "uagent.llmcapa_util.get_context_window", lambda *_args: 200_000
    )
    monkeypatch.setattr(core, "_last_responses_output_items", None, raising=False)
    monkeypatch.setattr(display, "_active_console_view", lambda: None)
    monkeypatch.delenv("UAGENT_SHOW_USAGE", raising=False)


def test_listener_gets_the_counts_and_decides_about_the_fallback() -> None:
    seen = []

    def listener(usage):
        seen.append(usage)
        return True

    with bind_usage_report(UsageReport(listener, ledger=TokenLedger())):
        assert display.record_token_usage(USAGE, _history(), model=MODEL) is True
    assert seen[0].to_dict() == COUNTS
    assert seen[0].lines()[0] == LINE

    with bind_usage_report(UsageReport(lambda _usage: None, ledger=TokenLedger())):
        assert display.record_token_usage(USAGE, _history(), model=MODEL) is False
    assert display.record_token_usage(USAGE, _history(), model=MODEL) is False


def test_unknown_counts_are_left_out(monkeypatch) -> None:
    monkeypatch.setattr("uagent.llmcapa_util.get_context_window", lambda *_args: None)
    seen = []
    with bind_usage_report(UsageReport(seen.append, ledger=TokenLedger())):
        display.record_token_usage({"output_tokens": 5}, _history(), model=MODEL)
    counts = seen[0].to_dict()
    assert counts["usage"] == {"output_tokens": 5}
    assert counts["context"]["estimated"] is True
    assert "window" not in counts["context"]


def test_conversations_with_their_own_ledger_do_not_mix() -> None:
    results: dict[str, dict] = {}
    barrier = threading.Barrier(2)

    def run(name: str, tokens: int) -> None:
        ledger, history = TokenLedger(), _history(name)
        report = UsageReport(
            lambda usage: results.update({name: usage.to_dict()}), ledger=ledger
        )
        with bind_usage_report(report):
            for _round in range(20):
                barrier.wait(10)
                display.record_token_usage(
                    {"input_tokens": tokens, "output_tokens": 0}, history, model=MODEL
                )

    threads = [
        threading.Thread(target=run, args=args) for args in (("a", 10), ("b", 700))
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert results["a"]["context"]["tokens"] == 10
    assert results["a"]["usage"]["input_tokens"] == 200
    assert results["b"]["usage"]["input_tokens"] == 14_000


@pytest.mark.parametrize(
    "copied", [copy.deepcopy, lambda v: pickle.loads(pickle.dumps(v))]
)
def test_ledger_survives_the_way_to_a_worker_process(copied) -> None:
    ledger, history = TokenLedger(), _history()
    ledger.record(USAGE, history, model=MODEL, session_id="s")
    query = {"model": MODEL, "session_id": "s"}
    before = ledger.usage(history, **query)
    moved, history = copied(ledger), copied(history)
    assert moved.usage(history, **query) == before
    assert moved.context(history, **query).measured

    # Still not fooled by a replaced history.
    assert moved.context(_history("x")[:1] * 2, **query) is None


def _published(room) -> list[dict]:
    events: list[dict] = []

    async def broadcast(event, **_kwargs):
        events.append(event)

    room.broadcast = broadcast
    return events


def _run_loop(room, action) -> None:
    async def main() -> None:
        room.loop = asyncio.get_running_loop()
        await asyncio.to_thread(action)
        await asyncio.sleep(0.05)

    asyncio.run(main())


@pytest.fixture
def web_room():
    pytest.importorskip("fastapi")
    from uagent.web_impl.rooms import WebRoom

    return WebRoom("usage")


def test_web_room_shows_and_keeps_its_counts(web_room, monkeypatch) -> None:
    events = _published(web_room)

    def turn() -> None:
        with bind_usage_report(web_room.usage_report()):
            assert display.record_token_usage(USAGE, _history(), model=MODEL)

    _run_loop(web_room, turn)
    short = "ctx 1,050/200k (1%)"
    expected = {"text": LINE, "short": short, **COUNTS}
    assert events == [{"type": "token_usage", "token_usage": expected}]
    assert web_room.token_usage == expected

    web_room.loop = None  # closed by now
    monkeypatch.setenv("UAGENT_SHOW_USAGE", "0")
    with bind_usage_report(web_room.usage_report()):
        assert not display.record_token_usage(USAGE, _history(), model=MODEL)
    assert web_room.token_usage == {"text": "", "short": ""}


def test_web_room_counts_travel_with_the_room(web_room) -> None:
    from uagent.web_impl.process_workers import RoomWorkerPool, room_state

    history = _history()
    with bind_usage_report(web_room.usage_report()):
        display.record_token_usage(USAGE, history, model=MODEL)
    state = pickle.loads(pickle.dumps(room_state(web_room)))
    assert state["token_usage"] == web_room.token_usage
    assert state["token_ledger"].context(history, model=MODEL).tokens == 1_050

    web_room.token_usage = {}
    web_room.loop = None
    event = {"type": "token_usage", "token_usage": state["token_usage"]}
    RoomWorkerPool._relay(web_room, event)
    assert web_room.token_usage == state["token_usage"]


def test_agui_run_publishes_context_and_usage(monkeypatch) -> None:
    from uagent.a2a.agui import AguiRun

    jsonschema = pytest.importorskip("jsonschema")
    schema_path = Path(display.__file__).parents[1] / "a2a" / "agui-events.schema.json"
    validator = jsonschema.Draft202012Validator(
        json.loads(schema_path.read_text(encoding="utf-8"))
    )
    monkeypatch.setenv("UAGENT_SHOW_USAGE", "0")  # only about UAG's own display

    run = AguiRun(
        run_id="r",
        thread_id="t",
        task_id="task",
        run_scope=RunScope(usage_totals=dict(USAGE)),
    )
    with bind_usage_report(UsageReport(run.on_token_usage, ledger=TokenLedger())):
        display.record_token_usage(USAGE, _history(), model=MODEL)
    run.emit_run_finished(outcome="success")

    update, finished = run.buffer.wait_events(0, timeout=0.1)
    for event in (update, finished):
        assert not list(validator.iter_errors(event))
    assert update["name"] == "token_usage"
    assert update["value"] == {"kind": "token_usage", **COUNTS}
    assert finished["context"] == COUNTS["context"]
    # The terminal event carries the totals in the AG-UI TokenUsage
    # list shape (the live token_usage CUSTOM above keeps UAG's flat
    # shape).  No effective provider / model was recorded on this
    # scope, so the single entry names neither.
    assert finished["usage"] == [
        {"inputTokens": 1_000, "cachedInputTokens": 400, "outputTokens": 50}
    ]
