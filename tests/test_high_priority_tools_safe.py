from __future__ import annotations

import json
from pathlib import Path


def _loads(s: str) -> dict:
    obj = json.loads(s)
    assert isinstance(obj, dict)
    return obj


def test_binary_edit_dry_run_write_keeps_file(repo_tmp_path: Path) -> None:
    from uagent.tools.binary_edit_tool import run_tool

    p = repo_tmp_path / "bin.dat"
    p.write_bytes(bytes.fromhex("00112233"))

    out = run_tool(
        {
            "path": str(p),
            "mode": "write",
            "dry_run": True,
            "offset": 1,
            "data_hex": "AA",
            "max_bytes": 200000000,
        }
    )
    obj = _loads(out)
    assert obj["ok"] is True
    assert obj["d"]["dry_run"] is True
    assert obj["d"]["would_write"] is True
    assert p.read_bytes() == bytes.fromhex("00112233")


def test_binary_edit_replace_rejects_size_change(repo_tmp_path: Path) -> None:
    from uagent.tools.binary_edit_tool import run_tool

    p = repo_tmp_path / "bin.dat"
    p.write_bytes(bytes.fromhex("AABBCCDD"))

    out = run_tool(
        {
            "path": str(p),
            "mode": "replace",
            "dry_run": True,
            "search_hex": "AA",
            "replace_hex": "AABB",
            "occurrence": 1,
            "max_bytes": 200000000,
        }
    )
    obj = _loads(out)
    assert obj["ok"] is False
    assert "same length" in obj["msg"]


def test_binary_edit_non_dry_run_with_monkeypatched_confirm(
    monkeypatch, repo_tmp_path: Path
) -> None:
    from uagent.tools.binary_edit_tool import run_tool

    p = repo_tmp_path / "bin.dat"
    p.write_bytes(bytes.fromhex("0011"))

    monkeypatch.setattr(
        "uagent.tools.binary_edit_tool._confirm_or_cancel", lambda _m: True
    )

    out = run_tool(
        {
            "path": str(p),
            "mode": "write",
            "dry_run": False,
            "offset": 0,
            "data_hex": "FF",
            "max_bytes": 200000000,
        }
    )
    obj = _loads(out)
    assert obj["ok"] is True
    assert obj["d"]["changed"] is True
    assert p.read_bytes() == bytes.fromhex("FF11")


def test_cmd_exec_json_blocks_destructive_command() -> None:
    from uagent.tools.cmd_exec_json_tool import run_tool

    out = run_tool({"command": "shutdown /s /t 0", "cwd": None})
    obj = _loads(out)
    assert obj["ok"] is False
    assert obj["st"] == "pol"
    assert obj["d"]["blocked"] is True
    assert obj["msg"]


def test_cmd_exec_json_blocks_when_confirmation_fails(monkeypatch) -> None:
    from uagent.tools.cmd_exec_json_tool import run_tool
    from uagent.tools.safe_exec_ops import ExecDecision

    monkeypatch.setattr(
        "uagent.tools.cmd_exec_json_tool.decide_cmd_exec",
        lambda _c, require_confirm_for_shell_metachar=False: ExecDecision(
            allowed=True,
            reason="need confirm",
            require_confirm=True,
            confirm_message="confirm",
        ),
    )
    monkeypatch.setattr(
        "uagent.tools.cmd_exec_json_tool.confirm_if_needed",
        lambda _d: "user cancelled",
    )

    out = run_tool({"command": "echo hi", "cwd": None})
    obj = _loads(out)
    assert obj["ok"] is False
    assert obj["st"] == "pol"
    assert obj["d"]["blocked"] is True
    assert "cancelled" in obj["msg"]


def test_cmd_exec_json_rejects_invalid_cwd_type() -> None:
    from uagent.tools.cmd_exec_json_tool import run_tool

    try:
        run_tool({"command": "echo hi", "cwd": 123})
    except ValueError as e:
        assert "cwd must be a string or null" in str(e)
        return

    raise AssertionError("expected ValueError for non-string cwd")


