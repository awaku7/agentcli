"""AG-UI per-run sub-agent declarations (``agents``).

The endpoint validates Claude-shaped definitions into the run
scope; the engine advertises them in the initial prompt; and the
existing ``run_sub_agent`` tool resolves a declared name after its
built-in and file-loaded roles, with the definition's tool list
narrowing the safe read-only base set and its model as the call's
default.
"""

from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient

from uagent.a2a import server
from uagent.a2a.task_store import InMemoryTaskStore
from uagent.decision import DecisionSettings
from uagent.runtime import sub_agent_autonomy
from uagent.runtime.identity_context import (
    DeclaredSubAgent,
    RunScope,
    bind_run_scope,
    current_run_scope,
)
from uagent.tools import sub_agent_tool

_BASE_PAYLOAD = {"messages": [{"role": "user", "content": "hello"}]}

_HELPER = {
    "name": "helper",
    "description": "Helps with small tasks",
    "prompt": "You are a helpful sub-agent.",
}


async def _allow_auth():
    return {"subject": "test"}


def _serve(monkeypatch: pytest.MonkeyPatch, fake) -> TestClient:
    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1")
    monkeypatch.setenv("UAGENT_HUMAN_ASK_TIMEOUT_SEC", "5")
    monkeypatch.setattr(server, "require_bearer_auth", _allow_auth)
    monkeypatch.setattr(server, "_build_task_store", InMemoryTaskStore)
    monkeypatch.setattr(server, "run_once", fake)
    app = server.build_app(credential_store=object(), sandbox_required=False)
    return TestClient(app)


def _scope_capturing_fake(captured: dict):
    def fake(*, user_text, task_id="", history=None, **_kwargs):
        captured["scope"] = current_run_scope()
        return {"role": "assistant", "content": "done"}, None

    return fake


class TestAgentDeclarationValidation:
    def test_valid_declarations_ride_the_scope(self, monkeypatch) -> None:
        captured: dict = {}
        client = _serve(monkeypatch, _scope_capturing_fake(captured))
        response = client.post(
            "/agui/run",
            json={
                **_BASE_PAYLOAD,
                "agents": [
                    _HELPER,
                    {
                        "name": "reviewer-x",
                        "description": "Reviews things",
                        "prompt": "You review.",
                        "tools": ["read_file", "file_grep", "read_file"],
                        "model": "sub-model",
                    },
                ],
            },
        )
        assert response.status_code == 200
        scope = captured["scope"]
        assert scope is not None
        assert [agent.name for agent in scope.sub_agents] == ["helper", "reviewer-x"]
        declared = scope.sub_agents[1]
        assert declared.tools == ("read_file", "file_grep")  # deduped
        assert declared.model == "sub-model"

    @pytest.mark.parametrize(
        "agents",
        [
            {"name": "x"},  # not a list
            [{"name": "x"}] * 17,  # too many
            ["nope"],  # entry not an object
            [{**_HELPER, "name": "bad name!"}],  # invalid characters
            [{**_HELPER, "name": "x" * 65}],  # name too long
            [_HELPER, _HELPER],  # duplicate names
            [{**_HELPER, "name": "planner"}],  # built-in collision
            [{**_HELPER, "description": ""}],  # empty description
            [{**_HELPER, "description": "d" * 1025}],  # description too long
            [{**_HELPER, "prompt": ""}],  # empty prompt
            [{**_HELPER, "prompt": "p" * 16385}],  # prompt too long
            [{**_HELPER, "tools": "read_file"}],  # tools not a list
            [{**_HELPER, "tools": ["read_file", 3]}],  # non-string tool
            [{**_HELPER, "model": ""}],  # empty model
            [{**_HELPER, "model": 7}],  # non-string model
        ],
    )
    def test_malformed_declarations_reject_the_run(self, monkeypatch, agents) -> None:
        captured: dict = {}
        client = _serve(monkeypatch, _scope_capturing_fake(captured))
        response = client.post("/agui/run", json={**_BASE_PAYLOAD, "agents": agents})
        assert response.status_code == 400
        assert "scope" not in captured


