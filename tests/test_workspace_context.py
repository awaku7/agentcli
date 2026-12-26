from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from uagent.runtime.workspace_context import (
    WorkspaceExecutionContext,
    automatic_backups_enabled,
    bind_workspace_context,
    current_workdir_root,
)
from uagent.tools import git_review_tool
from uagent.tools.create_file_tool import run_tool as create_file
from uagent.tools.apply_patch_tool import run_tool as apply_patch
from uagent.tools.excel_ops_tool import run_tool as excel_ops
from uagent.tools.file_exists_tool import run_tool as file_exists
from uagent.tools.list_dir_tool import run_tool as list_dir
from uagent.tools.read_file_tool import run_tool as read_file
from uagent.tools.replace_in_file_tool import run_tool as replace_in_file
from uagent.tools.run_tests_tool import run_tool as run_tests
from uagent.tools.search_files_tool import run_tool as search_files
from uagent.tools.safe_file_ops import safe_rename_path


def _response_data(response: str) -> dict:
    payload = json.loads(response)
    assert payload["ok"] is True
    return payload["d"]


def test_workspace_context_sets_root_and_restores_previous_context(tmp_path):
    original_root = current_workdir_root()
    workspace_root = tmp_path / "workspace"
    workspace_root.mkdir()
    context = WorkspaceExecutionContext(
        root=workspace_root,
        mode="worktree",
        workspace_id="workspace-1",
    )
    with bind_workspace_context(context):
        assert current_workdir_root() == workspace_root.resolve()
        assert automatic_backups_enabled() is False

    assert current_workdir_root() == original_root
    assert automatic_backups_enabled() is True


def test_discovery_tools_use_bound_worktree_root(tmp_path, monkeypatch):
    parent_root = tmp_path / "parent"
    parent_root.mkdir()
    workspace_root = tmp_path / "worktree"
    workspace_root.mkdir()
    (parent_root / "parent-only.txt").write_text("parent marker", encoding="utf-8")
    (workspace_root / "workspace-only.txt").write_text(
        "workspace marker", encoding="utf-8"
    )
    parent_sub = parent_root / "sub"
    parent_sub.mkdir()
    (parent_sub / "parent-nested.txt").write_text("parent marker", encoding="utf-8")
    workspace_sub = workspace_root / "sub"
    workspace_sub.mkdir()
    (workspace_sub / "workspace-nested.txt").write_text(
        "workspace marker", encoding="utf-8"
    )
    monkeypatch.chdir(parent_root)
    context = WorkspaceExecutionContext(
        root=workspace_root,
        mode="worktree",
        workspace_id="workspace-1",
    )

    with bind_workspace_context(context):
        listing = _response_data(list_dir({}))["text"]
        nested_listing = _response_data(list_dir({"path": "sub"}))["text"]
        matches = _response_data(
            search_files({"name_pattern": "*.txt", "content_pattern": "marker"})
        )["text"]
        nested_matches = _response_data(
            search_files(
                {"path": "sub", "name_pattern": "*.txt", "content_pattern": "marker"}
            )
        )["text"]

    assert "workspace-only.txt" in listing
    assert "parent-only.txt" not in listing
    assert "workspace-nested.txt" in nested_listing
    assert "parent-nested.txt" not in nested_listing
    assert "workspace-only.txt" in matches
    assert "parent-only.txt" not in matches
    assert "workspace-nested.txt" in nested_matches
    assert "parent-nested.txt" not in nested_matches


def test_file_exists_uses_bound_worktree_root(tmp_path, monkeypatch):
    parent_root = tmp_path / "parent"
    parent_root.mkdir()
    workspace_root = tmp_path / "worktree"
    workspace_root.mkdir()
    (parent_root / "notes.txt").write_text("parent", encoding="utf-8")
    (workspace_root / "notes.txt").write_text("worktree", encoding="utf-8")
    monkeypatch.chdir(parent_root)
    context = WorkspaceExecutionContext(
        root=workspace_root,
        mode="worktree",
        workspace_id="workspace-1",
    )

    with bind_workspace_context(context):
        result = _response_data(file_exists({"paths": ["notes.txt"]}))

    assert result["results"][0]["path"] == str(workspace_root / "notes.txt")
    assert result["results"][0]["exists"] is True


