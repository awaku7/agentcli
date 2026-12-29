from __future__ import annotations

import shutil
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from uagent.runtime.workspace_manager import (
    WorkspaceConfirmationRequired,
    WorkspaceManager,
    WorkspaceManagerError,
)


@pytest.fixture
def git_repo(tmp_path):
    git = shutil.which("git")
    if git is None:
        pytest.skip("Git is required for workspace manager tests")

    repo = tmp_path / "repo"
    repo.mkdir()

    def run(*args: str, cwd=repo) -> str:
        result = subprocess.run(
            [git, *args], cwd=cwd, capture_output=True, text=True, check=False
        )
        if result.returncode != 0:
            raise AssertionError(result.stderr)
        return result.stdout.strip()

    run("init")
    run("config", "user.name", "Workspace Tests")
    run("config", "user.email", "workspace-tests@example.invalid")
    (repo / "README.md").write_text("baseline", encoding="utf-8")
    run("add", "README.md")
    run("commit", "-m", "initial")
    return repo, run


@pytest.fixture
def manager(tmp_path):
    state = tmp_path / "state"
    instance = WorkspaceManager(
        worktree_root=state / "worktrees",
        registry_path=state / "workspaces.sqlite3",
    )
    yield instance
    instance.close()


def test_create_persists_worktree_and_preserves_parent_head(
    git_repo, manager, tmp_path
):
    repo, git = git_repo
    original_head = git("rev-parse", "HEAD")

    workspace = manager.create(
        repo, session_id="session-1", task_id="worker-1", agent_name="coder"
    )

    assert workspace.repo_root == repo.resolve()
    assert workspace.workspace_path.is_dir()
    assert repo not in workspace.workspace_path.parents
    assert workspace.base_commit == original_head
    assert workspace.branch_name.startswith("uag/session-1/worker-1-")
    assert git("rev-parse", "HEAD") == original_head
    assert git("rev-parse", "HEAD", cwd=workspace.workspace_path) == original_head
    assert manager.get_workspace(workspace.workspace_id) == workspace
    assert manager.list_workspaces(session_id="session-1") == [workspace]

    manager.close()
    reopened = WorkspaceManager(
        worktree_root=tmp_path / "state" / "worktrees",
        registry_path=tmp_path / "state" / "workspaces.sqlite3",
    )
    try:
        assert reopened.get_workspace(workspace.workspace_id) == workspace
    finally:
        reopened.close()


def test_create_resolves_repository_root_from_subdirectory(git_repo, manager):
    repo, _ = git_repo
    nested = repo / "src"
    nested.mkdir()

    workspace = manager.create(nested, session_id="s", task_id="t")

    assert workspace.repo_root == repo.resolve()


def test_git_environment_overrides_do_not_redirect_repository_commands(
    git_repo, manager, monkeypatch
):
    repo, _ = git_repo
    monkeypatch.setenv("GIT_DIR", str(repo / "missing-git-dir"))

    workspace = manager.create(repo, session_id="s", task_id="t")

    assert workspace.repo_root == repo.resolve()
    assert workspace.workspace_path.is_dir()


@pytest.mark.parametrize("dirty_kind", ["unstaged", "staged", "untracked"])
def test_create_rejects_dirty_source_without_creating_worktree(
    git_repo, manager, dirty_kind
):
    repo, git = git_repo
    if dirty_kind == "unstaged":
        (repo / "README.md").write_text("changed", encoding="utf-8")
    elif dirty_kind == "staged":
        (repo / "README.md").write_text("changed", encoding="utf-8")
        git("add", "README.md")
    else:
        (repo / "new.txt").write_text("untracked", encoding="utf-8")

    with pytest.raises(WorkspaceManagerError, match="uncommitted changes"):
        manager.create(repo, session_id="s", task_id="t")

    assert manager.list_workspaces() == []
    assert git("worktree", "list", "--porcelain").count("worktree ") == 1


