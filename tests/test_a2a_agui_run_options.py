"""AG-UI run options: model, prompt append, maxTurns, usage, output.

The endpoint parses the three options into a run scope and binds it
for the turn; the fake turn reads the scope through the same
ContextVar the engine reads, and reports usage / stop reason back
through the same recorders the round loop uses, so these tests cover
the whole path from payload to RUN_FINISHED without a live LLM.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from uagent.a2a import server
from uagent.a2a.task_store import InMemoryTaskStore
from uagent.llm_turn_context import _resolve_max_tool_rounds
from uagent.runtime.identity_context import (
    RunScope,
    bind_message_boundary,
    bind_run_scope,
    current_run_scope,
    record_run_stop_reason,
    record_run_usage,
)


async def _allow_auth():
    return {"subject": "test"}


def _parse_sse_body(text: str) -> list:
    return [
        json.loads(line[len("data: ") :])
        for line in text.splitlines()
        if line.startswith("data: ")
    ]


def _serve(monkeypatch: pytest.MonkeyPatch, fake) -> TestClient:
    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1")
    monkeypatch.setenv("UAGENT_HUMAN_ASK_TIMEOUT_SEC", "5")
    monkeypatch.setattr(server, "require_bearer_auth", _allow_auth)
    monkeypatch.setattr(server, "_build_task_store", InMemoryTaskStore)
    monkeypatch.setattr(server, "run_once", fake)
    app = server.build_app(credential_store=object(), sandbox_required=False)
    return TestClient(app)


def _run(client: TestClient, payload: dict) -> list:
    with client.stream("POST", "/agui/run", json=payload) as response:
        assert response.status_code == 200
        return _parse_sse_body(response.read().decode("utf-8"))


def _finished(events: list) -> dict:
    return next(e for e in events if e["type"] == "RUN_FINISHED")


_BASE_PAYLOAD = {"messages": [{"role": "user", "content": "hi"}]}


class TestRunOptionsReachTheTurn:
    def test_options_arrive_in_the_bound_scope(self, monkeypatch) -> None:
        seen: dict = {}

        def fake_run_once(*, user_text, task_id, history=None):
            scope = current_run_scope()
            assert scope is not None
            seen["model"] = scope.model
            seen["append"] = scope.system_prompt_append
            seen["max"] = scope.max_tool_rounds
            return {"role": "assistant", "content": "done"}, None

        client = _serve(monkeypatch, fake_run_once)
        events = _run(
            client,
            {
                **_BASE_PAYLOAD,
                "model": "gpt-6-luna",
                "systemPromptAppend": "Answer briefly.",
                "maxTurns": 3,
            },
        )
        assert seen == {
            "model": "gpt-6-luna",
            "append": "Answer briefly.",
            "max": 3,
        }
        finished = _finished(events)
        assert finished["outcome"] == {"type": "success"}
        assert "usage" not in finished

    def test_no_options_binds_an_empty_scope(self, monkeypatch) -> None:
        seen: dict = {}

        def fake_run_once(*, user_text, task_id, history=None):
            scope = current_run_scope()
            assert scope is not None
            seen["model"] = scope.model
            seen["append"] = scope.system_prompt_append
            seen["max"] = scope.max_tool_rounds
            return {"role": "assistant", "content": "done"}, None

        client = _serve(monkeypatch, fake_run_once)
        events = _run(client, dict(_BASE_PAYLOAD))
        assert seen == {"model": None, "append": None, "max": None}
        assert _finished(events)["outcome"] == {"type": "success"}


class TestUsageAndStopReason:
    def test_usage_totals_and_max_tool_rounds_outcome(self, monkeypatch) -> None:
        def fake_run_once(*, user_text, task_id, history=None):
            record_run_usage(
                {
                    "input_tokens_delta": 120,
                    "output_tokens_delta": 30,
                    "total_tokens_delta": 150,
                }
            )
            record_run_usage({"input_tokens_delta": 5})
            record_run_stop_reason("max_tool_rounds")
            return {"role": "assistant", "content": "partial"}, None

        client = _serve(monkeypatch, fake_run_once)
        events = _run(client, {**_BASE_PAYLOAD, "maxTurns": 2})
        finished = _finished(events)
        assert finished["outcome"] == {"type": "max_tool_rounds"}
        # The upstream AG-UI shape: a TokenUsage list.  The fake turn
        # bypasses the engine, so no effective provider / model was
        # recorded on the scope and the entry names neither.
        assert finished["usage"] == [
            {"inputTokens": 125, "outputTokens": 30, "totalTokens": 150}
        ]

    def test_reporting_works_without_any_options(self, monkeypatch) -> None:
        # Usage and the limit outcome must not depend on the client
        # having declared an unrelated option.
        def fake_run_once(*, user_text, task_id, history=None):
            record_run_usage({"input_tokens_delta": 10})
            record_run_stop_reason("max_tool_rounds")
            return {"role": "assistant", "content": "partial"}, None

        client = _serve(monkeypatch, fake_run_once)
        events = _run(client, dict(_BASE_PAYLOAD))
        finished = _finished(events)
        assert finished["outcome"] == {"type": "max_tool_rounds"}
        assert finished["usage"] == [{"inputTokens": 10}]

    def test_explicitly_reported_zero_usage_is_kept(self, monkeypatch) -> None:
        def fake_run_once(*, user_text, task_id, history=None):
            record_run_usage(
                {"cache_read_input_tokens_delta": 0, "output_tokens_delta": 0}
            )
            return {"role": "assistant", "content": "done"}, None

        client = _serve(monkeypatch, fake_run_once)
        events = _run(client, dict(_BASE_PAYLOAD))
        assert _finished(events)["usage"] == [
            {"cachedInputTokens": 0, "outputTokens": 0}
        ]

    def test_other_stop_reasons_keep_success_outcome(self, monkeypatch) -> None:
        def fake_run_once(*, user_text, task_id, history=None):
            record_run_stop_reason("")
            return {"role": "assistant", "content": "done"}, None

        client = _serve(monkeypatch, fake_run_once)
        events = _run(client, {**_BASE_PAYLOAD, "maxTurns": 2})
        assert _finished(events)["outcome"] == {"type": "success"}


class TestTerminalUsageShape:
    """The terminal events' usage list, driven through AguiRun."""

    def _run(self, scope: RunScope):
        from uagent.a2a.agui import AguiRun

        return AguiRun(run_id="r", thread_id="t", task_id="task", run_scope=scope)

    def _terminal(self, run, event_type: str) -> dict:
        events = run.buffer.wait_events(0, timeout=0.1)
        (event,) = [e for e in events if e["type"] == event_type]
        return event

    def test_finished_entry_names_the_effective_pair(self) -> None:
        scope = RunScope(effective_provider="openai", effective_model="gpt-6-luna")
        scope.usage_totals = {
            "input_tokens": 10,
            "cache_read_input_tokens": 4,
            "cache_write_input_tokens": 2,
            "output_tokens": 3,
            "total_tokens": 19,
        }
        run = self._run(scope)
        run.emit_run_finished(outcome="success")
        finished = self._terminal(run, "RUN_FINISHED")
        assert finished["usage"] == [
            {
                "provider": "openai",
                "model": "gpt-6-luna",
                "inputTokens": 10,
                "outputTokens": 3,
                "totalTokens": 19,
                "cachedInputTokens": 4,
                "cacheWriteInputTokens": 2,
            }
        ]

    def test_error_carries_usage_accumulated_before_the_failure(self) -> None:
        scope = RunScope(effective_provider="openai", effective_model="gpt-6-luna")
        scope.usage_totals = {"input_tokens": 7, "output_tokens": 1}
        run = self._run(scope)
        run.emit_run_error(code="run_failed", message="boom")
        error = self._terminal(run, "RUN_ERROR")
        assert error["usage"] == [
            {
                "provider": "openai",
                "model": "gpt-6-luna",
                "inputTokens": 7,
                "outputTokens": 1,
            }
        ]

    def test_error_without_totals_has_no_usage(self) -> None:
        run = self._run(RunScope())
        run.emit_run_error(code="run_failed", message="boom")
        error = self._terminal(run, "RUN_ERROR")
        assert "usage" not in error

    def test_unmapped_total_fields_are_dropped(self) -> None:
        # TokenUsage is a closed shape: a totals field with no
        # TokenUsage counterpart cannot ride the entry, and an entry
        # with no counts at all is not sent.
        scope = RunScope()
        scope.usage_totals = {"some_future_field": 5}
        run = self._run(scope)
        run.emit_run_finished(outcome="success")
        finished = self._terminal(run, "RUN_FINISHED")
        assert "usage" not in finished


