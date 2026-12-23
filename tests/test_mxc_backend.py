from __future__ import annotations

import io
import json
import os
import platform
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from uagent import hooks_engine, tools
from uagent.runtime import mxc_backend, sandbox_worker
from uagent.runtime.execution_broker import (
    IsolationLevel,
    SandboxCapabilities,
    SandboxCapability,
    SecurityProfile,
    TrustedSandboxScope,
    execution_profile,
    required_sandbox_capabilities,
)


def test_node_helper_pins_the_verified_mxc_sdk_version():
    helper = (
        Path(__file__).parents[1] / "src" / "uagent" / "runtime" / "mxc_node_helper"
    )
    manifest = json.loads((helper / "package.json").read_text(encoding="utf-8"))
    lock = json.loads((helper / "package-lock.json").read_text(encoding="utf-8"))
    assert manifest["dependencies"]["@microsoft/mxc-sdk"] == "1.3.0"
    assert lock["packages"]["node_modules/@microsoft/mxc-sdk"]["version"] == "1.3.0"


def test_mxc_host_paths_ignore_project_dotenv_values(monkeypatch, tmp_path):
    from uagent.runtime import runtime_init

    local_app_data = tmp_path / "local-app-data"
    project = tmp_path / "project"
    local_app_data.mkdir()
    project.mkdir()
    project_node = project / "node.exe"
    project_runtime = project / "mxc-runtime"
    monkeypatch.setattr(mxc_backend, "_local_app_data", lambda: local_app_data)
    monkeypatch.setenv("UAGENT_MXC_NODE", str(project_node))
    monkeypatch.setenv("UAGENT_MXC_RUNTIME_DIR", str(project_runtime))
    monkeypatch.setattr(runtime_init, "get_startup_uagent_env_snapshot", lambda: {})

    assert project_node not in mxc_backend._node_candidates()
    assert mxc_backend._runtime_dir() == local_app_data / "uagent" / "mxc_runtime"


def test_mxc_host_paths_accept_only_pre_dotenv_overrides(monkeypatch, tmp_path):
    from uagent.runtime import runtime_init

    local_app_data = tmp_path / "local-app-data"
    trusted_node = local_app_data / "uagent" / "toolchains" / "node.exe"
    trusted_runtime = local_app_data / "uagent" / "mxc_runtime_test"
    monkeypatch.setenv("LOCALAPPDATA", str(local_app_data))
    monkeypatch.setenv("UAGENT_MXC_NODE", str(tmp_path / "project-node.exe"))
    monkeypatch.setenv("UAGENT_MXC_RUNTIME_DIR", str(tmp_path / "project-runtime"))
    monkeypatch.setattr(
        runtime_init,
        "get_startup_uagent_env_snapshot",
        lambda: {
            "UAGENT_MXC_NODE": str(trusted_node),
            "UAGENT_MXC_RUNTIME_DIR": str(trusted_runtime),
        },
    )

    assert trusted_node in mxc_backend._node_candidates()
    assert mxc_backend._runtime_dir() == trusted_runtime


@pytest.mark.skipif(
    os.name != "nt", reason="Windows Node discovery is platform-specific"
)
def test_mxc_node_discovery_uses_startup_path_not_project_dotenv(monkeypatch, tmp_path):
    from uagent.runtime import runtime_init

    local_app_data = tmp_path / "local-app-data"
    startup_bin = tmp_path / "Program Files" / "nodejs"
    project_bin = tmp_path / "project" / "bin"
    local_app_data.mkdir()
    startup_bin.mkdir(parents=True)
    project_bin.mkdir(parents=True)
    trusted_node = startup_bin / "node.exe"
    project_node = project_bin / "node.exe"
    trusted_node.touch()
    project_node.touch()

    monkeypatch.setattr(mxc_backend, "_local_app_data", lambda: local_app_data)
    monkeypatch.setattr(runtime_init, "get_startup_uagent_env_snapshot", lambda: {})
    monkeypatch.setattr(
        runtime_init, "get_startup_path_snapshot", lambda: str(startup_bin)
    )
    monkeypatch.setenv("PATH", str(project_bin))
    monkeypatch.setattr(
        mxc_backend.shutil,
        "which",
        lambda executable, path=None: (
            str(trusted_node)
            if executable == "node.exe" and path == str(startup_bin)
            else None
        ),
    )

    candidates = mxc_backend._node_candidates()
    assert trusted_node.resolve() in candidates
    assert project_node.resolve() not in candidates


