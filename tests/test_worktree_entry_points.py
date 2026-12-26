"""A turn of each entry point starts a sub-agent that writes in a worktree.

Only the two models are fakes. The turn loop, the tool dispatcher, Git and the
files are real, and the process stays in the parent's checkout.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

import uagent.core as core_mod
from tests.test_registry_chat_parity import _Core
from tests.test_round_integration_regressions import (
    DeterministicTestWorkspaceKeyProvider,
)
from tests.test_sub_agent_worktree import git, native
from tests.test_sub_agent_worktree import repo as repo  # noqa: F401  (fixture)
from uagent import uagent_llm
from uagent.runtime.turn_context_runtime import call_with_resolved_turn_context
from uagent.runtime.workspace_manager import WorkspaceManager

CALL = {
    "agent_name": "general",
    "task": "write new.txt",
    "permission_level": "worktree_write",
}


@pytest.fixture()
def turn(repo, monkeypatch):  # noqa: F811
    """Run one turn whose model starts the sub-agent; return the tool result."""
    monkeypatch.setenv("UAGENT_PROVIDER", "deepseek")
    monkeypatch.setenv("UAGENT_RESPONSES", "0")
    monkeypatch.setenv("UAGENT_STREAMING", "0")
    monkeypatch.setattr(core_mod, "tools_enabled", True)
    monkeypatch.setattr(
        "uagent.runtime.round_identity.CredentialStoreWorkspaceKeyProvider",
        lambda: DeterministicTestWorkspaceKeyProvider(),
    )
    native(
        monkeypatch,
        [
            ("read_file", {"filename": "a.txt"}),
            ("create_file", {"filename": "new.txt", "content": "new"}),
        ],
    )
    requests: list[dict] = []

    def create(**kwargs):
        requests.append(kwargs)
        calls = None
        if len(requests) == 1:
            function = SimpleNamespace(name="run_sub_agent", arguments=json.dumps(CALL))
            calls = [SimpleNamespace(id="c1", type="function", function=function)]
        message = SimpleNamespace(role="assistant", content="ok", tool_calls=calls)
        reason = "tool_calls" if calls else "stop"
        return SimpleNamespace(
            id="r",
            choices=[SimpleNamespace(message=message, finish_reason=reason)],
            usage=None,
        )

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
    )
    core = _Core()
    monkeypatch.setattr(core_mod, "responses_state", core.responses_state)

    def run(host) -> dict:
        messages = [{"role": "user", "content": "go"}]
        host(
            uagent_llm.run_llm_rounds,
            "deepseek",
            client,
            "deepseek-chat",
            messages,
            core=core,
            make_client_fn=lambda _core: ("deepseek", client, "deepseek-chat"),
            append_result_to_outfile_fn=lambda _text: None,
            try_open_images_from_text_fn=lambda _text: None,
        )
        result = [m for m in requests[-1]["messages"] if m["role"] == "tool"][-1]
        return json.loads(result["content"])

    return run


def check(repo: Path, result: dict) -> None:  # noqa: F811
    assert result["ok"], result
    tree = result["d"]["worktree"]
    root = Path(tree["path"])
    assert (root / "new.txt").read_text("utf-8") == "new"
    assert tree["changed_files"] == ["new.txt"]
    assert not (repo / "new.txt").exists()
    assert git(repo, "status", "--porcelain") == ""
    assert Path.cwd() == repo


def test_cli(repo, turn) -> None:  # noqa: F811
    from uagent.cli_impl.main import run_turn_on_worker
    from uagent.runtime.display_channel import DisplayChannel

    core = SimpleNamespace(
        interrupt_lock=threading.Lock(),
        interrupt_requested=False,
        auto_pilot_exit_lock=threading.Lock(),
        auto_pilot_exit_requested=False,
        human_ask_queue=None,
    )

    def host(fn, *args, **kwargs):
        # The turn runs on a worker thread, as in the CLI.
        return call_with_resolved_turn_context(
            lambda *a, **k: run_turn_on_worker(
                core, fn, *a, channel=DisplayChannel(), **k
            ),
            *args,
            entry_point="cli",
            project_path=str(repo),
            session_id="cli-session",
            **kwargs,
        )

    result = turn(host)
    check(repo, result)
    assert result["d"]["worktree"]["branch"].startswith("uag/cli-session/general-")


def test_gui(repo, turn) -> None:  # noqa: F811
    def host(fn, *args, **kwargs):
        # What the GUI worker's ``_run_gui_turn`` does.
        return call_with_resolved_turn_context(
            fn,
            *args,
            entry_point="gui",
            project_path=str(repo),
            session_id="gui-session",
            **kwargs,
        )

    check(repo, turn(host))


def test_web(repo, turn, monkeypatch, tmp_path) -> None:  # noqa: F811
    pytest.importorskip("fastapi.testclient")
    from uagent.runtime.identity_context import IdentityContext, TurnContext
    from uagent.runtime.session_store import SessionStore, project_id_from_path
    from uagent.web_impl import agent_worker
    from uagent.web_impl.rooms import WebRoom

    monkeypatch.setattr(agent_worker, "resolve_identity_mode", lambda: "local")
    manager = agent_worker.web_manager
    monkeypatch.setattr(manager, "execution_profile", "local_trusted", raising=False)
    monkeypatch.setattr(manager, "sandbox_enabled", False, raising=False)
    monkeypatch.setattr(
        agent_worker.providers,
        "make_client",
        lambda _core: ("deepseek", object(), "deepseek-chat"),
    )
    elsewhere = tmp_path / "server"
    elsewhere.mkdir()
    with SessionStore(tmp_path / "sessions.sqlite3") as store:
        session = store.create_session(project="p", entry_point="web")
        core = SimpleNamespace(
            log_message=lambda _message: None,
            auto_pilot_active=False,
            interrupt_lock=threading.Lock(),
            interrupt_requested=False,
            status_busy=False,
            status_label="IDLE",
            _last_round_outcome={},
            session_store=store,
            session_id=session.session_id,
            _session_store_active_id=session.session_id,
        )
        monkeypatch.setattr(agent_worker, "core", core)

        def host(fn, *args, **kwargs):
            monkeypatch.setattr(
                agent_worker.llm_util,
                "run_llm_rounds",
                lambda *_a, **_k: fn(*args, **kwargs),
            )
            room = WebRoom("room")
            room.base_dir = str(repo)
            room.history_initialized = True
            room.private_session = True
            identity = {
                "principal_id": "local",
                "authenticated": True,
                "authn_kind": "local",
            }
            # The server works elsewhere; the room's folder is the repository.
            monkeypatch.chdir(elsewhere)
            agent_worker.run_agent_worker(
                room,
                "go",
                turn_context=TurnContext(
                    room_id="room",
                    project_id=project_id_from_path(str(repo)),
                    session_id=session.session_id,
                    entry_point="web",
                    private_session=True,
                    **identity,
                ),
                identity_context=IdentityContext(**identity),
                project_path=str(repo),
            )
            assert Path.cwd() == elsewhere
            monkeypatch.chdir(repo)

        check(repo, turn(host))


def test_a2a(repo, monkeypatch) -> None:  # noqa: F811
    testclient = pytest.importorskip("fastapi.testclient")
    from uagent.a2a import server
    from uagent.a2a.task_store import InMemoryTaskStore
    from uagent.tools import configure_default_confirmation, set_confirmation_callback

    native(monkeypatch, [("create_file", {"filename": "new.txt", "content": "new"})])

    async def allow():
        return {"subject": "test"}

    monkeypatch.setenv("UAGENT_A2A_AGUI_ENABLED", "1")
    monkeypatch.setattr(server, "require_bearer_auth", allow)
    monkeypatch.setattr(server, "_build_task_store", InMemoryTaskStore)
    monkeypatch.setattr(core_mod, "tools_enabled", True)
    configure_default_confirmation()
    try:
        client = testclient.TestClient(
            server.build_app(credential_store=object(), sandbox_required=False)
        )

        def call(**extra) -> dict:
            payload = {"toolCall": {"name": "run_sub_agent", "args": CALL}, **extra}
            with client.stream("POST", "/agui/run", json=payload) as response:
                assert response.status_code == 200, response.read()
                for line in response.iter_lines():
                    if line.startswith("data: "):
                        event = json.loads(line[len("data: ") :])
                        if event["type"] in ("RUN_FINISHED", "RUN_ERROR"):
                            return event
            raise AssertionError("the run did not finish")

        call(permissionMode="plan")
        with WorkspaceManager() as manager:
            assert manager.list_workspaces() == []
        finished = call()
        check(repo, json.loads(finished["toolResult"]["content"]))
    finally:
        set_confirmation_callback(None)


def test_a2a_tools_of_a_sub_agent_are_authorized() -> None:
    """The task waits for ``run_sub_agent`` while that calls its own tools."""
    from uagent.a2a.engine import (
        _a2a_task_authorization_is_current,
        _trusted_a2a_task_scope,
    )
    from uagent.runtime.execution import (
        current_lifecycle,
        lifecycle_execution,
        mark_tool_waiting,
    )
    from uagent.runtime.execution_broker import SecurityProfile, execution_profile

    scope = _trusted_a2a_task_scope("task", ".")
    with (
        execution_profile(SecurityProfile.REMOTE, sandbox_enabled=False, scope=scope),
        lifecycle_execution(),
    ):
        assert _a2a_task_authorization_is_current(scope)
        mark_tool_waiting()
        assert _a2a_task_authorization_is_current(scope)
        current_lifecycle().cancel()
        assert not _a2a_task_authorization_is_current(scope)