class TestRunOptionValidation:
    @pytest.mark.parametrize(
        "options",
        [
            {"model": 123},
            {"model": ""},
            {"model": "   "},
            {"systemPromptAppend": 42},
            {"systemPromptAppend": "x" * 16385},
            {"maxTurns": 0},
            {"maxTurns": -1},
            {"maxTurns": "3"},
            {"maxTurns": True},
            {"maxTurns": 1.5},
            {"outputFormat": "json"},
            {"outputFormat": {"type": "json_object", "schema": {}}},
            {"outputFormat": {"type": "json_schema"}},
            {"outputFormat": {"type": "json_schema", "schema": "x"}},
            {
                "outputFormat": {
                    "type": "json_schema",
                    "schema": {"type": "nonsense"},
                }
            },
            {
                "outputFormat": {
                    "type": "json_schema",
                    "schema": {"$ref": "http://127.0.0.1:8765/x"},
                }
            },
            {
                "outputFormat": {
                    "type": "json_schema",
                    "schema": {
                        "type": "object",
                        "properties": {"a": {"$ref": "https://example.com/s.json"}},
                    },
                }
            },
            {
                "outputFormat": {
                    "type": "json_schema",
                    "schema": {"$dynamicRef": "other.json#frag"},
                }
            },
        ],
    )
    def test_malformed_options_reject_the_run(self, monkeypatch, options) -> None:
        def fake_run_once(*, user_text, task_id, history=None):
            raise AssertionError("run must not start")

        client = _serve(monkeypatch, fake_run_once)
        response = client.post("/agui/run", json={**_BASE_PAYLOAD, **options})
        assert response.status_code == 400


