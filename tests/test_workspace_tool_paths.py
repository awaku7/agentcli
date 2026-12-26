"""Tools work in a task's own worktree while the process stays in the parent."""

from __future__ import annotations

import asyncio
import importlib
import json
from pathlib import Path

import pytest

from uagent import tools
from uagent.runtime import nested_instructions as nested
from uagent.runtime import runtime_instructions as ri
from uagent.runtime.workspace_context import (
    WorkspaceExecutionContext,
    bind_workspace_context,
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
