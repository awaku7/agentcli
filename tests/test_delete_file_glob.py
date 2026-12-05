from __future__ import annotations

import json
from pathlib import Path

import pytest


def _payload(raw: str) -> dict:
    payload = json.loads(raw)
    if isinstance(payload, dict) and "ok" in payload and "d" in payload:
        merged = dict(payload["d"] or {})
        merged["ok"] = payload["ok"]
        if not payload["ok"] and payload.get("msg") and "error" not in merged:
            merged["error"] = payload["msg"]
        return merged
    return payload


def _run_delete_file(args: dict) -> dict:
    from uagent.tools.delete_file_tool import run_tool

    out = run_tool(args)
    assert isinstance(out, str)
    return _payload(out)


def test_delete_file_glob_dry_run_lists_matches(repo_tmp_path: Path) -> None:
    # Arrange
    (repo_tmp_path / "a.org").write_text("x", encoding="utf-8")
    (repo_tmp_path / "b.org1").write_text("y", encoding="utf-8")
    (repo_tmp_path / "c.txt").write_text("z", encoding="utf-8")

    # Act (glob meta present -> glob mode; dry_run default True)
    res = _run_delete_file(
        {
            "filename": str(repo_tmp_path / "*.org*"),
            "missing_ok": False,
        }
    )

    # Assert
    assert res["ok"] is True
    assert res.get("dry_run") is True
    assert res["count"] == 2
    matches = [Path(p).name for p in res["matches"]]
    assert sorted(matches) == ["a.org", "b.org1"]


def test_delete_file_glob_missing_ok_when_no_matches(repo_tmp_path: Path) -> None:
    # Act
    res = _run_delete_file(
        {
            "filename": str(repo_tmp_path / "*.org*"),
            "missing_ok": True,
        }
    )

    # Assert
    assert res["ok"] is True
    assert res["deleted"] is False
    assert res["count"] == 0
    assert res["matches"] == []


def test_delete_file_single_path_deletes_file(
    monkeypatch: pytest.MonkeyPatch, repo_tmp_path: Path
) -> None:
    # Arrange
    target = repo_tmp_path / "x.txt"
    target.write_text("hi", encoding="utf-8")

    # Always confirm yes, without prompting interactive human_ask.
    monkeypatch.setattr(
        "uagent.tools.delete_file_tool._human_confirm",
        lambda _msg: True,
    )

    # Act
    res = _run_delete_file(
        {
            "filename": str(target),
            "missing_ok": False,
        }
    )

    # Assert
    assert res["ok"] is True
    assert res["deleted"] is True
    assert Path(res["path"]).name == "x.txt"
    assert not target.exists()


def test_delete_file_globstar_recursive_dry_run_lists_matches(
    repo_tmp_path: Path,
) -> None:
    (repo_tmp_path / "top.org").write_text("x", encoding="utf-8")
    nested = repo_tmp_path / "nested" / "deep"
    nested.mkdir(parents=True)
    (nested / "one.org1").write_text("y", encoding="utf-8")
    (nested / "two.txt").write_text("z", encoding="utf-8")

    res = _run_delete_file(
        {
            "filename": str(repo_tmp_path / "**/*.org*"),
            "missing_ok": False,
        }
    )

    assert res["ok"] is True
    assert res.get("dry_run") is True
    assert res["count"] == 2
    matches = sorted(Path(p).name for p in res["matches"])
    assert matches == ["one.org1", "top.org"]


def test_delete_file_org_glob_requires_internal_confirmation(
    monkeypatch: pytest.MonkeyPatch, repo_tmp_path: Path
) -> None:
    target = repo_tmp_path / "nested" / "backup.org12"
    target.parent.mkdir()
    target.write_text("x", encoding="utf-8")
    confirmations: list[str] = []

    def _confirm(message: str) -> bool:
        confirmations.append(message)
        return True

    monkeypatch.setattr("uagent.tools.delete_file_tool._human_confirm", _confirm)

    res = _run_delete_file(
        {
            "filename": str(repo_tmp_path / "**" / "*.org*"),
            "missing_ok": False,
            "dry_run": False,
        }
    )

    assert res["ok"] is True
    assert res["deleted"] is True
    assert confirmations
    assert not target.exists()


def test_delete_files_plural_argument_supports_wildcards(repo_tmp_path: Path) -> None:
    (repo_tmp_path / "first.log").write_text("1", encoding="utf-8")
    (repo_tmp_path / "second.log").write_text("2", encoding="utf-8")
    (repo_tmp_path / "other.txt").write_text("3", encoding="utf-8")

    from uagent.tools.delete_file_tool import TOOL_SPEC

    assert TOOL_SPEC["function"]["name"] == "delete_files"
    result = _run_delete_file(
        {"filenames": [str(repo_tmp_path / "*.log")], "skip": False}
    )

    assert result["dry_run"] is True
    assert result["count"] == 2
    assert sorted(Path(path).name for path in result["matches"]) == [
        "first.log",
        "second.log",
    ]


def test_delete_files_recursive_glob_deduplicates_nested_targets(
    monkeypatch: pytest.MonkeyPatch, repo_tmp_path: Path
) -> None:
    nested = repo_tmp_path / "nested" / "deep"
    nested.mkdir(parents=True)
    target = nested / "item.tmp"
    target.write_text("remove", encoding="utf-8")
    monkeypatch.setattr(
        "uagent.tools.delete_file_tool._human_confirm", lambda _msg: True
    )

    result = _run_delete_file(
        {
            "filenames": [str(repo_tmp_path / "nested" / "**")],
            "dry_run": False,
        }
    )

    assert result["deleted"] is True
    assert not target.exists()
    assert not nested.exists()


def test_delete_files_rejects_workdir_root() -> None:
    from uagent.tools.delete_file_tool import _resolve_matches

    with pytest.raises(PermissionError, match="workdir root"):
        _resolve_matches(str(Path.cwd()), allow_dir=True)