class TestMaxToolRoundsResolution:
    def test_bound_scope_wins_over_environment(self, monkeypatch) -> None:
        monkeypatch.setenv("UAGENT_MAX_TOOL_ROUNDS", "9")
        with bind_run_scope(RunScope(max_tool_rounds=3)):
            assert _resolve_max_tool_rounds() == 3

    def test_unbound_scope_uses_environment(self, monkeypatch) -> None:
        monkeypatch.setenv("UAGENT_MAX_TOOL_ROUNDS", "9")
        with bind_run_scope(None):
            assert _resolve_max_tool_rounds() == 9

    def test_scope_without_limit_uses_environment(self, monkeypatch) -> None:
        monkeypatch.setenv("UAGENT_MAX_TOOL_ROUNDS", "9")
        with bind_run_scope(RunScope(model="gpt-6-luna")):
            assert _resolve_max_tool_rounds() == 9


class TestEngineAppliesRunScope:
    """run_once_uag: the model override and the prompt append."""

    def _drive(
        self,
        monkeypatch,
        scope: RunScope | None,
        contents: list | None = None,
        reasons: list | None = None,
        events_log: list | None = None,
        history=None,
        consultant=None,
    ) -> dict:
        import contextlib

        from uagent import core
        import uagent.uagent_llm as uagent_llm
        import uagent.providers.util_providers as util_providers
        import uagent.util_tools as util_tools
        from uagent.a2a.engine import run_once_uag
        from uagent.runtime import session_store
        from uagent.runtime.execution import lifecycle_execution
        from uagent.runtime.identity_context import bind_hook_consultant

        captured: dict = {}
        scripted = list(contents or ["ok"])

        def fake_make_client(_core, model_override=None):
            captured["model_override"] = model_override
            return "openai", object(), model_override or "configured-model"

        def fake_rounds(provider, client, depname, messages, **kwargs):
            captured["depname"] = depname
            captured["messages"] = messages
            if events_log is not None:
                events_log.append("turn")
            # A mid-turn client rebuild must keep the override too.
            _prov, _cli, rebuilt_dep = kwargs["make_client_fn"](core)
            captured["rebuilt_depname"] = rebuilt_dep
            idx = captured.get("rounds", 0)
            captured["rounds"] = idx + 1
            content = scripted[min(idx, len(scripted) - 1)]
            messages.append({"role": "assistant", "content": content})
            if reasons:
                record_run_stop_reason(reasons[min(idx, len(reasons) - 1)])

        monkeypatch.setattr(util_providers, "make_client", fake_make_client)
        monkeypatch.setattr(
            session_store,
            "attach_opt_in_session_store",
            lambda *_args, **_kwargs: (None, "a2a-options-session"),
        )
        monkeypatch.setattr(
            session_store, "detach_opt_in_session_store", lambda *_args: None
        )
        monkeypatch.setattr(
            util_tools,
            "build_initial_messages",
            lambda **_kw: [{"role": "system", "content": "base prompt"}],
        )
        monkeypatch.setattr(core, "log_message", lambda _message: None)
        monkeypatch.setattr(uagent_llm, "run_llm_rounds", fake_rounds)

        boundary_ctx = (
            bind_message_boundary(lambda: events_log.append("boundary"))
            if events_log is not None
            else contextlib.nullcontext()
        )
        consultant_ctx = (
            bind_hook_consultant(consultant)
            if consultant is not None
            else contextlib.nullcontext()
        )
        with lifecycle_execution():
            with bind_run_scope(scope), boundary_ctx, consultant_ctx:
                message, error = run_once_uag(
                    user_text="hello", task_id="task-run-options", history=history
                )
        assert error is None
        assert message["content"] == scripted[-1]
        return captured

    def test_model_override_and_prompt_append(self, monkeypatch) -> None:
        captured = self._drive(
            monkeypatch,
            RunScope(model="override-model", system_prompt_append="Be terse."),
        )
        # The override goes into client construction, not just the
        # returned name, so model-dependent setup sees it too.
        assert captured["model_override"] == "override-model"
        assert captured["depname"] == "override-model"
        assert captured["rebuilt_depname"] == "override-model"
        assert captured["messages"][:2] == [
            {"role": "system", "content": "base prompt"},
            {"role": "system", "content": "Be terse."},
        ]

    def test_no_scope_keeps_configured_model(self, monkeypatch) -> None:
        captured = self._drive(monkeypatch, None)
        assert captured["model_override"] is None
        assert captured["depname"] == "configured-model"
        assert captured["messages"][:1] == [
            {"role": "system", "content": "base prompt"}
        ]

    def test_engine_records_the_effective_pair_on_the_scope(self, monkeypatch) -> None:
        # The terminal usage entry names the pair the turn ran on:
        # the override when one was declared, the configured model
        # otherwise.
        scope = RunScope(model="override-model")
        self._drive(monkeypatch, scope)
        assert scope.effective_provider == "openai"
        assert scope.effective_model == "override-model"

        scope = RunScope()
        self._drive(monkeypatch, scope)
        assert scope.effective_provider == "openai"
        assert scope.effective_model == "configured-model"

    def test_context_hooks_inject_in_order(self, monkeypatch) -> None:
        calls: list = []

        def consultant(point, excerpt=""):
            calls.append((point, excerpt))
            return {"SessionStart": "SS-CTX", "UserPromptSubmit": "UPS-CTX"}.get(point)

        captured = self._drive(monkeypatch, RunScope(), consultant=consultant)
        assert calls == [
            ("SessionStart", ""),
            ("UserPromptSubmit", "hello"),
            ("Stop", "ok"),
        ]
        # The captured list is live: the turn's own assistant reply
        # is appended after the user message, so compare the prefix.
        assert captured["messages"][:4] == [
            {"role": "system", "content": "base prompt"},
            {"role": "system", "content": "SS-CTX"},
            {"role": "system", "content": "UPS-CTX"},
            {"role": "user", "content": "hello"},
        ]

    def test_session_start_only_on_the_first_turn(self, monkeypatch) -> None:
        calls: list = []

        def consultant(point, excerpt=""):
            calls.append(point)
            return "CTX" if point != "Stop" else None

        history = [
            {"role": "user", "content": "earlier"},
            {"role": "assistant", "content": "earlier answer"},
        ]
        captured = self._drive(
            monkeypatch, RunScope(), history=history, consultant=consultant
        )
        assert calls == ["UserPromptSubmit", "Stop"]
        assert captured["messages"][:5] == [
            {"role": "system", "content": "base prompt"},
            {"role": "user", "content": "earlier"},
            {"role": "assistant", "content": "earlier answer"},
            {"role": "system", "content": "CTX"},
            {"role": "user", "content": "hello"},
        ]

    def test_failing_consultant_means_no_context(self, monkeypatch) -> None:
        def consultant(point, excerpt=""):
            raise RuntimeError("client gone")

        captured = self._drive(monkeypatch, RunScope(), consultant=consultant)
        assert captured["messages"][:2] == [
            {"role": "system", "content": "base prompt"},
            {"role": "user", "content": "hello"},
        ]