def test_git_review_uses_bound_worktree_for_git_and_file_reads(tmp_path, monkeypatch):
    git = shutil.which("git")
    if git is None:
        pytest.skip("Git is required for workspace review tests")

    def run_git(cwd, *args):
        subprocess.run(
            [git, *args], cwd=cwd, capture_output=True, text=True, check=True
        )

    parent_root = tmp_path / "parent"
    workspace_root = tmp_path / "worktree"
    for root in (parent_root, workspace_root):
        root.mkdir()
        run_git(root, "init")
        run_git(root, "config", "user.email", "workspace-tests@example.invalid")
        run_git(root, "config", "user.name", "Workspace Tests")

    (parent_root / "config.env").write_text("SAFE=true\n", encoding="utf-8")
    run_git(parent_root, "add", "config.env")
    run_git(parent_root, "commit", "-m", "initial parent")

    (workspace_root / "config.env").write_text("SAFE=true\n", encoding="utf-8")
    source_dir = workspace_root / "src"
    tests_dir = workspace_root / "tests"
    source_dir.mkdir()
    tests_dir.mkdir()
    tracked_source = source_dir / "widget.py"
    tracked_source.write_text("print('one')\n", encoding="utf-8")
    (tests_dir / "test_widget.py").write_text(
        "def test_widget(): pass\n", encoding="utf-8"
    )
    run_git(
        workspace_root, "add", "config.env", "src/widget.py", "tests/test_widget.py"
    )
    run_git(workspace_root, "commit", "-m", "initial worktree")

    tracked_source.write_text("print('two')\n", encoding="utf-8")
    (workspace_root / "config.env").write_text(
        "WORKSPACE_MARKER=true\n", encoding="utf-8"
    )
    monkeypatch.chdir(parent_root)
    monkeypatch.setattr(
        git_review_tool,
        "_SECRET_PATTERNS",
        (("workspace_marker", re.compile("WORKSPACE_MARKER")),),
    )
    context = WorkspaceExecutionContext(
        root=workspace_root,
        mode="worktree",
        workspace_id="workspace-1",
    )

    with bind_workspace_context(context):
        result = json.loads(git_review_tool.run_tool({"scan_secrets": True}))

    assert result["ok"] is True
    assert {item["path"] for item in result["d"]["files"]} == {
        "config.env",
        "src/widget.py",
    }
    test_candidates = {
        item["source"]: item["tests"] for item in result["d"]["test_candidates"]
    }
    assert test_candidates["src/widget.py"] == ["tests/test_widget.py"]
    assert result["d"]["secret_findings"] == [
        {"path": "config.env", "line": 1, "kind": "workspace_marker"}
    ]


def test_workspace_context_can_clear_an_inherited_context(tmp_path):
    workspace_root = tmp_path / "workspace"
    workspace_root.mkdir()
    context = WorkspaceExecutionContext(
        root=workspace_root,
        mode="worktree",
        workspace_id="workspace-1",
    )

    with bind_workspace_context(context):
        with bind_workspace_context(None):
            assert current_workdir_root() != workspace_root.resolve()
            assert automatic_backups_enabled() is True
        assert current_workdir_root() == workspace_root.resolve()


def test_worktree_mode_suppresses_create_file_overwrite_backup(tmp_path):
    workspace_root = tmp_path / "worktree"
    workspace_root.mkdir()
    target = workspace_root / "notes.txt"
    target.write_text("before", encoding="utf-8")
    context = WorkspaceExecutionContext(
        root=workspace_root,
        mode="worktree",
        workspace_id="workspace-1",
    )

    with bind_workspace_context(context):
        data = _response_data(
            create_file(
                {
                    "filename": "notes.txt",
                    "content": "after",
                    "overwrite": True,
                }
            )
        )

    assert data["backup_path"] is None
    assert target.read_text(encoding="utf-8") == "after"
    assert not (workspace_root / "notes.txt.org").exists()


def test_worktree_mode_suppresses_apply_patch_backup(tmp_path):
    workspace_root = tmp_path / "worktree"
    workspace_root.mkdir()
    target = workspace_root / "notes.txt"
    target.write_text("before\n", encoding="utf-8")
    patch_text = "\n".join(
        [
            "--- a/notes.txt",
            "+++ b/notes.txt",
            "@@ -1 +1 @@",
            "-before",
            "+after",
            "",
        ]
    )
    context = WorkspaceExecutionContext(
        root=workspace_root,
        mode="worktree",
        workspace_id="workspace-1",
    )

    with bind_workspace_context(context):
        data = _response_data(apply_patch({"patch_text": patch_text, "dry_run": False}))

    assert "backup" not in data["files"][0]
    assert target.read_text(encoding="utf-8") == "after\n"
    assert not (workspace_root / "notes.txt.org").exists()