class TestDeclaredAgentResolution:
    def _scope(self) -> RunScope:
        return RunScope(
            sub_agents=(
                DeclaredSubAgent(
                    name="helper",
                    description="Helps with small tasks",
                    prompt="You are a helpful sub-agent.",
                    tools=("read_file", "delete_file"),
                    model="declared-model",
                ),
            )
        )

    def test_declared_spec_shape(self) -> None:
        with bind_run_scope(self._scope()):
            spec = sub_agent_tool._declared_agent_spec("helper")
            assert spec is not None
            assert spec.system_prompt == "You are a helpful sub-agent."
            assert spec.allowed_tools == ["read_file", "delete_file"]
            assert spec.default_response_mode == "text"
            assert spec.default_model == "declared-model"
            assert sub_agent_tool._declared_agent_spec("missing") is None

    def test_no_scope_no_declared_agents(self) -> None:
        assert sub_agent_tool._declared_agent_spec("helper") is None

    def test_tools_only_narrow_the_safe_set(self) -> None:
        with bind_run_scope(self._scope()):
            spec = sub_agent_tool._declared_agent_spec("helper")
        visible = sub_agent_tool.SubAgentRunner._permission_visible_tool_names(
            "read_only", spec
        )
        # delete_file is named in the definition but is not in the
        # safe read-only base set, so it never becomes visible.
        assert visible == {"read_file"}

    def test_empty_tools_gets_the_full_safe_set(self) -> None:
        scope = RunScope(
            sub_agents=(DeclaredSubAgent(name="open", description="d", prompt="p"),)
        )
        with bind_run_scope(scope):
            spec = sub_agent_tool._declared_agent_spec("open")
        visible = sub_agent_tool.SubAgentRunner._permission_visible_tool_names(
            "read_only", spec
        )
        assert visible == set(sub_agent_tool._SUB_AGENT_READ_ONLY_TOOLS)


def _disable_decision_provider(monkeypatch):
    monkeypatch.setattr(
        sub_agent_autonomy,
        "get_decision_settings",
        lambda: DecisionSettings(provider="none", source="test"),
    )


