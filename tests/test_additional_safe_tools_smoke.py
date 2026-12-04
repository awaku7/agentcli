from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

import pytest


def _must_ok_json(s: str) -> dict[str, Any]:
    try:
        obj = json.loads(s)
    except Exception as e:  # pragma: no cover
        raise AssertionError(f"tool did not return JSON: {s!r} ({e})") from e
    assert isinstance(obj, dict)
    assert obj.get("ok") is True, obj
    return obj


def _must_ok_payload(s: str) -> dict[str, Any]:
    obj = _must_ok_json(s)
    payload = obj.get("d")
    return payload if isinstance(payload, dict) else obj


def test_replace_in_file_literal_preview(repo_tmp_path: Path) -> None:
    from uagent.tools.replace_in_file_tool import run_tool

    p = repo_tmp_path / "a.txt"
    p.write_text("hello world\n", encoding="utf-8")

    out = run_tool(
        {
            "path": str(p),
            "mode": "literal",
            "pattern": "world",
            "replacement": "there",
            "preview": True,
        }
    )

    assert isinstance(out, str)
    assert p.read_text(encoding="utf-8") == "hello world\n"  # preview must not edit

    obj = _must_ok_payload(out)
    assert isinstance(obj.get("diff"), str)
    assert "-hello world" in obj["diff"]
    assert "+hello there" in obj["diff"]


def test_read_file(repo_tmp_path: Path) -> None:
    from uagent.tools.read_file_tool import run_tool

    p = repo_tmp_path / "x.txt"
    p.write_text("line1\nline2\n", encoding="utf-8")

    out = run_tool({"path": str(p), "start_line": 1, "max_lines": 10})
    assert isinstance(out, str)
    assert "line1" in out


def test_file_exists(repo_tmp_path: Path) -> None:
    from uagent.tools.file_exists_tool import run_tool

    p = repo_tmp_path / "z.txt"
    p.write_text("x", encoding="utf-8")

    result = json.loads(run_tool({"paths": [str(p)]}))
    assert result["ok"] is True
    assert result["d"]["results"][0]["exists"] is True


def test_file_exists_tool_spec_supports_paths_array() -> None:
    from uagent.tools.file_exists_tool import TOOL_SPEC

    parameters = TOOL_SPEC["function"]["parameters"]
    assert parameters["required"] == ["paths"]
    assert "path" not in parameters["properties"]
    assert parameters["properties"]["paths"]["type"] == "array"
    assert parameters["properties"]["paths"]["items"]["type"] == "string"


def test_file_exists_multiple_paths_preserves_order_and_metadata(
    repo_tmp_path: Path,
) -> None:
    from uagent.tools.file_exists_tool import run_tool

    file_path = repo_tmp_path / "present.txt"
    dir_path = repo_tmp_path / "folder"
    missing_path = repo_tmp_path / "missing.txt"
    file_path.write_text("x", encoding="utf-8")
    dir_path.mkdir()

    result = json.loads(
        run_tool(
            {
                "paths": [str(file_path), str(missing_path), str(dir_path)],
            }
        )
    )

    assert result["ok"] is True
    assert result["d"]["count"] == 3
    assert result["d"]["existing_count"] == 2
    assert [item["path"] for item in result["d"]["results"]] == [
        str(file_path),
        str(missing_path),
        str(dir_path),
    ]
    assert result["d"]["results"][0]["exists"] is True
    assert result["d"]["results"][0]["is_dir"] is False
    assert result["d"]["results"][0]["size"] == "1 bytes"
    assert result["d"]["results"][1] == {"path": str(missing_path), "exists": False}
    assert result["d"]["results"][2]["exists"] is True
    assert result["d"]["results"][2]["is_dir"] is True


def test_file_exists_single_item_paths_uses_same_json_shape(
    repo_tmp_path: Path,
) -> None:
    from uagent.tools.file_exists_tool import run_tool

    path = repo_tmp_path / "single.txt"
    path.write_text("x", encoding="utf-8")
    result = json.loads(run_tool({"paths": [str(path)]}))

    assert result["ok"] is True
    assert result["d"]["count"] == 1
    assert result["d"]["existing_count"] == 1
    assert result["d"]["results"][0]["path"] == str(path)
    assert result["d"]["results"][0]["exists"] is True


