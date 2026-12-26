"""A "worktree_write" sub-agent edits files in a worktree of its own."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from uagent import tools
from uagent.runtime.workspace_context import current_workdir, current_workspace_context
from uagent.runtime.workspace_manager import WorkspaceManager
from uagent.tools import sub_agent_chain_tool, sub_agent_tool

DONE = json.dumps({"status": "completed", "role": "general", "summary": "done"})
COMPLETE = ("COMPLETE", "done")


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path / "home"))
    monkeypatch.setenv("UAGENT_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("UAGENT_LANG", "en")
    for name in ("UAGENT_RESPONSES", "UAGENT_REASONING", "UAGENT_POLICY_LEVEL"):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / "repo"
    (path / "sub").mkdir(parents=True)
    (path / "a.txt").write_text("one\ntwo\n", "utf-8")
    (path / "sub" / "b.txt").write_text("b\n", "utf-8")
    git(path, "init", "-q")
    git(path, "config", "core.autocrlf", "false")
    git(path, "add", "-A")
    git(path, "commit", "-qm", "first")
    monkeypatch.chdir(path)
    tools.get_tool_specs()  # loading the tools runs their modules again
    monkeypatch.setattr(sub_agent_tool, "_runner", sub_agent_tool.SubAgentRunner())
    monkeypatch.setattr(
        sub_agent_tool,
        "parse_reviewer_judgment",
        lambda _raw: COMPLETE,
    )
    return path


def native(monkeypatch, *turns, provider="openai"):
    """Answer with these tool calls, turn by turn, then with the result."""
    monkeypatch.setattr(
        sub_agent_tool, "make_client", lambda _cb: (provider, object(), "m")
    )
    seen: dict = {"messages": [], "tools": []}
    pending = list(turns)

    def call(_self, _client, _model, system, messages, specs, *_rest, **_named):
        seen["system"] = system
        seen["messages"] = messages
        seen["tools"].append({s["function"]["name"] for s in specs})
        seen["cwd"] = current_workdir()
        calls = pending.pop(0) if pending else []
        if isinstance(calls, BaseException):
            raise calls
        return (
            "" if calls else DONE,
            [
                {
                    "id": str(index),
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
                for index, (name, args) in enumerate(calls)
            ],
            {},
        )

    monkeypatch.setattr(sub_agent_tool.SubAgentRunner, "_call_openai_with_tools", call)
    monkeypatch.setattr(
        sub_agent_tool.SubAgentRunner,
        "_call_llm_single_round",
        lambda *_a, **_k: (DONE, {}),
    )
    return seen


def run(**extra) -> dict:
    args = {
        "agent_name": "general",
        "task": "edit",
        "permission_level": "worktree_write",
        **extra,
    }
    return json.loads(tools.run_tool("run_sub_agent", args))


def test_files_change_in_the_worktree_only(repo, monkeypatch, capsys) -> None:
    patch = "--- a/sub/b.txt\n+++ b/sub/b.txt\n@@ -1 +1 @@\n-b\n+B\n"
    seen = native(
        monkeypatch,
        [("read_file", {"filename": "a.txt"})],
        [
            ("create_file", {"filename": "new/日本語.txt", "content": 'f("x")\n'}),
            (
                "replace_in_file",
                {
                    "path": "a.txt",
                    "pattern": "two",
                    "replacement": "2",
                    "preview": False,
                },
            ),
            ("apply_patch", {"patch_text": patch, "dry_run": False}),
        ],
    )
    out = run()
    assert out["ok"], out
    tree = out["d"]["worktree"]
    root = Path(tree["path"])
    assert (root / "new" / "日本語.txt").read_text("utf-8") == 'f("x")\n'
    assert (root / "a.txt").read_text("utf-8") == "one\n2\n"
    assert (root / "sub" / "b.txt").read_text("utf-8") == "B\n"
    assert sorted(tree["changed_files"]) == ["a.txt", "new/日本語.txt", "sub/b.txt"]
    # The parent is as it was, and so is the process.
    assert git(repo, "status", "--porcelain") == ""
    assert (repo / "a.txt").read_text("utf-8") == "one\ntwo\n"
    assert current_workspace_context() is None
    assert seen["cwd"] == str(root)
    assert "two" in seen["messages"][2]["content"]
    assert {"create_file", "replace_in_file", "apply_patch"} <= seen["tools"][0]
    assert not {"cmd_exec", "bash_exec", "delete_files"} & seen["tools"][0]
    # The user is told where the files are.
    shown = capsys.readouterr().err
    assert str(root) in shown and tree["branch"] in shown and "日本語.txt" in shown
    # The branch is a normal one that can be merged as described.
    git(root, "add", "-A")
    git(root, "commit", "-qm", "work")
    git(repo, "merge", "-q", tree["branch"])
    assert (repo / "a.txt").read_text("utf-8") == "one\n2\n"


@pytest.mark.parametrize("inner", ["bash_exec", "code_map", "run_sub_agent"])
def test_other_tools_are_refused(repo, monkeypatch, inner) -> None:
    seen = native(monkeypatch, [(inner, {"command": "echo x", "filename": "a.txt"})])
    assert run()["ok"]
    assert json.loads(seen["messages"][2]["content"])["reason"] == "permission_denied"


@pytest.mark.parametrize(
    "name, args",
    [
        ("create_file", {"filename": "../out.txt", "content": "x"}),
        ("create_file", {"filename": "{repo}/out.txt", "content": "x"}),
        ("create_file", {"filename": "link/out.txt", "content": "x"}),
        ("create_file", {"filename": ".git", "content": "x", "overwrite": True}),
        ("create_file", {"filename": "sub/.GIT/x", "content": "x"}),
        ("read_file", {"filename": "{repo}/a.txt"}),
        (
            "replace_in_file",
            {"path": ".", "glob": "*", "pattern": "o", "replacement": "0"},
        ),
        (
            "apply_patch",
            {
                "patch_text": "--- a/.git\n+++ b/.git\n@@ -1 +1 @@\n-x\n+y\n",
                "dry_run": False,
            },
        ),
    ],
)
def test_the_agent_cannot_leave_its_worktree(repo, monkeypatch, name, args) -> None:
    args = {
        k: v.replace("{repo}", repo.as_posix()) if isinstance(v, str) else v
        for k, v in args.items()
    }
    outside = repo.parent / "outside"
    outside.mkdir()
    if str(args.get("filename", "")).startswith("link"):
        try:
            (repo / "link").symlink_to(outside, target_is_directory=True)
        except OSError:
            pytest.skip("symlinks are not available")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "link")
    seen = native(monkeypatch, [(name, args)])
    out = run()
    assert json.loads(seen["messages"][2]["content"])["reason"] == "permission_denied"
    assert out["d"]["worktree"]["changed_files"] == []
    assert not list(repo.parent.rglob("out.txt"))


@pytest.mark.parametrize("target", ["../out.txt", "link", "outlink/out.txt"])
@pytest.mark.parametrize("strip", [0, 1])
def test_a_patch_cannot_leave_the_worktree(repo, monkeypatch, target, strip) -> None:
    """Links count by what they point to: Git's data, or a folder elsewhere."""
    outside = repo.parent / "outside"
    outside.mkdir()
    try:
        (repo / "link").symlink_to(".git")
        (repo / "outlink").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks are not available")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "links")
    name = f"x/{target}" if strip else target
    old = "/dev/null" if target != "link" else name
    text = f"--- {old}\n+++ {name}\n@@ -0,0 +1 @@\n+x\n"
    args = {"patch_text": text, "dry_run": False, "strip": strip}
    seen = native(monkeypatch, [("apply_patch", args)])
    tree = run()["d"]["worktree"]
    assert json.loads(seen["messages"][2]["content"])["reason"] == "permission_denied"
    assert tree["changed_files"] == []
    assert not list(repo.parent.rglob("out.txt"))


