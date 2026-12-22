from __future__ import annotations

from types import SimpleNamespace

import pytest

from uagent import hooks_engine, tools
from uagent.a2a.engine import run_once_uag
from uagent.llm_flow_helpers import _execute_tool_calls
from uagent.runtime.identity_context import IdentityContext, TurnContext
from uagent.runtime.execution_broker import (
    CancellationResult,
    ExecutionClass,
    IsolationLevel,
    SandboxCapabilities,
    SandboxCapability,
    SecurityProfile,
    cancel_execution_safely,
    computer_use_allowed,
    current_remote_host_execution_allowed,
    is_computer_use_tool_spec,
    TrustedSandboxScope,
    classify_tool,
    execution_profile,
    is_trusted_local_web,
    route_tool,
    trusted_web_scope,
)


def _remote_scope() -> TrustedSandboxScope:
    return TrustedSandboxScope(
        deployment_id="test",
        principal_id="service",
        project_id="project",
        scope_kind="a2a-task",
        scope_id="task-1",
    )


def test_local_web_requires_exact_loopback_and_local_or_guest_identity():
    assert is_trusted_local_web("127.0.0.1", "local")
    assert is_trusted_local_web("127.0.0.1", "browser")
    for bind_host, identity_mode in (
        ("0.0.0.0", "local"),
        ("::", "local"),
        ("192.168.1.20", "local"),
        ("127.0.0.1", "oidc"),
        ("localhost", "local"),
        ("0.0.0.0", "browser"),
        ("localhost", "browser"),
    ):
        assert not is_trusted_local_web(bind_host, identity_mode)


def test_remote_web_scope_requires_nonlocal_authenticated_identity():
    local_identity = IdentityContext("local", True, "local")
    local_turn = TurnContext.from_identity(
        local_identity,
        entry_point="web",
        room_id="room-1",
        project_id="project-1",
    )
    assert trusted_web_scope(local_turn, "room-1") is None

    remote_identity = IdentityContext("alice", True, "oidc")
    remote_turn = TurnContext.from_identity(
        remote_identity,
        entry_point="web",
        room_id="room-1",
        project_id="project-1",
    )
    assert trusted_web_scope(remote_turn, "room-1") is not None


def test_concurrent_a2a_broker_authorization_uses_task_local_scope(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from uagent import core
    import uagent.uagent_llm as uagent_llm
    import uagent.providers.util_providers as util_providers
    import uagent.util_tools as util_tools
    from uagent.runtime.execution import lifecycle_execution
    from uagent.runtime.execution_broker import current_scope
    from uagent.runtime import session_store

    barrier = Barrier(2)
    observed: dict[str, str] = {}
    monkeypatch.setattr(core, "task_id", "sentinel", raising=False)
    monkeypatch.setattr(
        util_providers, "make_client", lambda _core: ("openai", object(), "model")
    )
    monkeypatch.setattr(
        session_store,
        "attach_opt_in_session_store",
        lambda *_args, **_kwargs: (None, "a2a-test-session"),
    )
    monkeypatch.setattr(
        session_store, "detach_opt_in_session_store", lambda *_args: None
    )
    monkeypatch.setattr(util_tools, "build_initial_messages", lambda **_kwargs: [])
    monkeypatch.setattr(core, "log_message", lambda _message: None)
    monkeypatch.setattr(core, "session_store", None, raising=False)
    monkeypatch.setitem(tools._RUNNERS, "get_current_time", lambda _args: "unused")
    monkeypatch.setitem(tools._TOOL_TRACE_FLAGS, "get_current_time", False)

    def run_rounds(_provider, _client, _model, messages, **_kwargs):
        barrier.wait(timeout=10)
        scope = current_scope()
        assert scope is not None
        result = tools.run_tool("get_current_time", {})
        observed[scope.scope_id] = result
        messages.append({"role": "assistant", "content": "done"})

    monkeypatch.setattr(uagent_llm, "run_llm_rounds", run_rounds)

    def run_task(task_id: str):
        with lifecycle_execution():
            return run_once_uag(user_text=task_id, task_id=task_id)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(run_task, ("task-a", "task-b")))

    assert all(error is None for _message, error in results)
    assert set(observed) == {"task-a", "task-b"}
    assert all("[get_current_time]" in result for result in observed.values()), observed
    assert core.task_id == "sentinel"


