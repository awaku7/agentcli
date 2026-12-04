from __future__ import annotations

import json
from pathlib import Path

from uagent.tools.wc_tool import run_tool


def test_wc_counts_utf8_and_chunk_boundaries(repo_tmp_path: Path) -> None:
    path = repo_tmp_path / "sample.txt"
    content = "alpha βeta\n最後の単語"
    path.write_text(content, encoding="utf-8")

    result = json.loads(run_tool({"paths": [str(path)], "chunk_size": 4096}))
    counts = result["d"]["files"][0]
    encoded = path.read_bytes()
    assert counts["lines"] == encoded.count(b"\n")
    assert counts["words"] == len(encoded.split())
    assert counts["bytes"] == len(encoded)
    assert counts["chars"] == len(encoded.decode("utf-8"))


def test_wc_rejects_invalid_chunk_size(repo_tmp_path: Path) -> None:
    path = repo_tmp_path / "sample.txt"
    path.write_text("text", encoding="utf-8")
    result = json.loads(run_tool({"paths": [str(path)], "chunk_size": "bad"}))
    assert result["ok"] is False
    assert result["st"] == "args"
    assert result["msg"] == "chunk_size must be an integer"


def test_wc_counts_include_all_fields(repo_tmp_path: Path) -> None:
    path = repo_tmp_path / "sample.txt"
    path.write_text("a b\n", encoding="utf-8")
    result = json.loads(run_tool({"paths": [str(path)]}))
    assert result["ok"] is True
    counts = result["d"]["files"][0]
    expected_size = len(path.read_bytes())
    assert counts["lines"] == 1
    assert counts["words"] == 2
    assert counts["bytes"] == expected_size
    assert counts["chars"] == expected_size
    assert counts["path"].endswith("sample.txt")
