from __future__ import annotations

import json
from pathlib import Path


from uagent.tools.replace_in_file_tool import run_tool as replace_in_file


def _payload(raw: str) -> dict:
    payload = json.loads(raw)
    if isinstance(payload, dict) and "ok" in payload and "d" in payload:
        merged = dict(payload["d"] or {})
        merged["ok"] = payload["ok"]
        if not payload["ok"] and payload.get("msg") and "error" not in merged:
            merged["error"] = payload["msg"]
        return merged
    return payload


def _load(out: str) -> dict:
    obj = _payload(out)
    assert isinstance(obj, dict)
    assert obj.get("ok") is True, obj
    return obj


def test_replace_all_in_files_excludes_binary_and_globs(repo_tmp_path: Path) -> None:
    included = repo_tmp_path / "included.txt"
    excluded = repo_tmp_path / "excluded.pyc"
    binary = repo_tmp_path / "binary.bin"
    nested = repo_tmp_path / "nested"
    nested.mkdir()
    nested_file = nested / "nested.txt"

    included.write_text("needle\n", encoding="utf-8")
    excluded.write_bytes(b"needle\x00\n")
    binary.write_bytes(b"needle\x00binary\n")
    nested_file.write_text("needle\n", encoding="utf-8")

    out = replace_in_file(
        {
            "path": str(repo_tmp_path),
            "action": "replace_all_in_files",
            "mode": "literal",
            "pattern": "needle",
            "replacement": "changed",
            "preview": False,
            "confirm_over": 999,
            "glob": "*",
            "recur": True,
        }
    )
    obj = _load(out)
    assert obj["written_files"] == 2
    assert included.read_text(encoding="utf-8") == "changed\n"
    assert nested_file.read_text(encoding="utf-8") == "changed\n"
    assert excluded.read_bytes() == b"needle\x00\n"
    assert binary.read_bytes() == b"needle\x00binary\n"


def test_replace_all_in_files_honors_custom_exclude_glob(repo_tmp_path: Path) -> None:
    keep = repo_tmp_path / "keep.txt"
    skip = repo_tmp_path / "skip.txt"
    keep.write_text("needle\n", encoding="utf-8")
    skip.write_text("needle\n", encoding="utf-8")

    out = replace_in_file(
        {
            "path": str(repo_tmp_path),
            "action": "replace_all_in_files",
            "pattern": "needle",
            "replacement": "changed",
            "preview": False,
            "confirm_over": 999,
            "exclude_globs": ["skip.txt"],
        }
    )
    _load(out)
    assert keep.read_text(encoding="utf-8") == "changed\n"
    assert skip.read_text(encoding="utf-8") == "needle\n"


def test_insert_before_respects_confirm_over(repo_tmp_path: Path) -> None:
    p = repo_tmp_path / "insert_many.txt"
    p.write_text("needle\nneedle\n", encoding="utf-8")

    obj = _load(
        replace_in_file(
            {
                "path": str(p),
                "action": "insert_before",
                "anchor_before": "needle",
                "replacement": "header\n",
                "preview": False,
                "confirm_over": 1,
            }
        )
    )
    assert obj["blocked"] is True
    assert obj["match_count"] == 2
    assert p.read_text(encoding="utf-8") == "needle\nneedle\n"


def test_replace_all_in_files_uses_aggregate_confirm_over(
    repo_tmp_path: Path,
) -> None:
    first = repo_tmp_path / "first.txt"
    second = repo_tmp_path / "second.txt"
    first.write_text("needle\n", encoding="utf-8")
    second.write_text("needle\n", encoding="utf-8")

    obj = _load(
        replace_in_file(
            {
                "path": str(repo_tmp_path),
                "action": "replace_all_in_files",
                "pattern": "needle",
                "replacement": "changed",
                "preview": False,
                "confirm_over": 1,
                "glob": "*.txt",
            }
        )
    )
    assert obj["blocked"] is True
    assert obj["match_count"] == 2
    assert first.read_text(encoding="utf-8") == "needle\n"
    assert second.read_text(encoding="utf-8") == "needle\n"
