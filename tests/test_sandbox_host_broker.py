"""Host-brokered operations for sandboxed turns (sandbox_host_broker.py)."""

from __future__ import annotations

import json
import os
from types import SimpleNamespace

import pytest

from uagent.runtime import sandbox_host_broker as broker


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "ws"
    (root / "attachments" / "t1").mkdir(parents=True)
    (root / "attachments" / "t1" / "01_a.wav").write_bytes(b"RIFFdata")
    return root


def test_reads_a_workspace_file(workspace):
    assert broker.read_workspace_file(workspace, "attachments/t1/01_a.wav", 100) == (
        b"RIFFdata"
    )


@pytest.mark.parametrize(
    "relative",
    ["/etc/passwd", "../x", "attachments/../x", "a\\\\b", "c:x", "", "./x", None, 3],
)
def test_refuses_paths_outside_the_plain_relative_form(workspace, relative):
    with pytest.raises(ValueError):
        broker.read_workspace_file(workspace, relative, 100)


def test_refuses_a_missing_file_a_directory_and_an_oversized_file(workspace):
    with pytest.raises(ValueError, match="not found"):
        broker.read_workspace_file(workspace, "attachments/t1/none.wav", 100)
    with pytest.raises(ValueError):
        broker.read_workspace_file(workspace, "attachments/t1", 100)
    with pytest.raises(ValueError, match="limit"):
        broker.read_workspace_file(workspace, "attachments/t1/01_a.wav", 3)


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
def test_refuses_symbolic_links(workspace, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("host secret")
    os.symlink(secret, workspace / "link.wav")
    os.symlink(tmp_path, workspace / "outside")

    with pytest.raises(ValueError):
        broker.read_workspace_file(workspace, "link.wav", 100)
    with pytest.raises(ValueError):
        broker.read_workspace_file(workspace, "outside/secret.txt", 100)


@pytest.fixture
def transcribe(monkeypatch):
    calls = []

    def fake(path, args, *, display_path):
        with open(path, "rb") as handle:
            data = handle.read()
        calls.append(
            SimpleNamespace(path=path, args=args, display=display_path, data=data)
        )
        return json.dumps({"ok": True, "text": "hello", "path": display_path})

    import uagent.tools.audio_transcribe_tool as tool

    monkeypatch.setattr(tool, "transcribe_trusted_file", fake)
    return calls


def test_transcribes_a_host_copy_and_names_the_workspace_path(workspace, transcribe):
    result = broker.run_host_brokered(
        workspace,
        "audio_transcribe",
        {"path": "attachments/t1/01_a.wav", "language": "ja"},
    )

    (call,) = transcribe
    assert call.data == b"RIFFdata"
    assert call.args == {"language": "ja"}
    assert call.display == "attachments/t1/01_a.wav"
    # The copy is outside the workspace and removed afterwards.
    assert not call.path.startswith(str(workspace))
    assert not os.path.exists(call.path)
    assert json.loads(result)["path"] == "attachments/t1/01_a.wav"
    assert str(workspace) not in result


@pytest.mark.parametrize(
    "args",
    [
        {"path": "attachments/t1/01_a.wav", "url": "https://example.com/a.wav"},
        {"path": "attachments/t1/01_a.wav", "api_key": "x"},
        "not an object",
    ],
)
def test_refuses_unsupported_arguments(workspace, transcribe, args):
    result = broker.run_host_brokered(workspace, "audio_transcribe", args)

    assert result.startswith("[sandbox broker]")
    assert transcribe == []


def test_the_size_cap_comes_from_the_settings(workspace, transcribe, monkeypatch):
    monkeypatch.setenv("UAGENT_ATTACHMENT_TRANSCRIBE_MAX_BYTES", "4")

    result = broker.run_host_brokered(
        workspace, "audio_transcribe", {"path": "attachments/t1/01_a.wav"}
    )

    assert "limit" in result
    assert transcribe == []


def test_unknown_operations_are_refused(workspace):
    assert broker.run_host_brokered(workspace, "read_file", {}).startswith(
        "[sandbox broker]"
    )


def test_the_spec_takes_no_url():
    (spec,) = broker.host_brokered_tool_specs()
    params = spec["function"]["parameters"]

    assert spec["function"]["name"] == "audio_transcribe"
    assert "url" not in params["properties"]
    assert params["required"] == ["path"]


def test_sandbox_specs_and_routed_names_include_the_broker():
    from uagent.runtime import mxc_backend

    names = [s["function"]["name"] for s in mxc_backend.sandbox_tool_specs()]
    assert "audio_transcribe" in names
    assert "audio_transcribe" in mxc_backend.sandbox_routed_tool_names()
    assert "audio_transcribe" not in mxc_backend.TOOL_NAMES


def test_the_manager_runs_brokered_operations_in_the_scope_workspace(
    workspace, transcribe
):
    from uagent.runtime import mxc_backend
    from uagent.runtime.execution_broker import TrustedSandboxScope

    manager = object.__new__(mxc_backend.MxcSessionManager)
    session = SimpleNamespace(
        workspace=workspace,
        run=lambda *a: pytest.fail("the worker must not run a brokered call"),
    )
    checked = []
    manager._checkout = lambda scope: ("key", session)
    manager._checkin = lambda key, sess: checked.append(key)
    scope = TrustedSandboxScope(
        deployment_id="a2a",
        principal_id="a2a-service",
        project_id="p",
        scope_kind="a2a-task",
        scope_id="t1",
        settings_session_id="t1",
    )

    result = manager.run_tool(
        scope, "audio_transcribe", {"path": "attachments/t1/01_a.wav"}
    )

    assert json.loads(result)["text"] == "hello"
    assert checked == ["key"]
    assert manager.run_tool(None, "audio_transcribe", {}).startswith("[sandbox error]")


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs FIFOs")
def test_a_fifo_is_refused_without_blocking(workspace):
    import threading

    os.mkfifo(workspace / "pipe.wav")
    outcome = {}

    def attempt():
        try:
            broker.read_workspace_file(workspace, "pipe.wav", 100)
        except ValueError as exc:
            outcome["error"] = str(exc)

    worker = threading.Thread(target=attempt, daemon=True)
    worker.start()
    worker.join(timeout=5)

    assert not worker.is_alive(), "opening a FIFO blocked the host"
    assert "regular file" in outcome["error"]


@pytest.fixture
def without_dir_fd(monkeypatch):
    # Force the fallback used where os.open has no dir_fd (Windows).
    monkeypatch.setattr(os, "supports_dir_fd", set())


def test_the_fallback_reads_a_workspace_file(workspace, without_dir_fd):
    assert broker.read_workspace_file(workspace, "attachments/t1/01_a.wav", 100) == (
        b"RIFFdata"
    )


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
def test_the_fallback_refuses_links(workspace, tmp_path, without_dir_fd):
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "secret.wav").write_bytes(b"secret")
    os.symlink(tmp_path / "out", workspace / "linked")

    with pytest.raises(ValueError, match="link"):
        broker.read_workspace_file(workspace, "linked/secret.wav", 100)