@pytest.mark.skipif(os.name != "nt", reason="MXC runtime setup is Windows-only")
def test_prepare_mxc_runtime_rejects_project_as_helper_root(monkeypatch, tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setattr(mxc_backend, "_find_node", lambda: project / "node.exe")
    monkeypatch.setattr(mxc_backend, "_node_version", lambda _node: (24, 22, 0))
    monkeypatch.setattr(mxc_backend.platform, "machine", lambda: "AMD64")
    monkeypatch.setattr(mxc_backend, "_runtime_dir", lambda: project)

    with pytest.raises(RuntimeError, match="selected work directory"):
        mxc_backend.prepare_mxc_runtime(allow_install=False)

    assert list(project.iterdir()) == []


def test_node_version_uses_only_the_node_and_system_directories(monkeypatch, tmp_path):
    monkeypatch.setattr(mxc_backend.sys, "platform", "win32")
    node = tmp_path / "toolchain" / "node.exe"
    system_root = tmp_path / "windows"
    project_path = tmp_path / "project-bin"
    captured = {}

    def fake_run(_args, **kwargs):
        captured.update(kwargs["env"])
        return SimpleNamespace(stdout="v24.22.0")

    monkeypatch.setenv("SystemRoot", str(system_root))
    monkeypatch.setenv("PATH", str(project_path))
    monkeypatch.setattr(mxc_backend.subprocess, "run", fake_run)

    assert mxc_backend._node_version(node) == (24, 22, 0)
    assert captured["PATH"] == os.pathsep.join(
        (str(node.parent), str(system_root / "System32"))
    )
    assert str(project_path) not in captured["PATH"]


def test_mxc_host_overrides_must_be_absolute(monkeypatch):
    from uagent.runtime import runtime_init

    monkeypatch.setattr(
        runtime_init,
        "get_startup_uagent_env_snapshot",
        lambda: {
            "UAGENT_MXC_NODE": "node.exe",
            "UAGENT_MXC_RUNTIME_DIR": "mxc-runtime",
        },
    )

    with pytest.raises(RuntimeError, match="UAGENT_MXC_NODE must be an absolute"):
        mxc_backend._node_candidates()
    with pytest.raises(
        RuntimeError, match="UAGENT_MXC_RUNTIME_DIR must be an absolute"
    ):
        mxc_backend._runtime_dir()


def test_mxc_requests_explicitly_forbid_host_dacl_mutation():
    helper = (
        Path(__file__).parents[1] / "src" / "uagent" / "runtime" / "mxc_node_helper"
    )
    source = (helper / "mxc_adapter.mjs").read_text(encoding="utf-8")
    assert source.count("fallback: { allowDaclMutation: false }") == 2


def test_python_workspace_monitor_stays_active_until_mxc_wait():
    helper = (
        Path(__file__).parents[1] / "src" / "uagent" / "runtime" / "mxc_node_helper"
    )
    source = (helper / "mxc_adapter.mjs").read_text(encoding="utf-8")
    outcome = source.index("const outcome = await Promise.race(")
    stop = source.index("const stopThroughMxc = async () => {", outcome)
    kill = source.index("processHandle.kill();", stop)
    wait = source.index("acceptRootExit(await waitForRoot", kill)
    monitor_stop = source.index("clearInterval(workspaceMonitor);", wait)
    assert outcome < stop < kill < wait < monitor_stop
    assert source.index("await workspaceMonitorPromise;", monitor_stop) > monitor_stop
    assert source.index("clearTimeout(executionTimer);", monitor_stop) > monitor_stop


@pytest.fixture
def local_scope() -> TrustedSandboxScope:
    return TrustedSandboxScope(
        deployment_id="cli",
        principal_id="test-user",
        project_id="test-project",
        scope_kind="cli-session",
        scope_id="test-session",
    )


def all_local_capabilities() -> SandboxCapabilities:
    return SandboxCapabilities(
        isolation_level=IsolationLevel.CONTAINER,
        available=frozenset(SandboxCapability),
    )


def test_mxc_backend_rejects_unsupported_platform_without_node_lookup(monkeypatch):
    monkeypatch.setattr(mxc_backend.os, "name", "posix")
    monkeypatch.setattr(mxc_backend.sys, "platform", "darwin")
    monkeypatch.setattr(mxc_backend.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(
        mxc_backend,
        "_find_node",
        lambda: (_ for _ in ()).throw(AssertionError("Node lookup must not run")),
    )
    with pytest.raises(RuntimeError, match="macOS Apple Silicon ARM64"):
        mxc_backend.prepare_mxc_runtime(allow_install=True)


def test_macos_uses_trusted_user_application_support(monkeypatch, tmp_path):
    monkeypatch.setattr(mxc_backend.sys, "platform", "darwin")
    monkeypatch.setattr(mxc_backend.os, "name", "posix")
    monkeypatch.setattr(mxc_backend, "_trusted_home", lambda: tmp_path)
    assert mxc_backend._local_app_data() == (
        tmp_path / "Library" / "Application Support"
    )


def test_macos_apple_silicon_host_node_lookup_is_not_from_project_dotenv(
    monkeypatch, tmp_path
):
    from uagent.runtime import runtime_init

    monkeypatch.setattr(mxc_backend.sys, "platform", "darwin")
    monkeypatch.setattr(mxc_backend.os, "name", "posix")
    monkeypatch.setattr(mxc_backend, "_local_app_data", lambda: tmp_path)
    monkeypatch.setattr(runtime_init, "get_startup_uagent_env_snapshot", lambda: {})
    monkeypatch.setenv("UAGENT_MXC_NODE", str(tmp_path / "untrusted-node"))
    candidates = mxc_backend._node_candidates()
    assert tmp_path / "untrusted-node" not in candidates
    assert (
        tmp_path / "uagent" / "toolchains" / "node-v24.22.0" / "bin" / "node"
    ) in candidates


def test_remote_profile_defaults_to_container_and_can_require_vm(monkeypatch):
    caps = all_local_capabilities()
    monkeypatch.delenv("UAGENT_REMOTE_SANDBOX_MIN_ISOLATION", raising=False)
    minimum, required = required_sandbox_capabilities(SecurityProfile.REMOTE)
    assert minimum is IsolationLevel.CONTAINER
    assert caps.satisfies(minimum_isolation=minimum, required=required)

    monkeypatch.setenv("UAGENT_REMOTE_SANDBOX_MIN_ISOLATION", "vm")
    minimum, required = required_sandbox_capabilities(SecurityProfile.REMOTE)
    assert minimum is IsolationLevel.VM
    assert not caps.satisfies(minimum_isolation=minimum, required=required)


def test_sandbox_tool_catalog_is_static_and_does_not_load_host_plugins(
    monkeypatch, local_scope
):
    monkeypatch.setattr(
        tools,
        "_ensure_loaded",
        lambda: (_ for _ in ()).throw(AssertionError("Host plugins must not load")),
    )
    with execution_profile(
        SecurityProfile.LOCAL_TRUSTED, sandbox_enabled=True, scope=local_scope
    ):
        names = {spec["function"]["name"] for spec in tools.get_tool_specs()}
    # The worker's own tools plus the operations the host runs for the
    # sandbox (sandbox_host_broker); the worker allowlist itself is
    # unchanged.
    assert names == set(mxc_backend.sandbox_routed_tool_names())
    assert set(mxc_backend.TOOL_NAMES) == sandbox_worker._ALLOWED
    assert names - set(mxc_backend.TOOL_NAMES) == {"audio_transcribe"}
    assert "command_exec" in names
    command = next(
        spec
        for spec in mxc_backend.sandbox_tool_specs()
        if spec["function"]["name"] == "command_exec"
    )
    properties = command["function"]["parameters"]["properties"]
    assert command["function"]["parameters"]["required"] == ["argv"]
    assert properties["argv"]["maxItems"] == 64
    assert len(names) == len(
        {spec["function"]["name"] for spec in mxc_backend.sandbox_tool_specs()}
    )
    assert {
        "list_dir",
        "search_files",
        "file_grep",
        "file_hash",
        "wc",
        "rename_path",
        "delete_files",
        "replace_in_file",
        "diff_files",
        "archive_ops",
        "document_extract",
        "structured_data",
        "sqlite_query",
        "calculate",
        "python_ast",
        "parse_eml",
        "file_type",
        "image_ops",
        "qr_code",
        "binary_edit",
        "security_scan",
        "git_ops",
        "command_exec",
    }.issubset(names)


def test_sandbox_route_fails_closed_when_backend_is_not_initialized(
    monkeypatch, local_scope
):
    called = []
    monkeypatch.setitem(tools._RUNNERS, "file_exists", lambda args: called.append(args))
    monkeypatch.setattr(
        tools,
        "_ensure_loaded",
        lambda: (_ for _ in ()).throw(AssertionError("Host runner was reached")),
    )
    monkeypatch.setattr(mxc_backend, "install_session_manager", lambda _: None)
    with execution_profile(
        SecurityProfile.LOCAL_TRUSTED, sandbox_enabled=True, scope=local_scope
    ):
        result = tools.run_tool("file_exists", {"path": "inside.txt"})
    assert "no compliant sandbox backend" in result
    assert called == []


def test_sandbox_calls_adapter_before_host_runner(monkeypatch, local_scope):
    class FakeManager:
        capabilities = all_local_capabilities()

        def run_tool(self, scope, name, args):
            assert scope == local_scope
            assert name == "file_exists"
            assert args == {"path": "inside.txt"}
            return '{"exists":true,"is_file":true,"is_dir":false}'

    fake = FakeManager()
    monkeypatch.setattr(mxc_backend, "current_session_manager", lambda: fake)
    monkeypatch.setattr(
        tools,
        "_ensure_loaded",
        lambda: (_ for _ in ()).throw(AssertionError("Host plugins must not load")),
    )
    monkeypatch.setattr(tools, "_emit_tool_trace", lambda *args: None)
    monkeypatch.setattr(tools, "_CONFIRMATION_CALLBACK", lambda *args: True)
    with execution_profile(
        SecurityProfile.LOCAL_TRUSTED, sandbox_enabled=True, scope=local_scope
    ):
        result = tools.run_tool("file_exists", {"path": "inside.txt"})
    assert result == '{"exists":true,"is_file":true,"is_dir":false}'


def test_sandbox_routed_calls_skip_host_alias_resolution(monkeypatch, local_scope):
    received = {}

    class FakeManager:
        capabilities = all_local_capabilities()

        def run_tool(self, scope, name, args):
            received.update(args)
            return "sandbox-result"

    fake = FakeManager()
    monkeypatch.setattr(mxc_backend, "current_session_manager", lambda: fake)
    monkeypatch.setattr(
        tools,
        "_ensure_loaded",
        lambda: (_ for _ in ()).throw(AssertionError("Host plugins must not load")),
    )
    monkeypatch.setattr(tools, "_emit_tool_trace", lambda *args: None)
    monkeypatch.setattr(tools, "_CONFIRMATION_CALLBACK", lambda *args: True)
    with execution_profile(
        SecurityProfile.LOCAL_TRUSTED, sandbox_enabled=True, scope=local_scope
    ):
        # @A{9} is not a host alias: the host resolver would reject the
        # call, but sandbox-routed calls expand aliases inside the worker
        # against the workspace store, so the token must reach the
        # manager untouched.
        result = tools.run_tool("read_file", {"path": "@A{9}/inside.txt"})
    assert result == "sandbox-result"
    assert received == {"path": "@A{9}/inside.txt"}


def test_sandbox_parallel_safety_does_not_load_host_plugins(monkeypatch, local_scope):
    monkeypatch.setattr(
        tools,
        "_ensure_loaded",
        lambda: (_ for _ in ()).throw(AssertionError("Host plugins must not load")),
    )
    with execution_profile(
        SecurityProfile.LOCAL_TRUSTED, sandbox_enabled=True, scope=local_scope
    ):
        assert tools.is_parallel_safe("file_exists", {"path": "a.txt"})
        assert tools.is_parallel_safe("read_file", {"path": "a.txt"})
        assert not tools.is_parallel_safe("create_file", {"filename": "a.txt"})
        assert not tools.is_parallel_safe("python_exec", {"code": "print(1)"})
        assert not tools.is_parallel_safe("command_exec", {"argv": ["git", "status"]})


def test_sandboxed_local_hooks_cannot_run_host_commands(monkeypatch, local_scope):
    monkeypatch.setattr(
        hooks_engine,
        "_execute_command_hook",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("Host hook command must not run")
        ),
    )
    with execution_profile(
        SecurityProfile.LOCAL_TRUSTED, sandbox_enabled=True, scope=local_scope
    ):
        result = hooks_engine.execute_hook(
            {"type": "command", "command": "echo unsafe"}, event_name="SessionStart"
        )
    assert result["ok"] is False
    assert "denied" in result["error"]


def test_unallowlisted_local_tool_is_denied_before_plugin_load(
    monkeypatch, local_scope
):
    monkeypatch.setattr(mxc_backend, "current_session_manager", lambda: None)
    monkeypatch.setattr(
        tools,
        "_ensure_loaded",
        lambda: (_ for _ in ()).throw(AssertionError("Host plugins must not load")),
    )
    with execution_profile(
        SecurityProfile.LOCAL_TRUSTED, sandbox_enabled=True, scope=local_scope
    ):
        result = tools.run_tool("cmd_exec_json", {"command": "echo unsafe"})
    assert "not available in the local sandbox" in result


def test_worker_file_tools_are_workspace_relative_and_reject_traversal(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(sandbox_worker, "ROOT", tmp_path.resolve())
    assert (
        sandbox_worker._dispatch(
            {
                "name": "create_file",
                "args": {"filename": "nested/hello.txt", "content": "hello"},
            }
        )
        == "Created nested/hello.txt"
    )
    assert (
        sandbox_worker._dispatch(
            {"name": "read_file", "args": {"path": "nested/hello.txt"}}
        )
        == "hello"
    )
    result = json.loads(
        sandbox_worker._dispatch(
            {"name": "file_exists", "args": {"path": "nested/hello.txt"}}
        )
    )
    assert result == {"exists": True, "is_file": True, "is_dir": False}
    with pytest.raises(ValueError, match="traversal"):
        sandbox_worker._dispatch(
            {"name": "read_file", "args": {"path": "../outside.txt"}}
        )


def test_worker_read_file_applies_byte_limit_after_start_line(monkeypatch, tmp_path):
    monkeypatch.setattr(sandbox_worker, "ROOT", tmp_path.resolve())
    target = tmp_path / "large.txt"
    target.write_bytes(b"line\n" * 250_000 + b"later section\n")

    result = sandbox_worker._dispatch(
        {
            "name": "read_file",
            "args": {
                "path": "large.txt",
                "start_line": 250_001,
                "max_bytes": 100,
            },
        }
    )

    assert result == "later section\n"


def test_sandbox_worker_exposes_bounded_workspace_file_tools(monkeypatch, tmp_path):
    monkeypatch.setattr(sandbox_worker, "ROOT", tmp_path.resolve())
    sandbox_worker._dispatch(
        {
            "name": "create_file",
            "args": {
                "filename": "a.txt",
                "content": """alpha
beta
alpha
""",
            },
        }
    )
    sandbox_worker._dispatch(
        {
            "name": "create_file",
            "args": {
                "filename": "b.txt",
                "content": """alpha
gamma
""",
            },
        }
    )

    listing = json.loads(sandbox_worker._dispatch({"name": "list_dir", "args": {}}))
    assert {entry["name"] for entry in listing["entries"]} == {"a.txt", "b.txt"}
    found = json.loads(
        sandbox_worker._dispatch(
            {"name": "search_files", "args": {"glob": "*.txt", "re_content": "^alpha"}}
        )
    )
    assert found["files"] == ["a.txt", "b.txt"]
    grep = json.loads(
        sandbox_worker._dispatch(
            {"name": "file_grep", "args": {"pattern": "alpha", "literal": True}}
        )
    )
    assert len(grep["matches"]) == 3
    counts = json.loads(
        sandbox_worker._dispatch({"name": "wc", "args": {"paths": ["a.txt"]}})
    )
    assert counts["files"][0]["lines"] == 3
    digest = json.loads(
        sandbox_worker._dispatch({"name": "file_hash", "args": {"paths": ["a.txt"]}})
    )
    assert len(digest["files"][0]["hash"]) == 64
    diff = sandbox_worker._dispatch(
        {"name": "diff_files", "args": {"path1": "a.txt", "path2": "b.txt"}}
    )
    assert "beta" in diff and "gamma" in diff

    changed = json.loads(
        sandbox_worker._dispatch(
            {
                "name": "replace_in_file",
                "args": {
                    "path": "a.txt",
                    "pattern": "alpha",
                    "replacement": "omega",
                    "occurrence": 1,
                },
            }
        )
    )
    assert changed["replacements"] == 1
    assert (tmp_path / "a.txt").read_text(encoding="utf-8").startswith("omega")
    sandbox_worker._dispatch(
        {"name": "rename_path", "args": {"src": "b.txt", "dst": "c.txt"}}
    )
    assert (tmp_path / "c.txt").is_file()
    with pytest.raises(PermissionError, match="confirmed=true"):
        sandbox_worker._dispatch(
            {"name": "delete_files", "args": {"filename": "c.txt"}}
        )
    sandbox_worker._dispatch(
        {"name": "delete_files", "args": {"filename": "c.txt", "confirmed": True}}
    )
    assert not (tmp_path / "c.txt").exists()

    for name in ("one.tmp", "two.tmp"):
        (tmp_path / name).write_text("remove", encoding="utf-8")
    deleted = json.loads(
        sandbox_worker._dispatch(
            {
                "name": "delete_files",
                "args": {"filenames": ["*.tmp"], "confirmed": True},
            }
        )
    )
    assert sorted(deleted["deleted"]) == ["one.tmp", "two.tmp"]


def test_mxc_workspace_data_and_archive_tools(monkeypatch, tmp_path):
    import sqlite3
    import zipfile

    monkeypatch.setattr(sandbox_worker, "ROOT", tmp_path.resolve())
    (tmp_path / "plain.txt").write_text("hello from sandbox", encoding="utf-8")
    archive_result = json.loads(
        sandbox_worker._dispatch(
            {
                "name": "archive_ops",
                "args": {
                    "action": "create",
                    "zip_path": "files.zip",
                    "sources": ["plain.txt"],
                },
            }
        )
    )
    assert archive_result["files"] == 1
    listing = json.loads(
        sandbox_worker._dispatch(
            {"name": "archive_ops", "args": {"action": "list", "zip_path": "files.zip"}}
        )
    )
    assert listing["entries"][0]["name"] == "plain.txt"
    assert (
        sandbox_worker._dispatch(
            {
                "name": "archive_ops",
                "args": {
                    "action": "view",
                    "zip_path": "files.zip",
                    "target_file": "plain.txt",
                },
            }
        )
        == "hello from sandbox"
    )
    sandbox_worker._dispatch(
        {
            "name": "archive_ops",
            "args": {"action": "extract", "zip_path": "files.zip", "dest_dir": "out"},
        }
    )
    assert (tmp_path / "out" / "plain.txt").read_text(
        encoding="utf-8"
    ) == "hello from sandbox"

    with zipfile.ZipFile(tmp_path / "unsafe.zip", "w") as archive:
        archive.writestr("../escape.txt", "no")
    with pytest.raises(ValueError, match="unsafe ZIP member"):
        sandbox_worker._dispatch(
            {
                "name": "archive_ops",
                "args": {"action": "list", "zip_path": "unsafe.zip"},
            }
        )

    (tmp_path / "data.json").write_text(
        '{"items":[1,2],"name":"demo"}', encoding="utf-8"
    )
    summary = json.loads(
        sandbox_worker._dispatch(
            {"name": "structured_data", "args": {"path": "data.json"}}
        )
    )
    assert summary["keys"] == ["items", "name"]
    section = json.loads(
        sandbox_worker._dispatch(
            {
                "name": "structured_data",
                "args": {"path": "data.json", "mode": "section", "pointer": "/items/1"},
            }
        )
    )
    assert section == 2
    (tmp_path / "table.csv").write_text(
        """name,value
alice,1
bob,2
""",
        encoding="utf-8",
    )
    csv_rows = json.loads(
        sandbox_worker._dispatch(
            {"name": "structured_data", "args": {"path": "table.csv", "format": "csv"}}
        )
    )
    assert csv_rows["rows"][1] == ["alice", "1"]
    (tmp_path / "data.xml").write_text(
        '<root><item id="1">one</item></root>', encoding="utf-8"
    )
    xml_summary = json.loads(
        sandbox_worker._dispatch(
            {"name": "structured_data", "args": {"path": "data.xml", "format": "xml"}}
        )
    )
    assert xml_summary["root"] == "root"
    (tmp_path / "data.toml").write_text(
        """[section]
value = 3
""",
        encoding="utf-8",
    )
    toml_summary = json.loads(
        sandbox_worker._dispatch(
            {"name": "structured_data", "args": {"path": "data.toml", "format": "toml"}}
        )
    )
    assert toml_summary["keys"] == ["section"]
    try:
        import yaml  # noqa: F401
    except ImportError:
        pass
    else:
        (tmp_path / "data.yaml").write_text("name: demo", encoding="utf-8")
        yaml_summary = json.loads(
            sandbox_worker._dispatch(
                {
                    "name": "structured_data",
                    "args": {"path": "data.yaml", "format": "yaml"},
                }
            )
        )
        assert yaml_summary["keys"] == ["name"]

    (tmp_path / "code.py").write_text(
        """import os

def run():
    return 1
""",
        encoding="utf-8",
    )
    ast_result = json.loads(
        sandbox_worker._dispatch({"name": "python_ast", "args": {"path": "code.py"}})
    )
    assert ast_result["definitions"][0]["name"] == "run"
    assert ast_result["imports"] == ["os"]
    assert (
        json.loads(
            sandbox_worker._dispatch(
                {"name": "calculate", "args": {"expression": "sqrt(81) + 1"}}
            )
        )["result"]
        == 10
    )
    with pytest.raises(ValueError, match="unsupported arithmetic"):
        sandbox_worker._dispatch(
            {"name": "calculate", "args": {"expression": "__import__('os')"}}
        )

    database = tmp_path / "data.sqlite"
    connection = sqlite3.connect(database)
    connection.execute("create table item (name text)")
    connection.execute("insert into item values ('safe')")
    connection.commit()
    connection.close()
    query = json.loads(
        sandbox_worker._dispatch(
            {
                "name": "sqlite_query",
                "args": {"path": "data.sqlite", "query": "select name from item"},
            }
        )
    )
    assert query["rows"] == [["safe"]]
    with pytest.raises(PermissionError, match="read-only"):
        sandbox_worker._dispatch(
            {
                "name": "sqlite_query",
                "args": {"path": "data.sqlite", "query": "delete from item"},
            }
        )

    binary_file = tmp_path / "sample.bin"
    binary_file.write_bytes(bytes.fromhex("00016f6c64ff"))
    preview = json.loads(
        sandbox_worker._dispatch(
            {
                "name": "binary_edit",
                "args": {
                    "path": "sample.bin",
                    "mode": "replace",
                    "search_hex": "6f6c64",
                    "replace_hex": "6e6577",
                    "dry_run": True,
                },
            }
        )
    )
    assert preview["dry_run"] is True
    assert binary_file.read_bytes() == bytes.fromhex("00016f6c64ff")
    sandbox_worker._dispatch(
        {
            "name": "binary_edit",
            "args": {
                "path": "sample.bin",
                "mode": "replace",
                "search_hex": "6f6c64",
                "replace_hex": "6e6577",
            },
        }
    )
    assert binary_file.read_bytes() == bytes.fromhex("00016e6577ff")
    sandbox_worker._dispatch(
        {
            "name": "binary_edit",
            "args": {
                "path": "sample.bin",
                "mode": "splice",
                "splice_op": "delete",
                "offset": 1,
                "delete_len": 2,
            },
        }
    )
    assert binary_file.read_bytes() == bytes.fromhex("006577ff")
    secret_file = tmp_path / "credentials.txt"
    key_name = "api_" + "key"
    secret_value = "supersecret" + "value123"
    secret_file.write_text(f"{key_name} = '{secret_value}'", encoding="utf-8")
    scan_result = sandbox_worker._dispatch(
        {"name": "security_scan", "args": {"path": "."}}
    )
    assert "credential_assignment" in scan_result
    assert "supersecretvalue123" not in scan_result

    (tmp_path / "mail.eml").write_text(
        """From: a@example.test
To: b@example.test
Subject: Hi

Body""",
        encoding="utf-8",
    )
    mail = json.loads(
        sandbox_worker._dispatch({"name": "parse_eml", "args": {"path": "mail.eml"}})
    )
    assert mail["subject"] == "Hi" and "Body" in mail["body"]
    assert (
        json.loads(
            sandbox_worker._dispatch(
                {"name": "file_type", "args": {"path": "plain.txt"}}
            )
        )["mime"]
        == "text/plain"
    )

    with zipfile.ZipFile(tmp_path / "sample.docx", "w") as office:
        office.writestr(
            "word/document.xml",
            '<w:document xmlns:w="urn:test"><w:p><w:r><w:t>Hello</w:t></w:r></w:p></w:document>',
        )
    extracted = json.loads(
        sandbox_worker._dispatch(
            {"name": "document_extract", "args": {"path": "sample.docx"}}
        )
    )
    assert "Hello" in extracted["text"]


def test_mxc_git_ops_are_workspace_local_and_offline(monkeypatch, tmp_path):
    import shutil

    if not shutil.which("git"):
        pytest.skip("Git is unavailable on this test host")
    monkeypatch.setattr(sandbox_worker, "ROOT", tmp_path.resolve())
    with pytest.raises(PermissionError, match="confirmed=true"):
        sandbox_worker._dispatch({"name": "git_ops", "args": {"command": "init"}})
    initialized = json.loads(
        sandbox_worker._dispatch(
            {"name": "git_ops", "args": {"command": "init", "confirmed": True}}
        )
    )
    assert initialized["returncode"] == 0
    sandbox_worker._dispatch(
        {
            "name": "create_file",
            "args": {"filename": "note.txt", "content": "sandbox git"},
        }
    )
    staged = json.loads(
        sandbox_worker._dispatch(
            {
                "name": "git_ops",
                "args": {
                    "command": "add",
                    "args": ["--", "note.txt"],
                    "confirmed": True,
                },
            }
        )
    )
    assert staged["returncode"] == 0
    committed = json.loads(
        sandbox_worker._dispatch(
            {
                "name": "git_ops",
                "args": {
                    "command": "commit",
                    "args": ["-m", "sandbox commit"],
                    "confirmed": True,
                },
            }
        )
    )
    assert committed["returncode"] == 0
    status = json.loads(
        sandbox_worker._dispatch(
            {"name": "git_ops", "args": {"command": "status", "args": ["--short"]}}
        )
    )
    assert status["returncode"] == 0 and status["stdout"].strip() == ""
    with pytest.raises(ValueError, match="allowlist"):
        sandbox_worker._dispatch({"name": "git_ops", "args": {"command": "push"}})
    with pytest.raises(PermissionError, match="traversal"):
        sandbox_worker._dispatch(
            {
                "name": "git_ops",
                "args": {
                    "command": "add",
                    "args": ["--", "../outside"],
                    "confirmed": True,
                },
            }
        )


def test_mxc_git_ops_allows_system_symlink_but_rejects_workspace_target(
    monkeypatch, tmp_path
):
    import shutil

    host_git = shutil.which("git")
    if os.name == "nt" or not host_git:
        pytest.skip("host Git symlink requires POSIX Git")

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    git_link = tmp_path / "git-link"
    git_link.symlink_to(Path(host_git).resolve())
    monkeypatch.setattr(sandbox_worker, "ROOT", workspace.resolve())
    monkeypatch.setattr(sandbox_worker.shutil, "which", lambda name: str(git_link))

    initialized = json.loads(
        sandbox_worker._dispatch(
            {"name": "git_ops", "args": {"command": "init", "confirmed": True}}
        )
    )
    assert initialized["returncode"] == 0

    git_link.unlink()
    target = workspace / "fake-git"
    target.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    target.chmod(0o755)
    git_link.symlink_to(target)
    with pytest.raises(PermissionError, match="outside the session workspace"):
        sandbox_worker._dispatch({"name": "git_ops", "args": {"command": "status"}})


def test_command_exec_cannot_run_in_persistent_worker(monkeypatch, tmp_path):
    monkeypatch.setattr(sandbox_worker, "ROOT", tmp_path.resolve())
    with pytest.raises(RuntimeError, match="one-shot MXC container"):
        sandbox_worker._dispatch(
            {"name": "command_exec", "args": {"argv": ["git", "status"]}}
        )


def test_mxc_optional_image_and_qr_tools(monkeypatch, tmp_path):
    pytest.importorskip("PIL")
    from PIL import Image

    monkeypatch.setattr(sandbox_worker, "ROOT", tmp_path.resolve())
    input_path = tmp_path / "input.png"
    Image.new("RGB", (2, 3), color="red").save(input_path)
    info = json.loads(
        sandbox_worker._dispatch(
            {"name": "image_ops", "args": {"path": "input.png", "action": "info"}}
        )
    )
    assert (info["width"], info["height"]) == (2, 3)
    resized = json.loads(
        sandbox_worker._dispatch(
            {
                "name": "image_ops",
                "args": {
                    "path": "input.png",
                    "action": "resize",
                    "width": 4,
                    "output_path": "resized.png",
                },
            }
        )
    )
    assert (resized["width"], resized["height"]) == (4, 6)
    try:
        import qrcode  # noqa: F401
    except ImportError:
        return
    qr = json.loads(
        sandbox_worker._dispatch(
            {"name": "qr_code", "args": {"text": "sandbox", "output_path": "qr.png"}}
        )
    )
    assert qr["width"] > 0 and (tmp_path / "qr.png").is_file()


def test_workspace_quota_scan_tolerates_vanished_children():
    helper = (
        Path(__file__).parents[1] / "src" / "uagent" / "runtime" / "mxc_node_helper"
    )
    source = (helper / "mxc_adapter.mjs").read_text(encoding="utf-8")
    start = source.index("function workspaceUsage(root)")
    end = source.index("async function executePythonInContainer", start)
    scanner = source[start:end]

    assert 'entry !== rootPath && error?.code === "ENOENT"' in scanner
    assert scanner.count("if (vanishedChild(entry, error))") == 4


def test_alternate_stream_scan_tolerates_vanished_files():
    helper = (
        Path(__file__).parents[1] / "src" / "uagent" / "runtime" / "mxc_node_helper"
    )
    source = (helper / "mxc_adapter.mjs").read_text(encoding="utf-8")
    start = source.index("const ALTERNATE_STREAM_SCAN_SCRIPT = [")
    end = source.index("async function alternateStreamUsage(root)", start)
    scanner = source[start:end]

    assert scanner.count("$winError -eq 2 -or $winError -eq 3") == 2
    assert "if (-not $isRoot" in scanner
    assert "Test-VanishedWorkspacePathError" in scanner
    assert "ErrorCategory]::ObjectNotFound" in scanner
    assert "async function alternateStreamUsage(root)" in source
    assert "const { stdout: output } = await execFileAsync(" in source
    assert "$pending = [System.Collections.Generic.Stack[string]]::new()" in scanner
    assert (
        "Get-ChildItem -LiteralPath $directoryPath -Force -ErrorAction Stop" in scanner
    )
    assert "Get-ChildItem -LiteralPath $root -Force -Recurse" not in scanner
    assert "$itemTotal += [long]$streamData.StreamSize" in scanner
    assert "$total += $itemTotal" in scanner


def test_non_python_tool_writes_are_checked_against_workspace_quota():
    helper = (
        Path(__file__).parents[1] / "src" / "uagent" / "runtime" / "mxc_node_helper"
    )
    source = (helper / "mxc_adapter.mjs").read_text(encoding="utf-8")
    start = source.index("const reply = nextReply(replyTimeoutMs);")
    end = source.index("if (result?.terminate === true)", start)
    handler = source[start:end]

    assert "usage = await workspaceUsage(workspace)" in handler
    assert handler.index("workspaceUsage(workspace)") < handler.index(
        "if (usage.exceeded)"
    )
    assert (
        "session workspace limit exceeded; the isolated worker was terminated"
        in handler
    )
    assert handler.index("await stopWorker()") < handler.index("writeHost(result)")


def test_python_completion_uses_mxc_wait_and_fails_closed():
    helper = (
        Path(__file__).parents[1] / "src" / "uagent" / "runtime" / "mxc_node_helper"
    )
    source = (helper / "mxc_adapter.mjs").read_text(encoding="utf-8")

    assert "const waitPromise = processHandle.wait();" in source
    assert "processHandle.kill();" in source
    assert "executionIncomplete = markerExitCode === null;" in source
    assert "process_tree_unverified: processTreeUnverified" in source
    assert "execution_incomplete: executionIncomplete" in source
    assert "Python execution exited before its completion marker" in source
    assert source.index("if (result.workspace_limit_exceeded)") < source.index(
        "if (result.execution_incomplete)"
    )
    assert "terminateMxcProcessTree" not in source
    assert "taskkill.exe" not in source


def test_worker_read_file_never_exceeds_serialized_result_cap(monkeypatch, tmp_path):
    monkeypatch.setattr(sandbox_worker, "ROOT", tmp_path.resolve())
    target = tmp_path / "controls.txt"
    target.write_bytes(b"\x00" * (sandbox_worker.MAX_READ_BYTES * 2))

    result = sandbox_worker._read_file({"path": "controls.txt", "max_bytes": 1_000_000})
    assert len(result) == sandbox_worker.MAX_READ_BYTES

    captured = io.StringIO()
    monkeypatch.setattr(sandbox_worker.sys, "stdout", captured)
    sandbox_worker._emit({"ok": True, "result": result})
    output = captured.getvalue()
    assert "tool result exceeds the bounded response limit" not in output
    assert len(output.encode("utf-8")) <= sandbox_worker.MAX_RESULT_BYTES + 1

    spec = next(
        item
        for item in mxc_backend.sandbox_tool_specs()
        if item["function"]["name"] == "read_file"
    )
    assert spec["function"]["parameters"]["properties"]["max_bytes"]["maximum"] == (
        sandbox_worker.MAX_READ_BYTES
    )


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("read_file", {"path": "carrier:payload"}),
        ("create_file", {"filename": "carrier:payload", "content": "x"}),
    ],
)
def test_worker_rejects_alternate_data_stream_paths(monkeypatch, tmp_path, name, args):
    monkeypatch.setattr(sandbox_worker, "ROOT", tmp_path.resolve())

    with pytest.raises(ValueError, match="alternate data stream"):
        sandbox_worker._dispatch({"name": name, "args": args})


