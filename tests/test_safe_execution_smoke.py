from __future__ import annotations

import json
import sqlite3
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


def test_calculator_smoke() -> None:
    from uagent.tools.calculator_tool import run_tool

    out = run_tool({"expression": "sqrt(144) + 1"})
    assert isinstance(out, str)
    payload = json.loads(out)
    assert payload["ok"] is True
    assert payload["msg"].startswith("[calculator]\n")
    assert "Result:" in payload["msg"]
    assert "13.0" in payload["msg"]


def test_db_query_select_and_pragma(repo_tmp_path: Path) -> None:
    from uagent.tools.db_query_tool import run_tool

    db = repo_tmp_path / "sample.db"
    conn = sqlite3.connect(db)
    try:
        conn.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, name TEXT)")
        conn.execute("INSERT INTO t(name) VALUES ('alice')")
        conn.commit()
    finally:
        conn.close()

    out_select = run_tool({"db_path": str(db), "sql": "SELECT id, name FROM t"})
    assert isinstance(out_select, str)
    assert "alice" in out_select
    # Tool returns the standard envelope; rows live under "d".
    obj_select = json.loads(out_select)
    assert obj_select["ok"] is True
    rows = obj_select["d"]["rows"]
    assert rows
    assert rows[0]["name"] == "alice"

    out_pragma = run_tool({"db_path": str(db), "sql": "PRAGMA table_info(t)"})
    assert isinstance(out_pragma, str)
    assert "name" in out_pragma
    obj_pragma = json.loads(out_pragma)
    assert obj_pragma["ok"] is True
    pragma_rows = obj_pragma["d"]["rows"]
    assert any(c.get("name") == "name" for c in pragma_rows)


def test_file_exists_metadata_smoke(repo_tmp_path: Path) -> None:
    from uagent.tools.file_exists_tool import run_tool

    p = repo_tmp_path / "meta.txt"
    p.write_text("x", encoding="utf-8")

    result = json.loads(run_tool({"paths": [str(p)]}))
    assert result["ok"] is True
    assert result["d"]["count"] == 1
    metadata = result["d"]["results"][0]
    assert metadata["exists"] is True
    assert metadata["is_dir"] is False
    assert metadata["created_time"]
    assert metadata["mtime"]
    assert metadata["atime"]
    assert metadata["ctime"]
    assert "owner" in metadata
    assert "group" in metadata


def test_get_env_mask_and_unmask(monkeypatch) -> None:
    from uagent.tools.get_env_tool import run_tool

    monkeypatch.setenv("UAGENT_TEST_ENV", "ABCDEFGH")

    out_masked = run_tool(
        {
            "name": "UAGENT_TEST_ENV",
            "missing_ok": False,
            "mask": True,
            "unmasked_chars": 2,
        }
    )
    assert json.loads(out_masked)["d"]["text"] == "UAGENT_TEST_ENV=AB***GH"

    out_plain = run_tool(
        {
            "name": "UAGENT_TEST_ENV",
            "missing_ok": False,
            "mask": False,
            "unmasked_chars": 2,
        }
    )
    assert json.loads(out_plain)["d"]["text"] == "UAGENT_TEST_ENV=ABCDEFGH"


def test_get_system_specs_smoke() -> None:
    from uagent.tools.system_specs_tool import run_tool

    out = run_tool({})
    obj = json.loads(out)["d"]
    assert isinstance(obj, dict)
    assert isinstance(obj.get("os"), dict)
    assert isinstance(obj["os"].get("sys_platform"), str)
    assert obj["os"]["sys_platform"]


def test_python_exec_smoke() -> None:
    from uagent.tools.python_exec_tool import run_tool

    out = run_tool({"code": "print(1 + 2)"})
    assert isinstance(out, str)
    assert "3" in out


def test_python_compile_py_compile_single_file(repo_tmp_path: Path) -> None:
    from uagent.tools.python_compile_tool import run_tool

    p = repo_tmp_path / "ok.py"
    p.write_text("print('ok')\n", encoding="utf-8")

    out = run_tool({"path": str(p)})
    assert isinstance(out, str)
    obj = json.loads(out)
    assert obj["ok"] is True
    assert obj["d"]["total"] == 1
    assert obj["d"]["passed"] == 1
    assert obj["d"]["failed"] == 0
    assert any(
        r.get("path") == str(p) and r.get("ok") is True for r in obj["d"]["results"]
    )