def test_a_search_does_not_follow_links_out_of_the_worktree(repo, monkeypatch) -> None:
    secret = repo.parent / "secret.txt"
    secret.write_text("KEYWORD outside", "utf-8")
    try:
        (repo / "link.txt").symlink_to(secret)
    except OSError:
        pytest.skip("symlinks are not available")
    (repo / "inside.txt").write_text("KEYWORD inside", "utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "link")
    seen = native(
        monkeypatch,
        [
            ("file_grep", {"path": ".", "pattern": "KEYWORD", "recur": True}),
            ("search_files", {"path": ".", "re_content": "KEYWORD"}),
        ],
    )
    assert run()["ok"]
    for message in seen["messages"][2:4]:
        assert "KEYWORD inside" in message["content"], message
        assert "outside" not in message["content"]


def test_text_calls_carry_file_contents(repo, monkeypatch) -> None:
    """Claude and Gemini call tools in the answer's text."""
    content = 'print("a (b)")\n# <tool_call> {"name": "x"} </tool_call>\n'
    call = json.dumps(
        {"name": "create_file", "arguments": {"filename": "x.py", "content": content}}
    )
    answers = [
        f"I start.\n<tool_call>\n{call}\n</tool_call>\n"
        '<tool_call>{"name": "create_file", "arguments": {"filename": "cut',
        DONE,
    ]
    prompts: list[tuple[str, str]] = []

    def answer(_self, _provider, _client, _model, system, user, *_rest):
        prompts.append((system, user))
        return (answers.pop(0) if answers else DONE), {}

    monkeypatch.setattr(
        sub_agent_tool, "make_client", lambda _cb: ("claude", object(), "m")
    )
    monkeypatch.setattr(sub_agent_tool.SubAgentRunner, "_call_llm_single_round", answer)
    out = run()
    root = Path(out["d"]["worktree"]["path"])
    assert (root / "x.py").read_text("utf-8") == content
    assert out["d"]["worktree"]["changed_files"] == ["x.py"]
    assert "patch_text" in prompts[0][0]  # the schemas
    assert "not one complete JSON object" in prompts[1][1]


def test_relative_paths_mean_the_folder_of_the_parent(repo, monkeypatch) -> None:
    monkeypatch.chdir(repo / "sub")
    for name in ("b.txt", str(repo / "sub" / "b.txt")):
        write = [("create_file", {"filename": "c", "content": "c"})]
        seen = native(monkeypatch, write)
        out = run(current_file=name, task=f"edit {len(name)}")
        root = Path(out["d"]["worktree"]["path"])
        assert out["ok"], out
        assert str(root / "sub" / "b.txt") in seen["messages"][0]["content"].replace(
            "\\\\", "\\"
        )
    assert not (repo / "sub" / "c").exists()


def test_refused_without_a_clean_repository(repo, monkeypatch, tmp_path) -> None:
    native(monkeypatch)
    (repo / "a.txt").write_text("changed", "utf-8")
    out = run()
    assert not out["ok"] and "uncommitted changes" in out["msg"]
    plain = tmp_path / "plain"
    plain.mkdir()
    monkeypatch.chdir(plain)
    out = run()
    assert not out["ok"] and "at least one commit" in out["msg"]
    with WorkspaceManager() as manager:
        assert manager.list_workspaces() == []


def test_the_same_task_can_be_tried_again(repo, monkeypatch) -> None:
    native(monkeypatch)
    first, second = run(cache_ttl=60), run(cache_ttl=60)
    assert first["ok"] and second["ok"]


def test_an_unused_worktree_is_removed(repo, monkeypatch, capsys) -> None:
    native(monkeypatch, [("read_file", {"filename": "a.txt"})])
    out = run()
    assert out["ok"]
    assert out["d"]["worktree"]["removed"] and "path" not in out["d"]["worktree"]
    assert "(no changes)" in capsys.readouterr().err
    assert git(repo, "branch", "--list", "uag/*") == ""
    assert len(git(repo, "worktree", "list").splitlines()) == 1
    with WorkspaceManager() as manager:
        assert manager.list_workspaces() == []


def test_a_worktree_with_a_commit_is_kept(repo, monkeypatch) -> None:
    from uagent.runtime.worktree_task import worktree_task

    with worktree_task("general") as task:
        (task.root / "x").write_text("x", "utf-8")
        git(task.root, "add", "-A")
        git(task.root, "commit", "-qm", "work")
    assert not task.removed and task.root.is_dir()


def test_a_stopped_agent_still_reports_its_worktree(repo, monkeypatch, capsys) -> None:
    write = [("create_file", {"filename": "half.txt", "content": "x"})]
    native(monkeypatch, write, KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        sub_agent_tool.run_tool(
            {
                "agent_name": "general",
                "task": "edit",
                "permission_level": "worktree_write",
            }
        )
    assert "half.txt" in capsys.readouterr().err
    with WorkspaceManager() as manager:
        assert [w.state for w in manager.list_workspaces()] == ["completed"]


def test_only_a_bound_worktree_and_a_known_role_can_write(repo, monkeypatch) -> None:
    native(monkeypatch, [("create_file", {"filename": "x", "content": "x"})])
    runner = sub_agent_tool.SubAgentRunner()
    assert "error" in runner.run("general", "edit", permission_level="worktree_write")
    assert not run(agent_name="nobody")["ok"]
    chain = {
        "chain": [
            {"agent_name": "general", "task": "t", "permission_level": "worktree_write"}
        ]
    }
    assert "run_sub_agent only" in sub_agent_chain_tool.run_tool(chain)
    with WorkspaceManager() as manager:
        assert manager.list_workspaces() == []
    assert git(repo, "status", "--porcelain") == ""


def test_plan_mode_refuses_the_whole_call(repo, monkeypatch) -> None:
    native(monkeypatch)
    monkeypatch.setenv("UAGENT_POLICY_LEVEL", "READ_ONLY")
    out = tools.run_tool(
        "run_sub_agent",
        {"agent_name": "general", "task": "t", "permission_level": "worktree_write"},
    )
    assert "worktree" not in out
    with WorkspaceManager() as manager:
        assert manager.list_workspaces() == []