def test_apply_patch_backups_resolved_file_in_bound_shared_root(tmp_path, monkeypatch):
    parent_root = tmp_path / "parent"
    parent_root.mkdir()
    workspace_root = tmp_path / "shared-root"
    workspace_root.mkdir()
    monkeypatch.chdir(parent_root)
    parent_target = parent_root / "notes.txt"
    parent_target.write_text("parent baseline\n", encoding="utf-8")
    target = workspace_root / "notes.txt"
    target.write_text("workspace baseline\n", encoding="utf-8")
    patch_text = "\n".join(
        [
            "--- a/notes.txt",
            "+++ b/notes.txt",
            "@@ -1 +1 @@",
            "-workspace baseline",
            "+workspace updated",
            "",
        ]
    )
    context = WorkspaceExecutionContext(root=workspace_root, mode="shared")

    with bind_workspace_context(context):
        data = _response_data(apply_patch({"patch_text": patch_text, "dry_run": False}))

    assert data["files"][0]["backup"] == str(target) + ".org"
    assert target.read_text(encoding="utf-8") == "workspace updated\n"
    assert (workspace_root / "notes.txt.org").read_text(encoding="utf-8") == (
        "workspace baseline\n"
    )
    assert parent_target.read_text(encoding="utf-8") == "parent baseline\n"
    assert not (parent_root / "notes.txt.org").exists()


def test_worktree_mode_suppresses_replace_in_file_backup(tmp_path):
    workspace_root = tmp_path / "worktree"
    workspace_root.mkdir()
    target = workspace_root / "notes.txt"
    target.write_text("before text", encoding="utf-8")
    context = WorkspaceExecutionContext(
        root=workspace_root,
        mode="worktree",
        workspace_id="workspace-1",
    )

    with bind_workspace_context(context):
        data = _response_data(
            replace_in_file(
                {
                    "path": "notes.txt",
                    "pattern": "before",
                    "replacement": "after",
                    "action": "replace",
                    "mode": "literal",
                    "preview": False,
                }
            )
        )

    assert "backup" not in data
    assert target.read_text(encoding="utf-8") == "after text"
    assert not (workspace_root / "notes.txt.org").exists()


def test_shared_mode_retains_existing_org_backup_behavior(tmp_path):
    workspace_root = tmp_path / "shared"
    workspace_root.mkdir()
    target = workspace_root / "notes.txt"
    target.write_text("before", encoding="utf-8")
    context = WorkspaceExecutionContext(root=workspace_root, mode="shared")

    with bind_workspace_context(context):
        data = _response_data(
            create_file(
                {
                    "filename": "notes.txt",
                    "content": "after",
                    "overwrite": True,
                }
            )
        )

    assert data["backup_path"] == str(target) + ".org"
    assert (workspace_root / "notes.txt.org").read_text(encoding="utf-8") == "before"


def test_workspace_context_rejects_missing_root(tmp_path):
    missing_root = tmp_path / "missing"

    with pytest.raises(ValueError, match="workspace root must be a directory"):
        WorkspaceExecutionContext(root=missing_root, mode="worktree", workspace_id="w")


def test_workspace_context_rejects_worktree_without_id(tmp_path):
    root = tmp_path / "worktree"
    root.mkdir()

    with pytest.raises(ValueError, match="workspace_id is required"):
        WorkspaceExecutionContext(root=root, mode="worktree")


