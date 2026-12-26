"""Tools work in a task's own worktree while the process stays in the parent."""

from __future__ import annotations

import asyncio
import importlib
import json
import re
from pathlib import Path

import pytest

from uagent import tools
from uagent.runtime import nested_instructions as nested
from uagent.runtime import runtime_instructions as ri
from uagent.runtime.workspace_context import (
    WorkspaceExecutionContext,
    bind_workspace_context,
    current_workdir,
    existing_workspace_path,
)
from uagent.tools.path_alias_shared import resolve_tool_args


@pytest.fixture
def trees(tmp_path, monkeypatch):
    """The same files in a parent and a worktree, with other contents."""
    monkeypatch.setenv("UAGENT_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("UAGENT_PATH_ALIAS_FILE", str(tmp_path / "aliases.json"))
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path / "home"))
    for name in ("UAGENT_LOAD_INSTRUCTIONS", "UAGENT_NON_INTERACTIVE"):
        monkeypatch.delenv(name, raising=False)
    parent, worktree = (tmp_path / "parent").resolve(), (tmp_path / "tree").resolve()
    for root in (parent, worktree):
        (root / "docs").mkdir(parents=True)
        (root / "docs" / "note.md").write_text(f"# {root.name}\n", "utf-8")
        (root / "docs" / "AGENTS.md").write_text(f"RULES OF {root.name}", "utf-8")
        (root / "AGENTS.md").write_text(f"ROOT OF {root.name}", "utf-8")
    (worktree / "only_here.md").write_text("# here\n", "utf-8")
    monkeypatch.chdir(parent)
    return parent, worktree


@pytest.fixture
def bound(trees):
    context = WorkspaceExecutionContext(
        root=trees[1], mode="worktree", workspace_id="workspace-1"
    )
    with bind_workspace_context(context):
        yield trees


def call(name: str, args: dict) -> str:
    return str(tools.run_tool(name, args))


def call_module(name: str, args: dict) -> str:
    """A tool that is not loaded, or asks first, with the dispatcher's arguments."""
    module = importlib.import_module(f"uagent.tools.{name}_tool")
    return str(module.run_tool(resolve_tool_args(args)))


def test_relative_paths_become_the_worktrees(bound) -> None:
    root = bound[1]
    args = {
        "path": "docs/note.md",
        "paths": ["a.md", str(bound[0] / "b.md")],
        "output_dir": ".",
        "img": "https://example.com/a.png",
        "root": "~/x",
        "file_pattern": "*.md",
        "source": "docs",
        "cwd": "",
    }
    assert resolve_tool_args(args) == {
        "path": str(root / "docs" / "note.md"),
        # An absolute path is meant as it is.
        "paths": [str(root / "a.md"), str(bound[0] / "b.md")],
        "output_dir": str(root),
        "img": "https://example.com/a.png",
        "root": "~/x",
        "file_pattern": "*.md",
        "source": "docs",
        "cwd": "",
    }
    assert resolve_tool_args({"path": "@A{0}/x"}) == {"path": str(root / "x")}


def test_nothing_changes_without_a_worktree(trees) -> None:
    args = {"path": "docs/note.md", "output_dir": "."}
    assert resolve_tool_args(args) == args


@pytest.mark.parametrize("name", ["get_workdir", "workspace_status"])
def test_the_working_directory_is_the_worktree(bound, name) -> None:
    out = call(name, {})
    assert json.dumps(str(bound[1]))[1:-1] in out
    assert json.dumps(str(bound[0]))[1:-1] not in out


@pytest.mark.parametrize(
    ("name", "args"),
    [
        (
            "binary_edit",
            {
                "mode": "replace",
                "dry_run": True,
                "path": "docs/note.md",
                "search_hex": "74726565",
                "replace_hex": "54524545",
            },
        ),
        ("mdformat", {}),
        ("security_scan", {}),
    ],
)
def test_tools_that_open_paths_themselves(bound, name, args) -> None:
    out = call_module(name, args)
    parent = json.dumps(str(bound[0]))[1:-1]
    assert parent not in out and str(bound[0]) not in out
    assert json.loads(out)["ok"], out


def test_the_search_index_is_the_worktrees(bound, monkeypatch) -> None:
    from uagent.tools import index_files_tool, semantic_search_files_tool

    searched: list[str] = []
    monkeypatch.setattr(semantic_search_files_tool, "_ENABLE_SEMANTIC_SEARCH", True)
    monkeypatch.setattr(semantic_search_files_tool, "_BM25_MODE", True)
    monkeypatch.setattr(
        semantic_search_files_tool,
        "_semantic_search_bm25",
        lambda _query, root, *_rest: searched.append(root) or "",
    )
    semantic_search_files_tool.semantic_search_files("here")
    assert searched == [str(bound[1])]

    indexed: list[str] = []
    monkeypatch.setattr(
        index_files_tool, "sync_file", lambda path, *_a, **_k: indexed.append(path)
    )
    index_files_tool.run_tool({"pattern": "*.md"})
    assert indexed
    assert all(Path(path).is_relative_to(bound[1]) for path in indexed)


def test_instruction_files_come_from_the_worktree(bound) -> None:
    added = nested.instructions_for_call("read_file", {"filename": "docs/note.md"}, [])
    assert "RULES OF tree" in str(added)
    assert "parent" not in str(added["parts"])
    started = ri.instructions_for_sub_agent()
    assert "ROOT OF tree" in started and "ROOT OF parent" not in started


def test_writes_stay_in_the_worktree(bound) -> None:
    parent, worktree = bound
    before = {p: p.read_bytes() for p in Path(parent).rglob("*") if p.is_file()}
    call_module("sbom", {"output_dir": "out"})
    assert (worktree / "out").is_dir()
    after = {p: p.read_bytes() for p in Path(parent).rglob("*") if p.is_file()}
    assert after == before