def test_worker_rejects_absolute_paths_and_unregistered_tools(monkeypatch, tmp_path):
    monkeypatch.setattr(sandbox_worker, "ROOT", tmp_path.resolve())
    with pytest.raises(ValueError, match="absolute paths"):
        sandbox_worker._dispatch(
            {"name": "read_file", "args": {"path": str(tmp_path / "file.txt")}}
        )
    with pytest.raises(ValueError, match="allowlist"):
        sandbox_worker._dispatch(
            {"name": "send_email", "args": {"to": "user@example.com"}}
        )


def test_scope_key_does_not_expose_session_identifiers(local_scope):
    hashed = mxc_backend._scope_key(local_scope)
    assert len(hashed) == 64
    assert "test-user" not in hashed
    assert "test-session" not in hashed


def test_manager_closes_obsolete_gui_session_after_session_transition():
    import threading

    old_scope = TrustedSandboxScope(
        deployment_id="gui",
        principal_id="local-user",
        project_id="project",
        scope_kind="gui-session",
        scope_id="old-session",
    )
    new_scope = TrustedSandboxScope(
        deployment_id="gui",
        principal_id="local-user",
        project_id="project",
        scope_kind="gui-session",
        scope_id="new-session",
    )

    class FakeSession:
        _scope = old_scope
        closed = False

        def close(self):
            self.closed = True

    session = FakeSession()
    manager = object.__new__(mxc_backend.MxcSessionManager)
    manager._sessions = {"old-key": session}
    manager._active_local_scopes = {
        (
            old_scope.deployment_id,
            old_scope.principal_id,
            old_scope.scope_kind,
        ): old_scope
    }
    manager._lock = threading.RLock()

    manager.activate_scope(new_scope)

    assert session.closed
    assert manager._sessions == {}
    assert manager.run_tool(old_scope, "file_exists", {"path": "x"}) == (
        "[sandbox error] stale local execution scope rejected"
    )
    assert manager._sessions == {}


