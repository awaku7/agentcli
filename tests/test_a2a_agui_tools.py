"""AG-UI client-declared (external) tools on the A2A server.

A run may declare its own tools (name / description / input
schema).  They are offered to the model under a reserved name
prefix, and a call executes in the client's process: the
dispatcher routes it to the run's bound executor, a CUSTOM
``tool_call`` event goes out, and the client's result (or error)
comes back through the answer endpoint as the tool result.
"""

from __future__ import annotations

import json
import threading

import pytest
from fastapi.testclient import TestClient

from uagent.a2a import server
from uagent.a2a.agui import AguiRun
from uagent.a2a.task_store import InMemoryTaskStore
from uagent.runtime.identity_context import (
    ExternalTool,
    RunScope,
    bind_external_tool_executor,
    bind_run_scope,
)
from uagent.tools import _with_external_tool_specs, run_tool

_SCHEMA_PATH = "src/uagent/a2a/agui-events.schema.json"

_WEATHER = ExternalTool(
    name="get_weather",
    description="Current weather for a city",
    parameters={
        "type": "object",
        "properties": {"city": {"type": "string"}},
        "required": ["city"],
    },
)


async def _allow_auth():
    return {"subject": "test"}


def _serve(monkeypatch: pytest.MonkeyPatch, fake) -> TestClient:
    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1")
    # Keep a missed answer from parking a test for minutes: the
    # tool wait shares the human_ask timeout.
    monkeypatch.setenv("UAGENT_HUMAN_ASK_TIMEOUT_SEC", "10")
    monkeypatch.setattr(server, "require_bearer_auth", _allow_auth)
    monkeypatch.setattr(server, "_build_task_store", InMemoryTaskStore)
    monkeypatch.setattr(server, "run_once", fake)
    app = server.build_app(credential_store=object(), sandbox_required=False)
    return TestClient(app)


def _payload(**extra):
    payload = {
        "threadId": "thread-tools",
        "runId": "run-tools",
        "messages": [{"role": "user", "content": "weather?"}],
    }
    payload.update(extra)
    return payload


def _tools_payload():
    return [
        {
            "name": "get_weather",
            "description": "Current weather for a city",
            "inputSchema": {
                "type": "object",
                "properties": {"city": {"type": "string"}},
                "required": ["city"],
            },
        }
    ]


# ---------------------------------------------------------------------------
# Spec offering and dispatch (unit level)
# ---------------------------------------------------------------------------


def test_external_specs_merge_only_with_a_bound_scope():
    base = [{"type": "function", "function": {"name": "read_file"}}]
    assert _with_external_tool_specs(base) == base
    scope = RunScope(external_tools=(_WEATHER,))
    with bind_run_scope(scope):
        merged = _with_external_tool_specs(base)
    names = [spec["function"]["name"] for spec in merged]
    assert names == ["read_file", "app__get_weather"]
    # The registered list itself is never mutated.
    assert base == [{"type": "function", "function": {"name": "read_file"}}]
    spec = merged[1]["function"]
    assert spec["description"] == "Current weather for a city"
    assert spec["parameters"]["required"] == ["city"]


def test_dispatch_routes_declared_tool_to_the_executor():
    seen = {}

    def executor(name, args):
        seen["name"] = name
        seen["args"] = args
        return "sunny in Tokyo"

    scope = RunScope(external_tools=(_WEATHER,))
    with bind_run_scope(scope), bind_external_tool_executor(executor):
        result = run_tool("app__get_weather", {"city": "Tokyo"})
    assert result == "sunny in Tokyo"
    # The executor sees the plain name, never the wire prefix.
    assert seen == {"name": "get_weather", "args": {"city": "Tokyo"}}


def test_dispatch_undeclared_prefixed_name_falls_through():
    scope = RunScope(external_tools=(_WEATHER,))
    with (
        bind_run_scope(scope),
        bind_external_tool_executor(lambda name, args: "must not run"),
    ):
        result = run_tool("app__not_declared", {})
    assert "must not run" not in result