@pytest.mark.parametrize(
    "paths,expected_error",
    [
        ([], "[file_exists error] path is empty"),
        ("not-a-list", "Provide a list of non-empty paths."),
        (["ok.txt", ""], "Provide a list of non-empty paths."),
        (["ok.txt", 1], "Provide a list of non-empty paths."),
    ],
)
def test_file_exists_rejects_invalid_paths_list(
    monkeypatch, paths, expected_error
) -> None:
    from uagent.tools import file_exists_tool

    monkeypatch.setattr(file_exists_tool, "_", lambda _key, default, **_kwargs: default)
    result = json.loads(file_exists_tool.run_tool({"paths": paths}))
    assert result == {"ok": False, "st": "args", "msg": expected_error, "d": {}}


def test_file_exists_requires_plural_paths_argument():
    from uagent.tools import file_exists_tool

    result = json.loads(file_exists_tool.run_tool({"path": "legacy.txt"}))
    assert result["ok"] is False
    assert result["st"] == "args"
    assert result["msg"]


def test_create_file(repo_tmp_path: Path) -> None:
    from uagent.tools.create_file_tool import run_tool

    out_path = repo_tmp_path / "out.txt"
    out = run_tool(
        {
            "filename": str(out_path),
            "path": str(out_path),
            "content": "abc",
            "encoding": "utf-8",
            "overwrite": False,
        }
    )

    assert isinstance(out, str)
    obj = _must_ok_json(out)
    assert obj["d"].get("path") == str(out_path)
    assert obj["d"].get("created") is True
    assert obj["d"].get("overwritten") is False
    assert obj["d"].get("backup_path") is None
    assert obj["d"].get("encoding") == "utf-8"
    assert out_path.read_text(encoding="utf-8") == "abc"


@pytest.mark.skipif(os.name != "nt", reason="Windows-only tool")
def test_get_os() -> None:
    from uagent.tools.system_specs_tool import run_tool

    out = run_tool({})
    assert isinstance(out, str)
    assert "windows" in out.lower()


def test_calculator() -> None:
    from uagent.tools.calculator_tool import run_tool

    out = run_tool({"expression": "123*(45+67)"})
    assert isinstance(out, str)
    assert "13776" in out


def test_zip_ops_roundtrip_relative_paths(repo_tmp_path: Path) -> None:
    """zip_ops rejects absolute paths (is_path_dangerous). Use relative paths in tests.

    Note: zip_ops stores arcnames as relpath(..., cwd), so extracted structure may
    include the full relative path from repo root. Assert using returned 'added'.
    """

    from uagent.tools.zip_ops_tool import run_tool

    # create input tree
    in_dir = repo_tmp_path / "d"
    in_dir.mkdir()
    (in_dir / "a.txt").write_text("x", encoding="utf-8")

    # IMPORTANT: pass zip_path/sources/dest_dir as *relative* paths
    zip_rel = (repo_tmp_path / "t.zip").relative_to(Path.cwd())
    src_rel = in_dir.relative_to(Path.cwd())
    out_rel_dir = (repo_tmp_path / "out").relative_to(Path.cwd())

    out_create = run_tool(
        {
            "action": "create",
            "zip_path": zip_rel.as_posix(),
            "sources": [src_rel.as_posix()],
            "dest_dir": ".",
            "exclude_globs": [],
            "overwrite": False,
            "max_files": 5000,
            "max_total_uncompressed_bytes": 500000000,
            "dry_run": False,
        }
    )
    assert isinstance(out_create, str)
    create_obj = _must_ok_json(out_create)

    zip_abs = repo_tmp_path / "t.zip"
    assert zip_abs.exists(), f"zip not created: {zip_abs} / out={out_create}"

    added = (create_obj.get("d") or {}).get("added")
    assert isinstance(added, list) and added, create_obj

    # Find the entry that ends with our file
    entry = next(
        (a for a in added if str(a).replace("\\", "/").endswith("/d/a.txt")), None
    )
    assert entry, f"expected an entry ending with /d/a.txt. added={added}"

    out_extract = run_tool(
        {
            "action": "extract",
            "zip_path": zip_rel.as_posix(),
            "sources": [],
            "dest_dir": out_rel_dir.as_posix(),
            "exclude_globs": [],
            "overwrite": False,
            "max_files": 5000,
            "max_total_uncompressed_bytes": 500000000,
            "dry_run": False,
        }
    )
    assert isinstance(out_extract, str)
    _must_ok_json(out_extract)

    extracted_file = repo_tmp_path / "out" / Path(str(entry))
    assert extracted_file.exists(), f"not extracted: {extracted_file}"
    assert extracted_file.read_text(encoding="utf-8") == "x"


