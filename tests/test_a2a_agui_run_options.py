"""AG-UI run options: model, systemPromptAppend, maxTurns, usage.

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
        assert finished["usage"] == {
            "input_tokens": 125,
            "output_tokens": 30,
            "total_tokens": 150,
        }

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
        assert finished["usage"] == {"input_tokens": 10}

    def test_explicitly_reported_zero_usage_is_kept(self, monkeypatch) -> None:
        def fake_run_once(*, user_text, task_id, history=None):
            record_run_usage(
                {"cache_read_input_tokens_delta": 0, "output_tokens_delta": 0}
            )
            return {"role": "assistant", "content": "done"}, None

        client = _serve(monkeypatch, fake_run_once)
        events = _run(client, dict(_BASE_PAYLOAD))
        assert _finished(events)["usage"] == {
            "cache_read_input_tokens": 0,
            "output_tokens": 0,
        }

    def test_other_stop_reasons_keep_success_outcome(self, monkeypatch) -> None:
        def fake_run_once(*, user_text, task_id, history=None):
            record_run_stop_reason("")
            return {"role": "assistant", "content": "done"}, None

        client = _serve(monkeypatch, fake_run_once)
        events = _run(client, {**_BASE_PAYLOAD, "maxTurns": 2})
        assert _finished(events)["outcome"] == {"type": "success"}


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

    def _drive(self, monkeypatch, scope: RunScope | None) -> dict:
        from uagent import core
        import uagent.uagent_llm as uagent_llm
        import uagent.providers.util_providers as util_providers
        import uagent.util_tools as util_tools
        from uagent.a2a.engine import run_once_uag
        from uagent.runtime import session_store
        from uagent.runtime.execution import lifecycle_execution

        captured: dict = {}

        def fake_make_client(_core, model_override=None):
            captured["model_override"] = model_override
            return "openai", object(), model_override or "configured-model"

        def fake_rounds(provider, client, depname, messages, **kwargs):
            captured["depname"] = depname
            captured["messages"] = [dict(m) for m in messages]
            # A mid-turn client rebuild must keep the override too.
            _prov, _cli, rebuilt_dep = kwargs["make_client_fn"](core)
            captured["rebuilt_depname"] = rebuilt_dep
            messages.append({"role": "assistant", "content": "ok"})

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

        with lifecycle_execution():
            with bind_run_scope(scope):
                message, error = run_once_uag(
                    user_text="hello", task_id="task-run-options"
                )
        assert error is None
        assert message["content"] == "ok"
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