def test_manager_rejects_stale_gui_scope_after_workdir_change(monkeypatch, tmp_path):
    created_projects = []

    class FakeProc:
        def poll(self):
            return None

    class FakeSession:
        def __init__(self, *, scope, node, runtime):
            self._scope = scope
            self._closed = False
            self._proc = FakeProc()
            created_projects.append(scope.project_id)

        def run(self, name, args):
            return self._scope.project_id

        def close(self):
            self._closed = True

    monkeypatch.setattr(mxc_backend, "_MxcSession", FakeSession)
    manager = mxc_backend.MxcSessionManager(
        node=tmp_path / "node.exe",
        runtime=tmp_path,
        capabilities=all_local_capabilities(),
    )
    old_scope = TrustedSandboxScope(
        deployment_id="gui",
        principal_id="local-user",
        project_id="old-workdir",
        scope_kind="gui-session",
        scope_id="same-session",
    )
    new_scope = TrustedSandboxScope(
        deployment_id="gui",
        principal_id="local-user",
        project_id="new-workdir",
        scope_kind="gui-session",
        scope_id="same-session",
    )

    manager.activate_scope(old_scope)
    assert manager.run_tool(old_scope, "file_exists", {"path": "x"}) == "old-workdir"
    manager.activate_scope(new_scope)

    assert manager.run_tool(old_scope, "file_exists", {"path": "x"}) == (
        "[sandbox error] stale local execution scope rejected"
    )
    assert manager.run_tool(new_scope, "file_exists", {"path": "x"}) == "new-workdir"
    assert created_projects == ["old-workdir", "new-workdir"]
    manager.close_all()


