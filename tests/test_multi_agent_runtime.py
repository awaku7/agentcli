import asyncio
import json
import shutil
import subprocess
import threading
from pathlib import Path

import pytest

from uagent.runtime.multi_agent import AgentTask, run_agents
from uagent.runtime.workspace_context import (
    WorkspaceExecutionContext,
    bind_workspace_context,
    current_workdir_root,
)
from uagent.runtime.workspace_manager import WorkspaceManager


def test_multi_agent_runs_concurrently_and_collects_results() -> None:
    async def scenario() -> None:
        result = await run_agents(
            [
                AgentTask("one", lambda _: "1"),
                AgentTask("two", lambda _: "2"),
            ]
        )
        assert result == {"one": "1", "two": "2"}

    asyncio.run(scenario())


def test_shared_agent_does_not_inherit_parent_worktree_context(tmp_path):
    workspace_root = tmp_path / "parent-worktree"
    workspace_root.mkdir()
    context = WorkspaceExecutionContext(
        root=workspace_root,
        mode="worktree",
        workspace_id="parent-workspace",
    )

    async def scenario() -> dict[str, Path]:
        with bind_workspace_context(context):
            return await run_agents(
                [AgentTask("shared", lambda _context: current_workdir_root())]
            )

    result = asyncio.run(scenario())

    assert result["shared"] == Path.cwd().resolve()


def test_failed_worktree_agent_marks_workspace_completed(tmp_path):
    git = shutil.which("git")
    if git is None:
        pytest.skip("Git is required for workspace manager tests")
    repo = tmp_path / "repo"
    repo.mkdir()

    def run_git(*args: str, cwd=repo) -> str:
        result = subprocess.run(
            [git, *args], cwd=cwd, capture_output=True, text=True, check=False
        )
        if result.returncode != 0:
            raise AssertionError(result.stderr)
        return result.stdout.strip()

    run_git("init")
    run_git("config", "user.name", "Workspace Tests")
    run_git("config", "user.email", "workspace-tests@example.invalid")
    (repo / "README.md").write_text("baseline", encoding="utf-8")
    run_git("add", "README.md")
    run_git("commit", "-m", "initial")

    manager = WorkspaceManager(
        worktree_root=tmp_path / "worktrees",
        registry_path=tmp_path / "workspaces.sqlite3",
    )

    async def failed_worker(_context: dict[str, str]) -> None:
        raise RuntimeError("agent failed")

    async def scenario():
        return await run_agents(
            [AgentTask("broken", failed_worker, workspace_mode="worktree")],
            fail_fast=False,
            workspace_manager=manager,
            repository_path=repo,
            session_id="session-failure",
        )

    try:
        result = asyncio.run(scenario())
        assert isinstance(result["broken"], RuntimeError)
        workspaces = manager.list_workspaces(session_id="session-failure")
        assert len(workspaces) == 1
        assert workspaces[0].state == "completed"
    finally:
        manager.close()


def test_cancelled_worktree_creation_is_finalized_and_retained(tmp_path):
    git = shutil.which("git")
    if git is None:
        pytest.skip("Git is required for workspace manager tests")
    repo = tmp_path / "repo"
    repo.mkdir()

    def run_git(*args: str, cwd=repo) -> str:
        result = subprocess.run(
            [git, *args], cwd=cwd, capture_output=True, text=True, check=False
        )
        if result.returncode != 0:
            raise AssertionError(result.stderr)
        return result.stdout.strip()

    run_git("init")
    run_git("config", "user.name", "Workspace Tests")
    run_git("config", "user.email", "workspace-tests@example.invalid")
    (repo / "README.md").write_text("baseline", encoding="utf-8")
    run_git("add", "README.md")
    run_git("commit", "-m", "initial")

    manager = WorkspaceManager(
        worktree_root=tmp_path / "worktrees",
        registry_path=tmp_path / "workspaces.sqlite3",
    )
    create_started = threading.Event()
    allow_create = threading.Event()
    create_finished = threading.Event()
    original_create = manager.create

    def delayed_create(*args, **kwargs):
        create_started.set()
        assert allow_create.wait(timeout=10)
        try:
            return original_create(*args, **kwargs)
        finally:
            create_finished.set()

    manager.create = delayed_create

    async def scenario():
        operation = asyncio.create_task(
            run_agents(
                [
                    AgentTask(
                        "cancelled", lambda _context: None, workspace_mode="worktree"
                    )
                ],
                workspace_manager=manager,
                repository_path=repo,
                session_id="session-cancelled-create",
            )
        )
        assert await asyncio.to_thread(create_started.wait, 5)
        operation.cancel()
        allow_create.set()
        with pytest.raises(asyncio.CancelledError):
            await operation

    try:
        asyncio.run(scenario())
        assert create_finished.wait(timeout=10)
        workspaces = manager.list_workspaces(session_id="session-cancelled-create")
        assert len(workspaces) == 1
        assert workspaces[0].state == "completed"
        assert workspaces[0].workspace_path.is_dir()
    finally:
        allow_create.set()
        manager.close()


