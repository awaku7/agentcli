"""``parallel_edits`` in traces: every agent and call below the tool's own span."""

from __future__ import annotations

import json
import threading
import time
from contextvars import ContextVar
from types import SimpleNamespace

import pytest

from uagent import core, tools
from uagent.runtime.observability import bootstrap, runtime
from uagent.runtime.token_ledger import TokenLedger
from uagent.tools import sub_agent_tool

from tests.test_parallel_edits import create, repo  # noqa: F401


class Backend:
    """Keep the spans; the parent comes from the context, like in OTel."""

    enabled = True

    def __init__(self) -> None:
        self.spans: list[Span] = []
        self.events: list[tuple[str, dict]] = []
        self.current: ContextVar = ContextVar("current_span", default=None)

    def start_span(self, operation, *, attributes=None, root=False):
        return Span(self, operation, dict(attributes or {}))

    def record_event(self, name, attributes=None):
        self.events.append((name, dict(attributes or {})))

    def record_counter(self, *_args, **_named):
        pass

    record_histogram = record_counter

    def named(self, operation: str) -> list:
        return [span for span in self.spans if span.operation == operation]


class Span:
    cancelled = False

    def __init__(self, backend, operation, attributes) -> None:
        self.backend, self.operation, self.attributes = backend, operation, attributes
        self.statuses: list[tuple] = []
        self.ends = 0

    def __enter__(self):
        self.thread = threading.get_ident()
        self.parent = self.backend.current.get()
        self.backend.spans.append(self)
        self.token = self.backend.current.set(self)
        return self

    def __exit__(self, kind, *_exc) -> bool:
        assert threading.get_ident() == self.thread
        self.backend.current.reset(self.token)
        self.ends += 1
        self.error = kind
        return False

    def set_attribute(self, key, value):
        self.attributes[key] = value

    def set_status(self, status, description=None):
        self.statuses.append((status, description))

    def add_event(self, *_args, **_named):
        pass


@pytest.fixture()
def backend(monkeypatch) -> Backend:
    fake = Backend()
    monkeypatch.setattr(bootstrap, "get_observability_backend", lambda: fake)
    monkeypatch.setattr(runtime, "get_observability_backend", lambda: fake)
    return fake


def models(monkeypatch, answer) -> None:
    """A client whose answers go through the code that makes the chat spans."""

    def respond(**request):
        calls = answer(request["messages"]) or []
        message = SimpleNamespace(
            content="" if calls else "report",
            tool_calls=[
                SimpleNamespace(
                    id=str(index),
                    type="function",
                    function=SimpleNamespace(name=name, arguments=json.dumps(args)),
                )
                for index, (name, args) in enumerate(calls)
            ],
        )
        return SimpleNamespace(
            choices=[SimpleNamespace(message=message, finish_reason="stop")],
            usage=SimpleNamespace(
                prompt_tokens=10,
                completion_tokens=5,
                total_tokens=15,
                prompt_tokens_details=SimpleNamespace(cached_tokens=8),
            ),
        )

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=respond))
    )
    monkeypatch.setattr(
        sub_agent_tool, "make_client", lambda _cb: ("openai", client, "m")
    )


def run() -> dict:
    tasks = [
        {"title": "SECRET title one", "instructions": "SECRET one"},
        {"title": "SECRET title two", "instructions": "SECRET two"},
    ]
    return json.loads(tools.run_tool("parallel_edits", {"tasks": tasks}))