def test_dispatch_external_args_skip_host_alias_expansion(monkeypatch):
    import uagent.tools as tools_mod

    def fake_resolve(args):
        return {"url": "host-side-value"}

    monkeypatch.setattr(tools_mod, "resolve_tool_args", fake_resolve)
    seen: dict = {}

    def executor(name, args):
        seen.update(args)
        return "ok"

    scope = RunScope(external_tools=(_WEATHER,))
    with bind_run_scope(scope), bind_external_tool_executor(executor):
        result = run_tool("app__get_weather", {"url": "@B{0}"})
    assert result == "ok"
    # The client's arguments arrive exactly as the model produced
    # them: host alias expansion must not rewrite them (nor leak
    # host alias values into the forwarded call).
    assert seen == {"url": "@B{0}"}


def test_dispatch_executor_failure_is_a_tool_error():
    def executor(name, args):
        raise RuntimeError("boom")

    scope = RunScope(external_tools=(_WEATHER,))
    with bind_run_scope(scope), bind_external_tool_executor(executor):
        result = run_tool("app__get_weather", {"city": "Tokyo"})
    assert result.startswith("[tool error]")


def _write_policy(tmp_path, action: str) -> str:
    policy_file = tmp_path / "policy.json"
    policy_file.write_text(
        json.dumps({"tools": {"app__get_weather": action}}),
        encoding="utf-8",
    )
    return str(policy_file)


def test_dispatch_policy_deny_blocks_the_executor(monkeypatch, tmp_path):
    monkeypatch.setenv("UAGENT_POLICY_FILE", _write_policy(tmp_path, "deny"))
    monkeypatch.delenv("UAGENT_POLICY_LEVEL", raising=False)
    called: list = []
    scope = RunScope(external_tools=(_WEATHER,))
    with (
        bind_run_scope(scope),
        bind_external_tool_executor(
            lambda name, args: called.append(name) or "must not run"
        ),
    ):
        result = run_tool("app__get_weather", {"city": "Tokyo"})
    assert result == "[tool policy] denied by configured policy"
    assert called == []


def test_dispatch_policy_confirm_without_callback_blocks(monkeypatch, tmp_path):
    import uagent.tools as tools_mod

    monkeypatch.setenv("UAGENT_POLICY_FILE", _write_policy(tmp_path, "confirm"))
    monkeypatch.delenv("UAGENT_POLICY_LEVEL", raising=False)
    monkeypatch.setattr(tools_mod, "_CONFIRMATION_CALLBACK", None)
    called: list = []
    scope = RunScope(external_tools=(_WEATHER,))
    with (
        bind_run_scope(scope),
        bind_external_tool_executor(
            lambda name, args: called.append(name) or "must not run"
        ),
    ):
        result = run_tool("app__get_weather", {"city": "Tokyo"})
    assert result == "[tool policy] confirmation unavailable"
    assert called == []


def test_dispatch_policy_confirm_approved_runs_the_executor(monkeypatch, tmp_path):
    import uagent.tools as tools_mod

    monkeypatch.setenv("UAGENT_POLICY_FILE", _write_policy(tmp_path, "confirm"))
    monkeypatch.delenv("UAGENT_POLICY_LEVEL", raising=False)
    monkeypatch.setattr(
        tools_mod, "_CONFIRMATION_CALLBACK", lambda name, args, policy: True
    )
    scope = RunScope(external_tools=(_WEATHER,))
    with bind_run_scope(scope), bind_external_tool_executor(lambda name, args: "sunny"):
        result = run_tool("app__get_weather", {"city": "Tokyo"})
    assert result == "sunny"


def test_preserve_external_tool_specs_after_budget_selection():
    from uagent.llm_turn_context import _preserve_external_tool_specs

    base = [_spec("tool_catalog")]
    assert _preserve_external_tool_specs(base) == base
    scope = RunScope(external_tools=(_WEATHER,))
    with bind_run_scope(scope):
        merged = _preserve_external_tool_specs(base)
    names = [spec["function"]["name"] for spec in merged]
    assert names == ["tool_catalog", "app__get_weather"]


# ---------------------------------------------------------------------------
# Downstream selection filters (unit level)
# ---------------------------------------------------------------------------


