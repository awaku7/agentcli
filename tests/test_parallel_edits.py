"""``parallel_edits``: several changes at once, put into the user's files."""

from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path

import pytest

from uagent import core, tools
from uagent.runtime import worktree_task as worktrees
from uagent.runtime.workspace_context import current_workdir, current_workspace_context
from uagent.runtime.workspace_manager import WorkspaceManager
from uagent.tools import parallel_edits_tool, sub_agent_chain_tool, sub_agent_tool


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
    (path / "a.txt").write_text("one\ntwo\nthree\n", "utf-8")
    (path / "sub" / "b.txt").write_text("b\n", "utf-8")
    (path / ".gitignore").write_text("*.log\n", "utf-8")
    git(path, "init", "-q")
    git(path, "config", "core.autocrlf", "false")
    git(path, "add", "-A")
    git(path, "commit", "-qm", "first")
    monkeypatch.chdir(path)
    monkeypatch.setattr(core, "interrupt_requested", False)
    tools.get_tool_specs()  # loading the tools runs their modules again
    monkeypatch.setattr(sub_agent_tool, "_runner", sub_agent_tool.SubAgentRunner())
    monkeypatch.setattr(
        sub_agent_tool, "parse_reviewer_judgment", lambda _raw: ("COMPLETE", "done")
    )
    return path


def agents(monkeypatch, **turns_by_task) -> dict:
    """Fake the models: the tool calls of each task, turn by turn.

    A task is known by its instructions. A turn is a list of calls, a function
    to run, or an exception to raise.
    """
    monkeypatch.setattr(
        sub_agent_tool, "make_client", lambda _cb: ("openai", object(), "m")
    )
    pending = {name: list(turns) for name, turns in turns_by_task.items()}
    seen: dict = {"messages": {}, "tools": set(), "system": "", "folders": set()}

    def call(_self, _client, _model, system, messages, specs, *_rest, **_named):
        name = messages[0]["content"].split()[0]
        seen["messages"][name] = messages
        seen["tools"] |= {spec["function"]["name"] for spec in specs}
        seen["system"] = system
        seen["folders"].add(current_workdir())
        turn = pending[name].pop(0) if pending[name] else []
        if isinstance(turn, BaseException):
            raise turn
        if callable(turn):
            turn = turn()
        calls = [
            {
                "id": str(index),
                "type": "function",
                "function": {"name": tool, "arguments": json.dumps(args)},
            }
            for index, (tool, args) in enumerate(turn)
        ]
        return ("" if calls else f"report of {name}"), calls, {}

    monkeypatch.setattr(sub_agent_tool.SubAgentRunner, "_call_openai_with_tools", call)
    monkeypatch.setattr(
        sub_agent_tool.SubAgentRunner,
        "_call_llm_single_round",
        lambda *_a, **_k: ("COMPLETE", {}),
    )
    return seen


def create(name: str, content: str = "x\n"):
    return ("create_file", {"filename": name, "content": content})


def replace(path: str, old: str, new: str):
    return (
        "replace_in_file",
        {"path": path, "pattern": old, "replacement": new, "preview": False},
    )


def run(*names: str) -> dict:
    tasks = [{"title": f"Task {name}", "instructions": name} for name in names]
    return json.loads(tools.run_tool("parallel_edits", {"tasks": tasks}))


def nothing_left(repo: Path) -> None:
    """No copy, no branch and no record stays behind."""
    assert git(repo, "branch", "--list", "uag/*") == ""
    assert len(git(repo, "worktree", "list").splitlines()) == 1
    with WorkspaceManager() as manager:
        assert manager.list_workspaces() == []
        assert not [p for p in manager.worktree_root.glob("*/*")]