def test_a2a_sandbox_tools_use_and_revoke_the_task_scoped_manager(
    monkeypatch, tmp_path
):
    from uagent import core
    import uagent.uagent_llm as uagent_llm
    import uagent.providers.util_providers as util_providers
    import uagent.util_tools as util_tools
    from uagent.a2a.engine import bind_sandbox_mode
    from uagent.runtime import mxc_backend, session_store
    from uagent.runtime.execution import lifecycle_execution

    class FakeManager:
        capabilities = SandboxCapabilities(
            isolation_level=IsolationLevel.CONTAINER,
            available=frozenset(SandboxCapability),
        )

        def __init__(self):
            self.active = set()
            self.calls = []
            self.closed = []

        def activate_scope(self, scope):
            self.active.add(scope)

        def run_tool(self, scope, name, args):
            assert scope in self.active
            self.calls.append((scope, name, args))
            return "a2a-sandboxed-result"

        def close_scope(self, scope):
            self.active.discard(scope)
            self.closed.append(scope)

    manager = FakeManager()
    host_runner_calls = []
    monkeypatch.delenv("UAGENT_REMOTE_SANDBOX_MIN_ISOLATION", raising=False)
    monkeypatch.setenv("UAGENT_POLICY_FILE", str(tmp_path / "policy.json"))
    (tmp_path / "policy.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(core, "tools_enabled", True, raising=False)
    monkeypatch.setattr(mxc_backend, "current_session_manager", lambda: manager)
    monkeypatch.setattr(
        util_providers, "make_client", lambda _core: ("openai", object(), "model")
    )
    monkeypatch.setattr(
        session_store,
        "attach_opt_in_session_store",
        lambda *_args, **_kwargs: (None, "a2a-sandbox-test-session"),
    )
    monkeypatch.setattr(
        session_store, "detach_opt_in_session_store", lambda *_args: None
    )
    monkeypatch.setattr(util_tools, "build_initial_messages", lambda **_kwargs: [])
    monkeypatch.setattr(core, "log_message", lambda _message: None)
    monkeypatch.setattr(core, "session_store", None, raising=False)
    monkeypatch.setitem(
        tools._RUNNERS,
        "python_exec",
        lambda _args: host_runner_calls.append(True) or "host-runner-called",
    )
    monkeypatch.setitem(tools._TOOL_TRACE_FLAGS, "python_exec", False)

    def run_rounds(_provider, _client, _model, messages, **_kwargs):
        result = tools.run_tool("python_exec", {"code": "print('isolated')"})
        messages.append({"role": "assistant", "content": result})

    monkeypatch.setattr(uagent_llm, "run_llm_rounds", run_rounds)
    # MXC is opt-in for A2A: bind the mode for this turn.
    with lifecycle_execution(), bind_sandbox_mode("mxc"):
        message, error = run_once_uag(user_text="run isolated", task_id="task-mxc")

    assert error is None
    assert message["content"] == "a2a-sandboxed-result"
    assert host_runner_calls == []
    assert len(manager.calls) == 1
    scope, name, args = manager.calls[0]
    assert scope.scope_kind == "a2a-task"
    assert scope.scope_id == "task-mxc"
    assert name == "python_exec"
    assert args == {"code": "print('isolated')"}
    assert manager.closed == [scope]
    assert manager.active == set()


def test_a2a_default_mode_runs_tools_on_the_host(monkeypatch, tmp_path):
    from uagent import core
    import uagent.uagent_llm as uagent_llm
    import uagent.providers.util_providers as util_providers
    import uagent.util_tools as util_tools
    from uagent.runtime import mxc_backend, session_store
    from uagent.runtime.execution import lifecycle_execution

    class FakeManager:
        capabilities = SandboxCapabilities(
            isolation_level=IsolationLevel.CONTAINER,
            available=frozenset(SandboxCapability),
        )

        def __init__(self):
            self.active = set()
            self.calls = []

        def activate_scope(self, scope):
            self.active.add(scope)

        def run_tool(self, scope, name, args):
            self.calls.append((scope, name, args))
            return "a2a-sandboxed-result"

        def close_scope(self, scope):
            self.active.discard(scope)

    manager = FakeManager()
    monkeypatch.setenv("UAGENT_POLICY_FILE", str(tmp_path / "policy.json"))
    (tmp_path / "policy.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(core, "tools_enabled", True, raising=False)
    # The default A2A mode is off (the unbound default): tools run on
    # the Host even though a sandbox manager exists in the process.
    monkeypatch.setattr(mxc_backend, "current_session_manager", lambda: manager)
    monkeypatch.setattr(
        util_providers, "make_client", lambda _core: ("openai", object(), "model")
    )
    monkeypatch.setattr(
        session_store,
        "attach_opt_in_session_store",
        lambda *_args, **_kwargs: (None, "a2a-host-test-session"),
    )
    monkeypatch.setattr(
        session_store, "detach_opt_in_session_store", lambda *_args: None
    )
    monkeypatch.setattr(util_tools, "build_initial_messages", lambda **_kwargs: [])
    monkeypatch.setattr(core, "log_message", lambda _message: None)
    monkeypatch.setattr(core, "session_store", None, raising=False)
    # Register the tool so the dispatch sees it as known, and
    # intercept at the host-runner boundary: plugin loading replaces
    # any _RUNNERS entry for python_exec with the real runner, so the
    # marker has to sit in _call_tool_runner itself.
    monkeypatch.setitem(tools._RUNNERS, "python_exec", lambda _args: "unused")
    host_calls = []

    def _fake_call_tool_runner(name, runner, args, *, tool_call_id):
        host_calls.append((name, args))
        return "host-runner-result"

    monkeypatch.setattr(tools, "_call_tool_runner", _fake_call_tool_runner)
    monkeypatch.setitem(tools._TOOL_TRACE_FLAGS, "python_exec", False)

    def run_rounds(_provider, _client, _model, messages, **_kwargs):
        result = tools.run_tool("python_exec", {"code": "print('on host')"})
        messages.append({"role": "assistant", "content": result})

    monkeypatch.setattr(uagent_llm, "run_llm_rounds", run_rounds)
    with lifecycle_execution():
        message, error = run_once_uag(user_text="run on host", task_id="task-host")

    assert error is None
    assert message["content"] == "host-runner-result"
    assert host_calls == [("python_exec", {"code": "print('on host')"})]
    assert manager.calls == []
    assert manager.active == set()


def test_a2a_default_mode_stages_attachments_into_the_working_directory(
    monkeypatch, tmp_path
):
    from pathlib import Path

    from uagent import core
    import uagent.uagent_llm as uagent_llm
    import uagent.providers.util_providers as util_providers
    import uagent.util_tools as util_tools
    from uagent.runtime import mxc_backend, session_store
    from uagent.runtime.execution import lifecycle_execution

    monkeypatch.setenv("UAGENT_POLICY_FILE", str(tmp_path / "policy.json"))
    (tmp_path / "policy.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(core, "tools_enabled", True, raising=False)
    monkeypatch.setattr(mxc_backend, "current_session_manager", lambda: None)
    monkeypatch.setattr(
        util_providers, "make_client", lambda _core: ("openai", object(), "model")
    )
    monkeypatch.setattr(
        session_store,
        "attach_opt_in_session_store",
        lambda *_args, **_kwargs: (None, "a2a-host-attach-session"),
    )
    monkeypatch.setattr(
        session_store, "detach_opt_in_session_store", lambda *_args: None
    )
    monkeypatch.setattr(util_tools, "build_initial_messages", lambda **_kwargs: [])
    monkeypatch.setattr(core, "log_message", lambda _message: None)
    monkeypatch.setattr(core, "session_store", None, raising=False)
    monkeypatch.chdir(tmp_path)

    source = tmp_path / "uploads" / "01_data.txt"
    source.parent.mkdir()
    source.write_text("attachment-bytes", encoding="utf-8")

    def run_rounds(_provider, _client, _model, messages, **_kwargs):
        # Host tools resolve the advertised workspace-relative path
        # against the working directory.
        text = Path("attachments/task-host/01_data.txt").read_text(encoding="utf-8")
        messages.append({"role": "assistant", "content": text})

    monkeypatch.setattr(uagent_llm, "run_llm_rounds", run_rounds)
    with lifecycle_execution():
        message, error = run_once_uag(
            user_text="read the attachment",
            task_id="task-host",
            workspace_files=[("attachments/task-host/01_data.txt", str(source))],
        )

    assert error is None
    assert message["content"] == "attachment-bytes"
    staged = tmp_path / "attachments" / "task-host" / "01_data.txt"
    assert staged.read_text(encoding="utf-8") == "attachment-bytes"


def test_remote_tools_advertised_only_with_sandbox_or_host_permission():
    from uagent.uagent_llm import _send_tools_allowed_for_current_execution

    # Remote Web shape: no sandbox and no host permission, so tools
    # are not advertised even though the dispatcher would deny calls.
    with execution_profile(SecurityProfile.REMOTE, scope=_remote_scope()):
        assert not _send_tools_allowed_for_current_execution()
    with execution_profile(
        SecurityProfile.REMOTE, scope=_remote_scope(), sandbox_enabled=True
    ):
        assert _send_tools_allowed_for_current_execution()
    # The A2A default (--sandbox off) binds the host permission.
    with execution_profile(
        SecurityProfile.REMOTE, scope=_remote_scope(), remote_host_execution=True
    ):
        assert _send_tools_allowed_for_current_execution()
    with execution_profile(SecurityProfile.LOCAL_TRUSTED):
        assert _send_tools_allowed_for_current_execution()


def test_a2a_requires_server_task_id_before_starting_run():
    with pytest.raises(ValueError, match="task_id is required"):
        run_once_uag(user_text="hello", task_id="")


def test_remote_call_without_trusted_scope_is_denied():
    decision = route_tool(
        "get_current_time", {}, profile=SecurityProfile.REMOTE, known_tool=True
    )
    assert not decision.allowed
    assert decision.reason == "trusted remote scope is required"


def test_remote_brokered_route_does_not_require_runner_registration():
    with execution_profile(SecurityProfile.REMOTE, scope=_remote_scope()):
        decision = route_tool(
            "get_current_time", {}, profile=SecurityProfile.REMOTE, known_tool=False
        )
    assert decision.allowed
    assert decision.execution_class is ExecutionClass.BROKERED


def test_remote_general_tools_fail_closed_without_backend():
    for name in ("read_file", "get_env", "http_request"):
        with execution_profile(SecurityProfile.REMOTE, scope=_remote_scope()):
            decision = route_tool(
                name, {}, profile=SecurityProfile.REMOTE, known_tool=True
            )
        assert decision.execution_class is ExecutionClass.SANDBOX
        assert not decision.allowed
        assert "sandbox" in decision.reason


def test_remote_host_execution_permission_allows_registered_tools():
    assert not current_remote_host_execution_allowed()
    with execution_profile(
        SecurityProfile.REMOTE, scope=_remote_scope(), remote_host_execution=True
    ):
        assert current_remote_host_execution_allowed()
        decision = route_tool(
            "read_file",
            {},
            profile=SecurityProfile.REMOTE,
            known_tool=True,
            remote_host_execution=current_remote_host_execution_allowed(),
        )
    assert decision.execution_class is ExecutionClass.SANDBOX
    assert decision.allowed
    # The permission is scoped to the bound context.
    assert not current_remote_host_execution_allowed()


def test_nested_execution_profile_inherits_host_execution_permission():
    # A nested dispatch scope that does not mention the permission
    # inherits the parent turn's host-execution permission instead of
    # silently clearing it; an explicit value still replaces it.
    with execution_profile(
        SecurityProfile.REMOTE, scope=_remote_scope(), remote_host_execution=True
    ):
        assert current_remote_host_execution_allowed()
        with execution_profile(SecurityProfile.REMOTE, scope=_remote_scope()):
            assert current_remote_host_execution_allowed()
        with execution_profile(
            SecurityProfile.REMOTE, scope=_remote_scope(), remote_host_execution=False
        ):
            assert not current_remote_host_execution_allowed()
        assert current_remote_host_execution_allowed()
    assert not current_remote_host_execution_allowed()


def test_sandbox_mode_binding_is_scoped_per_context():
    from uagent.a2a.engine import _bound_sandbox_mode, bind_sandbox_mode

    assert _bound_sandbox_mode() == "off"
    with bind_sandbox_mode("mxc"):
        assert _bound_sandbox_mode() == "mxc"
        with bind_sandbox_mode("auto"):
            assert _bound_sandbox_mode() == "auto"
        assert _bound_sandbox_mode() == "mxc"
    assert _bound_sandbox_mode() == "off"


def test_remote_host_execution_keeps_scope_and_registration_guards():
    # Without the permission, REMOTE + sandbox off is still denied.
    with execution_profile(SecurityProfile.REMOTE, scope=_remote_scope()):
        denied = route_tool(
            "read_file", {}, profile=SecurityProfile.REMOTE, known_tool=True
        )
    assert not denied.allowed
    assert denied.reason == "remote sandbox is disabled"
    # The permission does not waive the trusted-scope requirement.
    scopeless = route_tool(
        "read_file",
        {},
        profile=SecurityProfile.REMOTE,
        known_tool=True,
        remote_host_execution=True,
    )
    assert not scopeless.allowed
    assert scopeless.reason == "trusted remote scope is required"
    # Nor the registered-tool requirement.
    with execution_profile(
        SecurityProfile.REMOTE, scope=_remote_scope(), remote_host_execution=True
    ):
        unregistered = route_tool(
            "some_dynamic_tool",
            {},
            profile=SecurityProfile.REMOTE,
            known_tool=False,
            remote_host_execution=True,
        )
    assert not unregistered.allowed
    assert "unknown" in unregistered.reason


def test_external_data_classification_follows_host_execution_permission(
    monkeypatch,
):
    from uagent import llm_flow_helpers

    # Pin the registry so the test checks the context decision, not which
    # tool modules this environment happened to load.
    monkeypatch.setattr(
        tools, "get_external_data_tools", lambda: frozenset({"fetch_url"})
    )
    llm_flow_helpers._external_data_tool_registered.cache_clear()
    try:
        # A denied Remote turn never consults the external-data registry.
        with execution_profile(SecurityProfile.REMOTE, scope=_remote_scope()):
            assert not llm_flow_helpers._is_external_data_tool("fetch_url")
        # A host-permitted Remote turn runs the tool on the host, so its
        # results get the same external-content isolation as local results;
        # the denied answer above must not leak into this context.
        with execution_profile(
            SecurityProfile.REMOTE, scope=_remote_scope(), remote_host_execution=True
        ):
            assert llm_flow_helpers._is_external_data_tool("fetch_url")
            assert not llm_flow_helpers._is_external_data_tool("read_file")
        with execution_profile(SecurityProfile.LOCAL_TRUSTED):
            assert llm_flow_helpers._is_external_data_tool("fetch_url")
    finally:
        llm_flow_helpers._external_data_tool_registered.cache_clear()


def test_unregistered_remote_tool_is_denied_even_if_backend_exists():
    with execution_profile(SecurityProfile.REMOTE, scope=_remote_scope()):
        decision = route_tool(
            "some_dynamic_tool",
            {},
            profile=SecurityProfile.REMOTE,
            sandbox_enabled=True,
            backend_available=True,
            backend_capabilities=SandboxCapabilities(
                isolation_level=IsolationLevel.VM,
                available=frozenset(SandboxCapability),
            ),
            known_tool=False,
        )
    assert decision.execution_class is ExecutionClass.DENY
    assert not decision.allowed
    assert "unknown" in decision.reason


def test_remote_capability_probe_uses_container_by_default_and_vm_on_request(
    monkeypatch,
):
    monkeypatch.delenv("UAGENT_REMOTE_SANDBOX_MIN_ISOLATION", raising=False)
    partial = SandboxCapabilities(
        isolation_level=IsolationLevel.PROCESS,
        available=frozenset({SandboxCapability.FILESYSTEM_POLICY}),
    )
    with execution_profile(
        SecurityProfile.REMOTE, sandbox_enabled=True, scope=_remote_scope()
    ):
        denied = route_tool(
            "python_exec",
            {},
            profile=SecurityProfile.REMOTE,
            sandbox_enabled=True,
            backend_available=True,
            backend_capabilities=partial,
            known_tool=True,
        )
    assert not denied.allowed
    assert denied.reason == "sandbox capabilities are insufficient"

    standard = SandboxCapabilities(
        isolation_level=IsolationLevel.CONTAINER,
        available=frozenset(SandboxCapability),
    )
    with execution_profile(
        SecurityProfile.REMOTE, sandbox_enabled=True, scope=_remote_scope()
    ):
        standard_route = route_tool(
            "python_exec",
            {},
            profile=SecurityProfile.REMOTE,
            sandbox_enabled=True,
            backend_available=True,
            backend_capabilities=standard,
            known_tool=True,
        )
    assert standard_route.allowed
    assert not standard.remote_acceptance_passed

    monkeypatch.setenv("UAGENT_REMOTE_SANDBOX_MIN_ISOLATION", "vm")
    claims_vm = SandboxCapabilities(
        isolation_level=IsolationLevel.VM,
        available=frozenset(SandboxCapability),
    )
    with execution_profile(
        SecurityProfile.REMOTE, sandbox_enabled=True, scope=_remote_scope()
    ):
        still_unavailable = route_tool(
            "python_exec",
            {},
            profile=SecurityProfile.REMOTE,
            sandbox_enabled=True,
            backend_available=True,
            backend_capabilities=claims_vm,
            known_tool=True,
        )
    assert not still_unavailable.allowed
    assert (
        still_unavailable.reason == "remote VM sandbox acceptance evidence is missing"
    )


def test_remote_acceptance_status_must_be_a_boolean():
    with pytest.raises(ValueError, match="must be a boolean"):
        SandboxCapabilities(
            isolation_level=IsolationLevel.VM,
            available=frozenset(SandboxCapability),
            remote_acceptance_passed=1,
        )


def test_cancel_result_requires_confirmed_execution_stop():
    assert CancellationResult(execution_stopped=True).safe_to_reuse
    assert not CancellationResult(execution_stopped=False).safe_to_reuse
    assert not CancellationResult(
        execution_stopped=True, lease_terminated=True
    ).safe_to_reuse


def test_local_sandbox_opt_in_does_not_fall_back_to_host():
    decision = route_tool(
        "python_exec",
        {},
        profile=SecurityProfile.LOCAL_TRUSTED,
        sandbox_enabled=True,
        backend_available=False,
    )
    assert not decision.allowed
    assert decision.reason == "no compliant sandbox backend"


def test_remote_sandbox_opt_in_does_not_allow_missing_backend():
    with execution_profile(
        SecurityProfile.REMOTE, sandbox_enabled=True, scope=_remote_scope()
    ):
        decision = route_tool(
            "python_exec",
            {},
            profile=SecurityProfile.REMOTE,
            sandbox_enabled=True,
            backend_available=False,
            known_tool=True,
        )
    assert not decision.allowed
    assert decision.reason == "no compliant sandbox backend"


def test_local_off_preserves_direct_dispatch_without_probe(monkeypatch, tmp_path):
    monkeypatch.setenv("UAGENT_POLICY_FILE", str(tmp_path / "policy.json"))
    (tmp_path / "policy.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(tools, "_ensure_loaded", lambda: None)
    monkeypatch.setitem(tools._RUNNERS, "test_local", lambda _args: "local-ok")
    monkeypatch.setitem(tools._TOOL_TRACE_FLAGS, "test_local", False)

    with execution_profile(SecurityProfile.LOCAL_TRUSTED, sandbox_enabled=False):
        assert tools.run_tool("test_local", {}) == "local-ok"


def test_remote_dispatch_never_calls_host_runner(monkeypatch, tmp_path):
    monkeypatch.setenv("UAGENT_POLICY_FILE", str(tmp_path / "policy.json"))
    (tmp_path / "policy.json").write_text("{}", encoding="utf-8")
    calls: list[str] = []
    monkeypatch.setattr(
        tools, "_ensure_loaded", lambda: calls.append("plugin_load") or None
    )
    monkeypatch.setitem(
        tools._RUNNERS, "read_file", lambda _args: calls.append("runner") or "bad"
    )
    monkeypatch.setitem(tools._TOOL_TRACE_FLAGS, "read_file", False)

    with execution_profile(
        SecurityProfile.REMOTE,
        sandbox_enabled=False,
        scope=_remote_scope(),
        authorization_check=lambda: True,
    ):
        result = tools.run_tool("read_file", {"path": "secret.txt"})

    assert "execution denied" in result
    assert calls == []


def test_remote_brokered_time_does_not_enter_host_runner(monkeypatch, tmp_path):
    monkeypatch.setenv("UAGENT_POLICY_FILE", str(tmp_path / "policy.json"))
    (tmp_path / "policy.json").write_text("{}", encoding="utf-8")
    calls: list[str] = []
    monkeypatch.setattr(
        tools, "_ensure_loaded", lambda: calls.append("plugin_load") or None
    )
    # Remote fixed broker operations must work even when host tool plugins
    # have never been loaded and the generic runner registry is empty.
    monkeypatch.delitem(tools._RUNNERS, "get_current_time", raising=False)
    monkeypatch.delitem(
        tools._LAZY_TOOL_NAME_TO_MODULE, "get_current_time", raising=False
    )
    monkeypatch.setitem(tools._TOOL_TRACE_FLAGS, "get_current_time", False)

    with execution_profile(
        SecurityProfile.REMOTE,
        sandbox_enabled=False,
        scope=_remote_scope(),
        authorization_check=lambda: True,
    ):
        result = tools.run_tool("get_current_time", {})

    assert result.startswith("[get_current_time]")
    assert "NTP Sync:        N/A" in result
    assert calls == []


def test_brokered_operation_rejects_arguments():
    assert (
        classify_tool("get_current_time", {"host": "example.org"})
        is ExecutionClass.DENY
    )
    with execution_profile(SecurityProfile.REMOTE, scope=_remote_scope()):
        decision = route_tool(
            "get_current_time", {"host": "example.org"}, profile=SecurityProfile.REMOTE
        )
    assert not decision.allowed


def test_remote_capability_rejection_precedes_confirmation_and_runner(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("UAGENT_POLICY_FILE", str(tmp_path / "policy.json"))
    (tmp_path / "policy.json").write_text("{}", encoding="utf-8")
    calls: list[str] = []
    monkeypatch.setattr(
        tools, "_ensure_loaded", lambda: calls.append("plugin_load") or None
    )
    from uagent.runtime import mxc_backend

    monkeypatch.setattr(mxc_backend, "current_session_manager", lambda: None)
    monkeypatch.setitem(
        tools._RUNNERS,
        "python_exec",
        lambda _args: calls.append("runner") or "bad",
    )
    monkeypatch.setattr(
        tools,
        "_CONFIRMATION_CALLBACK",
        lambda *_args: calls.append("confirmation") or True,
    )

    with execution_profile(
        SecurityProfile.REMOTE,
        sandbox_enabled=True,
        scope=_remote_scope(),
        authorization_check=lambda: True,
    ):
        result = tools.run_tool("python_exec", {"code": "print('blocked')"})

    assert "no compliant sandbox backend" in result
    assert calls == []


def test_remote_parallel_dispatch_cannot_bypass_broker(monkeypatch, tmp_path):
    monkeypatch.setenv("UAGENT_POLICY_FILE", str(tmp_path / "policy.json"))
    (tmp_path / "policy.json").write_text("{}", encoding="utf-8")
    calls: list[str] = []
    monkeypatch.setattr(
        tools, "_ensure_loaded", lambda: calls.append("plugin_load") or None
    )
    monkeypatch.setitem(
        tools._RUNNERS, "get_env", lambda _args: calls.append("runner") or "bad"
    )
    monkeypatch.setitem(tools._TOOL_TRACE_FLAGS, "get_env", False)

    with execution_profile(
        SecurityProfile.REMOTE,
        sandbox_enabled=False,
        scope=_remote_scope(),
        authorization_check=lambda: True,
    ):
        result = tools.run_tools_parallel([("get_env", {"name": "PATH"})])

    assert len(result) == 1
    assert "execution denied" in result[0][2]
    assert calls == []


def test_policy_change_during_confirmation_blocks_runner(monkeypatch, tmp_path):
    policy_path = tmp_path / "policy.json"
    policy_path.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("UAGENT_POLICY_FILE", str(policy_path))
    calls: list[str] = []
    monkeypatch.setattr(tools, "_ensure_loaded", lambda: None)
    monkeypatch.setitem(
        tools._RUNNERS,
        "delete_file",
        lambda _args: calls.append("runner") or "bad",
    )
    monkeypatch.setitem(tools._TOOL_TRACE_FLAGS, "delete_file", False)

    def approve_then_revoke(*_args):
        policy_path.write_text('{"tools":{"delete_file":"deny"}}', encoding="utf-8")
        return True

    monkeypatch.setattr(tools, "_CONFIRMATION_CALLBACK", approve_then_revoke)
    result = tools.run_tool("delete_file", {"filename": str(tmp_path / "gone")})

    assert "policy changed" in result
    assert calls == []


def test_confirmation_cannot_change_approved_arguments(monkeypatch, tmp_path):
    policy_path = tmp_path / "policy.json"
    policy_path.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("UAGENT_POLICY_FILE", str(policy_path))
    calls: list[str] = []
    monkeypatch.setattr(tools, "_ensure_loaded", lambda: None)
    monkeypatch.setitem(
        tools._RUNNERS,
        "delete_file",
        lambda _args: calls.append("runner") or "bad",
    )
    monkeypatch.setitem(tools._TOOL_TRACE_FLAGS, "delete_file", False)

    def mutate_and_approve(_name, args, _policy):
        args["filename"] = "redirected-target"
        return True

    monkeypatch.setattr(tools, "_CONFIRMATION_CALLBACK", mutate_and_approve)
    result = tools.run_tool("delete_file", {"filename": str(tmp_path / "original")})

    assert result == "[tool policy] confirmation invalidated"
    assert calls == []


def test_tool_dispatch_revalidates_live_authorization_after_confirmation(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("UAGENT_POLICY_FILE", str(tmp_path / "policy.json"))
    (tmp_path / "policy.json").write_text("{}", encoding="utf-8")
    calls = []
    authorization_checks = []
    monkeypatch.setattr(tools, "_ensure_loaded", lambda: None)
    monkeypatch.setitem(
        tools._RUNNERS,
        "delete_file",
        lambda _args: calls.append("runner") or "unexpected",
    )
    monkeypatch.setitem(tools._TOOL_TRACE_FLAGS, "delete_file", False)
    monkeypatch.setattr(tools, "_CONFIRMATION_CALLBACK", lambda *_args: True)

    def revalidate_room_membership():
        authorization_checks.append("checked")
        # Model membership revocation while the confirmation UI is open.
        return len(authorization_checks) == 1

    with execution_profile(
        SecurityProfile.LOCAL_TRUSTED,
        authorization_check=revalidate_room_membership,
    ):
        result = tools.run_tool("delete_file", {"filename": str(tmp_path / "x")})

    assert "authorization" in result
    assert len(authorization_checks) == 2
    assert calls == []


def test_computer_use_is_only_available_to_local_trusted_sandbox_off():
    computer_spec = {
        "type": "function",
        "function": {"name": "computer", "parameters": {"type": "object"}},
    }
    assert is_computer_use_tool_spec(computer_spec)
    assert is_computer_use_tool_spec({"computer_use": {"environment": "browser"}})
    with execution_profile(SecurityProfile.LOCAL_TRUSTED, sandbox_enabled=False):
        assert computer_use_allowed()
    with execution_profile(SecurityProfile.LOCAL_TRUSTED, sandbox_enabled=True):
        assert not computer_use_allowed()
    with execution_profile(SecurityProfile.REMOTE, scope=_remote_scope()):
        assert not computer_use_allowed()


def test_cancel_contract_terminates_lease_if_execution_stop_is_unconfirmed():
    class FakeBackend:
        def __init__(self):
            self.cancel_call = None
            self.terminated = []

        def cancel_execution(self, execution_handle, *, reason):
            self.cancel_call = (execution_handle, reason)
            return CancellationResult(execution_stopped=False)

        def terminate(self, lease_handle):
            self.terminated.append(lease_handle)

    backend = FakeBackend()
    result = cancel_execution_safely(
        backend, "execution-1", "lease-1", reason="user stop"
    )

    assert backend.cancel_call == ("execution-1", "user stop")
    assert backend.terminated == ["lease-1"]
    assert not result.safe_to_reuse
    assert result.lease_terminated


def test_remote_user_prompt_submit_hook_cannot_spawn_host_command(
    monkeypatch, tmp_path
):
    from uagent.web_impl.agent_worker import _web_turn_execution_context
    from uagent.web_impl.rooms import WebRoom, web_manager

    calls = []
    monkeypatch.setattr(
        hooks_engine.subprocess,
        "run",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )
    monkeypatch.setattr(web_manager, "execution_profile", "remote", raising=False)
    monkeypatch.setattr(web_manager, "sandbox_enabled", False, raising=False)
    hooks = {
        "UserPromptSubmit": [
            {"type": "command", "command": "echo host-hook-must-not-run"}
        ]
    }
    identity = IdentityContext("alice", True, "oidc")
    turn = TurnContext.from_identity(
        identity,
        entry_point="web",
        room_id="remote-hook-room",
        project_id="project-1",
        session_id="session-1",
    )
    room = WebRoom("remote-hook-room")
    with _web_turn_execution_context(room, turn, identity, str(tmp_path)):
        results = hooks_engine.fire_user_prompt_submit("hello", hooks=hooks)

    assert calls == []
    assert len(results) == 1
    assert not results[0]["ok"]
    assert "remote" in results[0]["error"]


def test_remote_human_ask_response_is_bound_to_initiating_principal(monkeypatch):
    from uagent.web_impl.rooms import WebRoom, web_manager
    from uagent.web_impl.routes_ws import _human_ask_response_is_authorized

    room = WebRoom("shared-room")
    room._human_ask_expected_principal_id = "alice"
    monkeypatch.setattr(web_manager, "execution_profile", "remote", raising=False)

    assert _human_ask_response_is_authorized(room, "alice")
    assert not _human_ask_response_is_authorized(room, "bob")
    room._human_ask_expected_principal_id = ""
    assert not _human_ask_response_is_authorized(room, "alice")


def test_web_human_ask_revalidates_current_room_principal(monkeypatch):
    from uagent.runtime.identity_context import (
        IdentityContext,
        TurnContext,
        call_with_turn_context,
    )
    from uagent.runtime.execution_broker import trusted_web_scope
    from uagent.web_impl.init import _remote_human_ask_authorized
    from uagent.web_impl.rooms import WebRoom, web_manager

    identity = IdentityContext("alice", True, "oidc")
    turn = TurnContext.from_identity(
        identity,
        entry_point="web",
        room_id="room-1",
        project_id="project-1",
        session_id="session-1",
    )
    scope = trusted_web_scope(turn, turn.room_id)
    assert scope is not None
    room = WebRoom(turn.room_id)

    class Connection:
        def __init__(self):
            self.identity = identity
            self.authorized = True

        def validate_authentication_configuration(self):
            return None

        def validate_room_access(self, *, touch_activity=True):
            if not self.authorized:
                raise PermissionError("membership revoked")

    connection = Connection()
    room._connection_contexts["connection-1"] = connection
    monkeypatch.setattr(web_manager, "execution_profile", "remote", raising=False)

    with execution_profile(SecurityProfile.REMOTE, scope=scope):
        assert call_with_turn_context(
            turn,
            _remote_human_ask_authorized,
            room,
            identity_context=identity,
        )
        connection.authorized = False
        assert not call_with_turn_context(
            turn,
            _remote_human_ask_authorized,
            room,
            identity_context=identity,
        )


def test_web_turn_profile_blocks_user_prompt_submit_host_hook(monkeypatch):
    from uagent.web_impl.agent_worker import _web_turn_execution_context
    from uagent.web_impl.rooms import WebRoom, web_manager

    calls = []
    monkeypatch.setattr(
        hooks_engine.subprocess,
        "run",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )
    monkeypatch.setattr(web_manager, "execution_profile", "remote", raising=False)
    monkeypatch.setattr(web_manager, "sandbox_enabled", False, raising=False)
    room = WebRoom("room-1")
    identity = SimpleNamespace(
        authenticated=True,
        principal_id="alice",
        authn_kind="oidc",
    )
    turn = SimpleNamespace(
        authenticated=True,
        entry_point="web",
        room_id="room-1",
        principal_id="alice",
        project_id="project-1",
        authn_kind="oidc",
    )
    hooks = {
        "UserPromptSubmit": [
            {"type": "command", "command": "echo host-hook-must-not-run"}
        ]
    }

    with _web_turn_execution_context(room, turn, identity, "project-path"):
        results = hooks_engine.fire_user_prompt_submit("hello", hooks=hooks)

    assert calls == []
    assert len(results) == 1
    assert not results[0]["ok"]
    assert "remote" in results[0]["error"]


def test_remote_parallel_safety_check_does_not_load_plugins(monkeypatch):
    calls = []
    monkeypatch.setattr(
        tools, "_ensure_loaded", lambda: calls.append("plugin_load") or None
    )
    with execution_profile(
        SecurityProfile.REMOTE,
        scope=_remote_scope(),
        authorization_check=lambda: True,
    ):
        assert not tools.is_parallel_safe("unregistered_plugin_tool", {})
    assert calls == []


def test_remote_host_execution_parallel_safety_follows_policy(monkeypatch):
    monkeypatch.setitem(tools._RUNNERS, "git_ops", lambda _args: "unused")
    # In the A2A host mode (--sandbox off) the tool runs on the Host,
    # so the parallel decision follows the ordinary policy
    # classification, like a local turn.
    with execution_profile(
        SecurityProfile.REMOTE,
        scope=_remote_scope(),
        authorization_check=lambda: True,
        remote_host_execution=True,
    ):
        assert tools.is_parallel_safe("git_ops", {"command": "status"})
        assert not tools.is_parallel_safe("git_ops", {"command": "commit"})
        assert not tools.is_parallel_safe("unregistered_plugin_tool", {})
    # Without the host permission, a sandboxed Remote turn keeps
    # non-brokered tools serial.
    with execution_profile(
        SecurityProfile.REMOTE,
        scope=_remote_scope(),
        authorization_check=lambda: True,
    ):
        assert not tools.is_parallel_safe("git_ops", {"command": "status"})


def test_llm_tool_loop_rejects_unregistered_remote_tool_before_plugin_load(
    monkeypatch,
):
    plugin_loads = []

    def record_plugin_load():
        plugin_loads.append("load")

    monkeypatch.setattr(tools, "_ensure_loaded", record_plugin_load)
    core = SimpleNamespace(
        show_tool_output=False,
        set_status=lambda *args: None,
        log_message=lambda *args: None,
    )
    tool_calls = [
        {
            "id": "unknown-remote-tool",
            "type": "function",
            "function": {
                "name": "unregistered_plugin_tool",
                "arguments": "{}",
            },
        }
    ]
    messages = []

    with execution_profile(
        SecurityProfile.REMOTE,
        scope=_remote_scope(),
        authorization_check=lambda: True,
    ):
        _execute_tool_calls(
            tool_calls_list=tool_calls,
            messages=messages,
            core=core,
            cache_mgr=SimpleNamespace(record_file_access=lambda *_args: None),
        )

    assert plugin_loads == []
    assert (
        "unknown" in messages[-1]["content"]
        or "execution denied" in messages[-1]["content"]
    )


def test_web_turn_authorization_rechecks_live_room_membership(monkeypatch, tmp_path):
    from uagent.web_impl import connection_identity
    from uagent.web_impl.agent_worker import _web_turn_authorization_valid
    from uagent.web_impl.rooms import WebRoom

    identity = IdentityContext("alice", True, "oidc")
    turn = TurnContext.from_identity(
        identity,
        entry_point="web",
        room_id="room-1",
        project_id="project-1",
        session_id="session-1",
        server_bound_project=True,
    )
    room = WebRoom("room-1")
    membership_active = True

    def require_room_access(_identity, _room_id, *, touch_activity=True):
        if not membership_active:
            raise PermissionError("membership revoked")
        return "project-1", False

    monkeypatch.setattr(connection_identity, "require_room_access", require_room_access)

    assert _web_turn_authorization_valid(room, turn, identity, str(tmp_path))
    membership_active = False
    assert not _web_turn_authorization_valid(room, turn, identity, str(tmp_path))


def test_local_sandbox_revocation_closes_bound_room_lease(monkeypatch, tmp_path):
    from uagent.runtime.execution_broker import (
        IsolationLevel,
        SandboxCapabilities,
        SandboxCapability,
        current_authorization_valid,
        current_scope,
    )
    from uagent import tools
    from uagent.runtime import mxc_backend
    from uagent.web_impl import connection_identity
    from uagent.web_impl.agent_worker import _web_turn_execution_context
    from uagent.web_impl.rooms import WebRoom, web_manager

    identity = IdentityContext("local-user", True, "local")
    turn = TurnContext.from_identity(
        identity,
        entry_point="web",
        room_id="local-room",
        project_id="project-1",
        session_id="session-1",
        server_bound_project=True,
    )
    room = WebRoom("local-room")
    membership_active = True
    closed_scopes = []
    sandbox_calls = []
    capabilities = SandboxCapabilities(
        isolation_level=IsolationLevel.PROCESS,
        available=frozenset(SandboxCapability),
    )

    class FakeSandboxManager:
        def __init__(self):
            self.capabilities = capabilities

        def activate_scope(self, _scope):
            pass

        def revoke_scope(self, scope):
            closed_scopes.append(scope)
            return None

        def close_scope(self, scope):
            closed_scopes.append(scope)

        def run_tool(self, scope, name, args):
            sandbox_calls.append((scope, name, args))
            return "unexpected sandbox result"

    monkeypatch.setattr(
        web_manager, "execution_profile", "local_trusted", raising=False
    )
    monkeypatch.setattr(web_manager, "sandbox_enabled", True, raising=False)
    monkeypatch.setattr(
        web_manager, "sandbox_session_manager", FakeSandboxManager(), raising=False
    )

    def require_room_access(_identity, _room_id, *, touch_activity=True):
        if not membership_active:
            raise PermissionError("membership revoked")
        return "project-1", False

    monkeypatch.setattr(connection_identity, "require_room_access", require_room_access)
    monkeypatch.setattr(
        mxc_backend, "current_session_manager", lambda: FakeSandboxManager()
    )
    context = _web_turn_execution_context(room, turn, identity, str(tmp_path))
    with context:
        scope = current_scope()
        assert scope is not None
        web_manager.bind_sandbox_scope(room, scope)
        assert current_authorization_valid()

        membership_active = False
        result = tools.run_tool("file_exists", {"path": "must-not-run"})
        assert "authorization" in result

    assert room.current_sandbox_scope() is None
    assert closed_scopes == [scope]
    assert sandbox_calls == []


def test_web_broker_operation_is_rejected_when_room_membership_is_revoked(
    monkeypatch, tmp_path
):
    from uagent.web_impl import connection_identity
    from uagent.web_impl.agent_worker import _web_turn_authorization_valid
    from uagent.web_impl.rooms import WebRoom

    monkeypatch.setenv("UAGENT_POLICY_FILE", str(tmp_path / "policy.json"))
    (tmp_path / "policy.json").write_text("{}", encoding="utf-8")
    identity = IdentityContext("alice", True, "oidc")
    turn = TurnContext.from_identity(
        identity,
        entry_point="web",
        room_id="room-1",
        project_id="project-1",
        session_id="session-1",
        server_bound_project=True,
    )
    room = WebRoom("room-1")
    membership_active = True
    calls = []
    monkeypatch.setattr(
        tools,
        "_ensure_loaded",
        lambda: calls.append("runner registry loaded"),
    )
    monkeypatch.setitem(
        tools._RUNNERS, "get_current_time", lambda _args: "should not execute"
    )
    monkeypatch.setitem(tools._TOOL_TRACE_FLAGS, "get_current_time", False)

    def require_room_access(_identity, _room_id, *, touch_activity=True):
        if not membership_active:
            raise PermissionError("membership revoked")
        return "project-1", False

    monkeypatch.setattr(connection_identity, "require_room_access", require_room_access)
    scope = trusted_web_scope(turn, room.room_id)
    assert scope is not None

    def authorize():
        return _web_turn_authorization_valid(room, turn, identity, str(tmp_path))

    # The confirmation/execution boundary rechecks the live membership; revoke
    # it between the first admission check and the final pre-execution check.
    checks = []

    def revoke_between_checks():
        nonlocal membership_active
        checks.append(True)
        if len(checks) == 2:
            membership_active = False
        return authorize()

    with execution_profile(
        SecurityProfile.REMOTE,
        scope=scope,
        authorization_check=revoke_between_checks,
    ):
        result = tools.run_tool("get_current_time", {})

    assert "authorization" in result
    assert checks == [True, True]
    assert calls == []


def test_computer_use_tool_specs_are_filtered_for_remote_and_sandbox_profiles(
    monkeypatch,
):
    computer = {
        "type": "function",
        "function": {"name": "computer", "parameters": {"type": "object"}},
    }
    ordinary = {
        "type": "function",
        "function": {"name": "calculator", "parameters": {"type": "object"}},
    }
    monkeypatch.setattr(tools, "_ensure_loaded", lambda: None)
    monkeypatch.setattr(tools, "TOOL_SPECS", [computer, ordinary])
    monkeypatch.setattr(tools, "_TOOL_SPECS_DIRTY", True)
    monkeypatch.setattr(tools, "_TOOL_SPECS_CACHE", None)
    monkeypatch.setattr(tools, "_TOOL_SPECS_CACHE_EMBEDDED", None)
    monkeypatch.setattr(tools, "_ANALYZE_IMAGE_HIDDEN", None)

    with execution_profile(SecurityProfile.REMOTE, scope=_remote_scope()):
        remote_specs = tools.get_tool_specs()
    assert [spec["function"]["name"] for spec in remote_specs] == ["calculator"]

    from uagent.runtime import mxc_backend

    with execution_profile(SecurityProfile.LOCAL_TRUSTED, sandbox_enabled=True):
        sandbox_specs = tools.get_tool_specs()
    assert {spec["function"]["name"] for spec in sandbox_specs} == set(
        mxc_backend.sandbox_routed_tool_names()
    )


@pytest.mark.parametrize(
    ("profile", "sandbox_enabled"),
    [
        (SecurityProfile.REMOTE, False),
        (SecurityProfile.REMOTE, True),
        (SecurityProfile.LOCAL_TRUSTED, True),
    ],
)
def test_computer_use_alias_is_denied_before_tool_loading(
    monkeypatch, profile, sandbox_enabled
):
    loads = []
    monkeypatch.setattr(tools, "_ensure_loaded", lambda: loads.append(True))
    scope = _remote_scope() if profile is SecurityProfile.REMOTE else None

    with execution_profile(profile, sandbox_enabled=sandbox_enabled, scope=scope):
        result = tools.run_tool("computer_use", {"action": "screenshot"})

    assert "Computer Use is disabled" in result
    assert loads == []
