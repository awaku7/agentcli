"""AG-UI permission modes: declaration, policy cap, and the plan note.

``permissionMode`` is the run option with the smallest surface that
still means something: ``"default"`` keeps the server's configured
policy behavior, ``"plan"`` caps the run's tool calls at read-only
through the existing permission ladder.  Modes whose names would
promise behavior UAG does not have (``acceptEdits``,
``bypassPermissions``) are malformed here, not silently mapped.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from uagent.a2a import server
from uagent.a2a.task_store import InMemoryTaskStore
from uagent.runtime.identity_context import (
    RunScope,
    bind_run_scope,
    current_run_scope,
)
from uagent.runtime.policy_engine import (
    Permission,
    PolicyDecision,
    UnifiedPolicy,
    permission_from_environment,
)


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


_BASE_PAYLOAD = {"messages": [{"role": "user", "content": "hi"}]}


class TestPermissionModeReachesTheTurn:
    @pytest.mark.parametrize("mode", ["plan", "default"])
    def test_mode_arrives_in_the_bound_scope(self, monkeypatch, mode) -> None:
        seen: dict = {}

        def fake_run_once(*, user_text, task_id, history=None):
            scope = current_run_scope()
            assert scope is not None
            seen["mode"] = scope.permission_mode
            return {"role": "assistant", "content": "done"}, None

        client = _serve(monkeypatch, fake_run_once)
        with client.stream(
            "POST",
            "/agui/run",
            json={**_BASE_PAYLOAD, "permissionMode": mode},
        ) as response:
            assert response.status_code == 200
            response.read()
        assert seen["mode"] == mode

    def test_no_mode_binds_none(self, monkeypatch) -> None:
        seen: dict = {}

        def fake_run_once(*, user_text, task_id, history=None):
            scope = current_run_scope()
            assert scope is not None
            seen["mode"] = scope.permission_mode
            return {"role": "assistant", "content": "done"}, None

        client = _serve(monkeypatch, fake_run_once)
        with client.stream("POST", "/agui/run", json=dict(_BASE_PAYLOAD)) as (response):
            assert response.status_code == 200
            response.read()
        assert seen["mode"] is None


class TestPermissionModeValidation:
    @pytest.mark.parametrize(
        "mode",
        [
            "acceptEdits",  # not offered: the name would over-promise
            "bypassPermissions",  # not offered, by design
            "PLAN",  # case-sensitive
            "Plan",
            "",
            "readOnly",  # the ladder's name is not a mode name
            3,
            True,
            ["plan"],
        ],
    )
    def test_malformed_modes_reject_the_run(self, monkeypatch, mode) -> None:
        def fake_run_once(*, user_text, task_id, history=None):
            raise AssertionError("the turn must not start")

        client = _serve(monkeypatch, fake_run_once)
        response = client.post(
            "/agui/run",
            json={**_BASE_PAYLOAD, "permissionMode": mode},
        )
        assert response.status_code == 400


class TestPermissionComposition:
    """permission_from_environment: the scope cap only tightens."""

    def test_no_scope_no_env_is_legacy_none(self, monkeypatch) -> None:
        monkeypatch.delenv("UAGENT_POLICY_LEVEL", raising=False)
        assert permission_from_environment() is None

    def test_plan_caps_unset_env_at_read_only(self, monkeypatch) -> None:
        monkeypatch.delenv("UAGENT_POLICY_LEVEL", raising=False)
        with bind_run_scope(RunScope(permission_mode="plan")):
            assert permission_from_environment() is Permission.READ_ONLY

    def test_plan_tightens_a_looser_env(self, monkeypatch) -> None:
        monkeypatch.setenv("UAGENT_POLICY_LEVEL", "WRITE")
        with bind_run_scope(RunScope(permission_mode="plan")):
            assert permission_from_environment() is Permission.READ_ONLY

    def test_plan_never_loosens_a_stricter_env(self, monkeypatch) -> None:
        monkeypatch.setenv("UAGENT_POLICY_LEVEL", "NONE")
        with bind_run_scope(RunScope(permission_mode="plan")):
            assert permission_from_environment() is Permission.NONE

    def test_default_mode_leaves_the_env_answer(self, monkeypatch) -> None:
        monkeypatch.setenv("UAGENT_POLICY_LEVEL", "WRITE")
        with bind_run_scope(RunScope(permission_mode="default")):
            assert permission_from_environment() is Permission.WRITE

    def test_plan_denies_writes_and_allows_reads(self, monkeypatch) -> None:
        monkeypatch.delenv("UAGENT_POLICY_LEVEL", raising=False)
        with bind_run_scope(RunScope(permission_mode="plan")):
            policy = UnifiedPolicy.from_environment()
            assert policy.decide("read_file", {"path": "a.txt"}) is PolicyDecision.ALLOW
            assert (
                policy.decide("delete_file", {"path": "a.txt"}) is PolicyDecision.DENY
            )

    def test_plan_allows_tool_discovery(self, monkeypatch) -> None:
        # Catalog-based discovery is how a plan-mode run reaches
        # read-only tools at all: the catalog search and the load
        # step execute nothing, and the discovered tool is judged
        # on its own policy when called.
        monkeypatch.delenv("UAGENT_POLICY_LEVEL", raising=False)
        with bind_run_scope(RunScope(permission_mode="plan")):
            policy = UnifiedPolicy.from_environment()
            for name in ("tool_catalog", "tool_load", "unload_tool"):
                assert policy.decide(name, {}) is PolicyDecision.ALLOW, name
            # Loading a write tool does not launder it: the call
            # itself is still denied under the cap.
            assert (
                policy.decide("delete_file", {"path": "a.txt"}) is PolicyDecision.DENY
            )

    def test_without_a_mode_the_same_write_is_allowed(self, monkeypatch) -> None:
        monkeypatch.delenv("UAGENT_POLICY_LEVEL", raising=False)
        policy = UnifiedPolicy.from_environment()
        assert policy.decide("delete_file", {"path": "a.txt"}) is PolicyDecision.ALLOW


class TestEnginePlanNote:
    """run_once_uag: plan mode adds the plan note to the prompt."""

    def _drive(self, monkeypatch, scope) -> list:
        from uagent import core
        import uagent.uagent_llm as uagent_llm
        import uagent.providers.util_providers as util_providers
        import uagent.util_tools as util_tools
        from uagent.a2a.engine import run_once_uag
        from uagent.runtime import session_store
        from uagent.runtime.execution import lifecycle_execution

        captured: dict = {}

        def fake_make_client(_core, model_override=None):
            return "openai", object(), model_override or "configured-model"

        def fake_rounds(provider, client, depname, messages, **kwargs):
            captured["messages"] = list(messages)
            messages.append({"role": "assistant", "content": "the plan"})

        monkeypatch.setattr(util_providers, "make_client", fake_make_client)
        monkeypatch.setattr(
            session_store,
            "attach_opt_in_session_store",
            lambda *_args, **_kwargs: (None, "a2a-permission-session"),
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
                    user_text="hello",
                    task_id="task-permission-modes",
                    history=None,
                )
        assert error is None
        assert message["content"] == "the plan"
        return captured["messages"]

    def test_plan_mode_adds_the_note(self, monkeypatch) -> None:
        messages = self._drive(monkeypatch, RunScope(permission_mode="plan"))
        contents = [m.get("content", "") for m in messages]
        assert any("Permission mode for this run: plan" in c for c in contents)

    def test_default_mode_adds_no_note(self, monkeypatch) -> None:
        messages = self._drive(monkeypatch, RunScope(permission_mode="default"))
        contents = [m.get("content", "") for m in messages]
        assert not any("Permission mode for this run" in c for c in contents)