def test_create_rejects_non_repository_and_empty_repository(tmp_path, manager):
    not_a_repo = tmp_path / "not-a-repo"
    not_a_repo.mkdir()
    with pytest.raises(WorkspaceManagerError, match="not a Git repository"):
        manager.create(not_a_repo, session_id="s", task_id="t")

    git = shutil.which("git")
    assert git is not None
    empty_repo = tmp_path / "empty-repo"
    empty_repo.mkdir()
    subprocess.run([git, "init"], cwd=empty_repo, check=True, capture_output=True)
    with pytest.raises(WorkspaceManagerError, match="initial commit"):
        manager.create(empty_repo, session_id="s", task_id="t")


def test_create_rejects_submodule_repositories(git_repo, manager):
    repo, git = git_repo
    (repo / ".gitmodules").write_text(
        '[submodule "vendor/lib"]\n\tpath = vendor/lib\n\turl = https://example.invalid/lib.git\n',
        encoding="utf-8",
    )
    git("add", ".gitmodules")
    git("commit", "-m", "declare submodule")

    with pytest.raises(WorkspaceManagerError, match="submodules are not supported"):
        manager.create(repo, session_id="s", task_id="t")

    assert manager.list_workspaces() == []


def test_create_rejects_gitlink_without_gitmodules(git_repo, manager, tmp_path):
    repo, git = git_repo
    submodule_repo = tmp_path / "submodule"
    submodule_repo.mkdir()
    git("init", cwd=submodule_repo)
    git("config", "user.name", "Workspace Tests", cwd=submodule_repo)
    git("config", "user.email", "workspace-tests@example.invalid", cwd=submodule_repo)
    (submodule_repo / "child.txt").write_text("child", encoding="utf-8")
    git("add", "child.txt", cwd=submodule_repo)
    git("commit", "-m", "child initial", cwd=submodule_repo)
    child_commit = git("rev-parse", "HEAD", cwd=submodule_repo)
    git("update-index", "--add", "--cacheinfo", f"160000,{child_commit},vendor/lib")
    git("commit", "-m", "add gitlink")

    assert not (repo / ".gitmodules").exists()
    with pytest.raises(WorkspaceManagerError, match="submodules are not supported"):
        manager.create(repo, session_id="s", task_id="t")


def test_create_rejects_worktree_root_inside_repository(git_repo, tmp_path):
    repo, _ = git_repo
    manager = WorkspaceManager(
        worktree_root=repo / ".uag-worktrees",
        registry_path=tmp_path / "registry.sqlite3",
    )
    try:
        with pytest.raises(WorkspaceManagerError, match="outside the repository"):
            manager.create(repo, session_id="s", task_id="t")
        assert not (repo / ".uag-worktrees").exists()
    finally:
        manager.close()


def test_create_refuses_symlinked_repository_lock(git_repo, manager, tmp_path):
    repo, _ = git_repo
    target = tmp_path / "lock-target"
    target.write_bytes(b"do not touch")
    lock_path = repo / ".git" / "uag-workspace-manager.lock"
    try:
        lock_path.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("file symlinks are unavailable")

    with pytest.raises(WorkspaceManagerError, match="lock is a symlink"):
        manager.create(repo, session_id="s", task_id="t")

    assert target.read_bytes() == b"do not touch"
    assert manager.list_workspaces() == []


def test_status_reports_dirty_paths_and_commits_ahead(git_repo, manager):
    repo, git = git_repo
    workspace = manager.create(repo, session_id="s", task_id="t")

    clean_status = manager.status(workspace.workspace_id)
    assert clean_status.dirty is False
    assert clean_status.dirty_paths == ()
    assert clean_status.ahead_commits == 0

    (workspace.workspace_path / "README.md").write_text("task change", encoding="utf-8")
    dirty_status = manager.status(workspace.workspace_id)
    assert dirty_status.dirty is True
    assert "README.md" in dirty_status.dirty_paths

    git("add", "README.md", cwd=workspace.workspace_path)
    git("commit", "-m", "task change", cwd=workspace.workspace_path)
    committed_status = manager.status(workspace.workspace_id)
    assert committed_status.dirty is False
    assert committed_status.ahead_commits == 1


