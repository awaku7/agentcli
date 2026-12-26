"""Run one task in a Git worktree of its own and report what it left there."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from .workspace_context import (
    WorkspaceExecutionContext,
    bind_workspace_context,
    current_workdir,
)
from .workspace_manager import Workspace, WorkspaceManager, WorkspaceManagerError


@dataclass
class WorktreeTask:
    """The worktree of a task; ``changed_files`` is filled when the task ends."""

    workspace: Workspace
    root: Path
    changed_files: tuple[str, ...] = ()
    status_error: str = ""
    # Nothing was left in it, so the worktree and its branch are gone.
    removed: bool = False

    def localize(self, path: str) -> str:
        """The worktree's copy of a file of the parent's checkout."""
        candidate = Path(path).expanduser()
        if not candidate.is_absolute():
            return str(self.root / candidate)
        try:
            inside = candidate.resolve().relative_to(self.workspace.repo_root.resolve())
        except (OSError, RuntimeError, ValueError):
            return path
        return str(self.workspace.workspace_path / inside)


def session_id_for_worktree() -> str:
    """The session a worktree is recorded for, whatever started the task."""
    try:
        from .identity_context import get_current_turn_context

        turn = get_current_turn_context()
        if turn is not None and turn.session_id:
            return str(turn.session_id)
    except Exception:
        pass
    try:
        from .execution_broker import current_scope

        scope = current_scope()
        if scope is not None and scope.scope_id:
            return str(scope.scope_id)
    except Exception:
        pass
    from .. import core

    return str(getattr(core, "session_id", "") or "").strip() or "local"


@contextmanager
def worktree_task(name: str) -> Iterator[WorktreeTask]:
    """Bind a new worktree of the current repository while the block runs.

    A worktree with changes is kept afterwards, also when the block fails.
    One without any change or commit is removed with its branch.
    """
    from .execution_broker import current_sandbox_enabled

    if current_sandbox_enabled():
        raise WorkspaceManagerError("not available in a sandboxed session")
    start = Path(current_workdir()).resolve()
    with WorkspaceManager() as manager:
        workspace = manager.create(
            start, session_id=session_id_for_worktree(), task_id=name, agent_name=name
        )
        root = workspace.workspace_path
        try:
            # Relative paths mean the same folder as in the parent.
            inside = root / start.relative_to(workspace.repo_root.resolve())
            if inside.is_dir():
                root = inside
        except ValueError:
            pass
        task = WorktreeTask(workspace=workspace, root=root)
        try:
            context = WorkspaceExecutionContext(
                root=root, mode="worktree", workspace_id=workspace.workspace_id
            )
            with bind_workspace_context(context):
                yield task
        finally:
            try:
                manager.mark_completed(workspace.workspace_id)
                status = manager.status(workspace.workspace_id)
                task.changed_files = status.dirty_paths
                if not status.dirty and not status.ahead_commits:
                    manager.remove_unused(workspace.workspace_id)
                    task.removed = True
            except Exception as exc:
                # Do not hide how the task itself ended.
                task.status_error = f"{type(exc).__name__}: {exc}"


__all__ = ["WorktreeTask", "session_id_for_worktree", "worktree_task"]