def test_the_changes_end_up_in_the_users_files(repo, monkeypatch, capsys) -> None:
    patch = "--- a/sub/b.txt\n+++ b/sub/b.txt\n@@ -1 +1 @@\n-b\n+B\n"
    seen = agents(
        monkeypatch,
        first=[
            [("read_file", {"filename": "a.txt"})],
            [create("new/日本語.txt", 'f("x")\n'), replace("a.txt", "three", "3")],
        ],
        second=[[("apply_patch", {"patch_text": patch, "dry_run": False})]],
    )
    out = run("first", "second")
    assert out["ok"], out
    assert (repo / "new" / "日本語.txt").read_text("utf-8") == 'f("x")\n'
    assert (repo / "a.txt").read_text("utf-8") == "one\ntwo\n3\n"
    assert (repo / "sub" / "b.txt").read_text("utf-8") == "B\n"
    done = out["d"]["done"]
    assert [entry["title"] for entry in done] == ["Task first", "Task second"]
    assert sorted(done[0]["files"]) == ["a.txt", "new/日本語.txt"]
    assert done[0]["report"] == "report of first"
    # Each agent worked in a copy of its own, without a shell.
    assert len(seen["folders"]) == 2 and str(repo) not in seen["folders"]
    assert {"create_file", "replace_in_file", "apply_patch"} <= seen["tools"]
    assert not {"cmd_exec", "bash_exec", "code_map"} & seen["tools"]
    assert current_workspace_context() is None
    nothing_left(repo)
    shown = capsys.readouterr().err
    assert "Done: Task first" in shown and "worktree" not in shown.lower()
    # One change can be taken back.
    git(repo, "apply", "-R", done[0]["patch"])
    assert (repo / "a.txt").read_text("utf-8") == "one\ntwo\nthree\n"
    assert (repo / "sub" / "b.txt").read_text("utf-8") == "B\n"


def test_uncommitted_work_is_carried_over_and_stays(repo, monkeypatch) -> None:
    (repo / "a.txt").write_text("mine\none\ntwo\nthree\n", "utf-8")
    (repo / "staged.txt").write_text("staged\n", "utf-8")
    git(repo, "add", "staged.txt")
    (repo / "new.txt").write_text("new\n", "utf-8")
    (repo / "own.log").write_text("ignored\n", "utf-8")
    head = git(repo, "rev-parse", "HEAD")
    before = git(repo, "status", "--porcelain")
    agents(
        monkeypatch,
        first=[[replace("a.txt", "three", "3"), replace("new.txt", "new", "newer")]],
        second=[[create("c.txt")]],
    )
    assert len(run("first", "second")["d"]["done"]) == 2
    assert (repo / "a.txt").read_text("utf-8") == "mine\none\ntwo\n3\n"
    assert (repo / "new.txt").read_text("utf-8") == "newer\n"
    assert (repo / "own.log").read_text("utf-8") == "ignored\n"
    # Neither the branch nor what the user staged has changed.
    assert git(repo, "rev-parse", "HEAD") == head
    assert git(repo, "status", "--porcelain") == before + "?? c.txt\n" or sorted(
        git(repo, "status", "--porcelain").splitlines()
    ) == sorted([*before.splitlines(), "?? c.txt"])
    assert git(repo, "diff", "--cached", "--name-only") == "staged.txt\n"
    nothing_left(repo)


@pytest.mark.parametrize("flag", ["assume-unchanged", "skip-worktree"])
def test_files_that_git_does_not_look_at_are_carried_over(
    repo, monkeypatch, flag
) -> None:
    git(repo, "update-index", f"--{flag}", "a.txt")
    git(repo, "update-index", "--assume-unchanged", "sub/b.txt")
    (repo / "sub" / "b.txt").unlink()
    (repo / "a.txt").write_text("one\nTWO\nthree\n", "utf-8")
    flags = git(repo, "ls-files", "-v")
    agents(
        monkeypatch,
        first=[[replace("a.txt", "TWO", "2")]],
        second=[[create("sub/b.txt", "new\n")]],
    )
    assert len(run("first", "second")["d"]["done"]) == 2
    assert (repo / "a.txt").read_text("utf-8") == "one\n2\nthree\n"
    assert (repo / "sub" / "b.txt").read_text("utf-8") == "new\n"
    assert git(repo, "ls-files", "-v") == flags