def test_delete_file_glob_execute_confirmed(monkeypatch, repo_tmp_path: Path) -> None:
    from uagent.tools.delete_file_tool import run_tool

    f1 = repo_tmp_path / "a.tmp"
    f2 = repo_tmp_path / "b.tmp"
    f1.write_text("x", encoding="utf-8")
    f2.write_text("y", encoding="utf-8")

    monkeypatch.setattr("uagent.tools.delete_file_tool._human_confirm", lambda _m: True)

    out = run_tool(
        {
            "filename": str(repo_tmp_path / "*.tmp"),
            "missing_ok": False,
            "dry_run": False,
            "allow_dir": True,
        }
    )
    obj = _loads(out)
    assert obj["ok"] is True
    assert obj["d"]["deleted"] is True
    assert obj["d"]["count"] == 2
    assert not f1.exists()
    assert not f2.exists()


def test_delete_file_glob_cancelled_without_confirm(
    monkeypatch, repo_tmp_path: Path
) -> None:
    from uagent.tools.delete_file_tool import run_tool

    f1 = repo_tmp_path / "a.tmp"
    f1.write_text("x", encoding="utf-8")

    monkeypatch.setattr(
        "uagent.tools.delete_file_tool._human_confirm", lambda _m: False
    )

    out = run_tool(
        {
            "filename": str(repo_tmp_path / "*.tmp"),
            "missing_ok": False,
            "dry_run": False,
            "allow_dir": True,
        }
    )
    obj = _loads(out)
    assert obj["ok"] is False
    assert obj["st"] == "cx"
    assert obj["d"]["cancelled"] is True
    assert f1.exists()


def test_delete_file_only_dispatcher_approval_skips_internal_confirmation(
    monkeypatch, repo_tmp_path: Path
) -> None:
    from uagent.tools.delete_file_tool import run_tool
    from uagent.tools.tool_confirmation import dispatched_tool

    target = repo_tmp_path / "c.tmp"
    target.write_text("z", encoding="utf-8")

    def _boom(_msg: str) -> bool:
        raise AssertionError("internal confirmation should be skipped")

    monkeypatch.setattr("uagent.tools.delete_file_tool._human_confirm", _boom)

    with dispatched_tool("delete_files", approved=True):
        out = run_tool(
            {
                "filename": str(target),
                "missing_ok": False,
                "dry_run": False,
                "allow_dir": True,
                "confirmed": False,
            }
        )
    obj = _loads(out)
    assert obj["ok"] is True
    assert obj["d"]["deleted"] is True
    assert obj["d"]["count"] == 1
    assert not target.exists()


def test_delete_file_model_confirmed_flag_cannot_skip_approval(
    monkeypatch, repo_tmp_path: Path
) -> None:
    from uagent.tools.delete_file_tool import run_tool

    target = repo_tmp_path / "not_deleted.tmp"
    target.write_text("preserved", encoding="utf-8")
    monkeypatch.setattr(
        "uagent.tools.delete_file_tool._human_confirm", lambda _msg: False
    )

    out = run_tool({"filename": str(target), "dry_run": False, "confirmed": True})
    assert _loads(out)["d"]["cancelled"] is True
    assert target.read_text(encoding="utf-8") == "preserved"


def test_git_ops_rejects_force_push_without_allow_danger() -> None:
    from uagent.tools.git_ops_tool import run_tool

    out = run_tool({"command": "push", "args": ["--force"], "allow_danger": False})
    obj = _loads(out)
    assert obj["ok"] is False
    assert "allow_danger" in obj["d"]["stderr"]


def test_git_ops_rejects_shell_metachar_in_args() -> None:
    from uagent.tools.git_ops_tool import run_tool

    out = run_tool(
        {"command": "status", "args": ["--short&&whoami"], "allow_danger": False}
    )
    obj = _loads(out)
    assert obj["ok"] is False
    assert "--short&&whoami" in obj["d"]["stderr"]