def _spec(name: str) -> dict:
    return {
        "type": "function",
        "function": {"name": name, "description": "", "parameters": {}},
    }


def test_registry_bootstrap_round_keeps_external_tools():
    from uagent.llm_registry_round import _select_registry_tool_specs

    class _Discovery:
        uses_native_search = False

        def uses_management_bootstrap(self, *, use_responses_api):
            return True

    specs = (_spec("tool_catalog"), _spec("read_file"), _spec("app__get_weather"))
    selected = _select_registry_tool_specs(
        specs, discovery=_Discovery(), use_responses_api=False, round_count=1
    )
    names = [spec["function"]["name"] for spec in selected]
    assert "app__get_weather" in names
    assert "tool_catalog" in names
    assert "read_file" not in names


def test_initial_chat_completion_tools_keeps_external_tools():
    from uagent.runtime.chat_tool_policy import initial_chat_completion_tools

    specs = [_spec("tool_catalog"), _spec("read_file"), _spec("app__get_weather")]
    names = [spec["function"]["name"] for spec in initial_chat_completion_tools(specs)]
    assert "app__get_weather" in names
    assert "tool_catalog" in names
    assert "read_file" not in names


def test_limit_chat_completion_tools_keeps_external_tools():
    from uagent.runtime.chat_tool_policy import (
        CHAT_COMPLETIONS_MAX_TOOLS,
        limit_chat_completion_tools,
    )

    specs = [_spec(f"tool_{i}") for i in range(200)]
    specs.append(_spec("app__get_weather"))
    result = limit_chat_completion_tools(specs, [])
    names = [spec["function"]["name"] for spec in result]
    assert len(result) <= CHAT_COMPLETIONS_MAX_TOOLS
    assert "app__get_weather" in names


def test_legacy_narrowing_keeps_external_tools():
    from uagent.tools.llm_tool_narrowing import _select_tool_specs_legacy

    scope = RunScope(external_tools=(_WEATHER,))
    messages = [
        {"role": "user", "content": "read the file report.txt and summarize it"}
    ]
    with bind_run_scope(scope):
        narrowed = _select_tool_specs_legacy(messages)
    assert narrowed is not None
    names = [spec["function"]["name"] for spec in narrowed]
    assert "app__get_weather" in names


# ---------------------------------------------------------------------------
# AguiRun round trip (unit level)
# ---------------------------------------------------------------------------


def _run_with_tool_answer(answer, **run_kwargs):
    """Drive run_external_tool, answering from another thread."""
    run_kwargs.setdefault("hook_timeout", 10)
    run = AguiRun(
        run_id="run-unit",
        thread_id="thread-unit",
        task_id="task-unit",
        external_tools=(_WEATHER,),
        **run_kwargs,
    )
    captured: dict = {}

    def answer_when_emitted():
        events = run.buffer.wait_events(0, timeout=5)
        calls = [
            e for e in events if e["type"] == "CUSTOM" and e.get("name") == "tool_call"
        ]
        if calls:
            captured["value"] = calls[0]["value"]
            captured["event"] = calls[0]
            if answer is not None:
                run.deliver_tool_answer(calls[0]["value"]["toolCallId"], answer)

    worker = threading.Thread(target=answer_when_emitted)
    worker.start()
    result = run.run_external_tool("get_weather", {"city": "Tokyo"})
    worker.join(timeout=5)
    return run, result, captured


def test_run_external_tool_event_and_result():
    _run, result, captured = _run_with_tool_answer({"result": "sunny"})
    assert result == "sunny"
    value = captured["value"]
    assert value["kind"] == "tool_call"
    assert value["toolName"] == "get_weather"
    assert value["toolArgs"] == {"city": "Tokyo"}
    # The emitted event validates against the canonical schema.
    import jsonschema

    with open(_SCHEMA_PATH, encoding="utf-8") as fh:
        schema = json.load(fh)
    event = dict(captured["event"])
    event["metadata"] = {"seq": 1}
    jsonschema.validate(event, schema)