def test_agents_and_their_calls_are_below_the_tool(
    repo,  # noqa: F811
    backend,
    monkeypatch,
    capsys,
) -> None:
    ledger = TokenLedger()
    monkeypatch.setattr(core, "token_ledger", ledger, raising=False)

    def answer(messages):
        if any(message["role"] == "tool" for message in messages):
            return []
        first = "SECRET one" in str(messages)
        return [create("one.txt" if first else "two.txt")]

    models(monkeypatch, answer)
    assert len(run()["d"]["done"]) == 2

    (tool,) = [
        span
        for span in backend.named("execute_tool")
        if span.attributes["uag.tool.name"] == "parallel_edits"
    ]
    agents = backend.named("invoke_agent")
    assert [span.attributes for span in agents] == [
        {"uag.agent.name": "parallel_editor"}
    ] * 2
    assert all(span.parent is tool for span in agents)
    for agent in agents:
        below = [span for span in backend.spans if span.parent is agent]
        # Two turns and the judgment whether the task is complete.
        assert [span.operation for span in below].count("chat") == 3
        assert [
            span.attributes["uag.tool.name"]
            for span in below
            if span.operation == "execute_tool"
        ] == ["create_file"]
    assert all(span.ends == 1 and span.error is None for span in backend.spans)
    assert backend.events == [
        (
            "uag.parallel_edits.finished",
            {
                "uag.parallel_edits.tasks": 2,
                "uag.parallel_edits.done": 2,
                "uag.parallel_edits.overlapping": 0,
                "uag.parallel_edits.unfinished": 0,
                "uag.parallel_edits.stopped": 0,
            },
        )
    ]
    # What the user asked for stays out of the traces.
    exported = str([span.attributes for span in backend.spans])
    assert "SECRET" not in exported and str(repo.parent) not in exported

    # The requests of the agents count for the session, not for its context.
    chats = len(backend.named("chat"))
    usage = ledger.usage([])
    assert usage.context is None
    assert usage.totals == {
        "input_tokens": 10 * chats,
        "cache_read_input_tokens": 8 * chats,
        "output_tokens": 5 * chats,
    }
    assert {
        span.attributes["gen_ai.usage.cache_read.input_tokens"]
        for span in backend.named("chat")
    } == {8}

    # The user reads titles and short paths, not instructions or folders.
    shown = "".join(capsys.readouterr())
    assert "SECRET title one" in shown and 'filename="one.txt"' in shown
    assert "SECRET one" not in shown and str(repo.parent) not in shown


def test_stopped_agents_are_cancelled_not_failed(
    repo,  # noqa: F811
    backend,
    monkeypatch,
) -> None:
    both_asked = threading.Barrier(2)
    go_on = threading.Event()

    def answer(_messages):
        both_asked.wait(10)
        monkeypatch.setattr(core, "interrupt_requested", True)
        go_on.wait(10)
        return [create("one.txt")]

    models(monkeypatch, answer)
    assert run()["st"] == "cx"
    assert backend.events[0][1]["uag.parallel_edits.stopped"] == 1
    go_on.set()
    agents = backend.named("invoke_agent")
    deadline = time.monotonic() + 20
    while not all(span.ends for span in agents) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert [span.statuses for span in agents] == [[("unset", "cancelled")]] * 2
    assert all(span.attributes["uag.status"] == "cancelled" for span in agents)
    # Nothing of the tool's own span is touched by agents that end later.
    assert all(span.ends == 1 for span in backend.spans)
    assert not (repo / "one.txt").exists()


def test_a_stop_is_no_error_in_otel(monkeypatch) -> None:
    pytest.importorskip("opentelemetry.sdk")
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )
    from opentelemetry.trace import StatusCode

    from uagent.runtime.observability.otel_backend import OpenTelemetryBackend
    from uagent.runtime.observability.settings import get_observability_settings
    from uagent.tools import context

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    real = OpenTelemetryBackend(
        tracer=provider.get_tracer("test"),
        provider=provider,
        settings=get_observability_settings(),
    )
    monkeypatch.setattr(bootstrap, "get_observability_backend", lambda: real)
    for error in (sub_agent_tool.EditorStopped, RuntimeError):
        with pytest.raises(error):
            token = context.set_active_sub_agent("Title", role="parallel_editor")
            try:
                raise error
            finally:
                context.reset_active_sub_agent(token)
    stopped, failed = exporter.get_finished_spans()
    assert stopped.name == "invoke_agent parallel_editor"
    assert stopped.status.status_code is StatusCode.UNSET
    assert stopped.attributes["uag.status"] == "cancelled"
    assert "error.type" not in stopped.attributes and not stopped.events
    assert failed.status.status_code is StatusCode.ERROR
