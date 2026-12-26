"""Run one task in a Git worktree of its own and keep only its changes."""

from __future__ import annotations

import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from ..utils.paths import get_state_dir
from .workspace_context import WorkspaceExecutionContext, bind_workspace_context
from .workspace_manager import WorkspaceManager, WorkspaceManagerError

# Marks the worktrees that this module may discard.
OWNER = "parallel_edits"
_KEEP_WORKTREE_DAYS = 1
_KEEP_PATCH_DAYS = 14


@dataclass
class Snapshot:
    """The files of the user when the tasks started."""

    repo_root: Path
    commit: str
    # The folder the user works in, below ``repo_root``.
    folder: Path


@dataclass
class WorktreeTask:
    """The changes of a task; filled when the task ends."""

    patch: Path
    changed_files: tuple[str, ...] = ()
    # The files with the changes, as a Git tree.
    tree: str = ""
    # Why the changes could not be saved. The worktree is kept then.
    error: str = ""


def _manager() -> WorkspaceManager:
    # Tasks that start together wait for each other's checkout.
    return WorkspaceManager(lock_timeout_seconds=300)


def take_snapshot(folder: str | Path) -> Snapshot:
    """Record the user's files, with uncommitted changes, for new worktrees."""
    from .execution_broker import current_sandbox_enabled

    if current_sandbox_enabled():
        raise WorkspaceManagerError("sandboxed session")
    start = Path(folder).resolve()
    with _manager() as manager:
        _remove_leftovers(manager)
        repo_root, commit = manager.snapshot(start)
    try:
        inside = start.relative_to(repo_root.resolve())
    except ValueError:
        inside = Path()
    return Snapshot(repo_root=repo_root, commit=commit, folder=inside)


def patch_folder() -> Path:
    return get_state_dir() / "workspaces" / "patches"


def _remove_leftovers(manager: WorkspaceManager) -> None:
    """What a killed process left, and patches too old to be taken back."""
    manager.discard_abandoned(OWNER, days=_KEEP_WORKTREE_DAYS)
    oldest = time.time() - _KEEP_PATCH_DAYS * 86400
    try:
        for patch in patch_folder().glob("*.patch"):
            if patch.stat().st_mtime < oldest:
                patch.unlink()
    except OSError:
        pass


def apply_changes(snapshot: Snapshot, task: WorktreeTask) -> bool:
    """Make the changes of a task in the user's files; False if they overlap.

    All or nothing: a file that was changed at the same place since the
    snapshot, by another task or by the user, leaves every file as it is.
    Afterwards the patch of the task is what takes these changes back.
    """
    with _manager() as manager:
        try:
            manager.merge_into_files(
                snapshot.repo_root, snapshot.commit, task.tree, task.patch
            )
        except WorkspaceManagerError:
            return False
    return True


@contextmanager
def worktree_task(
    snapshot: Snapshot, *, session_id: str, patch: Path
) -> Iterator[WorktreeTask]:
    """Bind a new worktree with the user's files while the block runs.

    Afterwards the changes are in ``patch`` and the worktree is gone, also when
    the block fails. The user's own files are not touched.
    """
    with _manager() as manager:
        workspace = manager.create(
            snapshot.repo_root,
            session_id=session_id,
            task_id="task",
            agent_name=OWNER,
            base_commit=snapshot.commit,
        )
        task = WorktreeTask(patch=patch)
        try:
            root = workspace.workspace_path / snapshot.folder
            context = WorkspaceExecutionContext(
                # An empty or ignored folder is not in the snapshot.
                root=root if root.is_dir() else workspace.workspace_path,
                mode="worktree",
                workspace_id=workspace.workspace_id,
            )
            with bind_workspace_context(context):
                yield task
        finally:
            try:
                task.changed_files, task.tree = manager.export_patch(
                    workspace.workspace_id, patch
                )
            except Exception as exc:
                # Do not hide how the task itself ended, nor lose its work.
                task.error = f"{exc} ({workspace.workspace_path})"
                manager.mark_completed(workspace.workspace_id)
            else:
                try:
                    manager.discard(workspace.workspace_id)
                except (OSError, WorkspaceManagerError):
                    # A file is still open, for example. A later run retries.
                    pass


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


__all__ = [
    "Snapshot",
    "WorktreeTask",
    "apply_changes",
    "patch_folder",
    "session_id_for_worktree",
    "take_snapshot",
    "worktree_task",
]