def test_a_sparse_checkout_stays_sparse(repo, monkeypatch) -> None:
    git(repo, "sparse-checkout", "set", "--no-cone", "/a.txt", "/.gitignore")
    assert not (repo / "sub").exists()
    agents(
        monkeypatch, first=[[replace("a.txt", "two", "2")]], second=[[create("c.txt")]]
    )
    out = run("first", "second")["d"]
    # The files that are not checked out do not count as deleted.
    assert [entry["files"] for entry in out["done"]] == [["a.txt"], ["c.txt"]]
    assert "sub/b.txt" in git(repo, "ls-files") and not (repo / "sub").exists()


def test_changes_at_the_same_place_are_handed_back(repo, monkeypatch) -> None:
    agents(
        monkeypatch,
        first=[[replace("a.txt", "two", "2"), create("c.txt")]],
        second=[[replace("a.txt", "two", "zwei"), create("d.txt")]],
    )
    out = run("first", "second")
    assert out["ok"] and "1 of 2" in out["msg"]
    assert (repo / "a.txt").read_text("utf-8") == "one\n2\nthree\n"
    # All or nothing: no half of the second change is in the files.
    assert not (repo / "d.txt").exists()
    (second,) = out["d"]["overlapping"]
    assert second["title"] == "Task second" and "+zwei" in second["diff"]
    nothing_left(repo)


def test_a_change_does_not_move_to_text_that_looks_the_same(repo, monkeypatch) -> None:
    block = [f"line {number}\n" for number in range(10)]
    (repo / "same.txt").write_text("".join(block * 3), "utf-8")

    def change(line: int, new: str):
        def edit():
            path = Path(current_workdir()) / "same.txt"
            lines = path.read_text("utf-8").splitlines(keepends=True)
            lines[line] = new
            path.write_text("".join(lines), "utf-8")
            return []

        return edit

    agents(monkeypatch, first=[change(5, "first\n")], second=[change(5, "second\n")])
    out = run("first", "second")["d"]
    assert [entry["title"] for entry in out["done"]] == ["Task first"]
    assert [entry["title"] for entry in out["overlapping"]] == ["Task second"]
    expected = block * 3
    expected[5] = "first\n"
    assert (repo / "same.txt").read_text("utf-8") == "".join(expected)

    # Changes of different blocks go to their own places, also after a shift.
    agents(
        monkeypatch,
        third=[change(0, "new\nnew\nnew\nline 0\n")],
        fourth=[change(25, "fourth\n")],
    )
    out = run("third", "fourth")["d"]
    assert len(out["done"]) == 2
    expected[25] = "fourth\n"
    expected[0] = "new\nnew\nnew\nline 0\n"
    assert (repo / "same.txt").read_text("utf-8") == "".join(expected)
    # So does taking one back.
    git(repo, "apply", "-R", out["done"][1]["patch"])
    expected[25] = "line 5\n"
    assert (repo / "same.txt").read_text("utf-8") == "".join(expected)


def test_what_the_user_changes_meanwhile_is_kept(repo, monkeypatch) -> None:
    def user_edits():
        (repo / "a.txt").write_text("one\nMINE\nthree\n", "utf-8")
        return [replace("a.txt", "two", "2")]

    agents(monkeypatch, first=[user_edits], second=[[create("c.txt")]])
    out = run("first", "second")
    assert (repo / "a.txt").read_text("utf-8") == "one\nMINE\nthree\n"
    assert out["d"]["overlapping"][0]["title"] == "Task first"
    assert (repo / "c.txt").exists()


def test_an_unfinished_change_is_not_applied(repo, monkeypatch) -> None:
    monkeypatch.setattr(sub_agent_tool.SubAgentRunner, "_wait_for_retry", lambda _s: 0)
    agents(
        monkeypatch,
        first=[[create("half.txt")], RuntimeError("provider is down")],
        second=[[create("c.txt")]],
    )
    out = run("first", "second")
    assert not (repo / "half.txt").exists() and (repo / "c.txt").exists()
    (first,) = out["d"]["unfinished"]
    assert "provider is down" in first["report"] and "half.txt" in first["diff"]
    nothing_left(repo)