def test_git_ops_exposes_glab_and_routes_gitlab_read_operation(monkeypatch) -> None:
    from types import SimpleNamespace

    from uagent.tools import git_ops_tool

    commands = []
    monkeypatch.setattr(
        git_ops_tool,
        "run_git_command",
        lambda _args: {
            "ok": True,
            "returncode": 0,
            "stdout": "git@gitlab.com:group/project.git\n",
            "stderr": "",
        },
    )
    monkeypatch.setattr(git_ops_tool.shutil, "which", lambda name: "/tools/glab")

    def fake_run(command, **kwargs):
        commands.append(command)
        return SimpleNamespace(returncode=0, stdout=b"MR list", stderr=b"")

    monkeypatch.setattr(git_ops_tool.subprocess, "run", fake_run)
    result = git_ops_tool.run_tool({"command": "glab", "args": ["mr", "list"]})
    payload = _loads(result)

    assert (
        "glab"
        in git_ops_tool.TOOL_SPEC["function"]["parameters"]["properties"]["command"][
            "enum"
        ]
    )
    assert payload["ok"] is True
    assert payload["d"]["stdout"] == "MR list"
    assert commands == [["/tools/glab", "mr", "list"]]


def test_git_ops_glab_requires_gitlab_remote_and_danger_approval(monkeypatch) -> None:
    from uagent.tools import git_ops_tool

    monkeypatch.setattr(
        git_ops_tool,
        "run_git_command",
        lambda _args: {
            "ok": True,
            "returncode": 0,
            "stdout": "https://github.com/example/project.git\n",
            "stderr": "",
        },
    )
    monkeypatch.setattr(git_ops_tool.shutil, "which", lambda _name: "/tools/glab")
    blocked_remote = _loads(
        git_ops_tool.run_tool({"command": "glab", "args": ["mr", "list"]})
    )
    assert blocked_remote["ok"] is False

    monkeypatch.setattr(
        git_ops_tool,
        "run_git_command",
        lambda _args: {
            "ok": True,
            "returncode": 0,
            "stdout": "https://gitlab.com/group/project.git\n",
            "stderr": "",
        },
    )
    blocked_write = _loads(
        git_ops_tool.run_tool({"command": "glab", "args": ["mr", "merge", "42"]})
    )
    assert blocked_write["ok"] is False
    assert "allow_danger" in blocked_write["d"]["stderr"]


def test_git_ops_glab_runs_approved_merge(monkeypatch) -> None:
    from types import SimpleNamespace

    from uagent.tools import git_ops_tool

    commands = []
    monkeypatch.setattr(
        git_ops_tool,
        "run_git_command",
        lambda _args: {
            "ok": True,
            "returncode": 0,
            "stdout": "https://gitlab.com/group/project.git\n",
            "stderr": "",
        },
    )
    monkeypatch.setattr(git_ops_tool.shutil, "which", lambda _name: "/tools/glab")

    def fake_run(command, **kwargs):
        commands.append(command)
        return SimpleNamespace(returncode=0, stdout=b"Merged", stderr=b"")

    monkeypatch.setattr(git_ops_tool.subprocess, "run", fake_run)
    result = git_ops_tool.run_tool(
        {
            "command": "glab",
            "args": ["mr", "merge", "42"],
            "allow_danger": True,
        }
    )
    payload = _loads(result)

    assert payload["ok"] is True
    assert commands == [["/tools/glab", "mr", "merge", "42"]]
    assert git_ops_tool.describe_warning(
        {"command": "glab", "args": ["mr", "merge", "42"], "allow_danger": True}
    )


def test_git_ops_glab_rejects_unbounded_api_and_remote_override(monkeypatch) -> None:
    from uagent.tools import git_ops_tool

    monkeypatch.setattr(
        git_ops_tool,
        "run_git_command",
        lambda _args: {
            "ok": True,
            "returncode": 0,
            "stdout": "https://gitlab.com/group/project.git\n",
            "stderr": "",
        },
    )
    monkeypatch.setattr(git_ops_tool.shutil, "which", lambda _name: "/tools/glab")

    unbounded = _loads(
        git_ops_tool.run_tool({"command": "glab", "args": ["api", "/projects"]})
    )
    override = _loads(
        git_ops_tool.run_tool(
            {"command": "glab", "args": ["mr", "list", "--repo", "other/project"]}
        )
    )
    assert unbounded["ok"] is False
    assert override["ok"] is False