def test_db_query_sqlite(repo_tmp_path: Path) -> None:
    from uagent.tools.db_query_tool import run_tool

    db = repo_tmp_path / "t.db"
    con = sqlite3.connect(db)
    try:
        con.execute("create table t (id integer primary key, v text)")
        con.execute("insert into t (v) values ('a'),('b')")
        con.commit()
    finally:
        con.close()

    out = run_tool({"db_path": str(db), "sql": "SELECT count(*) as c FROM t"})
    assert isinstance(out, str)
    assert "2" in out


def test_search_files_simple(repo_tmp_path: Path) -> None:
    from uagent.tools.search_files_tool import run_tool

    (repo_tmp_path / "a.txt").write_text("hello", encoding="utf-8")
    (repo_tmp_path / "b.txt").write_text("world", encoding="utf-8")

    out = run_tool(
        {
            "root_path": str(repo_tmp_path),
            "name_pattern": "*.txt",
            "content_pattern": "hello",
            "case_sensitive": False,
            "max_results": 50,
            "fast_read_threshold_bytes": 8000000,
        }
    )
    assert isinstance(out, str)
    assert '"ok": false' not in out
    assert "a.txt" in out


def test_python_exec() -> None:
    from uagent.tools.python_exec_tool import run_tool

    out = run_tool({"code": "x=1+2\nprint(x)"})
    assert isinstance(out, str)
    assert "3" in out


def test_python_compile_py_compile_targets(repo_tmp_path: Path) -> None:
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
    assert any(r["path"] == str(good) and r["ok"] for r in obj["d"]["results"])
    assert any(r["path"] == str(nested_good) and r["ok"] for r in obj["d"]["results"])
    assert any(r["path"] == str(bad) and not r["ok"] for r in obj["d"]["results"])


def test_generate_prompt(repo_tmp_path: Path) -> None:
    from uagent.tools.generate_prompt_tool import run_tool

    p = repo_tmp_path / "a.txt"
    p.write_text("hello\nworld\n", encoding="utf-8")

    out = run_tool({"path": str(p), "template": "{lines} lines"})
    assert isinstance(out, str)


def test_get_env_missing_ok() -> None:
    from uagent.tools.get_env_tool import run_tool

    out = run_tool(
        {
            "name": "__UAGENT_TEST_ENV_NOT_SET__",
            "missing_ok": True,
            "mask": True,
            "unmasked_chars": 2,
        }
    )
    assert isinstance(out, str)
    assert "(not set)" in out


def test_json_serializable_payload_contract(repo_tmp_path: Path) -> None:
    payload: dict[str, Any] = {"path": str(repo_tmp_path / "x")}
    json.dumps(payload)


def test_replace_in_file_literal_replacement_newlines(repo_tmp_path: Path) -> None:
    from uagent.tools.replace_in_file_tool import run_tool

    p = repo_tmp_path / "b.txt"
    p.write_text("hello world\n", encoding="utf-8")

    out = run_tool(
        {
            "path": str(p),
            "mode": "literal",
            "pattern": "world",
            "replacement": "line1\\nline2",
            "preview": False,
        }
    )

    assert isinstance(out, str)
    obj = _must_ok_payload(out)
    assert obj["changed"] is True
    assert obj["replaced_count"] == 1
    assert p.read_text(encoding="utf-8") == "hello line1\nline2\n"