def test_python_compile_py_compile_directory_and_glob(repo_tmp_path: Path) -> None:
    from uagent.tools.python_compile_tool import run_tool

    pkg = repo_tmp_path / "pkg"
    nested = pkg / "nested"
    nested.mkdir(parents=True)

    good = pkg / "good.py"
    bad = pkg / "bad.py"
    nested_good = nested / "nested_good.py"

    good.write_text("x = 1\n", encoding="utf-8")
    bad.write_text("def broken(:\n    pass\n", encoding="utf-8")
    nested_good.write_text("y = 2\n", encoding="utf-8")

    out = run_tool({"paths": [str(pkg), str(pkg / "*.py")]})
    assert isinstance(out, str)
    obj = json.loads(out)
    assert obj["ok"] is False
    assert obj["d"]["failed"] >= 1
    paths_ok = {r["path"] for r in obj["d"]["results"] if r.get("ok")}
    paths_fail = {r["path"] for r in obj["d"]["results"] if not r.get("ok")}
    assert str(good) in paths_ok
    assert str(nested_good) in paths_ok
    assert str(bad) in paths_fail
    assert any(str(p).endswith("good.py") for p in paths_ok)


def test_recalc_excel_dry_run_defaults(repo_tmp_path: Path) -> None:
    from uagent.tools.recalc_excel_tool import run_tool

    xlsx = repo_tmp_path / "book.xlsx"
    xlsx.write_bytes(b"dummy")

    out = run_tool(
        {
            "path": str(repo_tmp_path),
            "include_glob": "*.xlsx",
            "recursive": False,
            "dry_run": True,
            "visible": False,
            "max_files": 200,
        }
    )
    obj = json.loads(out)
    assert obj["ok"] is True
    payload = obj["d"]
    assert payload["count"] == 1
    assert payload["dry_run"] is True
    assert payload["backup"] is False
    assert len(payload["targets"]) == 1


