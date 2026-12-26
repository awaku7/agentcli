"""Task-scoped workspace execution context for tool path and backup policy."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Literal

WorkspaceMode = Literal["shared", "worktree"]


@dataclass(frozen=True)
class WorkspaceExecutionContext:
    """Resolved root and lifecycle identity for one running task."""

    root: Path
    mode: WorkspaceMode = "shared"
    workspace_id: str | None = None

    def __post_init__(self) -> None:
        if self.mode not in {"shared", "worktree"}:
            raise ValueError("workspace mode must be 'shared' or 'worktree'")
        try:
            root = Path(self.root).expanduser().resolve(strict=True)
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            raise ValueError("workspace root must be a directory") from exc
        if not root.is_dir():
            raise ValueError("workspace root must be a directory")
        if self.mode == "worktree" and not str(self.workspace_id or "").strip():
            raise ValueError("workspace_id is required for worktree mode")
        object.__setattr__(self, "root", root)


_CURRENT_WORKSPACE_CONTEXT: ContextVar[WorkspaceExecutionContext | None] = ContextVar(
    "uagent_workspace_execution_context", default=None
)


def current_workspace_context() -> WorkspaceExecutionContext | None:
    """Return the task-local workspace context, if one is bound."""
    return _CURRENT_WORKSPACE_CONTEXT.get()


def current_workdir_root() -> Path:
    """Return the task-local root, falling back to the process working directory."""
    context = current_workspace_context()
    return context.root if context is not None else Path.cwd().resolve()


def automatic_backups_enabled() -> bool:
    """Keep legacy backups in shared workdirs, but avoid duplicates in worktrees."""
    context = current_workspace_context()
    return context is None or context.mode != "worktree"


@contextmanager
def bind_workspace_context(
    context: WorkspaceExecutionContext | None,
) -> Iterator[WorkspaceExecutionContext | None]:
    """Bind or clear a workspace in the current async task or worker thread."""
    if context is not None and not isinstance(context, WorkspaceExecutionContext):
        raise TypeError("context must be a WorkspaceExecutionContext or None")
    token: Token[WorkspaceExecutionContext | None] = _CURRENT_WORKSPACE_CONTEXT.set(
        context
    )
    try:
        yield context
    finally:
        _CURRENT_WORKSPACE_CONTEXT.reset(token)


__all__ = [
    "WorkspaceExecutionContext",
    "WorkspaceMode",
    "automatic_backups_enabled",
    "bind_workspace_context",
    "current_workdir_root",
    "current_workspace_context",
]