_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "count": {"type": "integer"},
    },
    "required": ["name", "count"],
    "additionalProperties": False,
}

_VALID_JSON = '{"name": "x", "count": 2}'


class TestStructuredOutputEndpoint:
    def test_schema_arrives_in_the_bound_scope(self, monkeypatch) -> None:
        seen: dict = {}

        def fake_run_once(*, user_text, task_id, history=None):
            scope = current_run_scope()
            assert scope is not None
            seen["schema"] = scope.output_schema
            return {"role": "assistant", "content": _VALID_JSON}, None

        client = _serve(monkeypatch, fake_run_once)
        _run(
            client,
            {
                **_BASE_PAYLOAD,
                "outputFormat": {
                    "type": "json_schema",
                    "schema": _OUTPUT_SCHEMA,
                },
            },
        )
        assert seen["schema"] == _OUTPUT_SCHEMA

    def test_validated_output_rides_run_finished(self, monkeypatch) -> None:
        def fake_run_once(*, user_text, task_id, history=None):
            scope = current_run_scope()
            assert scope is not None
            scope.structured_output = {"name": "x", "count": 2}
            return {"role": "assistant", "content": _VALID_JSON}, None

        client = _serve(monkeypatch, fake_run_once)
        events = _run(client, dict(_BASE_PAYLOAD))
        finished = _finished(events)
        assert finished["outcome"] == {"type": "success"}
        assert finished["structuredOutput"] == {"name": "x", "count": 2}

    def test_invalid_output_gets_its_own_outcome(self, monkeypatch) -> None:
        def fake_run_once(*, user_text, task_id, history=None):
            scope = current_run_scope()
            assert scope is not None
            scope.structured_output_invalid = True
            return {"role": "assistant", "content": "not json"}, None

        client = _serve(monkeypatch, fake_run_once)
        events = _run(client, dict(_BASE_PAYLOAD))
        finished = _finished(events)
        assert finished["outcome"] == {"type": "structured_output_invalid"}
        assert "structuredOutput" not in finished

    def test_limit_outcome_wins_over_invalid_output(self, monkeypatch) -> None:
        def fake_run_once(*, user_text, task_id, history=None):
            scope = current_run_scope()
            assert scope is not None
            scope.structured_output_invalid = True
            record_run_stop_reason("max_tool_rounds")
            return {"role": "assistant", "content": "not json"}, None

        client = _serve(monkeypatch, fake_run_once)
        events = _run(client, dict(_BASE_PAYLOAD))
        assert _finished(events)["outcome"] == {"type": "max_tool_rounds"}


