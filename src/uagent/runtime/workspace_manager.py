"""Manage isolated Git worktrees for UAG tasks."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator, Sequence

from ..utils.paths import get_state_dir

_REPOSITORY_LOCKS: dict[str, threading.RLock] = {}
_REPOSITORY_LOCKS_GUARD = threading.Lock()
# New files are copied into Git for a snapshot, and into every worktree.
_MAX_SNAPSHOT_BYTES = 100 * 1024 * 1024
# Not links, whose "contents" cannot be merged.
_FILE_MODES = {"100644", "100755"}


class WorkspaceManagerError(RuntimeError):
    """Raised when a workspace cannot be managed safely.

    ``code`` names the reasons a user can do something about.
    """

    def __init__(self, message: str = "", *, code: str = "") -> None:
        super().__init__(message)
        self.code = code


class WorkspaceConfirmationRequired(WorkspaceManagerError):
    """Raised when a destructive workspace operation lacks confirmation."""


@dataclass(frozen=True)
class Workspace:
    """Persisted identity and location of a task workspace."""

    workspace_id: str
    session_id: str
    task_id: str
    agent_name: str | None
    repo_root: Path
    git_common_dir: Path
    workspace_path: Path
    branch_name: str
    base_commit: str
    state: str
    created_at: str
    updated_at: str
    last_error_code: str | None = None


@dataclass(frozen=True)
class WorkspaceStatus:
    """Live Git status for one registered workspace."""

    workspace_id: str
    dirty: bool
    dirty_paths: tuple[str, ...]
    ahead_commits: int


@dataclass(frozen=True)
class WorkspaceReconciliation:
    """Non-destructive report from comparing registry and Git state."""

    interrupted_creates: tuple[str, ...] = ()
    missing_worktrees: tuple[str, ...] = ()
    completed_removals: tuple[str, ...] = ()
    unregistered_worktrees: tuple[str, ...] = ()
    unavailable_repositories: tuple[str, ...] = ()


class WorkspaceManager:
    """Create and inspect persistent, task-scoped Git worktrees.

    The registry lives under the UAG state directory by default. Worktree
    contents are never copied into the registry; Git remains the source of
    truth for the working tree and branch state.
    """

    def __init__(
        self,
        *,
        worktree_root: str | Path | None = None,
        registry_path: str | Path | None = None,
        git_executable: str | None = None,
        busy_timeout_ms: int = 5000,
        lock_timeout_seconds: float = 10.0,
    ) -> None:
        state_root = get_state_dir() / "workspaces"
        self.worktree_root = self._absolute_path(
            worktree_root if worktree_root is not None else state_root / "trees"
        )
        self.registry_path = self._absolute_path(
            registry_path
            if registry_path is not None
            else state_root / "workspaces.sqlite3"
        )
        executable = git_executable or shutil.which("git")
        if not executable:
            raise WorkspaceManagerError("Git executable was not found")
        self._git_executable = str(executable)
        self._lock_timeout_seconds = max(float(lock_timeout_seconds), 0.0)
        self._db_lock = threading.RLock()
        self._closed = False
        self.registry_path.parent.mkdir(parents=True, exist_ok=True)
        wait_ms = max(int(busy_timeout_ms), 0)
        try:
            self._connection = sqlite3.connect(
                self.registry_path,
                timeout=wait_ms / 1000.0,
                isolation_level=None,
                check_same_thread=False,
            )
            self._connection.row_factory = sqlite3.Row
            self._connection.execute(f"PRAGMA busy_timeout = {wait_ms}")
            self._connection.execute("PRAGMA journal_mode = WAL")
            self._connection.execute("PRAGMA synchronous = NORMAL")
            self._connection.executescript("""
                CREATE TABLE IF NOT EXISTS workspaces (
                    workspace_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    agent_name TEXT,
                    repo_root TEXT NOT NULL,
                    git_common_dir TEXT NOT NULL,
                    workspace_path TEXT NOT NULL UNIQUE,
                    branch_name TEXT NOT NULL UNIQUE,
                    base_commit TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN (
                        'preparing', 'active', 'completed', 'retained',
                        'cleanup_pending', 'failed'
                    )),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_error_code TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_workspaces_session_created
                    ON workspaces(session_id, created_at, workspace_id);
                CREATE INDEX IF NOT EXISTS idx_workspaces_repo_state
                    ON workspaces(git_common_dir, state, created_at);
            """)
            columns = {
                str(row["name"])
                for row in self._connection.execute("PRAGMA table_info(workspaces)")
            }
            if "last_error_code" not in columns:
                self._connection.execute(
                    "ALTER TABLE workspaces ADD COLUMN last_error_code TEXT"
                )
        except sqlite3.Error as exc:
            raise WorkspaceManagerError(
                f"could not open workspace registry: {exc}"
            ) from exc

    @staticmethod
    def _absolute_path(path: str | Path) -> Path:
        return Path(path).expanduser().absolute().resolve(strict=False)

    @staticmethod
    def _is_within(path: Path, root: Path) -> bool:
        try:
            path.relative_to(root)
        except ValueError:
            return False
        return True

    @staticmethod
    def _slug(value: str, *, fallback: str) -> str:
        slug = re.sub(r"[^A-Za-z0-9_-]+", "-", value).strip("-_")
        return slug[:40] or fallback

    @staticmethod
    def _timestamp() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="microseconds")

    def _ensure_open(self) -> None:
        if self._closed:
            raise WorkspaceManagerError("workspace manager is closed")

    @contextmanager
    def _repository_lock(self, git_common_dir: Path) -> Iterator[None]:
        """Serialize Git lifecycle operations across threads and processes."""
        key = os.path.normcase(str(git_common_dir.resolve(strict=False)))
        with _REPOSITORY_LOCKS_GUARD:
            thread_lock = _REPOSITORY_LOCKS.setdefault(key, threading.RLock())
        with thread_lock:
            with self._interprocess_repository_lock(git_common_dir):
                yield

    @contextmanager
    def _interprocess_repository_lock(self, git_common_dir: Path) -> Iterator[None]:
        """Lock a byte in the shared Git metadata directory."""
        self._ensure_open()
        lock_path = git_common_dir / "uag-workspace-manager.lock"
        try:
            if not git_common_dir.is_dir():
                raise WorkspaceManagerError(
                    "Git common directory is unavailable for workspace locking"
                )
            if lock_path.is_symlink():
                raise WorkspaceManagerError("repository workspace lock is a symlink")
            flags = os.O_RDWR | os.O_CREAT
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            file_descriptor = os.open(lock_path, flags, 0o600)
            with os.fdopen(file_descriptor, "r+b") as stream:
                if os.fstat(stream.fileno()).st_size == 0:
                    stream.write(b"\0")
                    stream.flush()
                deadline = time.monotonic() + self._lock_timeout_seconds
                locked = False
                if os.name == "nt":
                    import msvcrt

                    while not locked:
                        stream.seek(0)
                        try:
                            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                            locked = True
                        except OSError as exc:
                            if time.monotonic() >= deadline:
                                raise WorkspaceManagerError(
                                    "timed out waiting for repository workspace lock"
                                ) from exc
                            time.sleep(0.05)
                    try:
                        yield
                    finally:
                        stream.seek(0)
                        msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    while not locked:
                        try:
                            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                            locked = True
                        except BlockingIOError as exc:
                            if time.monotonic() >= deadline:
                                raise WorkspaceManagerError(
                                    "timed out waiting for repository workspace lock"
                                ) from exc
                            time.sleep(0.05)
                    try:
                        yield
                    finally:
                        fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
        except WorkspaceManagerError:
            raise
        except OSError as exc:
            raise WorkspaceManagerError(
                f"could not acquire repository workspace lock: {exc}"
            ) from exc

    def _run_git(
        self,
        args: Sequence[str],
        *,
        cwd: Path,
        env: dict[str, str] | None = None,
        stdin: str = "",
        output: Path | None = None,
    ) -> str:
        """Run Git and return what it prints, or write it unchanged to ``output``."""
        self._ensure_open()
        written = None
        try:
            written = output.open("wb") if output is not None else None
            result = subprocess.run(
                [self._git_executable, *args],
                cwd=cwd,
                input=stdin,
                stdout=written or subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
                check=False,
                env={
                    **{
                        key: value
                        for key, value in os.environ.items()
                        if not key.upper().startswith("GIT_")
                    },
                    "GIT_TERMINAL_PROMPT": "0",
                    **(env or {}),
                },
            )
        except FileNotFoundError as exc:
            raise WorkspaceManagerError("Git executable was not found") from exc
        except subprocess.TimeoutExpired as exc:
            raise WorkspaceManagerError("Git command timed out") from exc
        except OSError as exc:
            raise WorkspaceManagerError(f"could not run Git: {exc}") from exc
        finally:
            if written is not None:
                written.close()

        printed = result.stdout or ""
        if result.returncode != 0:
            detail = result.stderr.strip() or printed.strip()
            raise WorkspaceManagerError(
                f"Git command failed ({result.returncode}): {detail}"
            )
        return printed.rstrip("\r\n")

    def _repository_info(self, repository_path: str | Path) -> tuple[Path, Path, str]:
        if not str(repository_path).strip():
            raise WorkspaceManagerError("repository path is required")
        candidate = self._absolute_path(repository_path)
        if not candidate.is_dir():
            raise WorkspaceManagerError("repository path must be a directory")

        try:
            root_text = self._run_git(["rev-parse", "--show-toplevel"], cwd=candidate)
        except WorkspaceManagerError as exc:
            raise WorkspaceManagerError(
                "path is not a Git repository", code="no_repository"
            ) from exc
        repo_root = self._absolute_path(root_text)

        try:
            common_text = self._run_git(
                ["rev-parse", "--git-common-dir"], cwd=repo_root
            )
        except WorkspaceManagerError as exc:
            raise WorkspaceManagerError(
                "could not resolve Git common directory"
            ) from exc
        common_path = Path(common_text)
        if not common_path.is_absolute():
            common_path = repo_root / common_path
        git_common_dir = self._absolute_path(common_path)

        try:
            base_commit = self._run_git(
                ["rev-parse", "--verify", "HEAD"], cwd=repo_root
            )
        except WorkspaceManagerError as exc:
            raise WorkspaceManagerError(
                "repository needs an initial commit before creating a worktree",
                code="no_repository",
            ) from exc
        return repo_root, git_common_dir, base_commit

    def _repo_key(self, git_common_dir: Path) -> str:
        normalized = os.path.normcase(str(git_common_dir))
        return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]

    def _record_from_row(self, row: sqlite3.Row) -> Workspace:
        return Workspace(
            workspace_id=str(row["workspace_id"]),
            session_id=str(row["session_id"]),
            task_id=str(row["task_id"]),
            agent_name=(
                str(row["agent_name"]) if row["agent_name"] is not None else None
            ),
            repo_root=Path(str(row["repo_root"])),
            git_common_dir=Path(str(row["git_common_dir"])),
            workspace_path=Path(str(row["workspace_path"])),
            branch_name=str(row["branch_name"]),
            base_commit=str(row["base_commit"]),
            state=str(row["state"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
            last_error_code=(
                str(row["last_error_code"])
                if row["last_error_code"] is not None
                else None
            ),
        )

    def _get_row(self, workspace_id: str) -> sqlite3.Row:
        self._ensure_open()
        with self._db_lock:
            row = self._connection.execute(
                "SELECT * FROM workspaces WHERE workspace_id = ?",
                (workspace_id,),
            ).fetchone()
        if row is None:
            raise WorkspaceManagerError(f"unknown workspace: {workspace_id}")
        return row

    def _check_supported(self, repo_root: Path, commit: str) -> None:
        """Refuse a repository whose files a worktree would not hold."""
        if self._is_within(self.worktree_root, repo_root):
            raise WorkspaceManagerError("worktree root must be outside the repository")
        if self._is_within(self.registry_path, repo_root):
            raise WorkspaceManagerError("registry path must be outside the repository")
        if (repo_root / ".gitmodules").is_file():
            raise WorkspaceManagerError(
                "repositories with submodules are not supported for isolated workspaces"
            )
        try:
            tree_entries = self._run_git(
                ["ls-tree", "-r", "--full-tree", commit], cwd=repo_root
            )
        except WorkspaceManagerError as exc:
            raise WorkspaceManagerError("could not inspect repository tree") from exc
        if any(line.startswith("160000 commit ") for line in tree_entries.splitlines()):
            raise WorkspaceManagerError(
                "repositories with submodules are not supported for isolated workspaces"
            )

    def create(
        self,
        repository_path: str | Path,
        *,
        session_id: str,
        task_id: str,
        agent_name: str | None = None,
        base_commit: str | None = None,
    ) -> Workspace:
        """Create a worktree from a clean repository at its current HEAD.

        With ``base_commit``, usually a ``snapshot``, it starts from that commit
        instead, and uncommitted changes of the repository do not matter.
        """
        self._ensure_open()
        if not isinstance(session_id, str) or not session_id.strip():
            raise WorkspaceManagerError("session_id is required")
        if not isinstance(task_id, str) or not task_id.strip():
            raise WorkspaceManagerError("task_id is required")

        repo_root, git_common_dir, _ = self._repository_info(repository_path)
        with self._repository_lock(git_common_dir):
            repo_root, locked_common_dir, head = self._repository_info(repo_root)
            carries_changes = base_commit is not None
            base_commit = base_commit or head
            if locked_common_dir != git_common_dir:
                raise WorkspaceManagerError("repository identity changed during setup")
            self._check_supported(repo_root, base_commit)

            try:
                dirty_output = self._run_git(
                    ["status", "--porcelain", "--untracked-files=all"], cwd=repo_root
                )
            except WorkspaceManagerError as exc:
                raise WorkspaceManagerError(
                    "could not inspect repository status"
                ) from exc
            if dirty_output and not carries_changes:
                raise WorkspaceManagerError(
                    "repository has uncommitted changes; worktree creation was refused",
                    code="uncommitted_changes",
                )

            workspace_id = uuid.uuid4().hex
            session_slug = self._slug(session_id, fallback="session")
            task_slug = self._slug(task_id, fallback="task")
            branch_name = f"uag/{session_slug}/{task_slug}-{workspace_id[:8]}"
            workspace_path = self._absolute_path(
                self.worktree_root / self._repo_key(git_common_dir) / workspace_id
            )
            if self._is_within(workspace_path, repo_root):
                raise WorkspaceManagerError(
                    "worktree path must be outside the repository"
                )
            if workspace_path.exists() or workspace_path.is_symlink():
                raise WorkspaceManagerError("workspace path already exists")

            created_at = self._timestamp()
            row_values = (
                workspace_id,
                session_id,
                task_id,
                agent_name,
                str(repo_root),
                str(git_common_dir),
                str(workspace_path),
                branch_name,
                base_commit,
                "preparing",
                created_at,
                created_at,
            )
            workspace_path.parent.mkdir(parents=True, exist_ok=True)
            with self._db_lock:
                try:
                    self._connection.execute("BEGIN IMMEDIATE")
                    self._connection.execute(
                        """INSERT INTO workspaces (
                            workspace_id, session_id, task_id, agent_name,
                            repo_root, git_common_dir, workspace_path, branch_name,
                            base_commit, state, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        row_values,
                    )
                    self._connection.execute("COMMIT")
                except sqlite3.IntegrityError as exc:
                    if self._connection.in_transaction:
                        self._connection.execute("ROLLBACK")
                    raise WorkspaceManagerError(
                        "workspace branch or path already exists"
                    ) from exc
                except sqlite3.Error as exc:
                    if self._connection.in_transaction:
                        self._connection.execute("ROLLBACK")
                    raise WorkspaceManagerError(
                        f"could not persist workspace: {exc}"
                    ) from exc

            try:
                self._run_git(
                    [
                        # A hook of the project is for the user's own checkouts.
                        *(
                            ("-c", "core.hooksPath=/dev/null")
                            if carries_changes
                            else ()
                        ),
                        "worktree",
                        "add",
                        "-b",
                        branch_name,
                        str(workspace_path),
                        base_commit,
                    ],
                    cwd=repo_root,
                )
            except WorkspaceManagerError:
                try:
                    self._set_state(
                        workspace_id, "failed", error_code="git_create_failed"
                    )
                except WorkspaceManagerError:
                    pass
                raise

            try:
                self._set_state(workspace_id, "active")
            except WorkspaceManagerError as exc:
                raise WorkspaceManagerError(
                    "worktree was created but registry state could not be updated; "
                    f"run reconcile for workspace {workspace_id}"
                ) from exc

            return self.get_workspace(workspace_id)

    def get_workspace(self, workspace_id: str) -> Workspace:
        """Return one persisted workspace record."""
        return self._record_from_row(self._get_row(workspace_id))

    def list_workspaces(self, *, session_id: str | None = None) -> list[Workspace]:
        """List workspaces in deterministic creation order."""
        self._ensure_open()
        self.reconcile()
        with self._db_lock:
            if session_id is None:
                rows = self._connection.execute(
                    "SELECT * FROM workspaces ORDER BY rowid"
                ).fetchall()
            else:
                rows = self._connection.execute(
                    "SELECT * FROM workspaces WHERE session_id = ? ORDER BY rowid",
                    (session_id,),
                ).fetchall()
        return [self._record_from_row(row) for row in rows]

    @staticmethod
    def _normalized_path(path: str | Path) -> str:
        return os.path.normcase(str(Path(path).resolve(strict=False)))

    @staticmethod
    def _parse_worktree_paths(output: str) -> set[str]:
        return {
            WorkspaceManager._normalized_path(line.removeprefix("worktree "))
            for line in output.splitlines()
            if line.startswith("worktree ")
        }

    def _discover_managed_worktrees(self) -> list[tuple[Path, Path]]:
        """Find live linked worktrees below this manager's external root."""
        if not self.worktree_root.is_dir() or self.worktree_root.is_symlink():
            return []
        discovered: list[tuple[Path, Path]] = []
        try:
            repository_dirs = tuple(self.worktree_root.iterdir())
        except OSError:
            return []
        for repository_dir in repository_dirs:
            if repository_dir.is_symlink() or not repository_dir.is_dir():
                continue
            try:
                candidates = tuple(repository_dir.iterdir())
            except OSError:
                continue
            for candidate in candidates:
                if candidate.is_symlink() or not candidate.is_dir():
                    continue
                git_file = candidate / ".git"
                if not git_file.is_file():
                    continue
                try:
                    common_text = self._run_git(
                        ["rev-parse", "--git-common-dir"], cwd=candidate
                    )
                    common_dir = Path(common_text)
                    if not common_dir.is_absolute():
                        common_dir = candidate / common_dir
                    common_dir = self._absolute_path(common_dir)
                    if self._repo_key(common_dir) != repository_dir.name:
                        continue
                    output = self._run_git(
                        ["worktree", "list", "--porcelain"], cwd=candidate
                    )
                except WorkspaceManagerError:
                    continue
                if self._normalized_path(candidate) in self._parse_worktree_paths(
                    output
                ):
                    discovered.append((common_dir, self._absolute_path(candidate)))
        return discovered

    def _all_rows(self) -> list[sqlite3.Row]:
        with self._db_lock:
            return self._connection.execute(
                "SELECT * FROM workspaces ORDER BY rowid"
            ).fetchall()

    def _rows_for_repository(self, git_common_dir: str) -> list[sqlite3.Row]:
        with self._db_lock:
            return self._connection.execute(
                "SELECT * FROM workspaces WHERE git_common_dir = ? ORDER BY rowid",
                (git_common_dir,),
            ).fetchall()

    def _delete_record(self, workspace_id: str) -> None:
        with self._db_lock:
            try:
                self._connection.execute("BEGIN IMMEDIATE")
                self._connection.execute(
                    "DELETE FROM workspaces WHERE workspace_id = ?",
                    (workspace_id,),
                )
                self._connection.execute("COMMIT")
            except sqlite3.Error as exc:
                if self._connection.in_transaction:
                    self._connection.execute("ROLLBACK")
                raise WorkspaceManagerError(
                    f"could not update workspace registry: {exc}"
                ) from exc

    def reconcile(self) -> WorkspaceReconciliation:
        """Reconcile registry rows with Git without deleting worktree data.

        Interrupted creation rows are marked failed. A confirmed removal that
        completed in Git but not in SQLite is finalized in the registry. Other
        missing or unregistered worktrees are reported, never auto-removed.
        """
        self._ensure_open()
        rows = self._all_rows()
        repositories: dict[str, Path] = {}
        for row in rows:
            repositories.setdefault(
                str(row["git_common_dir"]), Path(str(row["repo_root"]))
            )

        interrupted: list[str] = []
        missing: list[str] = []
        completed_removals: list[str] = []
        unavailable: list[str] = []
        for common_text, repo_root in repositories.items():
            common_dir = Path(common_text)
            try:
                with self._repository_lock(common_dir):
                    # Creation/removal may have completed while this operation
                    # waited for the repository lock. Never apply lifecycle
                    # decisions from the earlier registry snapshot.
                    repository_rows = self._rows_for_repository(common_text)
                    if not repository_rows:
                        continue
                    try:
                        worktree_output = self._run_git(
                            ["worktree", "list", "--porcelain"], cwd=repo_root
                        )
                    except WorkspaceManagerError:
                        unavailable.append(common_text)
                        continue
                    registered = self._parse_worktree_paths(worktree_output)
                    for row in repository_rows:
                        workspace_id = str(row["workspace_id"])
                        workspace_path = Path(str(row["workspace_path"]))
                        normalized = self._normalized_path(workspace_path)
                        path_present = (
                            workspace_path.exists() or workspace_path.is_symlink()
                        )
                        real_directory = (
                            not workspace_path.is_symlink() and workspace_path.is_dir()
                        )
                        is_registered = normalized in registered
                        state = str(row["state"])

                        if state == "cleanup_pending":
                            if not path_present:
                                self._delete_record(workspace_id)
                                completed_removals.append(workspace_id)
                            elif not real_directory or not is_registered:
                                self._set_state(
                                    workspace_id,
                                    "failed",
                                    error_code="cleanup_state_mismatch",
                                )
                                missing.append(workspace_id)
                            continue

                        if state == "preparing":
                            error_code = (
                                "creation_interrupted"
                                if real_directory and is_registered
                                else "creation_incomplete"
                            )
                            self._set_state(
                                workspace_id, "failed", error_code=error_code
                            )
                            interrupted.append(workspace_id)
                        elif state in {"active", "completed", "retained"} and (
                            not real_directory or not is_registered
                        ):
                            self._set_state(
                                workspace_id,
                                "failed",
                                error_code="worktree_missing",
                            )
                            missing.append(workspace_id)
            except WorkspaceManagerError as exc:
                if "workspace lock" in str(
                    exc
                ) or "common directory is unavailable" in str(exc):
                    unavailable.append(common_text)
                    continue
                raise

        known_paths = {
            self._normalized_path(str(row["workspace_path"]))
            for row in self._all_rows()
        }
        unregistered = tuple(
            sorted(
                str(path)
                for _, path in self._discover_managed_worktrees()
                if self._normalized_path(path) not in known_paths
            )
        )
        return WorkspaceReconciliation(
            interrupted_creates=tuple(interrupted),
            missing_worktrees=tuple(missing),
            completed_removals=tuple(completed_removals),
            unregistered_worktrees=unregistered,
            unavailable_repositories=tuple(unavailable),
        )

    def _verify_worktree(self, workspace: Workspace) -> None:
        if (
            workspace.workspace_path.is_symlink()
            or not workspace.workspace_path.is_dir()
        ):
            raise WorkspaceManagerError(
                "workspace path is missing or is not a real directory"
            )
        try:
            output = self._run_git(
                ["worktree", "list", "--porcelain"], cwd=workspace.repo_root
            )
        except WorkspaceManagerError as exc:
            raise WorkspaceManagerError("workspace repository is unavailable") from exc

        expected = os.path.normcase(str(workspace.workspace_path.resolve()))
        registered = {
            os.path.normcase(line.removeprefix("worktree "))
            for line in output.splitlines()
            if line.startswith("worktree ")
        }
        if expected not in registered:
            raise WorkspaceManagerError(
                "workspace path is not a registered Git worktree"
            )

    @staticmethod
    def _dirty_paths(status_output: str) -> tuple[str, ...]:
        return tuple(
            line[3:]
            for line in status_output.splitlines()
            if len(line) > 3 and line[:2] != "  "
        )

    def status(self, workspace_id: str) -> WorkspaceStatus:
        """Inspect live dirtiness and commits ahead of the captured base."""
        workspace = self.get_workspace(workspace_id)
        self._verify_worktree(workspace)
        try:
            status_output = self._run_git(
                [
                    "-c",
                    "core.quotepath=false",
                    "status",
                    "--porcelain=v1",
                    "--untracked-files=all",
                    "--ignored=matching",
                ],
                cwd=workspace.workspace_path,
            )
        except WorkspaceManagerError as exc:
            raise WorkspaceManagerError("could not inspect workspace status") from exc
        try:
            ahead_output = self._run_git(
                ["rev-list", "--count", f"{workspace.base_commit}..HEAD"],
                cwd=workspace.workspace_path,
            )
        except WorkspaceManagerError as exc:
            raise WorkspaceManagerError("workspace base commit is unavailable") from exc
        dirty_paths = self._dirty_paths(status_output)
        return WorkspaceStatus(
            workspace_id=workspace.workspace_id,
            dirty=bool(dirty_paths),
            dirty_paths=dirty_paths,
            ahead_commits=int(ahead_output or "0"),
        )

    def _set_state(
        self,
        workspace_id: str,
        state: str,
        *,
        error_code: str | None = None,
    ) -> Workspace:
        self._get_row(workspace_id)
        updated_at = self._timestamp()
        with self._db_lock:
            self._connection.execute(
                "UPDATE workspaces SET state = ?, updated_at = ?, last_error_code = ? "
                "WHERE workspace_id = ?",
                (state, updated_at, error_code, workspace_id),
            )
        return self.get_workspace(workspace_id)

    def mark_completed(self, workspace_id: str) -> Workspace:
        """Mark a finished task while keeping its worktree available."""
        return self._set_state(workspace_id, "completed")

    def retain(self, workspace_id: str) -> Workspace:
        """Keep a workspace beyond the task's normal completion boundary."""
        return self._set_state(workspace_id, "retained")

    def remove(self, workspace_id: str, *, confirmed: bool = False) -> None:
        """Remove a clean worktree with no task commits after confirmation.

        The local branch is intentionally kept so removing a worktree can never
        discard task commits or silently remove a branch reference.
        """
        self._ensure_open()
        if confirmed is not True:
            raise WorkspaceConfirmationRequired(
                "removing a workspace requires confirmed=True"
            )
        workspace = self.get_workspace(workspace_id)
        if workspace.state in {"preparing", "active"}:
            raise WorkspaceManagerError(
                "cannot remove an active workspace; mark the task completed first"
            )

        with self._repository_lock(workspace.git_common_dir):
            workspace = self.get_workspace(workspace_id)
            if workspace.state in {"preparing", "active"}:
                raise WorkspaceManagerError(
                    "cannot remove an active workspace; mark the task completed first"
                )
            self._verify_worktree(workspace)
            current_status = self.status(workspace_id)
            if current_status.dirty:
                raise WorkspaceManagerError("cannot remove a dirty workspace")
            if current_status.ahead_commits:
                raise WorkspaceManagerError(
                    "cannot remove a workspace with unmerged commits"
                )

            self._set_state(workspace_id, "cleanup_pending")
            try:
                self._run_git(
                    ["worktree", "remove", str(workspace.workspace_path)],
                    cwd=workspace.repo_root,
                )
            except Exception as exc:
                if isinstance(exc, WorkspaceManagerError):
                    raise
                raise WorkspaceManagerError(
                    f"could not remove workspace: {exc}"
                ) from exc

            self._delete_record(workspace_id)

    def _stage_all(
        self, root: Path, *options: str, env: dict[str, str] | None = None
    ) -> None:
        """Stage the files of a worktree as they are, whatever Git was told.

        Files can be marked as not to be looked at: "S" for skip-worktree, a
        small letter for assume-unchanged. What the user or an agent sees
        counts, so their entries are made anew. Only a missing "S" file keeps
        its mark: it is not deleted, but left out by a sparse checkout.
        """
        git = ["-c", "core.safecrlf=false", "-c", "core.hooksPath=/dev/null"]
        # Otherwise Git refuses new files outside of a sparse checkout.
        git += ["-c", "core.sparseCheckout=false"]
        listed = self._run_git([*git, "ls-files", "-s", "-v", "-z"], cwd=root, env=env)
        entries = ""
        for line in filter(None, listed.split("\0")):
            tag, entry = line.split(" ", 1)
            if tag == "S" or tag.islower():
                name = entry.split("\t", 1)[1]
                if tag not in "Ss" or os.path.lexists(root / name):
                    entries += f"{entry}\0"
        if entries:
            # Removing the marks is not enough: Git can have noted the size and
            # time of a changed file for the old contents. New entries have none.
            self._run_git(
                [*git, "update-index", "-z", "--index-info"],
                cwd=root,
                env=env,
                stdin=entries,
            )
        self._run_git([*git, "add", "-A", *options], cwd=root, env=env)

    def snapshot(self, repository_path: str | Path) -> tuple[Path, str]:
        """The files as they are now, as a commit that no branch points to.

        Holds uncommitted changes and new files, but not ignored ones. The
        user's index, branch and files are not touched. Returns the root of the
        repository and the commit.
        """
        self._ensure_open()
        repo_root, _common_dir, head = self._repository_info(repository_path)
        new_files = self._run_git(
            ["ls-files", "--others", "--exclude-standard", "-z"], cwd=repo_root
        )
        size = 0
        for name in filter(None, new_files.split("\0")):
            try:
                size += (repo_root / name).lstat().st_size
            except OSError:
                continue
        if size > _MAX_SNAPSHOT_BYTES:
            raise WorkspaceManagerError("the files that Git does not track are too big")

        index = Path(self._run_git(["rev-parse", "--git-path", "index"], cwd=repo_root))
        with tempfile.TemporaryDirectory(prefix="uag-index-") as folder:
            own_index = Path(folder) / "index"
            if (repo_root / index).is_file():
                shutil.copy2(repo_root / index, own_index)
            env = {"GIT_INDEX_FILE": str(own_index)}
            self._stage_all(repo_root, env=env)
            tree = self._run_git(["write-tree"], cwd=repo_root, env=env)
        # Also a repository inside this one, which Git records as a submodule.
        self._check_supported(repo_root, tree)
        if tree == self._run_git(["rev-parse", "HEAD^{tree}"], cwd=repo_root):
            return repo_root, head
        commit = self._run_git(
            [
                *("-c", "user.name=uag", "-c", "user.email=uag@localhost"),
                *("commit-tree", tree, "-p", head, "-m", "uag: files of a task"),
            ],
            cwd=repo_root,
        )
        return repo_root, commit

    def export_patch(
        self, workspace_id: str, target: Path
    ) -> tuple[tuple[str, ...], str]:
        """Write all changes of a worktree to ``target``.

        Returns the changed files and the tree with the result. Also files that
        Git ignores count: a new worktree has none, so the task made them.
        Without changes nothing is written.
        """
        workspace = self.get_workspace(workspace_id)
        # Git cannot list the worktrees while another one is added or removed.
        with self._repository_lock(workspace.git_common_dir):
            self._verify_worktree(workspace)
        cwd = workspace.workspace_path
        self._stage_all(cwd, "-f")
        tree = self._run_git(["write-tree"], cwd=cwd)
        files = self._write_diff(cwd, workspace.base_commit, tree, target)
        return files, tree

    def _write_diff(
        self, cwd: Path, old: str, new: str, target: Path, *, context: int = 3
    ) -> tuple[str, ...]:
        """Write the changes between two trees to ``target``; return the files."""
        diff = ["diff-tree", "-r", "--no-renames"]
        names = self._run_git([*diff, "--name-only", "-z", old, new], cwd=cwd)
        files = tuple(filter(None, names.split("\0")))
        if not files:
            return ()
        target.parent.mkdir(parents=True, exist_ok=True)
        # The options keep the user's settings for diffs out of the patch.
        self._run_git(
            [
                *diff,
                *("-p", "--binary", "--full-index", "--no-color", "--no-ext-diff"),
                *("--no-textconv", "--src-prefix=a/", "--dst-prefix=b/"),
                *(f"--unified={context}", "--inter-hunk-context=0"),
                f"--output={target}",
                old,
                new,
            ],
            cwd=cwd,
        )
        if not target.is_file() or not target.stat().st_size:
            raise WorkspaceManagerError("could not save the changes of the workspace")
        return files

    def merge_into_files(
        self, repo_root: Path, base: str, tree: str, patch: Path
    ) -> None:
        """Make the changes from ``base`` to ``tree`` in the user's files.

        All or nothing: fails if the files were changed at the same places since
        ``base``. The changes are merged and not found by their context, which
        could be a text elsewhere that looks the same. ``patch`` becomes what
        was really changed, for taking it back.
        """
        _root, now = self.snapshot(repo_root)
        with tempfile.TemporaryDirectory(prefix="uag-merge-") as folder:
            merged = self._merge_trees(repo_root, base, now, tree, Path(folder))
            exact = Path(folder) / "exact.patch"
            # With whole files as context, Git applies it to these files only.
            if not self._write_diff(repo_root, now, merged, exact, context=10**8):
                patch.unlink(missing_ok=True)
                return
            undo = Path(folder) / "undo.patch"
            self._write_diff(repo_root, now, merged, undo)
            self._run_git(
                [
                    *("-c", "core.safecrlf=false", "apply", "--whitespace=nowarn"),
                    str(exact),
                ],
                cwd=repo_root,
            )
            shutil.copyfile(undo, patch)

    def _merge_trees(
        self, repo_root: Path, base: str, ours: str, theirs: str, folder: Path
    ) -> str:
        """Merge two trees that come from ``base``; fails on a conflict."""
        env = {"GIT_INDEX_FILE": str(folder / "index")}
        self._run_git(
            ["read-tree", "-i", "-m", "--aggressive", base, ours, theirs],
            cwd=repo_root,
            env=env,
        )
        unmerged: dict[str, dict[str, tuple[str, str]]] = {}
        listed = self._run_git(["ls-files", "-u", "-z"], cwd=repo_root, env=env)
        for entry in filter(None, listed.split("\0")):
            facts, name = entry.split("\t", 1)
            mode, blob, stage = facts.split()
            unmerged.setdefault(name, {})[stage] = (mode, blob)
        for name, stages in unmerged.items():
            if len(stages) != 3 or not _FILE_MODES.issuperset(
                mode for mode, _blob in stages.values()
            ):
                raise WorkspaceManagerError(f"conflicting changes: {name}")
            (base_mode, base_blob), (mode, blob), (their_mode, their_blob) = (
                stages[stage] for stage in "123"
            )
            if mode == base_mode:
                mode = their_mode
            if blob == base_blob:
                blob = their_blob
            elif their_blob not in (base_blob, blob):
                blob = self._merge_blobs(repo_root, base_blob, blob, their_blob, folder)
            self._run_git(
                ["update-index", "--cacheinfo", f"{mode},{blob},{name}"],
                cwd=repo_root,
                env=env,
            )
        return self._run_git(["write-tree"], cwd=repo_root, env=env)

    def _merge_blobs(
        self, repo_root: Path, base: str, ours: str, theirs: str, folder: Path
    ) -> str:
        """Merge three versions of a file; fails on a conflict or without text."""
        files = [str(folder / name) for name in ("ours", "base", "theirs")]
        for file, blob in zip(files, (ours, base, theirs)):
            self._run_git(["cat-file", "blob", blob], cwd=repo_root, output=Path(file))
        self._run_git(["merge-file", "-q", *files], cwd=repo_root)
        return self._run_git(
            ["hash-object", "-w", "--no-filters", files[0]], cwd=repo_root
        )

    def discard(self, workspace_id: str) -> None:
        """Remove a worktree with everything in it, and its branch.

        For worktrees whose changes were exported or are not wanted. A branch
        that got a commit in the meantime is kept.
        """
        workspace = self.get_workspace(workspace_id)
        with self._repository_lock(workspace.git_common_dir):
            if not self._is_within(workspace.workspace_path, self.worktree_root):
                raise WorkspaceManagerError("workspace is outside the managed folder")
            if workspace.workspace_path.exists():
                self._verify_worktree(workspace)
                self._set_state(workspace_id, "cleanup_pending")
                self._run_git(
                    ["worktree", "remove", "--force", str(workspace.workspace_path)],
                    cwd=workspace.repo_root,
                )
            branch = f"refs/heads/{workspace.branch_name}"
            try:
                self._run_git(
                    ["update-ref", "-d", branch, workspace.base_commit],
                    cwd=workspace.repo_root,
                )
            except WorkspaceManagerError:
                pass
            self._delete_record(workspace_id)

    def discard_abandoned(self, agent_name: str, *, days: float) -> None:
        """Discard worktrees that a crashed or killed process left behind."""
        oldest = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        for row in self._all_rows():
            if row["agent_name"] == agent_name and row["updated_at"] < oldest:
                try:
                    self.discard(row["workspace_id"])
                except (OSError, WorkspaceManagerError):
                    continue

    def close(self) -> None:
        """Close the registry connection; safe to call more than once."""
        if self._closed:
            return
        with self._db_lock:
            if not self._closed:
                self._connection.close()
                self._closed = True

    def __enter__(self) -> WorkspaceManager:
        self._ensure_open()
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


__all__ = [
    "Workspace",
    "WorkspaceConfirmationRequired",
    "WorkspaceManager",
    "WorkspaceManagerError",
    "WorkspaceReconciliation",
    "WorkspaceStatus",
]