def test_stop_changes_nothing_and_cleans_up(repo, monkeypatch) -> None:
    release = threading.Event()

    def stop():
        core.interrupt_requested = True
        release.wait(10)
        return [create("late.txt")]

    agents(monkeypatch, first=[[create("c.txt")]], second=[stop])
    started = time.monotonic()
    out = run("first", "second")
    # The turn ends at once, although a request is still open.
    assert time.monotonic() - started < 8
    assert not out["ok"] and out["st"] == "cx"
    assert git(repo, "status", "--porcelain") == ""
    release.set()
    for thread in threading.enumerate():
        if thread.name == "uag-parallel-edit":
            thread.join(20)
    nothing_left(repo)


def test_paths_start_at_the_folder_of_the_user(repo, monkeypatch) -> None:
    monkeypatch.chdir(repo / "sub")
    agents(
        monkeypatch, first=[[replace("b.txt", "b", "B")]], second=[[create("c.txt")]]
    )
    assert len(run("first", "second")["d"]["done"]) == 2
    assert (repo / "sub" / "b.txt").read_text("utf-8") == "B\n"
    assert (repo / "sub" / "c.txt").exists()


def test_settings_for_diffs_do_not_matter(repo, monkeypatch) -> None:
    for key, value in (
        ("diff.noprefix", "true"),
        ("diff.context", "0"),
        ("color.ui", "always"),
        ("diff.external", "false"),
        ("core.safecrlf", "true"),
    ):
        git(repo, "config", key, value)
    (repo / "image.bin").write_bytes(b"\0\1\2")
    agents(
        monkeypatch,
        first=[[replace("a.txt", "two", "2")]],
        second=[[create("trace.log", "made by the agent\n")]],
    )
    assert len(run("first", "second")["d"]["done"]) == 2
    assert (repo / "a.txt").read_text("utf-8") == "one\n2\nthree\n"
    # A file that Git ignores is not lost.
    assert (repo / "trace.log").exists()


def test_windows_line_ends_stay(repo, monkeypatch) -> None:
    git(repo, "config", "core.autocrlf", "true")
    (repo / "a.txt").write_bytes(b"one\r\ntwo\r\nthree\r\n")
    agents(
        monkeypatch,
        first=[[replace("a.txt", "two", "2")]],
        second=[[create("c.txt")]],
    )
    assert len(run("first", "second")["d"]["done"]) == 2
    assert (repo / "a.txt").read_bytes() == b"one\r\n2\r\nthree\r\n"


def test_elsewhere_the_model_is_told_to_do_it_itself(
    repo, monkeypatch, tmp_path
) -> None:
    agents(monkeypatch, first=[], second=[])
    plain = tmp_path / "plain"
    plain.mkdir()
    monkeypatch.chdir(plain)
    out = run("first", "second")
    assert not out["ok"] and "one after another" in out["msg"]
    assert "yourself" in out["d"]["next"]
    assert run("first")["st"] == "args"

    # A repository inside the repository would be missing in the copies.
    monkeypatch.chdir(repo)
    git(repo, "init", "-q", "inner")
    git(repo / "inner", "commit", "-q", "--allow-empty", "-m", "inner")
    out = run("first", "second")
    assert not out["ok"] and "submodules" in out["msg"]
    assert git(repo, "status", "--porcelain").split() == ["??", "inner/"]


def test_leftovers_of_a_killed_process_are_removed(repo, monkeypatch) -> None:
    snapshot = worktrees.take_snapshot(repo)
    with WorkspaceManager() as manager:
        for owner in (worktrees.OWNER, "someone else"):
            manager.create(
                repo,
                session_id="s",
                task_id="t",
                agent_name=owner,
                base_commit=snapshot.commit,
            )
        worktrees.take_snapshot(repo)
        assert len(manager.list_workspaces()) == 2  # may still be at work
        monkeypatch.setattr(worktrees, "_KEEP_WORKTREE_DAYS", 0)
        worktrees.take_snapshot(repo)
        assert [w.agent_name for w in manager.list_workspaces()] == ["someone else"]