def test_the_fallback_refuses_a_file_swapped_while_opening(
    workspace, tmp_path, without_dir_fd, monkeypatch
):
    outside = tmp_path / "secret.wav"
    outside.write_bytes(b"host secret")
    real_open = os.open
    target = str((workspace / "attachments" / "t1" / "01_a.wav").resolve())

    def swapped_open(path, flags, *args, **kwargs):
        # The sandbox swaps a directory for a junction right before the
        # host opens: the handle is a file outside the workspace.
        if str(path) == target:
            return real_open(str(outside), flags, *args, **kwargs)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", swapped_open)

    with pytest.raises(ValueError, match="changed"):
        broker.read_workspace_file(workspace, "attachments/t1/01_a.wav", 100)


def _brokering_manager(workspace):
    from uagent.runtime import mxc_backend
    from uagent.runtime.execution_broker import TrustedSandboxScope

    manager = object.__new__(mxc_backend.MxcSessionManager)
    session = SimpleNamespace(workspace=workspace)
    manager._checkout = lambda scope: ("key", session)
    manager._checkin = lambda key, sess: None
    scope = TrustedSandboxScope(
        deployment_id="a2a",
        principal_id="a2a-service",
        project_id="p",
        scope_kind="a2a-task",
        scope_id="t1",
        settings_session_id="t1",
    )
    return manager, scope


def test_workspace_aliases_expand_before_brokering(workspace, transcribe):
    from uagent.runtime import sandbox_worker

    manager, scope = _brokering_manager(workspace)
    # The store the worker's path_alias tool writes in the workspace.
    aliases_file = sandbox_worker._alias_store_path(
        "path_aliases.json", create=True, root=workspace
    )
    aliases_file.write_text(json.dumps({"1": "attachments/t1"}))

    result = manager.run_tool(scope, "audio_transcribe", {"path": "@A{1}/01_a.wav"})

    assert json.loads(result)["path"] == "attachments/t1/01_a.wav"
    assert transcribe[0].display == "attachments/t1/01_a.wav"


def test_an_alias_cannot_escape_its_root(workspace, transcribe):
    manager, scope = _brokering_manager(workspace)

    result = manager.run_tool(scope, "audio_transcribe", {"path": "@A{0}/../x.wav"})

    assert json.loads(result)["ok"] is False
    assert transcribe == []


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
@pytest.mark.parametrize("linked", ["file", "directory"])
def test_a_linked_alias_store_is_not_followed(workspace, tmp_path, transcribe, linked):
    outside = tmp_path / "other-scope"
    outside.mkdir()
    (outside / "path_aliases.json").write_text(json.dumps({"1": "host-private"}))
    if linked == "directory":
        os.symlink(outside, workspace / ".uag")
    else:
        (workspace / ".uag").mkdir()
        os.symlink(
            outside / "path_aliases.json", workspace / ".uag" / "path_aliases.json"
        )
    manager, scope = _brokering_manager(workspace)

    result = manager.run_tool(scope, "audio_transcribe", {"path": "@A{1}/clip.wav"})

    assert "host-private" not in result
    assert transcribe == []