def test_manager_caps_active_session_workers(monkeypatch, tmp_path):
    class FakeProc:
        def poll(self):
            return None

    class FakeSession:
        def __init__(self, *, scope, node, runtime):
            self._closed = False
            self._proc = FakeProc()

        def run(self, name, args):
            return "isolated"

        def close(self):
            self._closed = True

    monkeypatch.setattr(mxc_backend, "_MxcSession", FakeSession)
    manager = mxc_backend.MxcSessionManager(
        node=tmp_path / "node.exe",
        runtime=tmp_path,
        capabilities=all_local_capabilities(),
    )
    scopes = [
        TrustedSandboxScope(
            deployment_id="cli",
            principal_id="user",
            project_id="project",
            scope_kind="cli-session",
            scope_id=f"session-{i}",
        )
        for i in range(mxc_backend.MAX_ACTIVE_SESSIONS + 1)
    ]
    for scope in scopes[: mxc_backend.MAX_ACTIVE_SESSIONS]:
        assert manager.run_tool(scope, "file_exists", {"path": "x"}) == "isolated"
    assert "active session limit" in manager.run_tool(
        scopes[-1], "file_exists", {"path": "x"}
    )
    assert len(manager._sessions) == mxc_backend.MAX_ACTIVE_SESSIONS
    manager.close_all()


def test_manager_parks_and_resumes_web_room_workspaces_at_worker_capacity(
    monkeypatch, tmp_path
):
    workspaces = {}
    created = []
    cleaned_dormant = []

    class FakeProc:
        def poll(self):
            return None

    class FakeSession:
        def __init__(self, *, scope, node, runtime, resume_workspace=False):
            self._scope = scope
            self._closed = False
            self._workspace_preserved = False
            self._proc = FakeProc()
            self.was_resumed = resume_workspace
            if resume_workspace:
                assert scope.scope_id in workspaces
            else:
                workspaces[scope.scope_id] = {}
            created.append((scope.scope_id, resume_workspace))

        def run(self, name, args):
            workspace = workspaces[self._scope.scope_id]
            if name == "create_file":
                workspace[args["filename"]] = args["content"]
                return "created"
            return workspace.get(args["path"], "missing")

        def close(self, *, preserve_workspace=False):
            self._closed = True
            self._workspace_preserved = preserve_workspace
            if not preserve_workspace:
                workspaces.pop(self._scope.scope_id, None)

    monkeypatch.setattr(mxc_backend, "_MxcSession", FakeSession)
    monkeypatch.setattr(
        mxc_backend,
        "_remove_dormant_web_workspace",
        lambda scope: cleaned_dormant.append(scope),
    )
    manager = mxc_backend.MxcSessionManager(
        node=tmp_path / "node.exe",
        runtime=tmp_path,
        capabilities=all_local_capabilities(),
    )
    scopes = [
        TrustedSandboxScope(
            deployment_id="web",
            principal_id="user",
            project_id=f"project-{index}",
            scope_kind="web-room",
            scope_id=f"room-{index}",
            binding_generation=f"generation-{index}",
        )
        for index in range(mxc_backend.MAX_ACTIVE_SESSIONS + 2)
    ]
    for scope in scopes:
        manager.activate_scope(scope)
        assert (
            manager.run_tool(
                scope,
                "create_file",
                {"filename": "marker.txt", "content": scope.scope_id},
            )
            == "created"
        )

    assert len(manager._sessions) == mxc_backend.MAX_ACTIVE_SESSIONS
    assert manager._dormant_web_scopes[mxc_backend._scope_key(scopes[0])] == scopes[0]
    assert workspaces[scopes[0].scope_id]["marker.txt"] == scopes[0].scope_id

    assert (
        manager.run_tool(scopes[0], "read_file", {"path": "marker.txt"})
        == scopes[0].scope_id
    )
    assert created[-1] == (scopes[0].scope_id, True)
    assert len(manager._sessions) == mxc_backend.MAX_ACTIVE_SESSIONS

    cleanup = manager.revoke_scope(scopes[1])
    assert cleanup is not None
    cleanup()
    assert cleaned_dormant == [scopes[1]]
    manager.close_all()
    assert len(cleaned_dormant) == 2


def test_manager_activates_and_revokes_a2a_task_scopes(monkeypatch, tmp_path):
    created = []

    class FakeProc:
        def poll(self):
            return None

    class FakeSession:
        def __init__(self, *, scope, node, runtime):
            self._scope = scope
            self._closed = False
            self._proc = FakeProc()
            created.append(self)

        def run(self, name, args):
            return f"{self._scope.scope_id}:{name}"

        def close(self):
            self._closed = True

    monkeypatch.setattr(mxc_backend, "_MxcSession", FakeSession)
    manager = mxc_backend.MxcSessionManager(
        node=tmp_path / "node.exe",
        runtime=tmp_path,
        capabilities=all_local_capabilities(),
    )
    scope = TrustedSandboxScope(
        deployment_id="a2a",
        principal_id="a2a-service",
        project_id="project",
        scope_kind="a2a-task",
        scope_id="task-42",
    )

    manager.activate_scope(scope)
    assert manager.run_tool(scope, "file_exists", {"path": "x"}) == (
        "task-42:file_exists"
    )
    manager.close_scope(scope)
    assert created[0]._closed
    assert manager._sessions == {}
    assert "unbound A2A Task" in manager.run_tool(scope, "file_exists", {"path": "x"})
    manager.close_all()


def test_manager_refuses_a2a_scope_without_spawning(tmp_path):
    manager = mxc_backend.MxcSessionManager(
        node=tmp_path / "node.exe",
        runtime=tmp_path,
        capabilities=all_local_capabilities(),
    )
    a2a_scope = TrustedSandboxScope(
        deployment_id="a2a",
        principal_id="service",
        project_id="project",
        scope_kind="a2a-task",
        scope_id="task",
    )
    assert "unbound A2A Task" in manager.run_tool(
        a2a_scope, "file_exists", {"path": "x"}
    )
    assert manager._sessions == {}


def test_read_file_result_is_bounded(monkeypatch, tmp_path):
    monkeypatch.setattr(sandbox_worker, "ROOT", tmp_path.resolve())
    (tmp_path / "large.txt").write_text("x" * (sandbox_worker.MAX_TEXT_BYTES + 5))
    result = sandbox_worker._dispatch(
        {"name": "read_file", "args": {"path": "large.txt", "max_bytes": 100}}
    )
    assert result == "x" * 100


def test_local_web_room_scope_routes_tools_only_to_the_sandbox_manager(
    monkeypatch,
):
    scope = TrustedSandboxScope(
        deployment_id="web",
        principal_id="local-user",
        project_id="local-project",
        scope_kind="web-room",
        scope_id="room-1",
    )
    observed = []

    class Manager:
        capabilities = all_local_capabilities()

        def run_tool(self, received_scope, name, args):
            observed.append((received_scope, name, args))
            return "sandbox-result"

    manager = Manager()
    monkeypatch.setattr(mxc_backend, "current_session_manager", lambda: manager)
    monkeypatch.setitem(
        tools._RUNNERS,
        "file_exists",
        lambda _args: (_ for _ in ()).throw(
            AssertionError("sandbox route reached the Host runner")
        ),
    )

    with execution_profile(
        SecurityProfile.LOCAL_TRUSTED, sandbox_enabled=True, scope=scope
    ):
        result = tools.run_tool("file_exists", {"path": "inside.txt"})

    assert result == "sandbox-result"
    assert observed == [(scope, "file_exists", {"path": "inside.txt"})]