# --- what an agent may do ---------------------------------------------------


def refused(seen: dict) -> bool:
    answer = json.loads(seen["messages"]["first"][2]["content"])
    return answer.get("reason") == "permission_denied"


@pytest.mark.parametrize(
    "call",
    [
        ("bash_exec", {"command": "echo x"}),
        ("code_map", {}),
        ("parallel_edits", {"tasks": []}),
        ("run_sub_agent", {"agent_name": "general", "task": "x"}),
        create("../out.txt"),
        create("{repo}/out.txt"),
        create("outlink/out.txt"),
        create("sub/.GIT/x"),
        ("create_file", {"filename": ".git", "content": "x", "overwrite": True}),
        ("read_file", {"filename": "{repo}/a.txt"}),
        ("replace_in_file", {"path": ".", "pattern": "o", "replacement": "0"}),
        *(
            (
                "apply_patch",
                {
                    "patch_text": f"--- /dev/null\n+++ {name}\n@@ -0,0 +1 @@\n+x\n",
                    "dry_run": False,
                    "strip": strip,
                },
            )
            for name, strip in (
                ("../out.txt", 0),
                ("x/../out.txt", 1),
                ("outlink/out.txt", 0),
                ("gitlink", 0),
            )
        ),
    ],
)
def test_an_agent_cannot_leave_its_copy(repo, monkeypatch, call) -> None:
    outside = repo.parent / "outside"
    outside.mkdir()
    try:
        (repo / "outlink").symlink_to(outside, target_is_directory=True)
        (repo / "gitlink").symlink_to(".git")
    except OSError:
        pytest.skip("symlinks are not available")
    name, args = call
    args = {
        key: (
            value.replace("{repo}", repo.as_posix())
            if isinstance(value, str)
            else value
        )
        for key, value in args.items()
    }
    seen = agents(monkeypatch, first=[[(name, args)]], second=[[create("c.txt")]])
    out = run("first", "second")
    assert refused(seen)
    assert out["d"]["done"][0]["files"] == []
    assert not list(repo.parent.rglob("out.txt"))


def test_a_search_does_not_follow_links_out_of_the_copy(repo, monkeypatch) -> None:
    (repo.parent / "secret.txt").write_text("KEYWORD outside", "utf-8")
    try:
        (repo / "link.txt").symlink_to(repo.parent / "secret.txt")
    except OSError:
        pytest.skip("symlinks are not available")
    (repo / "inside.txt").write_text("KEYWORD inside", "utf-8")
    seen = agents(
        monkeypatch,
        first=[
            [
                ("file_grep", {"path": ".", "pattern": "KEYWORD", "recur": True}),
                ("search_files", {"path": ".", "re_content": "KEYWORD"}),
            ]
        ],
        second=[],
    )
    run("first", "second")
    for message in seen["messages"]["first"][2:4]:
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
    ]
    prompts: list[tuple[str, str]] = []

    def answer(_self, _provider, _client, _model, system, user, *_rest):
        if not user.startswith("first"):
            return "COMPLETE", {}
        prompts.append((system, user))
        return (answers.pop(0) if answers else "finished"), {}

    monkeypatch.setattr(
        sub_agent_tool, "make_client", lambda _cb: ("claude", object(), "m")
    )
    monkeypatch.setattr(sub_agent_tool.SubAgentRunner, "_call_llm_single_round", answer)
    assert run("first", "second")["ok"]
    assert (repo / "x.py").read_text("utf-8") == content
    assert "patch_text" in prompts[0][0]  # the schemas
    assert "not one complete JSON object" in prompts[1][1]