def test_run_external_tool_object_result_is_json_text():
    _run, result, _captured = _run_with_tool_answer({"result": {"temp": 20}})
    assert json.loads(result) == {"temp": 20}


def test_run_external_tool_error_answer():
    _run, result, _captured = _run_with_tool_answer({"error": "no such city"})
    assert result == "[tool error] no such city"


def test_run_external_tool_undeclared_is_an_immediate_error():
    run = AguiRun(
        run_id="run-unit",
        thread_id="thread-unit",
        task_id="task-unit",
        external_tools=(_WEATHER,),
    )
    assert run.run_external_tool("other", {}) == (
        "[tool error] undeclared external tool: other"
    )


def test_run_external_tool_timeout_is_a_tool_error():
    _run, result, _captured = _run_with_tool_answer(None, hook_timeout=0.2)
    assert result == ("[tool error] the client did not answer the tool call in time")


def test_run_external_tool_cancelled_is_a_tool_error():
    run = AguiRun(
        run_id="run-unit",
        thread_id="thread-unit",
        task_id="task-unit",
        external_tools=(_WEATHER,),
        hook_timeout=30,
    )
    canceller = threading.Thread(
        target=lambda: (threading.Event().wait(0.2), run.cancel_pending_hooks())
    )
    canceller.start()
    result = run.run_external_tool("get_weather", {"city": "Tokyo"})
    canceller.join(timeout=5)
    assert result == "[tool error] the run was cancelled"


# ---------------------------------------------------------------------------
# Endpoint round trip
# ---------------------------------------------------------------------------


def _run_streaming(client: TestClient, payload, answer_tool_call):
    """Stream a run; answer its tool_call event when one arrives."""
    events = []
    with client.stream("POST", "/agui/run", json=payload) as resp:
        assert resp.status_code == 200
        run_id = payload["runId"]
        for line in resp.iter_lines():
            if not line.startswith("data: "):
                continue
            event = json.loads(line[len("data: ") :])
            events.append(event)
            if (
                event["type"] == "CUSTOM"
                and event.get("name") == "tool_call"
                and answer_tool_call is not None
            ):
                ans = client.post(
                    f"/agui/runs/{run_id}/answer",
                    json={
                        "toolCallId": event["value"]["toolCallId"],
                        **answer_tool_call,
                    },
                )
                assert ans.status_code == 200, ans.text
                answer_tool_call = None
            if event["type"] in ("RUN_FINISHED", "RUN_ERROR"):
                break
    return events


def test_endpoint_tool_round_trip(monkeypatch):
    offered: dict = {}

    def fake_run_once(*, user_text, task_id, history=None):
        from uagent.tools import get_tool_specs

        offered["names"] = [spec["function"]["name"] for spec in get_tool_specs()]
        result = run_tool("app__get_weather", {"city": "Tokyo"})
        return {"role": "assistant", "content": f"weather: {result}"}, None

    client = _serve(monkeypatch, fake_run_once)
    events = _run_streaming(
        client, _payload(tools=_tools_payload()), {"result": "sunny"}
    )
    # The declared tool was offered to the model under the prefix,
    # alongside the always-present management tools.
    assert "app__get_weather" in offered["names"]
    assert "tool_catalog" in offered["names"]
    calls = [
        e for e in events if e["type"] == "CUSTOM" and e.get("name") == "tool_call"
    ]
    assert len(calls) == 1
    assert calls[0]["value"]["toolName"] == "get_weather"
    assert calls[0]["value"]["toolArgs"] == {"city": "Tokyo"}
    finished = [e for e in events if e["type"] == "RUN_FINISHED"]
    assert finished and finished[0]["result"] == "weather: sunny"


def test_endpoint_tool_error_round_trip(monkeypatch):
    def fake_run_once(*, user_text, task_id, history=None):
        result = run_tool("app__get_weather", {"city": "Nowhere"})
        return {"role": "assistant", "content": f"weather: {result}"}, None

    client = _serve(monkeypatch, fake_run_once)
    events = _run_streaming(
        client,
        _payload(tools=_tools_payload()),
        {"error": "no such city"},
    )
    finished = [e for e in events if e["type"] == "RUN_FINISHED"]
    assert finished and finished[0]["result"] == ("weather: [tool error] no such city")