class TestStructuredOutputEngine:
    """run_once_uag: marker in the prompt, validation, one repair."""

    def test_valid_answer_needs_no_repair(self, monkeypatch) -> None:
        scope = RunScope(output_schema=_OUTPUT_SCHEMA)
        captured = TestEngineAppliesRunScope()._drive(
            monkeypatch, scope, contents=[_VALID_JSON]
        )
        assert captured["rounds"] == 1
        markers = [
            m
            for m in captured["messages"]
            if m.get("role") == "system"
            and "response_mode: json" in str(m.get("content") or "")
        ]
        assert len(markers) == 1
        from uagent.runtime.identity_context import structured_output_of

        assert structured_output_of(scope) == (True, {"name": "x", "count": 2})
        assert scope.structured_output_invalid is False

    def test_fenced_answer_is_accepted(self, monkeypatch) -> None:
        scope = RunScope(output_schema=_OUTPUT_SCHEMA)
        captured = TestEngineAppliesRunScope()._drive(
            monkeypatch, scope, contents=[f"```json\n{_VALID_JSON}\n```"]
        )
        assert captured["rounds"] == 1
        assert scope.structured_output_invalid is False

    def test_invalid_answer_is_repaired_once(self, monkeypatch) -> None:
        scope = RunScope(output_schema=_OUTPUT_SCHEMA)
        captured = TestEngineAppliesRunScope()._drive(
            monkeypatch, scope, contents=['{"name": "x"}', _VALID_JSON]
        )
        assert captured["rounds"] == 2
        corrections = [
            m
            for m in captured["messages"]
            if m.get("role") == "user"
            and "structured result" in str(m.get("content") or "")
        ]
        assert len(corrections) == 1
        from uagent.runtime.identity_context import structured_output_of

        assert structured_output_of(scope) == (True, {"name": "x", "count": 2})
        assert scope.structured_output_invalid is False

    def test_still_invalid_after_repair_is_flagged(self, monkeypatch) -> None:
        scope = RunScope(output_schema=_OUTPUT_SCHEMA)
        captured = TestEngineAppliesRunScope()._drive(
            monkeypatch,
            scope,
            contents=["not json", '{"name": 1, "count": "z"}'],
        )
        assert captured["rounds"] == 2
        assert scope.structured_output_invalid is True
        from uagent.runtime.identity_context import structured_output_of

        assert structured_output_of(scope) == (False, None)

    _REF_SCHEMA = {
        "$defs": {"word": {"type": "string"}},
        "type": "object",
        "properties": {"name": {"$ref": "#/$defs/word"}},
        "required": ["name"],
    }

    def test_internal_reference_schema_validates(self, monkeypatch) -> None:
        scope = RunScope(output_schema=self._REF_SCHEMA)
        captured = TestEngineAppliesRunScope()._drive(
            monkeypatch, scope, contents=['{"name": "x"}']
        )
        assert captured["rounds"] == 1
        from uagent.runtime.identity_context import structured_output_of

        assert structured_output_of(scope) == (True, {"name": "x"})

    def test_external_reference_schema_never_fetches(self, monkeypatch) -> None:
        # Even if a schema with an external $ref reached the engine,
        # validation must degrade to "not matching" — never a fetch,
        # never a crashed run.
        scope = RunScope(output_schema={"$ref": "http://127.0.0.1:9/never-fetched"})
        captured = TestEngineAppliesRunScope()._drive(
            monkeypatch, scope, contents=['{"name": "x"}', '{"name": "y"}']
        )
        assert captured["rounds"] == 2
        assert scope.structured_output_invalid is True

    def test_no_repair_after_the_round_limit(self, monkeypatch) -> None:
        # The budget the client allowed is spent: a repair turn
        # would restart it from zero and bury the limit stop.
        scope = RunScope(output_schema=_OUTPUT_SCHEMA)
        captured = TestEngineAppliesRunScope()._drive(
            monkeypatch,
            scope,
            contents=['{"name": "x"}'],
            reasons=["max_tool_rounds"],
        )
        assert captured["rounds"] == 1
        assert scope.structured_output_invalid is True
        assert scope.stop_reason == "max_tool_rounds"

    def test_valid_answer_at_the_round_limit_still_counts(self, monkeypatch) -> None:
        scope = RunScope(output_schema=_OUTPUT_SCHEMA)
        captured = TestEngineAppliesRunScope()._drive(
            monkeypatch,
            scope,
            contents=[_VALID_JSON],
            reasons=["max_tool_rounds"],
        )
        assert captured["rounds"] == 1
        assert scope.structured_output_invalid is False
        from uagent.runtime.identity_context import structured_output_of

        assert structured_output_of(scope) == (True, {"name": "x", "count": 2})

    def test_repair_separates_the_streamed_answers(self, monkeypatch) -> None:
        # The failed answer was already streamed as one message:
        # the boundary must land between the two turns so the
        # repair streams as a fresh message, never concatenated.
        events_log: list = []
        scope = RunScope(output_schema=_OUTPUT_SCHEMA)
        TestEngineAppliesRunScope()._drive(
            monkeypatch,
            scope,
            contents=['{"name": "x"}', _VALID_JSON],
            events_log=events_log,
        )
        assert events_log == ["turn", "boundary", "turn"]

    def test_no_boundary_without_a_repair(self, monkeypatch) -> None:
        events_log: list = []
        scope = RunScope(output_schema=_OUTPUT_SCHEMA)
        TestEngineAppliesRunScope()._drive(
            monkeypatch, scope, contents=[_VALID_JSON], events_log=events_log
        )
        assert events_log == ["turn"]

    _NUMBER_SCHEMA = {
        "type": "object",
        "properties": {"n": {"type": "number"}},
        "required": ["n"],
    }

    def test_non_finite_numbers_are_repaired_not_accepted(self, monkeypatch) -> None:
        scope = RunScope(output_schema=self._NUMBER_SCHEMA)
        captured = TestEngineAppliesRunScope()._drive(
            monkeypatch, scope, contents=['{"n": NaN}', '{"n": 5}']
        )
        assert captured["rounds"] == 2
        from uagent.runtime.identity_context import structured_output_of

        assert structured_output_of(scope) == (True, {"n": 5})

    def test_overflow_numbers_never_match(self, monkeypatch) -> None:
        scope = RunScope(output_schema=self._NUMBER_SCHEMA)
        captured = TestEngineAppliesRunScope()._drive(
            monkeypatch, scope, contents=['{"n": 1e400}', '{"n": Infinity}']
        )
        assert captured["rounds"] == 2
        assert scope.structured_output_invalid is True

    def test_parse_candidates_reject_non_finite(self) -> None:
        from uagent.a2a.engine import _parse_structured_candidate

        assert _parse_structured_candidate('{"n": 1.5}') == (True, {"n": 1.5})
        assert _parse_structured_candidate('{"n": NaN}') == (False, None)
        assert _parse_structured_candidate('{"n": Infinity}') == (False, None)
        assert _parse_structured_candidate('{"n": -Infinity}') == (False, None)
        assert _parse_structured_candidate('{"n": 1e400}') == (False, None)
        assert _parse_structured_candidate("[1, [2, NaN]]") == (False, None)


