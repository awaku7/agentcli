"""Genre-wide activation is retired; per-tool discovery remains available."""

import inspect
import json
from pathlib import Path

from uagent.util_common import parse_startup_args
from uagent.web_impl.app import app


def test_genre_mask_cli_option_removed(monkeypatch):
    import sys

    monkeypatch.setattr(sys, "argv", ["uag"])
    args, _unknown = parse_startup_args()
    assert "tool_genre_mask" not in args
    assert "--tool-genre-mask" not in inspect.getsource(parse_startup_args)


def test_genre_control_api_removed():
    import uagent.web_impl.routes_api  # noqa: F401 - register API routes

    assert not any(
        getattr(route, "path", "") == "/api/tool-genres" for route in app.routes
    )


def test_individual_tool_discovery_remains():
    from uagent.tools._tool_load_util import enable_single_tool, is_tool_loadable
    from uagent.tools.tools_control_tool import _register_tools_subcommands

    assert callable(enable_single_tool)
    assert callable(is_tool_loadable)
    _register_tools_subcommands()
    from uagent.tools import tools_control_tool

    commands = {spec["subcommand"] for spec in tools_control_tool.CMD_SPECS}
    assert {"list", "load", "reload"} <= commands
    assert "on" not in commands
    assert "off" not in commands


def test_bash_exec_loadable_matches_availability():
    from uagent.tools import bash_exec_tool
    from uagent.tools._tool_load_util import is_tool_loadable

    # LOAD_DISABLED_REASON must be empty exactly when the tool is
    # available; a constant message string would make bash_exec
    # impossible to load via tool_load / --enable-tool anywhere.
    assert (bash_exec_tool.LOAD_DISABLED_REASON == "") == bash_exec_tool._TOOL_AVAILABLE
    assert (
        is_tool_loadable(bash_exec_tool.TOOL_SPEC, bash_exec_tool)
        == bash_exec_tool._TOOL_AVAILABLE
    )


def test_pwsh_exec_loadable_matches_availability():
    from uagent.tools import pwsh_exec_tool
    from uagent.tools._tool_load_util import is_tool_loadable

    # Same invariant as bash_exec: the disabled reason is empty exactly
    # when the tool is available, and loadability follows availability.
    assert (pwsh_exec_tool.LOAD_DISABLED_REASON == "") == pwsh_exec_tool._TOOL_AVAILABLE
    assert pwsh_exec_tool.TOOL_SPEC["tool_level"] == (
        1 if pwsh_exec_tool._TOOL_AVAILABLE else -1
    )
    assert (
        is_tool_loadable(pwsh_exec_tool.TOOL_SPEC, pwsh_exec_tool)
        == pwsh_exec_tool._TOOL_AVAILABLE
    )


def test_pwsh_exec_loadable_on_windows():
    # Reload the module with os.name patched to "nt" so its import-time
    # availability check sees Windows: pwsh_exec must become a normally
    # loadable level-1 tool there. (Regression: the genre-era change made
    # tool_level a constant -1, and the constant LOAD_DISABLED_REASON
    # would have blocked tool_load even on Windows.)
    import importlib
    import os
    from unittest import mock

    from uagent.tools import pwsh_exec_tool
    from uagent.tools._tool_load_util import is_tool_loadable

    try:
        with mock.patch.object(os, "name", "nt"):
            importlib.reload(pwsh_exec_tool)
        assert pwsh_exec_tool._TOOL_AVAILABLE is True
        assert pwsh_exec_tool.LOAD_DISABLED_REASON == ""
        assert pwsh_exec_tool.TOOL_SPEC["tool_level"] == 1
        assert is_tool_loadable(pwsh_exec_tool.TOOL_SPEC, pwsh_exec_tool) is True
    finally:
        importlib.reload(pwsh_exec_tool)


