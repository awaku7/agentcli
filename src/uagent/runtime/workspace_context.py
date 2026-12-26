"""Task-scoped workspace execution context for tool path and backup policy."""

from __future__ import annotations

import os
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


def current_workdir() -> str:
    """The working directory to report or start from, as the process names it.

    Unlike ``current_workdir_root`` it does not resolve the process directory,
    whose name can differ from its real path (a mapped drive, for example).
    """
    context = current_workspace_context()
    return str(context.root) if context is not None else os.getcwd()


def resolve_workspace_path(path: str | Path) -> str:
    """Resolve a relative path against the bound task workspace when present."""
    context = current_workspace_context()
    raw_path = str(path)
    if context is None or not raw_path:
        return raw_path
    candidate = Path(raw_path).expanduser()
    if not candidate.is_absolute():
        candidate = context.root / candidate
    return str(candidate)


def existing_workspace_path(value: str) -> str:
    """Resolve ``value`` only when it names something in the task workspace.

    For arguments that can also be a URL or a short name such as ``owner/repo``.
    """
    path = resolve_workspace_path(value)
    return path if path != value and os.path.exists(path) else value


def leaves_worktree(path: str | Path) -> bool:
    """Whether a file found in a task's worktree is a link to somewhere else.

    Git's own data counts as elsewhere. Always False without a worktree.
    """
    context = current_workspace_context()
    if context is None or context.mode != "worktree":
        return False
    try:
        inside = Path(resolve_workspace_path(path)).resolve().relative_to(context.root)
    except (OSError, RuntimeError, ValueError):
        return True
    return any(part.casefold() == ".git" for part in inside.parts)


def automatic_backups_enabled(path: str | Path | None = None) -> bool:
    """Keep shared backups and backups for writes outside a managed worktree."""
    context = current_workspace_context()
    if context is None or context.mode != "worktree":
        return True
    if path is None:
        return False
    try:
        candidate = Path(resolve_workspace_path(path)).resolve(strict=False)
        candidate.relative_to(context.root)
    except (OSError, RuntimeError, ValueError):
        return True
    return False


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
    "current_workdir",
    "current_workdir_root",
    "current_workspace_context",
    "existing_workspace_path",
    "leaves_worktree",
    "resolve_workspace_path",
]