def test_workspace_context_root_is_resolved(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(root, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("directory symlinks are unavailable")

    context = WorkspaceExecutionContext(root=alias, mode="shared")

    assert context.root == Path(root).resolve()


def test_run_tests_auto_detects_framework_in_bound_workspace(tmp_path, monkeypatch):
    workspace_root = tmp_path / "worktree"
    workspace_root.mkdir()
    (workspace_root / "package.json").write_text("{}", encoding="utf-8")
    context = WorkspaceExecutionContext(
        root=workspace_root,
        mode="worktree",
        workspace_id="workspace-1",
    )
    monkeypatch.setattr(
        "uagent.tools.run_tests_tool._cmd_exec_json",
        lambda *_args, **_kwargs: ("ok", "", 0, None),
    )

    with bind_workspace_context(context):
        data = _response_data(run_tests({"framework": "auto"}))

    assert data["framework"] == "npm"
    assert data["detected"] == "npm"


def test_relative_rename_uses_bound_worktree_and_preserves_parent_files(
    tmp_path, monkeypatch
):
    parent_root = tmp_path / "parent"
    parent_root.mkdir()
    workspace_root = tmp_path / "worktree"
    workspace_root.mkdir()
    monkeypatch.chdir(parent_root)

    parent_source = parent_root / "source.txt"
    parent_target = parent_root / "target.txt"
    parent_source.write_text("parent source", encoding="utf-8")
    parent_target.write_text("parent target", encoding="utf-8")
    workspace_source = workspace_root / "source.txt"
    workspace_target = workspace_root / "target.txt"
    workspace_source.write_text("workspace source", encoding="utf-8")
    workspace_target.write_text("workspace target", encoding="utf-8")
    context = WorkspaceExecutionContext(
        root=workspace_root,
        mode="worktree",
        workspace_id="workspace-1",
    )

    with bind_workspace_context(context):
        safe_rename_path(
            "source.txt",
            "target.txt",
            overwrite=True,
            confirmation_already_granted=True,
        )

    assert not workspace_source.exists()
    assert workspace_target.read_text(encoding="utf-8") == "workspace source"
    assert parent_source.read_text(encoding="utf-8") == "parent source"
    assert parent_target.read_text(encoding="utf-8") == "parent target"


def test_excel_paths_follow_bound_worktree_and_backup_external_destination(
    tmp_path, monkeypatch
):
    import openpyxl

    parent_root = tmp_path / "parent"
    parent_root.mkdir()
    workspace_root = tmp_path / "worktree"
    workspace_root.mkdir()
    monkeypatch.chdir(parent_root)

    def write_workbook(path: Path, value: str) -> None:
        workbook = openpyxl.Workbook()
        sheet = workbook.active
        sheet.title = "Data"
        sheet["A1"] = value
        workbook.save(path)
        workbook.close()

    def read_cell(path: Path) -> str:
        workbook = openpyxl.load_workbook(path, data_only=True)
        try:
            return str(workbook["Data"]["A1"].value)
        finally:
            workbook.close()

    write_workbook(parent_root / "input.xlsx", "parent input")
    write_workbook(parent_root / "output.xlsx", "parent output")
    write_workbook(workspace_root / "input.xlsx", "worktree input")
    write_workbook(workspace_root / "output.xlsx", "worktree output")
    write_workbook(parent_root / "external.xlsx", "external old")
    context = WorkspaceExecutionContext(
        root=workspace_root,
        mode="worktree",
        workspace_id="workspace-1",
    )

    with bind_workspace_context(context):
        inside = _response_data(
            excel_ops(
                {
                    "action": "keep_only_sheets",
                    "file_path": "input.xlsx",
                    "output_path": "output.xlsx",
                    "keep_sheets": ["Data"],
                }
            )
        )
        outside = _response_data(
            excel_ops(
                {
                    "action": "keep_only_sheets",
                    "file_path": "input.xlsx",
                    "output_path": str(parent_root / "external.xlsx"),
                    "keep_sheets": ["Data"],
                }
            )
        )

    assert inside["backup"] is None
    assert read_cell(workspace_root / "output.xlsx") == "worktree input"
    assert read_cell(parent_root / "output.xlsx") == "parent output"
    assert not (workspace_root / "output.xlsx.org").exists()
    assert outside["backup"] == str(parent_root / "external.xlsx.org")
    external_backup = tmp_path / "external-backup.xlsx"
    external_backup.write_bytes((parent_root / "external.xlsx.org").read_bytes())
    assert read_cell(external_backup) == "external old"
    assert read_cell(parent_root / "external.xlsx") == "worktree input"


def test_read_file_uses_bound_workspace_for_relative_path(tmp_path, monkeypatch):
    parent_root = tmp_path / "parent"
    parent_root.mkdir()
    workspace_root = tmp_path / "worktree"
    workspace_root.mkdir()
    monkeypatch.chdir(parent_root)
    (parent_root / "notes.txt").write_text("parent version", encoding="utf-8")
    (workspace_root / "notes.txt").write_text("workspace version", encoding="utf-8")
    context = WorkspaceExecutionContext(
        root=workspace_root,
        mode="worktree",
        workspace_id="workspace-1",
    )
    monkeypatch.setattr("uagent.tools.read_file_tool.sync_file", None)

    with bind_workspace_context(context):
        data = _response_data(read_file({"filename": "notes.txt"}))
        missing = json.loads(read_file({}))

    assert data["text"] == "workspace version"
    assert missing["ok"] is False
    assert "filename/path is not specified" in missing["msg"]