def test_batch_state_init_and_load_smoke(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.tools.batch_state_tool import run_tool

    monkeypatch.setenv("UAGENT_BATCHES_DIR", str(repo_tmp_path / "batches"))

    out_init = run_tool(
        {
            "action": "init",
            "batch_id": "smoke-batch",
            "task_description": "smoke",
        }
    )
    obj_init = _payload(out_init)
    assert obj_init["ok"] is True
    assert obj_init["batch_id"] == "smoke-batch"
    assert obj_init["state"]["batch_id"] == "smoke-batch"
    assert obj_init["state"]["status"] == "active"

    out_load = run_tool({"action": "load", "batch_id": "smoke-batch"})
    obj_load = _payload(out_load)
    assert obj_load["ok"] is True
    assert obj_load["state"]["batch_id"] == "smoke-batch"
    assert obj_load["state"]["targets"] == []

    out_status = run_tool({"action": "status", "batch_id": "smoke-batch"})
    obj_status = _payload(out_status)
    assert obj_status["ok"] is True
    assert obj_status["state"]["status"] == "active"
    assert obj_status["state"]["batch_id"] == "smoke-batch"


def test_batch_state_reset_smoke(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.tools.batch_state_tool import run_tool

    monkeypatch.setenv("UAGENT_BATCHES_DIR", str(repo_tmp_path / "batches"))

    out_init = run_tool(
        {
            "action": "init",
            "batch_id": "reset-batch",
            "task_description": "smoke",
            "instructions": "元の指示",
            "targets": [
                {"dir": "src", "files": ["a.py", "b.py"]},
                {"dir": "docs", "files": ["c.md"]},
            ],
        }
    )
    obj_init = _payload(out_init)
    assert obj_init["ok"] is True
    assert obj_init["state"]["instructions"] == "元の指示"
    assert obj_init["state"]["file"] == "src/a.py"

    out_reset = run_tool({"action": "reset", "batch_id": "reset-batch"})
    obj_reset = _payload(out_reset)
    assert obj_reset["ok"] is True
    assert obj_reset["state"]["instructions"] == "元の指示"
    assert obj_reset["state"]["current_target"] == 0
    assert obj_reset["state"]["file"] == "src/a.py"
    assert obj_reset["state"]["pending_files"] == ["src/a.py", "src/b.py", "docs/c.md"]


def test_batch_state_current_complete_file_skip_error_and_list_smoke(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.tools.batch_state_tool import run_tool

    monkeypatch.setenv("UAGENT_BATCHES_DIR", str(repo_tmp_path / "batches"))

    obj_init = _payload(
        run_tool(
            {
                "action": "init",
                "batch_id": "progress-batch",
                "task_description": "progress",
                "targets": [
                    {"dir": "src", "files": ["a.py", "b.py"]},
                    {"dir": "docs", "files": ["c.md"]},
                ],
            }
        )
    )
    assert obj_init["ok"] is True
    assert obj_init["state"]["file"] == "src/a.py"
    assert obj_init["state"]["pending_count"] == 3
    assert obj_init["state"]["recommended_next_action"]["action"] == "current"

    obj_current = _payload(
        run_tool({"action": "current", "batch_id": "progress-batch"})
    )
    assert obj_current["ok"] is True
    assert obj_current["file"] == "src/a.py"
    assert obj_current["pending_count"] == 3
    assert obj_current["recommended_next_action"]["file"] == "src/a.py"

    obj_complete = _payload(
        run_tool(
            {
                "action": "complete_file",
                "batch_id": "progress-batch",
                "reason": "done a",
            }
        )
    )
    assert obj_complete["ok"] is True
    assert obj_complete["state"]["completed_files"] == ["src/a.py"]
    assert obj_complete["state"]["file"] == "src/b.py"
    assert obj_complete["state"]["done_count"] == 1
    assert obj_complete["state"]["pending_count"] == 2

    obj_skip = _payload(
        run_tool(
            {
                "action": "skip_file",
                "batch_id": "progress-batch",
                "file": "src/b.py",
                "reason": "not needed",
            }
        )
    )
    assert obj_skip["ok"] is True
    assert obj_skip["state"]["skipped_files"] == ["src/b.py"]
    assert obj_skip["state"]["file"] == "docs/c.md"
    assert obj_skip["state"]["done_count"] == 2
    assert obj_skip["state"]["skipped_count"] == 1

    obj_error = _payload(
        run_tool(
            {
                "action": "error_file",
                "batch_id": "progress-batch",
                "file": "docs/c.md",
                "reason": "failed",
            }
        )
    )
    assert obj_error["ok"] is True
    assert obj_error["state"]["status"] == "done"
    assert obj_error["state"]["error_files"] == ["docs/c.md"]
    assert obj_error["state"]["file"] == ""
    assert obj_error["state"]["done_count"] == 3
    assert obj_error["state"]["pending_count"] == 0
    assert obj_error["state"]["error_count"] == 1
    assert obj_error["state"]["recommended_next_action"]["action"] == "finalize"

    obj_list = _payload(run_tool({"action": "list"}))
    assert obj_list["ok"] is True
    assert obj_list["count"] == 1
    assert obj_list["summary"]["done_count"] == 1
    assert obj_list["batches"][0]["batch_id"] == "progress-batch"
    assert obj_list["batches"][0]["pending_count"] == 0


def test_batch_state_reset_clears_file_result_records(
    repo_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uagent.tools.batch_state_tool import run_tool

    monkeypatch.setenv("UAGENT_BATCHES_DIR", str(repo_tmp_path / "batches"))

    obj_init = _payload(
        run_tool(
            {
                "action": "init",
                "batch_id": "reset-records-batch",
                "task_description": "reset records",
                "targets": [{"dir": "src", "files": ["a.py", "b.py", "c.py"]}],
            }
        )
    )
    assert obj_init["ok"] is True

    assert (
        _payload(
            run_tool({"action": "complete_file", "batch_id": "reset-records-batch"})
        )["ok"]
        is True
    )
    assert (
        _payload(
            run_tool(
                {
                    "action": "skip_file",
                    "batch_id": "reset-records-batch",
                    "file": "src/b.py",
                }
            )
        )["ok"]
        is True
    )
    assert (
        _payload(
            run_tool(
                {
                    "action": "error_file",
                    "batch_id": "reset-records-batch",
                    "file": "src/c.py",
                }
            )
        )["ok"]
        is True
    )

    obj_before = _payload(
        run_tool({"action": "status", "batch_id": "reset-records-batch"})
    )
    assert obj_before["state"]["status"] == "done"
    assert obj_before["state"]["pending_count"] == 0

    obj_reset = _payload(
        run_tool({"action": "reset", "batch_id": "reset-records-batch"})
    )
    assert obj_reset["ok"] is True
    assert obj_reset["state"]["status"] == "active"
    assert obj_reset["state"]["file"] == "src/a.py"
    assert obj_reset["state"]["pending_files"] == ["src/a.py", "src/b.py", "src/c.py"]
    assert obj_reset["state"]["completed_files"] == []
    assert obj_reset["state"]["skipped_files"] == []
    assert obj_reset["state"]["error_files"] == []
    assert obj_reset["state"]["done_count"] == 0
    assert obj_reset["state"]["pending_count"] == 3