def test_startup_scope_without_session_id_uses_process_unique_fallback(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(mxc_backend.os, "getpid", lambda: 54321)

    scope = mxc_backend.startup_scope(
        entry_point="cli", project_path=str(tmp_path), session_id=""
    )

    assert scope.scope_id.startswith("cli-54321-")
    assert len(scope.scope_id.rsplit("-", 1)[-1]) == 32

    monkeypatch.setattr(mxc_backend.os, "getpid", lambda: 54322)
    other_process_scope = mxc_backend.startup_scope(
        entry_point="cli", project_path=str(tmp_path), session_id=""
    )
    assert other_process_scope.scope_id != scope.scope_id


def test_local_web_room_scope_is_unique_per_process(monkeypatch):
    monkeypatch.setattr(mxc_backend.os, "getpid", lambda: 54321)
    scope = mxc_backend.local_web_room_scope(
        principal_id="local-user",
        project_id="project",
        room_id="room-1",
        room_generation="generation-1",
    )

    assert scope.deployment_id == "web"
    assert scope.scope_kind == "web-room"
    assert scope.scope_id.startswith("room-1-54321-")
    recreated_room_scope = mxc_backend.local_web_room_scope(
        principal_id="local-user",
        project_id="project",
        room_id="room-1",
        room_generation="generation-2",
    )
    assert recreated_room_scope.scope_id != scope.scope_id

    monkeypatch.setattr(mxc_backend.os, "getpid", lambda: 54322)
    other_process_scope = mxc_backend.local_web_room_scope(
        principal_id="local-user",
        project_id="project",
        room_id="room-1",
        room_generation="generation-1",
    )
    assert other_process_scope.scope_id != scope.scope_id


def test_closing_evicted_room_scope_does_not_close_recreated_room_scope(
    monkeypatch, tmp_path
):
    class FakeProcess:
        @staticmethod
        def poll():
            return None

    sessions = []

    class FakeSession:
        def __init__(self, *, scope, node, runtime):
            self._scope = scope
            self._closed = False
            self._proc = FakeProcess()
            sessions.append(self)

        def run(self, name, args):
            return f"{name}:{self._scope.scope_id}"

        def close(self):
            self._closed = True

    monkeypatch.setattr(mxc_backend, "_MxcSession", FakeSession)
    manager = mxc_backend.MxcSessionManager(
        node=tmp_path / "node.exe",
        runtime=tmp_path,
        capabilities=all_local_capabilities(),
    )
    old_scope = mxc_backend.local_web_room_scope(
        principal_id="local-user",
        project_id="project",
        room_id="room-1",
        room_generation="old-room-instance",
    )
    recreated_scope = mxc_backend.local_web_room_scope(
        principal_id="local-user",
        project_id="project",
        room_id="room-1",
        room_generation="new-room-instance",
    )

    manager.activate_scope(old_scope)
    manager.run_tool(old_scope, "file_exists", {"path": "old.txt"})
    manager.activate_scope(recreated_scope)
    manager.run_tool(recreated_scope, "file_exists", {"path": "new.txt"})
    manager.close_scope(old_scope)

    assert sessions[0]._closed
    assert not sessions[1]._closed
    assert manager.run_tool(recreated_scope, "file_exists", {"path": "newer.txt"})
    manager.close_all()


def test_mxc_session_manager_accepts_only_matching_local_web_room_scope(
    monkeypatch, tmp_path
):
    observed = []

    class FakeProcess:
        @staticmethod
        def poll():
            return None

    class FakeSession:
        def __init__(self, *, scope, node, runtime):
            observed.append((scope, node, runtime))
            self._closed = False
            self._proc = FakeProcess()

        @staticmethod
        def run(name, args):
            return f"{name}:{args['path']}"

        def close(self):
            self._closed = True

    monkeypatch.setattr(mxc_backend, "_MxcSession", FakeSession)
    manager = mxc_backend.MxcSessionManager(
        node=tmp_path / "node.exe",
        runtime=tmp_path,
        capabilities=all_local_capabilities(),
    )
    scope = mxc_backend.local_web_room_scope(
        principal_id="local-user",
        project_id="local-project",
        room_id="room-7",
        room_generation="generation-1",
    )
    manager.activate_scope(scope)

    assert manager.run_tool(scope, "file_exists", {"path": "inside.txt"}) == (
        "file_exists:inside.txt"
    )
    assert observed[0][0] == scope

    wrong_binding = TrustedSandboxScope(
        deployment_id="cli",
        principal_id="local-user",
        project_id="local-project",
        scope_kind="web-room",
        scope_id="room-8",
    )
    assert "trusted local" in manager.run_tool(
        wrong_binding, "file_exists", {"path": "inside.txt"}
    )


def test_manager_fences_revoked_web_room_scopes(monkeypatch, tmp_path):
    created_scopes = []

    class FakeProcess:
        @staticmethod
        def poll():
            return None

    class FakeSession:
        def __init__(self, *, scope, node, runtime):
            self._scope = scope
            self._closed = False
            self._proc = FakeProcess()
            created_scopes.append(scope)

        def run(self, _name, _args):
            return self._scope.scope_id

        def close(self):
            self._closed = True

    monkeypatch.setattr(mxc_backend, "_MxcSession", FakeSession)
    manager = mxc_backend.MxcSessionManager(
        node=tmp_path / "node.exe",
        runtime=tmp_path,
        capabilities=all_local_capabilities(),
    )
    scope = mxc_backend.local_web_room_scope(
        principal_id="local-user",
        project_id="project",
        room_id="room-a",
        room_generation="generation-a",
    )

    assert "revoked or unbound" in manager.run_tool(scope, "file_exists", {"path": "x"})
    manager.activate_scope(scope)
    assert manager.run_tool(scope, "file_exists", {"path": "x"}) == scope.scope_id
    cleanup = manager.revoke_scope(scope)
    assert cleanup is not None
    cleanup()

    assert "revoked or unbound" in manager.run_tool(scope, "file_exists", {"path": "x"})
    fresh_scope = mxc_backend.local_web_room_scope(
        principal_id="local-user",
        project_id="project",
        room_id="room-a",
        room_generation="generation-b",
    )
    manager.activate_scope(fresh_scope)
    assert (
        manager.run_tool(fresh_scope, "file_exists", {"path": "x"})
        == fresh_scope.scope_id
    )
    assert created_scopes == [scope, fresh_scope]
    manager.close_all()


def test_revocation_blocks_web_tool_queued_on_session_lock(monkeypatch, tmp_path):
    import threading

    class FakeProcess:
        @staticmethod
        def poll():
            return None

    class FakeSession:
        def __init__(self, *, scope, node, runtime):
            self._scope = scope
            self._closed = False
            self._proc = FakeProcess()
            self._lock = threading.RLock()
            self._revoked = threading.Event()
            self.run_attempted = threading.Event()
            self.executed = []

        def run(self, name, _args):
            self.run_attempted.set()
            with self._lock:
                if self._revoked.is_set():
                    raise PermissionError("sandbox scope has been revoked")
                self.executed.append(name)
                return "executed"

        def revoke(self):
            self._revoked.set()

        def close(self):
            with self._lock:
                self._closed = True

    monkeypatch.setattr(mxc_backend, "_MxcSession", FakeSession)
    manager = mxc_backend.MxcSessionManager(
        node=tmp_path / "node.exe",
        runtime=tmp_path,
        capabilities=all_local_capabilities(),
    )
    scope = mxc_backend.local_web_room_scope(
        principal_id="alice",
        project_id="project",
        room_id="room-a",
        room_generation="generation-a",
    )
    manager.activate_scope(scope)
    assert manager.run_tool(scope, "file_exists", {"path": "first"}) == "executed"
    session = manager._sessions[mxc_backend._scope_key(scope)]

    outcome = []
    with session._lock:
        worker = threading.Thread(
            target=lambda: outcome.append(
                manager.run_tool(scope, "read_file", {"path": "queued"})
            )
        )
        worker.start()
        assert session.run_attempted.wait(1)
        cleanup = manager.revoke_scope(scope)
        assert cleanup is not None
        assert session._revoked.is_set()

    worker.join(2)
    assert not worker.is_alive()
    assert len(outcome) == 1
    assert "revoked" in outcome[0]
    assert session.executed == ["file_exists"]
    cleanup()
    manager.close_all()


def test_web_room_release_revokes_scope_before_fresh_binding(monkeypatch, tmp_path):
    from uagent.web_impl.rooms import WebManager

    class FakeProcess:
        @staticmethod
        def poll():
            return None

    class FakeSession:
        def __init__(self, *, scope, node, runtime):
            self._scope = scope
            self._closed = False
            self._proc = FakeProcess()

        def run(self, _name, _args):
            return self._scope.scope_id

        def close(self):
            self._closed = True

    monkeypatch.setattr(mxc_backend, "_MxcSession", FakeSession)
    sessions = mxc_backend.MxcSessionManager(
        node=tmp_path / "node.exe",
        runtime=tmp_path,
        capabilities=all_local_capabilities(),
    )
    rooms = WebManager()
    rooms.sandbox_session_manager = sessions
    room = rooms.get_room("room-a")
    scope = mxc_backend.local_web_room_scope(
        principal_id="alice",
        project_id="project-a",
        room_id=room.room_id,
        room_generation=room.sandbox_scope_generation(),
    )
    rooms.bind_sandbox_scope(room, scope)
    assert sessions.run_tool(scope, "file_exists", {"path": "x"}) == scope.scope_id

    assert rooms.release_room_sandbox_scope(room, expected_scope=scope)
    assert "revoked or unbound" in sessions.run_tool(
        scope, "file_exists", {"path": "x"}
    )
    fresh_scope = mxc_backend.local_web_room_scope(
        principal_id="alice",
        project_id="project-a",
        room_id=room.room_id,
        room_generation=room.sandbox_scope_generation(),
    )
    rooms.bind_sandbox_scope(room, fresh_scope)
    assert (
        sessions.run_tool(fresh_scope, "file_exists", {"path": "x"})
        == fresh_scope.scope_id
    )
    sessions.close_all()


def test_web_room_release_fences_scope_before_detaching_lease(monkeypatch, tmp_path):
    from uagent.web_impl.rooms import WebManager

    created_scopes = []

    class FakeProcess:
        @staticmethod
        def poll():
            return None

    class FakeSession:
        def __init__(self, *, scope, node, runtime):
            self._scope = scope
            self._closed = False
            self._proc = FakeProcess()
            created_scopes.append(scope)

        def run(self, _name, _args):
            return self._scope.scope_id

        def close(self):
            self._closed = True

    monkeypatch.setattr(mxc_backend, "_MxcSession", FakeSession)
    session_manager = mxc_backend.MxcSessionManager(
        node=tmp_path / "node.exe",
        runtime=tmp_path,
        capabilities=all_local_capabilities(),
    )
    web_manager = WebManager()
    web_manager.sandbox_session_manager = session_manager
    room = web_manager.get_room("room-a")
    scope = mxc_backend.local_web_room_scope(
        principal_id="alice",
        project_id="project-a",
        room_id=room.room_id,
        room_generation=room.sandbox_scope_generation(),
    )
    web_manager.bind_sandbox_scope(room, scope)
    assert session_manager.run_tool(scope, "file_exists", {"path": "x"}) == (
        scope.scope_id
    )

    assert web_manager.release_room_sandbox_scope(room, expected_scope=scope)
    assert room.current_sandbox_scope() is None
    assert room.sandbox_scope_generation() != scope.binding_generation
    assert "revoked or unbound" in session_manager.run_tool(
        scope, "file_exists", {"path": "x"}
    )

    fresh_scope = mxc_backend.local_web_room_scope(
        principal_id="alice",
        project_id="project-a",
        room_id=room.room_id,
        room_generation=room.sandbox_scope_generation(),
    )
    web_manager.bind_sandbox_scope(room, fresh_scope)
    assert session_manager.run_tool(fresh_scope, "file_exists", {"path": "x"}) == (
        fresh_scope.scope_id
    )
    assert created_scopes == [scope, fresh_scope]
    session_manager.close_all()


def test_manager_prunes_inactive_sessions_before_enforcing_limit(monkeypatch, tmp_path):
    class FakeProcess:
        def __init__(self, exit_code=None):
            self.exit_code = exit_code

        def poll(self):
            return self.exit_code

    class FakeSession:
        def __init__(self, *, scope, node, runtime):
            self._closed = False
            self._proc = FakeProcess()
            self.close_called = False

        def run(self, name, args):
            return "session-result"

        def close(self):
            self.close_called = True
            self._closed = True

    monkeypatch.setattr(mxc_backend, "_MxcSession", FakeSession)
    manager = mxc_backend.MxcSessionManager(
        node=tmp_path / "node.exe",
        runtime=tmp_path,
        capabilities=all_local_capabilities(),
    )
    inactive = []
    for index in range(mxc_backend.MAX_ACTIVE_SESSIONS):
        stale_scope = TrustedSandboxScope(
            deployment_id="cli",
            principal_id="local-user",
            project_id="project",
            scope_kind="cli-session",
            scope_id=f"stale-{index}",
        )
        stale_session = FakeSession(
            scope=stale_scope, node=manager.node, runtime=manager.runtime
        )
        if index % 2:
            stale_session._closed = True
        else:
            stale_session._proc.exit_code = 1
        manager._sessions[mxc_backend._scope_key(stale_scope)] = stale_session
        inactive.append(stale_session)

    new_scope = TrustedSandboxScope(
        deployment_id="cli",
        principal_id="local-user",
        project_id="project",
        scope_kind="cli-session",
        scope_id="new-scope",
    )

    assert manager.run_tool(new_scope, "file_exists", {"path": "x"}) == (
        "session-result"
    )
    assert all(session.close_called for session in inactive)
    assert set(manager._sessions) == {mxc_backend._scope_key(new_scope)}


def test_cli_session_transition_releases_previous_worker(monkeypatch, tmp_path):
    class FakeProcess:
        def poll(self):
            return None

    class FakeSession:
        def __init__(self, *, scope, node, runtime):
            self._scope = scope
            self._closed = False
            self._proc = FakeProcess()

        def run(self, name, args):
            return f"{name}:{args['path']}"

        def close(self):
            self._closed = True

    monkeypatch.setattr(mxc_backend, "_MxcSession", FakeSession)
    manager = mxc_backend.MxcSessionManager(
        node=tmp_path / "node.exe",
        runtime=tmp_path,
        capabilities=all_local_capabilities(),
    )
    first = TrustedSandboxScope(
        deployment_id="cli",
        principal_id="local-user",
        project_id="project",
        scope_kind="cli-session",
        scope_id="session-one",
    )
    second = TrustedSandboxScope(
        deployment_id="cli",
        principal_id="local-user",
        project_id="project",
        scope_kind="cli-session",
        scope_id="session-two",
    )

    assert manager.run_tool(first, "read_file", {"path": "one.txt"}) == (
        "read_file:one.txt"
    )
    old_session = manager._sessions[mxc_backend._scope_key(first)]
    assert manager.run_tool(second, "read_file", {"path": "two.txt"}) == (
        "read_file:two.txt"
    )

    assert old_session._closed is True
    assert set(manager._sessions) == {mxc_backend._scope_key(second)}


@pytest.mark.skipif(
    mxc_backend.sys.platform == "darwin",
    reason="macOS intentionally preserves unverified crash-orphan workspaces",
)
def test_workspace_scavenger_removes_only_unleased_workspaces(tmp_path):
    key = "a" * 64
    root = tmp_path / "sandboxes"
    workspace = root / key
    workspace.mkdir(parents=True)
    readonly_file = workspace / "data.txt"
    readonly_file.write_text("test", encoding="utf-8")
    readonly_file.chmod(stat.S_IREAD)

    lease = mxc_backend._acquire_workspace_lease(root, key)
    assert lease is not None
    mxc_backend._scavenge_orphaned_workspaces(root)
    assert workspace.is_dir()

    mxc_backend._release_workspace_lease(lease)
    mxc_backend._scavenge_orphaned_workspaces(root)
    assert not workspace.exists()
    assert not mxc_backend._workspace_lease_path(root, key).exists()


@pytest.mark.skipif(
    mxc_backend.sys.platform == "darwin",
    reason="macOS intentionally preserves unverified crash-orphan workspaces",
)
def test_workspace_scavenger_skips_one_unremovable_directory(monkeypatch, tmp_path):
    key = "b" * 64
    root = tmp_path / "sandboxes"
    workspace = root / key
    workspace.mkdir(parents=True)
    lease = mxc_backend._acquire_workspace_lease(root, key)
    assert lease is not None
    mxc_backend._release_workspace_lease(lease)

    def fail_remove(_workspace):
        raise PermissionError("simulated stale workspace failure")

    with monkeypatch.context() as patch:
        patch.setattr(mxc_backend, "_remove_workspace_tree", fail_remove)
        mxc_backend._scavenge_orphaned_workspaces(root)

    assert workspace.is_dir()
    assert mxc_backend._workspace_lease_path(root, key).exists()
    mxc_backend._scavenge_orphaned_workspaces(root)
    assert not workspace.exists()


def test_macos_scavenger_preserves_unverified_crash_workspaces(monkeypatch, tmp_path):
    """macOS cannot infer process-tree termination from an unlocked lease."""
    monkeypatch.setattr(mxc_backend.sys, "platform", "darwin")
    root = tmp_path / "sandboxes"
    key = "c" * 64
    workspace = root / key
    workspace.mkdir(parents=True)
    secret = workspace / "secret.txt"
    secret.write_text("not safe to delete", encoding="utf-8")
    lease = mxc_backend._acquire_workspace_lease(root, key)
    assert lease is not None
    mxc_backend._release_workspace_lease(lease)

    mxc_backend._scavenge_orphaned_workspaces(root)
    assert secret.read_text(encoding="utf-8") == "not safe to delete"
    assert mxc_backend._workspace_lease_path(root, key).exists()


def test_python_prefix_cannot_contain_the_selected_work_directory(
    monkeypatch, tmp_path
):
    prefix = tmp_path / "venv"
    project = prefix / "project"
    project.mkdir(parents=True)
    monkeypatch.chdir(project)

    with pytest.raises(RuntimeError, match="selected work directory"):
        mxc_backend._validate_sandbox_read_root(prefix)
    with pytest.raises(RuntimeError, match="selected work directory"):
        mxc_backend._validate_sandbox_read_root(
            prefix, require_existing_directory=False
        )
    with pytest.raises(RuntimeError, match="filesystem roots"):
        mxc_backend._validate_sandbox_read_root(Path(tmp_path.anchor))

    profile = tmp_path / "profile"
    profile.mkdir()
    outside_workdir = tmp_path / "outside-workdir"
    outside_workdir.mkdir()
    monkeypatch.setenv("USERPROFILE", str(profile))
    monkeypatch.chdir(outside_workdir)
    with pytest.raises(RuntimeError, match="per-user data"):
        mxc_backend._validate_sandbox_read_root(profile)

    external_prefix = tmp_path / "external-venv"
    external_prefix.mkdir()
    assert (
        mxc_backend._validate_sandbox_read_root(external_prefix)
        == external_prefix.resolve()
    )


def test_startup_scope_persisted_session_is_process_instance_specific(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(mxc_backend.os, "getpid", lambda: 54321)
    first = mxc_backend.startup_scope(
        entry_point="cli", project_path=str(tmp_path), session_id="saved-session"
    )
    monkeypatch.setattr(mxc_backend.os, "getpid", lambda: 54322)
    second = mxc_backend.startup_scope(
        entry_point="cli", project_path=str(tmp_path), session_id="saved-session"
    )

    assert first.scope_id.startswith("saved-session-54321-")
    assert second.scope_id.startswith("saved-session-54322-")
    assert first.scope_id != second.scope_id


def _fake_git_root(tmp_path):
    root = tmp_path / "Program Files" / "Git"
    (root / "cmd").mkdir(parents=True)
    (root / "cmd" / "git.exe").touch()
    (root / "bin").mkdir()
    (root / "bin" / "git.exe").touch()
    return root


def _stub_git_host(monkeypatch, tmp_path, *, snapshot=None, startup_path=""):
    from uagent.runtime import runtime_init

    monkeypatch.setattr(mxc_backend.sys, "platform", "win32")
    monkeypatch.setattr(
        runtime_init, "get_startup_uagent_env_snapshot", lambda: snapshot or {}
    )
    monkeypatch.setattr(runtime_init, "get_startup_path_snapshot", lambda: startup_path)
    monkeypatch.setattr(
        mxc_backend, "_local_app_data", lambda: tmp_path / "local-app-data"
    )
    monkeypatch.delenv("ProgramFiles", raising=False)
    monkeypatch.delenv("ProgramFiles(x86)", raising=False)


def test_host_git_install_is_windows_only(monkeypatch, tmp_path):
    _stub_git_host(monkeypatch, tmp_path)
    monkeypatch.setattr(mxc_backend.sys, "platform", "linux")
    assert mxc_backend._host_git_install() is None


def test_host_git_install_from_startup_path(monkeypatch, tmp_path):
    root = _fake_git_root(tmp_path)
    _stub_git_host(monkeypatch, tmp_path, startup_path=str(root / "cmd"))
    monkeypatch.setattr(
        mxc_backend.shutil,
        "which",
        lambda executable, path=None: (
            str(root / "cmd" / "git.exe") if path == str(root / "cmd") else None
        ),
    )
    assert mxc_backend._host_git_install() == (str(root), str(root / "cmd"))


def test_host_git_install_from_program_files(monkeypatch, tmp_path):
    root = _fake_git_root(tmp_path)
    _stub_git_host(monkeypatch, tmp_path)
    monkeypatch.setattr(mxc_backend.shutil, "which", lambda executable, path=None: None)
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "Program Files"))
    assert mxc_backend._host_git_install() == (str(root), str(root / "cmd"))