def test_remove_requires_confirmation(git_repo, manager):
    repo, _ = git_repo
    workspace = manager.create(repo, session_id="s", task_id="t")

    with pytest.raises(WorkspaceConfirmationRequired):
        manager.remove(workspace.workspace_id)

    assert workspace.workspace_path.is_dir()
    assert manager.get_workspace(workspace.workspace_id) == workspace


def test_remove_refuses_active_workspace(git_repo, manager):
    repo, _ = git_repo
    workspace = manager.create(repo, session_id="s", task_id="t")

    with pytest.raises(WorkspaceManagerError, match="active workspace"):
        manager.remove(workspace.workspace_id, confirmed=True)

    assert workspace.workspace_path.is_dir()


def test_remove_refuses_dirty_or_unmerged_worktree(git_repo, manager):
    repo, git = git_repo
    dirty = manager.create(repo, session_id="s", task_id="dirty")
    (dirty.workspace_path / "README.md").write_text("dirty", encoding="utf-8")
    manager.mark_completed(dirty.workspace_id)
    with pytest.raises(WorkspaceManagerError, match="dirty"):
        manager.remove(dirty.workspace_id, confirmed=True)
    assert dirty.workspace_path.is_dir()

    committed = manager.create(repo, session_id="s", task_id="committed")
    (committed.workspace_path / "README.md").write_text("committed", encoding="utf-8")
    git("add", "README.md", cwd=committed.workspace_path)
    git("commit", "-m", "task commit", cwd=committed.workspace_path)
    manager.mark_completed(committed.workspace_id)
    with pytest.raises(WorkspaceManagerError, match="unmerged commits"):
        manager.remove(committed.workspace_id, confirmed=True)
    assert committed.workspace_path.is_dir()


def test_remove_refuses_ignored_workspace_content(git_repo, manager):
    repo, git = git_repo
    (repo / ".gitignore").write_text("cache/", encoding="utf-8")
    git("add", ".gitignore")
    git("commit", "-m", "ignore cache")
    workspace = manager.create(repo, session_id="s", task_id="t")
    cache_file = workspace.workspace_path / "cache" / "valuable.bin"
    cache_file.parent.mkdir()
    cache_file.write_bytes(b"keep")
    manager.mark_completed(workspace.workspace_id)

    with pytest.raises(WorkspaceManagerError, match="dirty"):
        manager.remove(workspace.workspace_id, confirmed=True)

    assert cache_file.read_bytes() == b"keep"


def test_remove_clean_worktree_keeps_branch_and_forgets_record(git_repo, manager):
    repo, git = git_repo
    workspace = manager.create(repo, session_id="s", task_id="t")
    manager.mark_completed(workspace.workspace_id)

    manager.remove(workspace.workspace_id, confirmed=True)

    assert not workspace.workspace_path.exists()
    assert manager.list_workspaces() == []
    assert git("branch", "--list", workspace.branch_name) == workspace.branch_name
    assert git("worktree", "list", "--porcelain").count("worktree ") == 1


def test_mark_completed_and_retain_update_persisted_state(git_repo, manager):
    repo, _ = git_repo
    workspace = manager.create(repo, session_id="s", task_id="t")

    completed = manager.mark_completed(workspace.workspace_id)
    assert completed.state == "completed"
    retained = manager.retain(workspace.workspace_id)
    assert retained.state == "retained"
    assert manager.get_workspace(workspace.workspace_id) == retained


def test_ids_must_be_nonempty_and_unknown_workspace_is_reported(git_repo, manager):
    repo, _ = git_repo
    with pytest.raises(WorkspaceManagerError, match="session_id"):
        manager.create(repo, session_id=" ", task_id="t")
    with pytest.raises(WorkspaceManagerError, match="task_id"):
        manager.create(repo, session_id="s", task_id=" ")
    with pytest.raises(WorkspaceManagerError, match="unknown workspace"):
        manager.get_workspace("missing")


def test_default_state_directory_and_sqlite_indexes(tmp_path, monkeypatch):
    state = tmp_path / "uag-state"
    monkeypatch.setenv("UAGENT_STATE_DIR", str(state))

    manager = WorkspaceManager()
    try:
        assert manager.registry_path == state / "workspaces" / "workspaces.sqlite3"
        assert manager.worktree_root == state / "workspaces" / "trees"
        indexes = {
            row["name"]
            for row in manager._connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            )
        }
        assert "idx_workspaces_session_created" in indexes
        assert "idx_workspaces_repo_state" in indexes
    finally:
        manager.close()