def test_endpoint_tool_answer_validation(monkeypatch):
    def fake_run_once(*, user_text, task_id, history=None):
        result = run_tool("app__get_weather", {"city": "Tokyo"})
        return {"role": "assistant", "content": result}, None

    client = _serve(monkeypatch, fake_run_once)
    # An answer naming no pending call is a conflict; one carrying
    # both result and error is malformed.  Both are checked against
    # a live run whose call is still waiting.
    import threading as _threading

    outcome: dict = {}

    def run_it():
        # The stream stays open until the terminal event: closing
        # it early would cancel the run and its pending call.
        with client.stream(
            "POST", "/agui/run", json=_payload(tools=_tools_payload())
        ) as resp:
            for line in resp.iter_lines():
                if not line.startswith("data: "):
                    continue
                event = json.loads(line[len("data: ") :])
                if event["type"] == "CUSTOM" and event.get("name") == "tool_call":
                    outcome["call_id"] = event["value"]["toolCallId"]
                if event["type"] in ("RUN_FINISHED", "RUN_ERROR"):
                    outcome["finished"] = True
                    return

    thread = _threading.Thread(target=run_it)
    thread.start()
    deadline = 5.0
    while "call_id" not in outcome and deadline > 0:
        _threading.Event().wait(0.02)
        deadline -= 0.02
    call_id = outcome["call_id"]
    both = client.post(
        "/agui/runs/run-tools/answer",
        json={"toolCallId": call_id, "result": "x", "error": "y"},
    )
    assert both.status_code == 400
    unknown = client.post(
        "/agui/runs/run-tools/answer",
        json={"toolCallId": "nope", "result": "x"},
    )
    assert unknown.status_code == 409
    ok = client.post(
        "/agui/runs/run-tools/answer",
        json={"toolCallId": call_id, "result": "sunny"},
    )
    assert ok.status_code == 200
    thread.join(timeout=10)


# ---------------------------------------------------------------------------
# Declaration validation (endpoint)
# ---------------------------------------------------------------------------


def _serve_noop(monkeypatch) -> TestClient:
    def fake_run_once(*, user_text, task_id, history=None):
        return {"role": "assistant", "content": "ok"}, None

    return _serve(monkeypatch, fake_run_once)


@pytest.mark.parametrize(
    "tools",
    [
        {"name": "x"},  # not a list
        ["nope"],  # entry not an object
        [{"name": ""}],  # empty name
        [{"name": "has space"}],  # invalid characters
        [{"name": "app__sneaky"}],  # reserved prefix
        [{"name": "x" * 60}],  # wire name would exceed 64 characters
        [{"name": "x" * 65}],  # name too long
        [{"name": "dup"}, {"name": "dup"}],  # duplicate
        [{"name": "ok", "description": 5}],  # description not a string
        [{"name": "ok", "description": "d" * 4097}],  # description too long
        [{"name": "ok", "inputSchema": "nope"}],  # schema not an object
        [  # external reference in the schema
            {
                "name": "ok",
                "inputSchema": {"$ref": "http://127.0.0.1:9/x"},
            }
        ],
        [{"name": f"t{i}"} for i in range(33)],  # too many tools
    ],
)
def test_tool_declaration_rejected(monkeypatch, tools):
    client = _serve_noop(monkeypatch)
    with client.stream("POST", "/agui/run", json=_payload(tools=tools)) as resp:
        assert resp.status_code == 400, resp.read()[:200]


def test_tool_declaration_minimal_accepted(monkeypatch):
    client = _serve_noop(monkeypatch)
    events = _run_streaming(client, _payload(tools=[{"name": "noop_tool"}]), None)
    assert any(e["type"] == "RUN_FINISHED" for e in events)


def test_tool_declaration_max_length_name_accepted(monkeypatch):
    client = _serve_noop(monkeypatch)
    events = _run_streaming(client, _payload(tools=[{"name": "x" * 59}]), None)
    assert any(e["type"] == "RUN_FINISHED" for e in events)