def test_host_git_install_override_wins_and_must_be_valid(monkeypatch, tmp_path):
    import pytest

    root = _fake_git_root(tmp_path)
    _stub_git_host(
        monkeypatch,
        tmp_path,
        snapshot={"UAGENT_MXC_GIT": str(root / "cmd" / "git.exe")},
    )
    assert mxc_backend._host_git_install() == (
        str(root.resolve()),
        str((root / "cmd").resolve()),
    )

    _stub_git_host(monkeypatch, tmp_path, snapshot={"UAGENT_MXC_GIT": "relative/git"})
    with pytest.raises(RuntimeError, match="must be an absolute path"):
        mxc_backend._host_git_install()

    _stub_git_host(
        monkeypatch, tmp_path, snapshot={"UAGENT_MXC_GIT": str(tmp_path / "nope")}
    )
    with pytest.raises(RuntimeError, match="does not point to a Git installation"):
        mxc_backend._host_git_install()


def test_host_git_install_missing_returns_none(monkeypatch, tmp_path):
    _stub_git_host(monkeypatch, tmp_path)
    monkeypatch.setattr(mxc_backend.shutil, "which", lambda executable, path=None: None)
    assert mxc_backend._host_git_install() is None


def test_response_timeout_seconds_budgets():
    assert mxc_backend._response_timeout_seconds("read_file") == 45
    assert mxc_backend._response_timeout_seconds("python_exec") == 60
    assert mxc_backend._response_timeout_seconds("command_exec") == 60
    # Network / first-use-install tools get the long budget so a
    # 180-second dependency install or a long HTTP request can finish.
    for name in (
        "http_request",
        "quantities",
        "date_calc",
        "svg_to_image",
        "mermaid_render",
        "mmd_to_svg",
        "qr_code",
    ):
        assert mxc_backend._response_timeout_seconds(name) == 300