def test_parallel_tasks_keep_their_own_roots(trees) -> None:
    async def workdir(root: Path) -> str:
        context = WorkspaceExecutionContext(
            root=root, mode="worktree", workspace_id=root.name
        )
        with bind_workspace_context(context):
            await asyncio.sleep(0)
            return await asyncio.to_thread(call, "get_workdir", {})

    async def both() -> list[str]:
        return await asyncio.gather(*(workdir(root) for root in trees))

    for root, out in zip(trees, asyncio.run(both())):
        assert json.loads(out)["d"]["path"] == str(root)


def test_coverage_is_read_from_the_worktree(bound, monkeypatch) -> None:
    from uagent.tools import coverage_report_tool

    for root, covered in zip(bound, (1, 3)):
        (root / "coverage.xml").write_text(
            "<coverage><metrics statements='4' "
            f"coveredstatements='{covered}'/></coverage>",
            "utf-8",
        )
    # Only the worktree has the command.
    phpunit = bound[1] / "vendor" / "bin" / "phpunit"
    phpunit.parent.mkdir(parents=True)
    phpunit.write_text("", "utf-8")
    ran_in: list[Path] = []
    monkeypatch.setattr(
        coverage_report_tool, "_run", lambda *_a: ran_in.append(1) or (0, "", "")
    )
    out = json.loads(coverage_report_tool.run_tool({"language": "php"}))
    assert ran_in and out["ok"], out
    assert out["d"]["coverage"]["statements_percent"] == 75


def test_paths_with_their_own_argument_names(bound) -> None:
    args = resolve_tool_args({"save_as": "a.bin", "storage_state": "s.json"})
    assert args == {
        "save_as": str(bound[1] / "a.bin"),
        "storage_state": str(bound[1] / "s.json"),
    }


def test_an_artifact_is_exported_to_the_worktree(bound, monkeypatch) -> None:
    from types import SimpleNamespace

    from uagent.tools import artifact_export_tool

    payload = bound[0].parent / "payload.txt"
    payload.write_text("saved", "utf-8")
    item = SimpleNamespace(artifact_id="a", media_type="text/plain", name="payload.txt")
    manager = SimpleNamespace(close=lambda: None)
    monkeypatch.setattr(
        artifact_export_tool,
        "get_owned_artifact",
        lambda _ref: (manager, item, payload, None),
    )
    monkeypatch.setenv("UAGENT_WORKDIR", str(bound[0]))
    for name in ("one.txt", "docs/two.txt"):
        args = resolve_tool_args({"artifact_id": "a", "output_path": name})
        out = json.loads(artifact_export_tool.run_tool(args))
        assert out["ok"], out
        assert (bound[1] / name).read_text("utf-8") == "saved"
        assert not (bound[0] / name).exists()
    # The parent is outside the folder of the task.
    args = {"artifact_id": "a", "output_path": str(bound[0] / "no.txt")}
    assert not json.loads(artifact_export_tool.run_tool(args))["ok"]


def test_browser_files_stay_in_the_worktree(bound) -> None:
    from types import SimpleNamespace

    from uagent.tools import browser_playwright_tool as browser

    resolve = browser.ActionRuntime.resolve_download_path
    runtime = SimpleNamespace(download_dir="browser_downloads")
    assert resolve(runtime, {"path": "x/a.zip"}, "a.zip") == str(
        bound[1] / "x" / "a.zip"
    )
    assert resolve(runtime, {}, "a.zip") == str(
        bound[1] / "browser_downloads" / "a.zip"
    )
    assert not (bound[0] / "x").exists()

    async def inside_a_running_loop() -> str:
        async def root() -> str:
            return current_workdir()

        return browser._run_async_blocking(root)

    assert asyncio.run(inside_a_running_loop()) == str(bound[1])


def test_processes_start_in_the_worktree(bound, monkeypatch) -> None:
    from uagent.tools import spawn_process_tool

    started: list[str] = []
    monkeypatch.setattr(
        spawn_process_tool.subprocess,
        "Popen",
        lambda *_a, **kw: started.append(kw["cwd"]),
    )
    spawn_process_tool.run_tool({"command": "echo hi"})
    assert started == [str(bound[1])]


def test_a_source_is_a_path_only_when_it_exists(bound) -> None:
    assert existing_workspace_path("docs") == str(bound[1] / "docs")
    for source in ("owner/repo", "https://example.com/a.git", ""):
        assert existing_workspace_path(source) == source


# Tools that use the process directory on purpose, and why.
_PROCESS_DIRECTORY = {
    "_catalog.py": "an old location of downloaded data",
    "agent_skills_shared.py": "project skills are those the process loaded",
    "artifact_access.py": "saved results belong to the session, not the task",
    "artifact_export_tool.py": "without a worktree only",
    "artifact_read_tool.py": "saved results belong to the session, not the task",
    "change_workdir_tool.py": "moves the process",
    "plugin_manage_tool.py": "project plugins are those the process loaded",
    "set_timer_tool.py": "runs later, when the worktree may be gone",
    "skills_apm_tool.py": "project skills are those the process loaded",
}


def test_tools_use_the_process_directory_only_on_purpose() -> None:
    folder = Path(tools.__file__).parent
    found = {
        path.relative_to(folder).as_posix()
        for path in folder.rglob("*.py")
        if re.search(r"\bgetcwd\(\)|\bPath\.cwd\(\)", path.read_text("utf-8"))
    }
    # browser_playwright names it only after the task's root is applied.
    assert found - {"browser_playwright_tool.py"} == set(_PROCESS_DIRECTORY)