class TestDeclaredAgentRun:
    def _drive(self, monkeypatch, *, call_kwargs):
        _disable_decision_provider(monkeypatch)
        runner = sub_agent_tool.SubAgentRunner()
        monkeypatch.setattr(runner, "_write_log", lambda *a, **k: None)
        seen: dict = {}

        def fake_make_client(_cb):
            seen["depname"] = os.environ.get("UAGENT_OPENAI_DEPNAME", "")
            return "openai", object(), seen["depname"] or "configured-model"

        monkeypatch.setattr(sub_agent_tool, "make_client", fake_make_client)

        def fake_call(
            provider,
            client,
            model_name,
            system_prompt,
            user_prompt,
            timeout,
            max_retries,
            response_mode,
        ):
            seen["model_name"] = model_name
            seen["system_prompt"] = system_prompt
            seen["response_mode"] = response_mode
            return (
                "the final answer",
                0,
                {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            )

        monkeypatch.setattr(runner, "_call_with_retry", fake_call)
        scope = RunScope(
            sub_agents=(
                DeclaredSubAgent(
                    name="helper",
                    description="Helps with small tasks",
                    prompt="You are a helpful sub-agent.",
                    model="declared-model",
                ),
            )
        )
        with bind_run_scope(scope):
            result = runner.run("helper", "do the small task", **call_kwargs)
        return result, seen

    def test_declared_agent_gets_the_instruction_files(
        self, monkeypatch, tmp_path
    ) -> None:
        for name in ("UAGENT_LOAD_INSTRUCTIONS", "UAGENT_NON_INTERACTIVE"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("UAGENT_STATE_DIR", str(tmp_path / "state"))
        (tmp_path / "AGENTS.md").write_text("PROJECT RULES", encoding="utf-8")
        monkeypatch.chdir(tmp_path)
        _result, seen = self._drive(monkeypatch, call_kwargs={"provider": "openai"})
        assert seen["system_prompt"].startswith("You are a helpful sub-agent.\n")
        assert "PROJECT RULES" in seen["system_prompt"]

    def test_declared_agent_runs_with_its_prompt_and_model(self, monkeypatch) -> None:
        monkeypatch.setenv("UAGENT_LOAD_INSTRUCTIONS", "0")
        result, seen = self._drive(monkeypatch, call_kwargs={"provider": "openai"})
        assert "the final answer" in result
        assert seen["system_prompt"] == "You are a helpful sub-agent."
        assert seen["response_mode"] == "text"
        assert seen["depname"] == "declared-model"
        assert seen["model_name"] == "declared-model"

    def test_declared_model_applies_without_a_provider_argument(
        self, monkeypatch
    ) -> None:
        # The common configuration: no provider argument and no
        # sub-agent provider env — the client inherits the server's
        # provider, and the declared model must still apply (the
        # inherit branch sets the detected provider's depname env
        # around client construction) instead of silently falling
        # back to the configured model.
        import uagent.providers.util_providers as util_providers

        monkeypatch.setattr(util_providers, "detect_provider", lambda: "openai")
        monkeypatch.setenv("UAGENT_OPENAI_DEPNAME", "configured-model")
        monkeypatch.delenv("UAGENT_SUB_AGENT_PROVIDER", raising=False)
        monkeypatch.delenv("UAGENT_SUB_AGENT_DEPNAME", raising=False)
        _result, seen = self._drive(monkeypatch, call_kwargs={})
        assert seen["depname"] == "declared-model"
        assert seen["model_name"] == "declared-model"
        # The temporary env override is restored afterwards.
        assert os.environ.get("UAGENT_OPENAI_DEPNAME") == "configured-model"

    def test_duplicate_guard_is_scoped_to_the_run(self, monkeypatch) -> None:
        # The runner (and its duplicate guard) is shared
        # process-wide: the same declared name + task in a SECOND
        # run must execute, while a repeat inside the SAME run is
        # still blocked as a duplicate.
        _disable_decision_provider(monkeypatch)
        runner = sub_agent_tool.SubAgentRunner()
        monkeypatch.setattr(runner, "_write_log", lambda *a, **k: None)
        monkeypatch.setattr(
            sub_agent_tool,
            "make_client",
            lambda _cb: ("openai", object(), "test-model"),
        )
        calls: list = []

        def fake_call(
            provider,
            client,
            model_name,
            system_prompt,
            user_prompt,
            timeout,
            max_retries,
            response_mode,
        ):
            if system_prompt.startswith("You are a conservative completion reviewer"):
                return (
                    "COMPLETE",
                    0,
                    {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                )
            calls.append(user_prompt)
            return (
                "the final answer",
                0,
                {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            )

        monkeypatch.setattr(runner, "_call_with_retry", fake_call)

        def scope() -> RunScope:
            return RunScope(
                sub_agents=(
                    DeclaredSubAgent(
                        name="helper", description="d", prompt="You help."
                    ),
                )
            )

        first_scope = scope()
        with bind_run_scope(first_scope):
            first = runner.run("helper", "same task")
        assert "the final answer" in first

        with bind_run_scope(first_scope):
            repeat = runner.run("helper", "same task")
        assert '"blocked"' in repeat

        with bind_run_scope(scope()):
            second_run = runner.run("helper", "same task")
        assert "the final answer" in second_run
        assert len(calls) == 2

    def test_call_model_wins_over_the_definition(self, monkeypatch) -> None:
        _result, seen = self._drive(
            monkeypatch,
            call_kwargs={"provider": "openai", "model_name": "call-model"},
        )
        assert seen["depname"] == "call-model"
        assert seen["model_name"] == "call-model"


class TestRunToolPermissionDefault:
    def _capture(self, monkeypatch, *, scope, args):
        captured: dict = {}

        class _StubRunner:
            def run(self, agent_name, task_text, **kwargs):
                captured.update(kwargs)
                captured["agent_name"] = agent_name
                return "ok"

        monkeypatch.setattr(sub_agent_tool, "_runner", _StubRunner())
        with bind_run_scope(scope):
            result = sub_agent_tool.run_tool(args)
        assert '"ok": true' in result
        return captured

    def test_declared_agent_defaults_to_read_only(self, monkeypatch) -> None:
        scope = RunScope(
            sub_agents=(DeclaredSubAgent(name="helper", description="d", prompt="p"),)
        )
        captured = self._capture(
            monkeypatch,
            scope=scope,
            args={"agent_name": "helper", "task": "x"},
        )
        assert captured["permission_level"] == "read_only"

    def test_explicit_level_wins(self, monkeypatch) -> None:
        scope = RunScope(
            sub_agents=(DeclaredSubAgent(name="helper", description="d", prompt="p"),)
        )
        captured = self._capture(
            monkeypatch,
            scope=scope,
            args={"agent_name": "helper", "task": "x", "permission_level": "none"},
        )
        assert captured["permission_level"] == "none"

    def test_builtin_agent_keeps_the_none_default(self, monkeypatch) -> None:
        captured = self._capture(
            monkeypatch,
            scope=RunScope(),
            args={"agent_name": "planner", "task": "x"},
        )
        assert captured["permission_level"] == "none"


class TestEngineAdvertisesDeclaredAgents:
    def test_initial_prompt_lists_declared_agents(self, monkeypatch) -> None:
        from uagent import core
        import uagent.uagent_llm as uagent_llm
        import uagent.providers.util_providers as util_providers
        import uagent.util_tools as util_tools
        from uagent.a2a.engine import run_once_uag
        from uagent.runtime import session_store
        from uagent.runtime.execution import lifecycle_execution
        from uagent.runtime.identity_context import bind_hook_consultant

        snapshots: list = []

        def fake_rounds(provider, client, depname, messages, **kwargs):
            snapshots.append(list(messages))
            messages.append({"role": "assistant", "content": "done"})

        monkeypatch.setattr(
            util_providers,
            "make_client",
            lambda _core, model_override=None: (
                "openai",
                object(),
                model_override or "configured-model",
            ),
        )
        monkeypatch.setattr(
            session_store,
            "attach_opt_in_session_store",
            lambda *_a, **_k: (None, "a2a-agents-session"),
        )
        monkeypatch.setattr(
            session_store, "detach_opt_in_session_store", lambda *_a: None
        )
        monkeypatch.setattr(
            util_tools,
            "build_initial_messages",
            lambda **_kw: [{"role": "system", "content": "base prompt"}],
        )
        monkeypatch.setattr(core, "log_message", lambda _m: None)
        monkeypatch.setattr(uagent_llm, "run_llm_rounds", fake_rounds)

        scope = RunScope(
            sub_agents=(
                DeclaredSubAgent(
                    name="helper",
                    description="Helps with small tasks",
                    prompt="You are a helpful sub-agent.",
                ),
            )
        )
        with lifecycle_execution():
            with bind_run_scope(scope):
                with bind_hook_consultant(lambda _p, _e: None):
                    _message, error = run_once_uag(
                        user_text="hello", task_id="task-agents", history=None
                    )
        assert error is None
        notes = [
            m
            for m in snapshots[0]
            if m.get("role") == "system" and "run_sub_agent" in str(m.get("content"))
        ]
        assert len(notes) == 1
        assert "- helper: Helps with small tasks" in notes[0]["content"]