def test_git_ops_glab_recognizes_configured_self_hosted_gitlab(monkeypatch) -> None:
    from uagent.tools import git_ops_tool

    monkeypatch.setenv("GITLAB_HOST", "https://code.example.com")
    monkeypatch.setattr(
        git_ops_tool,
        "run_git_command",
        lambda _args: {
            "ok": True,
            "returncode": 0,
            "stdout": "ssh://git@code.example.com/group/project.git\n",
            "stderr": "",
        },
    )

    assert git_ops_tool._is_gitlab_origin() is True


def test_rename_path_wraps_errors_from_safe_layer(monkeypatch) -> None:
    from uagent.tools.rename_path_tool import run_tool

    def _boom(
        *,
        src: str,
        dst: str,
        overwrite: bool,
        mkdirs: bool,
        confirmation_already_granted: bool,
    ) -> None:
        raise FileExistsError("already exists")

    monkeypatch.setattr("uagent.tools.rename_path_tool.safe_rename_path", _boom)

    out = run_tool(
        {"src": "a.txt", "dst": "b.txt", "overwrite": False, "mkdirs": False}
    )
    obj = _loads(out)
    assert obj["ok"] is False
    assert obj["msg"].startswith("[rename_path error]")
    assert "already exists" in obj["msg"]


def test_rename_path_forwards_only_dispatcher_confirmation(monkeypatch) -> None:
    from uagent.tools.rename_path_tool import run_tool
    from uagent.tools.tool_policy import (
        CONFIRMATION_GRANTED_ARG,
        CONFIRMATION_GRANTED_TOKEN,
    )

    received: list[bool] = []

    def _capture(
        *,
        src: str,
        dst: str,
        overwrite: bool,
        mkdirs: bool,
        confirmation_already_granted: bool,
    ) -> None:
        received.append(confirmation_already_granted)

    monkeypatch.setattr("uagent.tools.rename_path_tool.safe_rename_path", _capture)

    common_args = {"src": "a.txt", "dst": "b.txt"}
    assert _loads(
        run_tool({**common_args, CONFIRMATION_GRANTED_ARG: CONFIRMATION_GRANTED_TOKEN})
    )["msg"].startswith("[OK]")
    assert _loads(run_tool({**common_args, CONFIRMATION_GRANTED_ARG: True}))[
        "msg"
    ].startswith("[OK]")

    assert received == [True, False]


def test_rename_path_approved_by_dispatcher_skips_safe_layer_prompt(
    monkeypatch, tmp_path: Path
) -> None:
    from uagent.tools.rename_path_tool import run_tool
    from uagent.tools.tool_policy import (
        CONFIRMATION_GRANTED_ARG,
        CONFIRMATION_GRANTED_TOKEN,
    )

    source = tmp_path / "source.txt"
    destination = tmp_path / "destination.txt"
    source.write_text("source", encoding="utf-8")
    destination.write_text("old destination", encoding="utf-8")

    def _unexpected_prompt(*_args, **_kwargs) -> bool:
        raise AssertionError("safe layer requested a duplicate confirmation")

    monkeypatch.setattr(
        "uagent.tools.safe_file_ops._ask_user_confirm_rename", _unexpected_prompt
    )

    result = run_tool(
        {
            "src": str(source),
            "dst": str(destination),
            "overwrite": True,
            CONFIRMATION_GRANTED_ARG: CONFIRMATION_GRANTED_TOKEN,
        }
    )

    assert _loads(result)["msg"].startswith("[OK]")
    assert destination.read_text(encoding="utf-8") == "source"
    assert not source.exists()