def test_duplicate_task_names_create_distinct_workspaces(git_repo, manager):
    repo, _ = git_repo

    first = manager.create(repo, session_id="s", task_id="t")
    second = manager.create(repo, session_id="s", task_id="t")

    assert first.workspace_id != second.workspace_id
    assert first.workspace_path != second.workspace_path
    assert first.branch_name != second.branch_name
    assert len(manager.list_workspaces(session_id="s")) == 2


def test_list_workspaces_is_filtered_and_deterministic(git_repo, manager):
    repo, _ = git_repo
    first = manager.create(repo, session_id="s1", task_id="t1")
    second = manager.create(repo, session_id="s2", task_id="t2")
    third = manager.create(repo, session_id="s1", task_id="t3")

    assert manager.list_workspaces(session_id="s1") == [first, third]
    assert manager.list_workspaces() == [first, second, third]


def test_branch_names_are_safe_for_git_refs(git_repo, manager):
    repo, git = git_repo
    workspace = manager.create(
        repo, session_id="../../session", task_id="feature name with spaces"
    )

    assert git("check-ref-format", "--branch", workspace.branch_name)
    assert ".." not in workspace.branch_name
    assert " " not in workspace.branch_name


def test_context_manager_closes_registry(tmp_path):
    with WorkspaceManager(
        worktree_root=tmp_path / "worktrees",
        registry_path=tmp_path / "registry.sqlite3",
    ) as manager:
        assert manager.registry_path.exists()


def test_reconcile_marks_interrupted_creation_without_deleting_worktree(
    git_repo, manager, monkeypatch
):
    repo, _ = git_repo
    original_set_state = manager._set_state

    def fail_activation(workspace_id, state, *, error_code=None):
        if state == "active":
            raise WorkspaceManagerError("injected registry failure")
        return original_set_state(workspace_id, state, error_code=error_code)

    monkeypatch.setattr(manager, "_set_state", fail_activation)
    with pytest.raises(WorkspaceManagerError, match="worktree was created") as exc_info:
        manager.create(repo, session_id="s", task_id="t")

    workspace_id = str(exc_info.value).rsplit(" ", maxsplit=1)[-1]
    report = manager.reconcile()
    preparing = manager.get_workspace(workspace_id)
    assert preparing.state == "failed"
    assert preparing.workspace_path.is_dir()
    assert preparing.last_error_code == "creation_interrupted"
    assert preparing.workspace_id in report.interrupted_creates
    assert preparing.workspace_path.is_dir()


def test_reconcile_finishes_confirmed_removal_after_restart(git_repo, manager):
    repo, git = git_repo
    workspace = manager.create(repo, session_id="s", task_id="t")
    manager.mark_completed(workspace.workspace_id)
    manager._set_state(workspace.workspace_id, "cleanup_pending")
    git("worktree", "remove", str(workspace.workspace_path), cwd=repo)

    report = manager.reconcile()

    assert workspace.workspace_id in report.completed_removals
    assert manager.list_workspaces() == []
    assert git("branch", "--list", workspace.branch_name) == workspace.branch_name


def test_reconcile_reports_unregistered_managed_worktree_without_removing_it(
    git_repo, manager
):
    repo, git = git_repo
    _, common_dir, _ = manager._repository_info(repo)
    orphan_path = manager.worktree_root / manager._repo_key(common_dir) / "orphan"
    orphan_path.parent.mkdir(parents=True)
    git("worktree", "add", "--detach", str(orphan_path), "HEAD", cwd=repo)

    report = manager.reconcile()

    assert str(orphan_path.resolve()) in report.unregistered_worktrees
    assert orphan_path.is_dir()