class TestMakeClientModelOverride:
    """make_client: construction decisions follow the effective model.

    Gemini picks the preview API version (v1beta) from the model at
    client construction time, while the round loop enables tool
    retrieval from the model it was handed — an override swapped in
    only after construction would pair a retrieval request with a
    v1 client.
    """

    def _drive(self, monkeypatch, *, override):
        import sys
        import types

        import uagent.providers.util_providers as util_providers

        clients: list = []

        class FakeGenaiClient:
            def __init__(self, **kwargs):
                clients.append(kwargs)

        fake_google = types.ModuleType("google")
        fake_genai = types.ModuleType("google.genai")
        fake_genai.Client = FakeGenaiClient
        fake_google.genai = fake_genai
        monkeypatch.setitem(sys.modules, "google", fake_google)
        monkeypatch.setitem(sys.modules, "google.genai", fake_genai)
        monkeypatch.setattr(util_providers, "detect_provider", lambda: "gemini")
        monkeypatch.setattr(util_providers, "get_model_name", lambda: "plain-model")
        monkeypatch.setattr(
            util_providers, "_ensure_provider_dependency", lambda _provider: None
        )
        monkeypatch.setattr(util_providers, "_google_genai_http_backend", lambda: "sdk")
        monkeypatch.setattr(
            util_providers,
            "_gemini_tool_retrieval_supported",
            lambda name, _provider: name == "retrieval-model",
        )

        class _Core:
            def get_env(self, _name, default=None):
                return "test-key"

            def get_env_url(self, _name, default=None):
                return default

        provider, _client, model_name = util_providers.make_client(
            _Core(), model_override=override
        )
        assert provider == "gemini"
        return model_name, clients

    def test_override_model_drives_construction(self, monkeypatch) -> None:
        model_name, clients = self._drive(monkeypatch, override="retrieval-model")
        assert model_name == "retrieval-model"
        assert clients[0]["http_options"] == {"api_version": "v1beta"}

    def test_configured_model_without_override(self, monkeypatch) -> None:
        model_name, clients = self._drive(monkeypatch, override=None)
        assert model_name == "plain-model"
        assert clients[0]["http_options"] == {}