def test_writing_is_not_open_to_other_calls(repo, monkeypatch) -> None:
    agents(monkeypatch, first=[[create("c.txt")]])
    call = {
        "agent_name": "general",
        "task": "first",
        "permission_level": "worktree_write",
    }
    assert not json.loads(sub_agent_tool.run_tool(call))["ok"]
    assert "error" in sub_agent_chain_tool.run_tool({"chain": [call]})
    assert git(repo, "status", "--porcelain") == ""


def test_plan_mode_refuses_the_call(repo, monkeypatch) -> None:
    agents(monkeypatch, first=[[create("c.txt")]], second=[[create("d.txt")]])
    monkeypatch.setenv("UAGENT_POLICY_LEVEL", "READ_ONLY")
    out = tools.run_tool(
        "parallel_edits",
        {
            "tasks": [
                {"title": name, "instructions": name} for name in ("first", "second")
            ]
        },
    )
    assert "[tool policy]" in out or "policy" in out
    assert git(repo, "status", "--porcelain") == ""


def test_a_cancelled_a2a_task_stops_its_agents(repo, monkeypatch) -> None:
    """A2A cancels the lifecycle of the task; there is no F12."""
    from uagent.runtime.execution import current_lifecycle, lifecycle_execution
    from uagent.runtime.lifecycle import AgentStatus

    both_asked = threading.Barrier(2)
    returned = threading.Event()

    def cancel():
        if both_asked.wait(10) == 0:
            current_lifecycle().cancel()
        returned.wait(10)
        return [create("late.txt")]

    again: list = []
    turns = [cancel, lambda: again.append(1) or []]
    agents(monkeypatch, first=turns, second=turns)
    with lifecycle_execution() as lifecycle:
        assert run("first", "second")["st"] == "cx"
        assert lifecycle.status is AgentStatus.CANCELLED
    returned.set()
    for thread in threading.enumerate():
        if thread.name == "uag-parallel-edit":
            thread.join(20)
    assert not again
    assert git(repo, "status", "--porcelain") == ""
    nothing_left(repo)


def test_rights_that_ended_meanwhile_change_nothing(repo, monkeypatch) -> None:
    agents(monkeypatch, first=[[create("c.txt")]], second=[[create("d.txt")]])
    monkeypatch.setattr(parallel_edits_tool, "_may_still_write", lambda: False)
    assert run("first", "second")["st"] == "cx"
    assert git(repo, "status", "--porcelain") == ""


# --- how the model gets the idea --------------------------------------------


def test_the_model_always_knows_the_tool(repo, monkeypatch) -> None:
    from uagent.core_impl import prompt

    names = {spec["function"]["name"] for spec in tools.get_tool_specs()}
    assert "parallel_edits" in names
    assert "parallel_edits" in prompt.get_system_prompt()
    monkeypatch.setenv("UAGENT_SYSTEM_PROMPT", "full")
    assert "parallel_edits" in prompt.get_system_prompt()
    monkeypatch.setenv("UAGENT_EMBEDDED", "1")
    text = prompt.get_system_prompt()
    assert "parallel_edits" not in text and "## Rules" in text


def test_every_language_keeps_the_hint_on_one_line() -> None:
    """Leaving it out goes by line and by the name of the tool."""
    from gettext import GNUTranslations

    import uagent

    locales = Path(uagent.__file__).parent / "locales"
    source = next(
        line
        for line in core.SYSTEM_PROMPT_MSGID.splitlines()
        if "parallel_edits" in line
    )
    assert source.startswith("- ")
    files = list(locales.glob("*/LC_MESSAGES/uag.mo"))
    assert len(files) == 38
    for path in files:
        with path.open("rb") as file:
            catalog = GNUTranslations(file)
        (message,) = [
            text
            for text in catalog._catalog.values()
            if isinstance(text, str) and "parallel_edits" in text
        ]
        assert message.startswith("- ") and message.count("\n") == 1, path


def test_the_user_reads_what_is_done_at_the_same_time() -> None:
    text = parallel_edits_tool.describe(
        {"tasks": [{"title": "Fix login"}, {"title": "Add search"}]}
    )
    assert "Fix login" in text and "Add search" in text