def test_repository_lock_serializes_managers_with_different_registries(
    git_repo, tmp_path, monkeypatch
):
    repo, _ = git_repo
    shared_worktree_root = tmp_path / "worktrees"
    first = WorkspaceManager(
        worktree_root=shared_worktree_root,
        registry_path=tmp_path / "first.sqlite3",
    )
    second = WorkspaceManager(
        worktree_root=shared_worktree_root,
        registry_path=tmp_path / "second.sqlite3",
    )
    first_entered = threading.Event()
    second_entered = threading.Event()
    release_first = threading.Event()
    first_git = first._run_git
    second_git = second._run_git

    def pause_first(args, *, cwd):
        if list(args[:2]) == ["worktree", "add"]:
            first_entered.set()
            assert release_first.wait(timeout=5)
        return first_git(args, cwd=cwd)

    def observe_second(args, *, cwd):
        if list(args[:2]) == ["worktree", "add"]:
            second_entered.set()
        return second_git(args, cwd=cwd)

    monkeypatch.setattr(first, "_run_git", pause_first)
    monkeypatch.setattr(second, "_run_git", observe_second)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first_future = pool.submit(
                first.create, repo, session_id="s", task_id="one"
            )
            assert first_entered.wait(timeout=5)
            second_future = pool.submit(
                second.create, repo, session_id="s", task_id="two"
            )
            assert not second_entered.wait(timeout=0.2)
            release_first.set()
            first_workspace = first_future.result(timeout=10)
            second_workspace = second_future.result(timeout=10)
        assert first_workspace.workspace_path != second_workspace.workspace_path
        assert second_entered.is_set()
    finally:
        release_first.set()
        first.close()
        second.close()


def test_reconcile_refreshes_rows_after_waiting_for_create_lock(
    git_repo, manager, monkeypatch
):
    repo, _ = git_repo
    create_waiting_for_git = threading.Event()
    release_create = threading.Event()
    reconcile_snapshot_read = threading.Event()
    original_run_git = manager._run_git
    original_all_rows = manager._all_rows

    def pause_create(args, *, cwd):
        if list(args[:2]) == ["worktree", "add"]:
            create_waiting_for_git.set()
            assert release_create.wait(timeout=5)
        return original_run_git(args, cwd=cwd)

    def observe_reconcile_snapshot():
        rows = original_all_rows()
        reconcile_snapshot_read.set()
        return rows

    monkeypatch.setattr(manager, "_run_git", pause_create)
    monkeypatch.setattr(manager, "_all_rows", observe_reconcile_snapshot)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            create_future = pool.submit(
                manager.create, repo, session_id="s", task_id="writer"
            )
            assert create_waiting_for_git.wait(timeout=5)
            reconcile_future = pool.submit(manager.reconcile)
            assert reconcile_snapshot_read.wait(timeout=5)
            release_create.set()
            workspace = create_future.result(timeout=10)
            reconcile_future.result(timeout=10)

        assert manager.get_workspace(workspace.workspace_id).state == "active"
    finally:
        release_create.set()


def test_export_lists_the_worktrees_only_under_the_repository_lock(
    git_repo, manager, tmp_path, monkeypatch
):
    # "git worktree list" fails when another worktree is removed meanwhile, for
    # example by a parallel edit that ended at the same time.
    repo, _run = git_repo
    workspace = manager.create(
        repo, session_id="session", task_id="task", agent_name="editor"
    )
    (workspace.workspace_path / "new.txt").write_text("x\n", encoding="utf-8")
    held: list[bool] = []
    run_git = manager._run_git

    def recording(args, **kwargs):
        if list(args[:2]) == ["worktree", "list"]:
            with WorkspaceManager(
                worktree_root=tmp_path / "other",
                registry_path=tmp_path / "other.sqlite3",
                lock_timeout_seconds=0,
            ) as other:
                try:
                    # The file lock also stops this thread's second handle.
                    with other._interprocess_repository_lock(workspace.git_common_dir):
                        held.append(False)
                except WorkspaceManagerError:
                    held.append(True)
        return run_git(args, **kwargs)

    monkeypatch.setattr(manager, "_run_git", recording)
    files, _tree = manager.export_patch(
        workspace.workspace_id, tmp_path / "changes.patch"
    )

    assert files == ("new.txt",)
    assert held == [True]