def test_invalid_git_override_fails_before_lease(monkeypatch, tmp_path, local_scope):
    lease_calls = []
    if sys.platform == "darwin" and platform.machine().lower() not in {
        "arm64",
        "aarch64",
    }:
        # Intel Macs are outside the MXC platform gate, so the session
        # constructor raises before the Git check there; present as a
        # Linux host so the ordering under test is what runs.
        monkeypatch.setattr(sys, "platform", "linux")

    def raising_git_install():
        raise RuntimeError("UAGENT_MXC_GIT does not point to a Git install")

    monkeypatch.setattr(mxc_backend, "_host_git_install", raising_git_install)
    monkeypatch.setattr(
        mxc_backend,
        "_acquire_workspace_lease",
        lambda *args: lease_calls.append(args) or object(),
    )
    with pytest.raises(RuntimeError, match="UAGENT_MXC_GIT"):
        mxc_backend._MxcSession(
            scope=local_scope,
            node=tmp_path / "node",
            runtime=tmp_path / "runtime",
        )
    # The invalid override must surface before any session resource
    # (workspace lease, helper process) is acquired, so nothing leaks.
    assert lease_calls == []


# --- trusted staging into a scope's workspace (AG-UI attachments) -------


def _staging_manager(workspace):
    from uagent.runtime import mxc_backend

    manager = object.__new__(mxc_backend.MxcSessionManager)
    session = SimpleNamespace(workspace=workspace)
    checked = []
    manager._checkout = lambda scope: ("key", session)
    manager._checkin = lambda key, sess: checked.append(key)
    return manager, checked


def _a2a_scope():
    from uagent.runtime.execution_broker import TrustedSandboxScope

    return TrustedSandboxScope(
        deployment_id="a2a",
        principal_id="a2a-service",
        project_id="p",
        scope_kind="a2a-task",
        scope_id="task-1",
        settings_session_id="task-1",
    )


def test_stage_files_copies_into_the_workspace(tmp_path):
    source = tmp_path / "src.pdf"
    source.write_bytes(b"%PDF")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    manager, checked = _staging_manager(workspace)

    error = manager.stage_files(
        _a2a_scope(), [("attachments/task-1/01_src.pdf", source)]
    )

    assert error is None
    assert (workspace / "attachments/task-1/01_src.pdf").read_bytes() == b"%PDF"
    assert checked == ["key"]


def test_stage_files_can_keep_existing_files(tmp_path):
    source = tmp_path / "src.txt"
    source.write_bytes(b"original")
    workspace = tmp_path / "ws"
    (workspace / "attachments/task-1").mkdir(parents=True)
    (workspace / "attachments/task-1/01_src.txt").write_bytes(b"edited")
    manager, _checked = _staging_manager(workspace)

    error = manager.stage_files(
        _a2a_scope(),
        [
            ("attachments/task-1/01_src.txt", source),
            ("attachments/task-1/02_new.txt", source),
        ],
        replace_existing=False,
    )

    assert error is None
    assert (workspace / "attachments/task-1/01_src.txt").read_bytes() == b"edited"
    assert (workspace / "attachments/task-1/02_new.txt").read_bytes() == b"original"


@pytest.mark.parametrize(
    "relative", ["/abs/x", "../x", "a/../x", "a\\\\b", "c:x", "", "a//b", "./x"]
)
def test_stage_files_rejects_unsafe_destinations(tmp_path, relative):
    source = tmp_path / "s"
    source.write_bytes(b"x")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    manager, checked = _staging_manager(workspace)

    error = manager.stage_files(_a2a_scope(), [(relative, source)])

    assert error and "staging failed" in error
    assert checked == ["key"]


def test_stage_files_refuses_a_symlinked_directory(tmp_path):
    source = tmp_path / "s"
    source.write_bytes(b"x")
    outside = tmp_path / "outside"
    outside.mkdir()
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "attachments").symlink_to(outside)
    manager, _checked = _staging_manager(workspace)

    error = manager.stage_files(_a2a_scope(), [("attachments/f", source)])

    assert error
    assert not (outside / "f").exists()


def test_stage_files_requires_a_trusted_scope(tmp_path):
    manager, checked = _staging_manager(tmp_path)

    assert manager.stage_files(None, []) is not None
    assert checked == []


def test_manager_parks_an_a2a_task_workspace_for_its_next_turn(monkeypatch, tmp_path):
    # An input-required turn parks its task's workspace; the resumed
    # turn of the same task gets the files back, and closing the scope
    # (task finished or cancelled) deletes it.
    workspaces = {}
    created = []
    cleaned_dormant = []

    class FakeProc:
        def poll(self):
            return None

    class FakeSession:
        def __init__(self, *, scope, node, runtime, resume_workspace=False):
            self._scope = scope
            self._closed = False
            self._workspace_preserved = False
            self._proc = FakeProc()
            if resume_workspace:
                assert scope.scope_id in workspaces
            else:
                workspaces[scope.scope_id] = {}
            created.append((scope.scope_id, resume_workspace))

        def run(self, name, args):
            workspace = workspaces[self._scope.scope_id]
            if name == "create_file":
                workspace[args["filename"]] = args["content"]
                return "created"
            return workspace.get(args["path"], "missing")

        def close(self, *, preserve_workspace=False):
            self._closed = True
            self._workspace_preserved = preserve_workspace
            if not preserve_workspace:
                workspaces.pop(self._scope.scope_id, None)

    monkeypatch.setattr(mxc_backend, "_MxcSession", FakeSession)
    monkeypatch.setattr(
        mxc_backend,
        "_remove_dormant_web_workspace",
        lambda scope: cleaned_dormant.append(scope),
    )
    manager = mxc_backend.MxcSessionManager(
        node=tmp_path / "node.exe",
        runtime=tmp_path,
        capabilities=all_local_capabilities(),
    )
    scope = TrustedSandboxScope(
        deployment_id="a2a",
        principal_id="a2a-service",
        project_id="project",
        scope_kind="a2a-task",
        scope_id="task-1",
        settings_session_id="task-1",
    )

    manager.activate_scope(scope)
    manager.run_tool(scope, "create_file", {"filename": "a.txt", "content": "hi"})
    manager.park_scope(scope)

    # Parked: fenced (no tool runs until the next turn activates it).
    assert "revoked or unbound" in manager.run_tool(
        scope, "file_exists", {"path": "a.txt"}
    )
    assert workspaces["task-1"] == {"a.txt": "hi"}

    manager.activate_scope(scope)
    assert manager.run_tool(scope, "file_exists", {"path": "a.txt"}) == "hi"
    assert created == [("task-1", False), ("task-1", True)]

    # A turn that runs no tool keeps the workspace parked.
    manager.park_scope(scope)
    assert manager.parked_a2a_task_ids() == {"task-1"}
    manager.activate_scope(scope)
    manager.park_scope(scope)
    assert "task-1" in workspaces

    manager.close_scope(scope)
    assert cleaned_dormant == [scope]
    manager.close_all()


def test_mxc_helper_required_files_are_all_in_package_data():
    import ast
    import fnmatch
    import tomllib

    repo_root = Path(__file__).resolve().parents[1]
    backend_source = (
        repo_root / "src" / "uagent" / "runtime" / "mxc_backend.py"
    ).read_text(encoding="utf-8")
    required = None
    for node in ast.walk(ast.parse(backend_source)):
        if not (
            isinstance(node, ast.FunctionDef) and node.name == "prepare_mxc_runtime"
        ):
            continue
        for sub in ast.walk(node):
            if (
                isinstance(sub, ast.Tuple)
                and sub.elts
                and all(
                    isinstance(elt, ast.Constant) and isinstance(elt.value, str)
                    for elt in sub.elts
                )
            ):
                values = [elt.value for elt in sub.elts]
                if "mxc_adapter.mjs" in values:
                    required = values
                    break
        if required is not None:
            break
    assert required, "required-file list not found in prepare_mxc_runtime"

    pyproject = tomllib.loads(
        (repo_root / "pyproject.toml").read_text(encoding="utf-8")
    )
    patterns = pyproject["tool"]["setuptools"]["package-data"]["uagent"]
    missing = [
        name
        for name in required
        if not any(
            fnmatch.fnmatchcase(f"runtime/mxc_node_helper/{name}", pattern)
            for pattern in patterns
        )
    ]
    assert not missing, (
        "prepare_mxc_runtime requires these MXC helper files but the "
        "pyproject.toml package-data does not ship them: " + ", ".join(missing)
    )


def test_adapter_keeps_the_desktop_blocked_while_user32_can_load():
    adapter = (
        Path(mxc_backend.__file__).parent / "mxc_node_helper" / "mxc_adapter.mjs"
    ).read_text(encoding="utf-8")
    assert (
        '{ disable: false, clipboard: "none", allowInputInjection: false }' in adapter
    )
    # The Windows probe checks the same policy the worker runs with.
    assert adapter.count("ui: UI_POLICY,") == 2


@pytest.mark.skipif(
    shutil.which("node") is None
    or (sys.platform == "darwin" and platform.machine() != "arm64"),
    reason="needs Node.js on a platform the adapter supports",
)
def test_failed_worker_start_names_the_reason(tmp_path):
    """Run the adapter against a stand-in SDK whose worker dies at once."""
    source = Path(mxc_backend.__file__).parent / "mxc_node_helper" / "mxc_adapter.mjs"
    shutil.copy2(source, tmp_path / "mxc_adapter.mjs")
    sdk = tmp_path / "node_modules" / "@microsoft" / "mxc-sdk"
    sdk.mkdir(parents=True)
    (sdk / "package.json").write_text(
        json.dumps({"type": "module", "exports": {"./v1": "./v1.js"}}),
        encoding="utf-8",
    )
    (sdk / "v1.js").write_text(
        """
import { EOL } from "node:os";
import { PassThrough } from "node:stream";
export async function spawn() {
  const [standardInput, standardOutput, standardError] =
    [new PassThrough(), new PassThrough(), new PassThrough()];
  const done = new Promise((resolve) => setTimeout(() => {
    standardError.end("File C:/secret/path.py" + EOL + "ImportError: no _ssl" + EOL);
    standardOutput.end();
    resolve({ exitCode: 1, timedOut: false });
  }, 50));
  return { standardInput, standardOutput, standardError,
    wait: () => done, kill() {}, dispose() {} };
}
""",
        encoding="utf-8",
    )
    folder = str(tmp_path)
    config = {
        "workspace": folder,
        "pythonExe": folder,
        "pythonRoot": folder,
        "pythonEnvRoot": folder,
        "workerScript": folder,
        "helperRoot": folder,
        "sessionEnv": {},
    }
    done = subprocess.run(
        [shutil.which("node"), str(tmp_path / "mxc_adapter.mjs"), "worker"],
        input=json.dumps(config) + "\n",
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    reply = json.loads(done.stdout.splitlines()[-1])
    assert reply["ok"] is False or not reply.get("ready")
    assert "(exit code 1): ImportError: no _ssl" in reply["error"]
    assert "secret" not in reply["error"]
