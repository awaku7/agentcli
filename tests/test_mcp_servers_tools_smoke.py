from __future__ import annotations

import json
from pathlib import Path


def _payload(raw: str) -> dict:
    payload = json.loads(raw)
    if isinstance(payload, dict) and "ok" in payload and "d" in payload:
        merged = dict(payload["d"] or {})
        merged["ok"] = payload["ok"]
        if not payload["ok"] and payload.get("msg") and "error" not in merged:
            merged["error"] = payload["msg"]
        return merged
    return payload


def _write_config(path: Path, servers: list[dict]) -> None:
    path.write_text(
        json.dumps({"mcp_servers": servers}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _load_config(path: Path) -> dict:
    return _payload(path.read_text(encoding="utf-8"))


def test_tool_catalog_smoke() -> None:
    from uagent.tools.catalog_tool import run_tool

    out = run_tool({"query": "read file", "max_results": 5})
    obj = _payload(out)
    assert obj["ok"] is True
    assert isinstance(obj.get("tools"), list)
    assert any(item.get("name") == "read_file" for item in obj["tools"])

    mcp_out = run_tool({"query": "mcp", "max_results": 100})
    mcp_obj = _payload(mcp_out)
    assert any(item.get("name") == "mcp_resources" for item in mcp_obj["tools"])
    assert any(item.get("name") == "mcp_prompts" for item in mcp_obj["tools"])


def test_mcp_servers_init_template_smoke(repo_tmp_path: Path) -> None:
    from uagent.tools.mcp_servers_tool import run_tool

    path = repo_tmp_path / "mcp_servers.json"
    out = run_tool(
        {
            "action": "init_template",
            "path": str(path),
            "default_name": "local",
            "default_url": "http://example.test/mcp",
            "transport": "streamable-http",
        }
    )

    obj = _payload(out)
    assert obj["ok"] is True
    assert obj["action"] == "init_template"

    assert path.exists()
    data = _load_config(path)
    assert data["mcp_servers"][0]["name"] == "local"
    assert data["mcp_servers"][0]["url"] == "http://example.test/mcp"


def test_mcp_servers_add_list_validate_set_default_remove_smoke(
    repo_tmp_path: Path,
) -> None:
    from uagent.tools.mcp_servers_tool import run_tool

    path = repo_tmp_path / "mcp_servers.json"
    _write_config(
        path,
        [
            {
                "name": "first",
                "url": "http://first.test/mcp",
                "transport": "streamable-http",
            },
            {
                "name": "second",
                "url": "http://second.test/mcp",
                "transport": "streamable-http",
            },
        ],
    )

    out_add = run_tool(
        {
            "action": "add",
            "name": "third",
            "url": "http://third.test/mcp",
            "transport": "streamable-http",
            "path": str(path),
            "set_default": False,
            "replace": False,
            "create_if_missing": True,
        }
    )
    add_obj = _payload(out_add)
    assert add_obj["ok"] is True
    assert add_obj["count"] == 3

    out_list = run_tool(
        {
            "action": "list",
            "path": str(path),
            "pretty": True,
            "validate": True,
            "default_only": False,
        }
    )
    list_obj = _payload(out_list)
    assert list_obj["ok"] is True
    assert list_obj["count"] == 3
    assert list_obj["default"]["name"] == "first"

    out_validate = run_tool(
        {"action": "validate", "path": str(path), "fail_on_warning": False}
    )
    validate_obj = _payload(out_validate)
    assert validate_obj["count"] == 3
    assert validate_obj["errors"] == []
    assert validate_obj["overall"] == "OK"
    assert isinstance(validate_obj["warnings"], list)

    out_set_default = run_tool(
        {"action": "set_default", "server_name": "third", "path": str(path)}
    )
    set_default_obj = _payload(out_set_default)
    assert set_default_obj["ok"] is True

    data_after_default = _load_config(path)
    assert data_after_default["mcp_servers"][0]["name"] == "third"

    out_remove = run_tool(
        {
            "action": "remove",
            "name": "second",
            "path": str(path),
            "require_nonempty": False,
        }
    )
    remove_obj = _payload(out_remove)
    assert remove_obj["ok"] is True

    data_after_remove = _load_config(path)
    names = [row["name"] for row in data_after_remove["mcp_servers"]]
    assert names == ["third", "first"]