def test_worktree_agent_receives_isolated_root_and_completes_workspace(tmp_path):
    git = shutil.which("git")
    if git is None:
        pytest.skip("Git is required for workspace manager tests")
    repo = tmp_path / "repo"
    repo.mkdir()

    def run_git(*args: str, cwd=repo) -> str:
        result = subprocess.run(
            [git, *args], cwd=cwd, capture_output=True, text=True, check=False
        )
        if result.returncode != 0:
            raise AssertionError(result.stderr)
        return result.stdout.strip()

    run_git("init")
    run_git("config", "user.name", "Workspace Tests")
    run_git("config", "user.email", "workspace-tests@example.invalid")
    (repo / "README.md").write_text("baseline", encoding="utf-8")
    run_git("add", "README.md")
    run_git("commit", "-m", "initial")

    manager = WorkspaceManager(
        worktree_root=tmp_path / "worktrees",
        registry_path=tmp_path / "workspaces.sqlite3",
    )
    observed: dict[str, str] = {}

    async def worker(context: dict[str, str]) -> str:
        from uagent.runtime.workspace_context import current_workdir_root
        from uagent.tools.create_file_tool import run_tool

        root = Path(context["workspace_root"])
        observed["workspace_id"] = context["workspace_id"]
        observed["bound_root"] = str(current_workdir_root())
        payload = json.loads(
            run_tool(
                {
                    "filename": "worker.txt",
                    "content": "isolated result",
                }
            )
        )
        assert payload["ok"] is True
        assert Path(payload["d"]["path"]).parent == root
        return "done"

    async def scenario() -> dict[str, str]:
        return await run_agents(
            [AgentTask("writer", worker, workspace_mode="worktree")],
            workspace_manager=manager,
            repository_path=repo,
            session_id="session-1",
        )

    try:
        result = asyncio.run(scenario())
        assert result == {"writer": "done"}
        workspace = manager.get_workspace(observed["workspace_id"])
        assert workspace.state == "completed"
        assert observed["bound_root"] == str(workspace.workspace_path)
        assert (workspace.workspace_path / "worker.txt").read_text(
            encoding="utf-8"
        ) == "isolated result"
        assert not (repo / "worker.txt").exists()
    finally:
        manager.close()


def test_worktree_agent_requires_manager_root_and_session():
    task = AgentTask("writer", lambda _context: "unused", workspace_mode="worktree")

    async def scenario() -> None:
        with pytest.raises(ValueError, match="workspace_manager"):
            await run_agents([task])

    asyncio.run(scenario())


def test_multi_agent_non_fail_fast_collects_exceptions() -> None:
    async def bad(_: dict) -> None:
        raise RuntimeError("failed")

    async def scenario() -> None:
        result = await run_agents([AgentTask("bad", bad)], fail_fast=False)
        assert isinstance(result["bad"], RuntimeError)
        with pytest.raises(ValueError):
            await run_agents(
                [AgentTask("same", lambda _: 1), AgentTask("same", lambda _: 2)]
            )

    asyncio.run(scenario())


def test_remote_runtime_wait_and_cancel(monkeypatch) -> None:
    from uagent.runtime.remote_agent import RemoteAgentRuntime

    runtime = RemoteAgentRuntime(base_url="https://agent.example")
    statuses = iter(["IN_PROGRESS", "SUCCEEDED"])
    runtime.client.get_task = lambda _task_id: {"task": {"status": next(statuses)}}
    runtime.client.cancel_task = lambda task_id: {
        "task": {"id": task_id, "status": "CANCELLED"}
    }
    result = runtime.wait("task-1", timeout=1, interval=0)
    assert result["task"]["status"] == "SUCCEEDED"
    assert runtime.cancel("task-1")["task"]["status"] == "CANCELLED"
    runtime.close()