def test_web_clients_no_longer_request_genre_controls():
    root = Path(__file__).resolve().parents[1]
    paths = (
        "frontend/src/App.svelte",
        "frontend/src/lib/components/UnifiedPanel.svelte",
        "frontend/src/lib/stores.svelte.js",
        "src/uagent/static/assets/index.js",
        "src/uagent/templates/index.html",
    )
    for path in paths:
        source = (root / path).read_text(encoding="utf-8")
        assert "/api/tool-genres" not in source
        assert "toggleGenre(" not in source


def test_tools_and_catalog_no_longer_expose_genre_metadata():
    from uagent.tools import get_tool_catalog
    from uagent.tools._tool_load_util import _find_tool_modules

    root = Path(__file__).resolve().parents[1]
    tool_dirs = (root / "src/uagent/tools", root / "src/uagent/tools_rust")
    for tool_dir in tool_dirs:
        for path in tool_dir.rglob("*.py"):
            assert '"tool_genre"' not in path.read_text(encoding="utf-8"), path

    for _module_name, module in _find_tool_modules():
        for attr in dir(module):
            if attr.startswith("TOOL_SPEC"):
                spec = getattr(module, attr, None)
                if isinstance(spec, dict):
                    assert "tool_genre" not in spec
    tool_control_messages = json.loads(
        (root / "src/uagent/tools/tools_control_tool.json").read_text(encoding="utf-8")
    )
    assert all(
        "genre" not in json.dumps(messages, ensure_ascii=False).lower()
        for messages in tool_control_messages.values()
        if isinstance(messages, dict)
    )
    assert all("genre" not in row for row in get_tool_catalog(query="", all_items=True))


def test_bundled_web_javascript_parses():
    import shutil
    import subprocess

    import pytest

    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js unavailable; packaged JS parse check not run")
    bundle = Path(__file__).resolve().parents[1] / "src/uagent/static/assets/index.js"
    subprocess.run(
        [node, "--check", str(bundle)],
        check=True,
        capture_output=True,
        text=True,
    )


def test_retired_startup_masks_are_absent_in_gui_web_and_a2a():
    root = Path(__file__).resolve().parents[1]
    entrypoints = (
        "src/uagent/scheckgui_impl/main.py",
        "src/uagent/web_impl/init.py",
        "src/uagent/a2a/server.py",
    )
    for path in entrypoints:
        source = (root / path).read_text(encoding="utf-8")
        assert "--tool-genre-mask" not in source


def test_tools_help_contains_no_retired_category_command():
    from types import SimpleNamespace

    from uagent.util_help import format_help_detail

    result = format_help_detail("tools", core=SimpleNamespace(tr=lambda value: value))
    assert ":tools on|off" in result
    assert ":tools list" in result
    assert ":tools load" in result
    assert "<genre>" not in result
    assert "genre" not in result.lower()


def test_current_documentation_does_not_advertise_genre_switches():
    root = Path(__file__).resolve().parents[1]
    communication = (root / "docs/COMMUNICATION.md").read_text(encoding="utf-8")
    active_docs = (
        root / "src/uagent/docs/TOOL_FLOW.md",
        root / "src/uagent/docs/DEVELOP.md",
        root / "src/uagent/docs/DEVELOP.ja.md",
        root / "src/uagent/docs/DEVELOP_TOOL.md",
        root / "src/uagent/docs/BLE_REQUIREMENTS.md",
        root / "src/uagent/docs/SPEC_CL2IDX_DDS2IDX.md",
        root / "skills/create-tool/SKILL.md",
    )
    assert "comm_control enable" not in communication
    assert "UAGENT_COMM_ENABLED=1" not in communication
    for path in active_docs:
        source = path.read_text(encoding="utf-8")
        assert "tool_genre" not in source
        assert "tool genre" not in source.lower()
    for path in (root / "docs").glob("TOOL_CREATOR_GUIDE.*.md"):
        assert "tool_genre" not in path.read_text(encoding="utf-8")
    assert "tool_genre" not in (root / "TOOL_CREATOR_GUIDE.md").read_text(
        encoding="utf-8"
    )
