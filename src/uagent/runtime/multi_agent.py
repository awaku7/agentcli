"""Small multi-agent orchestration primitives built on the DAG runtime."""

from __future__ import annotations

import asyncio
import inspect
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable

from .workspace_context import (
    WorkspaceExecutionContext,
    WorkspaceMode,
    bind_workspace_context,
)
from .workspace_manager import WorkspaceManager


@dataclass(frozen=True)
class AgentTask:
    name: str
    run: Callable[[dict[str, Any]], Awaitable[Any] | Any]
    workspace_mode: WorkspaceMode = "shared"

    def __post_init__(self) -> None:
        if self.workspace_mode not in {"shared", "worktree"}:
            raise ValueError("workspace_mode must be 'shared' or 'worktree'")


async def _await_task_after_cancellation(task: asyncio.Task[Any]) -> Any:
    """Wait for a shielded operation to finish despite repeated cancellation."""
    while True:
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            if task.done():
                return task.result()


async def run_agents(
    tasks: list[AgentTask],
    *,
    fail_fast: bool = True,
    workspace_manager: WorkspaceManager | None = None,
    repository_path: str | Path | None = None,
    session_id: str | None = None,
) -> dict[str, Any]:
    """Run independent agents, optionally assigning isolated Git worktrees.

    Shared tasks keep the legacy empty context. Worktree tasks receive a
    task-scoped context containing their workspace identifiers and execute
    inside a ContextVar-bound root so file tools can resolve paths there.
    Worktrees are retained after the task finishes; this function never merges
    or deletes them.
    """
    names = [task.name for task in tasks]
    if len(set(names)) != len(names):
        raise ValueError("duplicate agent task name")

    needs_worktree = any(task.workspace_mode == "worktree" for task in tasks)
    if needs_worktree:
        if workspace_manager is None:
            raise ValueError("workspace_manager is required for worktree tasks")
        if repository_path is None or not str(repository_path).strip():
            raise ValueError("repository_path is required for worktree tasks")
        if session_id is None or not session_id.strip():
            raise ValueError("session_id is required for worktree tasks")

    async def invoke(task: AgentTask) -> tuple[str, Any]:
        if task.workspace_mode == "shared":
            with bind_workspace_context(None):
                value = task.run({})
                if inspect.isawaitable(value):
                    value = await value
            return task.name, value

        assert workspace_manager is not None
        assert repository_path is not None
        assert session_id is not None
        create_operation = asyncio.create_task(
            asyncio.to_thread(
                workspace_manager.create,
                repository_path,
                session_id=session_id,
                task_id=task.name,
                agent_name=task.name,
            )
        )
        try:
            workspace = await asyncio.shield(create_operation)
        except asyncio.CancelledError as cancellation:
            try:
                workspace = await _await_task_after_cancellation(create_operation)
            except BaseException as create_error:
                cancellation.add_note(
                    "Workspace creation did not produce a workspace after "
                    f"cancellation: {type(create_error).__name__}: {create_error}"
                )
            else:
                try:
                    workspace_manager.mark_completed(workspace.workspace_id)
                except Exception as state_error:
                    cancellation.add_note(
                        "Could not finalize the cancelled workspace: "
                        f"{type(state_error).__name__}: {state_error}"
                    )
            raise
        task_context = {
            "workspace_id": workspace.workspace_id,
            "workspace_mode": "worktree",
            "workspace_root": str(workspace.workspace_path),
            "repo_root": str(workspace.repo_root),
            "branch_name": workspace.branch_name,
        }
        execution_context = WorkspaceExecutionContext(
            root=workspace.workspace_path,
            mode="worktree",
            workspace_id=workspace.workspace_id,
        )
        try:
            with bind_workspace_context(execution_context):
                value = task.run(task_context)
                if inspect.isawaitable(value):
                    value = await value
        except BaseException as task_error:
            try:
                # The task has stopped, but keep its worktree and original
                # exception so cleanup/recovery remains explicit.
                workspace_manager.mark_completed(workspace.workspace_id)
            except Exception as state_error:
                task_error.add_note(
                    "Could not finalize the failed workspace: "
                    f"{type(state_error).__name__}: {state_error}"
                )
            raise
        await asyncio.to_thread(
            workspace_manager.mark_completed, workspace.workspace_id
        )
        return task.name, value

    if fail_fast:
        pairs = await asyncio.gather(*(invoke(task) for task in tasks))
        return dict(pairs)

    results: dict[str, Any] = {}
    outcomes = await asyncio.gather(
        *(invoke(task) for task in tasks), return_exceptions=True
    )
    for task, outcome in zip(tasks, outcomes):
        results[task.name] = outcome
    return results


__all__ = ["AgentTask", "run_agents"]
