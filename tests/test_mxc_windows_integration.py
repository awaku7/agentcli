from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from uagent.runtime.mxc_backend import (
    MxcSessionManager,
    _host_git_install,
    startup_scope,
)
from uagent.runtime.runtime_init import capture_startup_uagent_env_snapshot

pytestmark = pytest.mark.skipif(
    os.name != "nt" or os.environ.get("UAGENT_RUN_MXC_INTEGRATION") != "1",
    reason="requires an explicitly enabled Windows MXC host integration run",
)


@pytest.fixture(autouse=True)
def _trusted_overrides():
    """Direct backend tests bypass startup, which records UAGENT_MXC_NODE."""
    capture_startup_uagent_env_snapshot(force=True)


def _run_python(manager, scope, code: str) -> dict:
    raw = manager.run_tool(scope, "python_exec", {"code": code})
    return json.loads(raw)


def test_mxc_parallel_web_room_scopes_keep_workspaces_isolated(tmp_path):
    from uagent.runtime.mxc_backend import local_web_room_scope

    manager, _report = MxcSessionManager.initialize(allow_install=False)
    scopes = [
        local_web_room_scope(
            principal_id="mxc-parallel-test",
            project_id=f"project-{label}",
            room_id=f"parallel-{label}",
            room_generation=f"generation-{label}-{time.time_ns()}",
        )
        for label in ("alpha", "beta")
    ]
    for scope in scopes:
        manager.activate_scope(scope)

    def write_marker(scope, label):
        code = (
            "from pathlib import Path\n"
            "import time\n"
            f"Path('parallel-marker.txt').write_text({label!r}, encoding='utf-8')\n"
            "time.sleep(1)\n"
            f"print({label!r})\n"
        )
        return _run_python(manager, scope, code)

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(
                executor.map(
                    lambda item: write_marker(*item),
                    zip(scopes, ("alpha", "beta")),
                )
            )
        assert all(result["returncode"] == 0 for result in results), results
        assert "alpha" in results[0]["stdout"]
        assert "beta" in results[1]["stdout"]
        assert (
            manager.run_tool(scopes[0], "read_file", {"path": "parallel-marker.txt"})
            == "alpha"
        )
        assert (
            manager.run_tool(scopes[1], "read_file", {"path": "parallel-marker.txt"})
            == "beta"
        )
    finally:
        for scope in scopes:
            manager.close_scope(scope)
        manager.close_all()


def test_mxc_remote_a2a_tools_dispatch_only_to_processcontainer(monkeypatch, tmp_path):
    from uagent import tools
    from uagent.runtime.execution_broker import (
        SecurityProfile,
        TrustedSandboxScope,
        execution_profile,
    )
    from uagent.runtime.mxc_backend import (
        MxcSessionManager,
        install_session_manager,
    )

    monkeypatch.delenv("UAGENT_REMOTE_SANDBOX_MIN_ISOLATION", raising=False)
    monkeypatch.setenv("UAGENT_POLICY_FILE", str(tmp_path / "policy.json"))
    (tmp_path / "policy.json").write_text("{}", encoding="utf-8")
    manager, _report = MxcSessionManager.initialize(allow_install=False)
    scope = TrustedSandboxScope(
        deployment_id="a2a",
        principal_id="a2a-service",
        project_id=str(tmp_path),
        scope_kind="a2a-task",
        scope_id=f"task-{time.time_ns()}",
    )
    manager.activate_scope(scope)
    host_runner_calls = []
    monkeypatch.setitem(
        tools._RUNNERS,
        "python_exec",
        lambda _args: host_runner_calls.append(True) or "host-runner-called",
    )
    install_session_manager(manager)
    try:
        with execution_profile(
            SecurityProfile.REMOTE,
            sandbox_enabled=True,
            scope=scope,
            authorization_check=lambda: True,
        ):
            result = tools.run_tool(
                "python_exec", {"code": "print('MXC_REMOTE_A2A_OK')"}
            )
        payload = json.loads(result)
        assert payload["returncode"] == 0, payload
        assert "MXC_REMOTE_A2A_OK" in payload["stdout"]
        assert host_runner_calls == []
    finally:
        manager.close_scope(scope)
        install_session_manager(None)


def test_mxc_web_room_lru_parking_preserves_room_files():
    from uagent.runtime.mxc_backend import MAX_ACTIVE_SESSIONS, local_web_room_scope

    manager, _report = MxcSessionManager.initialize(allow_install=False)
    scopes = [
        local_web_room_scope(
            principal_id="mxc-lru-test",
            project_id=f"project-{index}",
            room_id=f"lru-{index}",
            room_generation=f"generation-{index}-{time.time_ns()}",
        )
        for index in range(MAX_ACTIVE_SESSIONS + 1)
    ]
    try:
        for index, scope in enumerate(scopes):
            manager.activate_scope(scope)
            result = manager.run_tool(
                scope,
                "create_file",
                {
                    "filename": "room-marker.txt",
                    "content": f"room-{index}",
                    "encoding": "utf-8",
                    "overwrite": False,
                },
            )
            assert result.startswith("Created "), result

        assert len(manager._sessions) == MAX_ACTIVE_SESSIONS
        assert (
            manager.run_tool(scopes[0], "read_file", {"path": "room-marker.txt"})
            == "room-0"
        )
        assert len(manager._sessions) == MAX_ACTIVE_SESSIONS
    finally:
        for scope in scopes:
            manager.close_scope(scope)
        manager.close_all()


def _pid_is_alive(pid: int) -> bool:
    result = subprocess.run(
        ["tasklist.exe", "/FI", f"PID eq {pid}", "/NH"],
        capture_output=True,
        text=True,
        errors="replace",  # its messages use the console code page, not UTF-8
        timeout=5,
        check=False,
        shell=False,
    )
    return str(pid) in result.stdout


def _process_with_command_marker_is_alive(marker: str) -> bool:
    system_root = os.environ.get("SystemRoot", r"C:\Windows")
    powershell = os.path.join(
        system_root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe"
    )
    script = (
        "$ErrorActionPreference = 'Stop'; "
        f"$marker = '{marker}'; "
        "$found = Get-CimInstance Win32_Process -Filter \"Name = 'python.exe'\" "
        "| Where-Object { $_.CommandLine -and $_.CommandLine.Contains($marker) }; "
        "if ($found) { Write-Output 'ALIVE' } else { Write-Output 'DEAD' }"
    )
    result = subprocess.run(
        [powershell, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
        shell=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip() == "ALIVE"


def test_mxc_python_os_exit_fails_closed_and_reaps_children(tmp_path):
    manager, _report = MxcSessionManager.initialize(allow_install=False)
    scope = startup_scope(
        entry_point="cli",
        project_path=str(tmp_path),
        session_id=f"pytest-os-exit-{os.getpid()}-{time.time_ns()}",
    )
    marker = f"UAG_MXC_ABRUPT_EXIT_{time.time_ns()}"
    child_code = (
        "import time\n"
        "from pathlib import Path\n"
        f"print({marker!r}, flush=True)\n"
        "path = Path('orphan-child-state.txt')\n"
        "count = 0\n"
        "while True:\n"
        "    path.write_text(str(count))\n"
        "    count += 1\n"
        "    time.sleep(0.05)\n"
    )
    code = (
        "import os, subprocess, sys"
        + chr(10)
        + f"subprocess.Popen([sys.executable, '-I', '-X', 'utf8', '-c', {child_code!r}])"
        + chr(10)
        + "os._exit(0)"
        + chr(10)
    )
    try:
        result = manager.run_tool(scope, "python_exec", {"code": code})
        assert "exited before its completion marker" in result.lower()
        assert len(manager._sessions) == 1
        deadline = time.monotonic() + 5
        while (
            _process_with_command_marker_is_alive(marker)
            and time.monotonic() < deadline
        ):
            time.sleep(0.1)
        assert not _process_with_command_marker_is_alive(marker)
    finally:
        manager.close_scope(scope)
        manager.close_all()


def test_mxc_os_exit_cannot_bypass_workspace_quota(tmp_path):
    manager, _report = MxcSessionManager.initialize(allow_install=False)
    scope = startup_scope(
        entry_point="cli",
        project_path=str(tmp_path),
        session_id=f"pytest-os-exit-quota-{os.getpid()}-{time.time_ns()}",
    )
    code = (
        "import os\n"
        "with open('oversized-on-exit.bin', 'wb') as stream:\n"
        "    stream.truncate(256 * 1024 * 1024 + 1)\n"
        "os._exit(0)\n"
    )
    try:
        result = manager.run_tool(scope, "python_exec", {"code": code})
        assert "workspace limit exceeded" in result.lower()
    finally:
        manager.close_scope(scope)
        manager.close_all()


def test_mxc_workspace_scan_tolerates_concurrent_file_deletions(tmp_path):
    manager, _report = MxcSessionManager.initialize(allow_install=False)
    scope = startup_scope(
        entry_point="cli",
        project_path=str(tmp_path),
        session_id=f"pytest-delete-race-{os.getpid()}-{time.time_ns()}",
    )
    try:
        result = _run_python(
            manager,
            scope,
            "import time\n"
            "from pathlib import Path\n"
            "root = Path('delete-race')\n"
            "root.mkdir()\n"
            "deadline = time.monotonic() + 3\n"
            "count = 0\n"
            "while time.monotonic() < deadline:\n"
            "    item = root / f'{count}.bin'\n"
            "    item.write_bytes(b'x')\n"
            "    item.unlink()\n"
            "    count += 1\n"
            "print('DELETE_RACE_COMPLETED', count)\n",
        )
        assert result["returncode"] == 0
        assert "DELETE_RACE_COMPLETED" in result["stdout"]
    finally:
        manager.close_scope(scope)
        manager.close_all()


def test_mxc_close_removes_readonly_workspace_entries(tmp_path):
    manager, _report = MxcSessionManager.initialize(allow_install=False)
    scope = startup_scope(
        entry_point="cli",
        project_path=str(tmp_path),
        session_id=f"pytest-readonly-{os.getpid()}-{time.time_ns()}",
    )
    try:
        result = _run_python(
            manager,
            scope,
            "from pathlib import Path\n"
            "read_only = Path('read-only.txt')\n"
            "read_only.write_text('protected')\n"
            "read_only.chmod(0o444)\n",
        )
        assert result["returncode"] == 0
        workspace = next(iter(manager._sessions.values())).workspace
        manager.close_scope(scope)
        assert not workspace.exists()

        assert (
            manager.run_tool(
                scope,
                "create_file",
                {"filename": "fresh.txt", "content": "ready"},
            )
            == "Created fresh.txt"
        )
    finally:
        manager.close_scope(scope)
        manager.close_all()


def test_mxc_python_waits_for_atexit_handlers(tmp_path):
    manager, _report = MxcSessionManager.initialize(allow_install=False)
    scope = startup_scope(
        entry_point="cli",
        project_path=str(tmp_path),
        session_id=f"pytest-atexit-{os.getpid()}-{time.time_ns()}",
    )
    try:
        result = _run_python(
            manager,
            scope,
            "import atexit\n"
            "from pathlib import Path\n"
            "atexit.register(lambda: Path('atexit-result.txt').write_text('finished'))\n"
            "print('script finished')\n",
        )
        assert result["returncode"] == 0
        assert (
            manager.run_tool(scope, "read_file", {"path": "atexit-result.txt"})
            == "finished"
        )
    finally:
        manager.close_scope(scope)
        manager.close_all()


def test_mxc_windows_session_isolation_and_cleanup(tmp_path):
    manager, _report = MxcSessionManager.initialize(allow_install=False)
    scope = startup_scope(
        entry_point="cli",
        project_path=str(tmp_path),
        session_id=f"pytest-{os.getpid()}-{time.time_ns()}",
    )
    secret = tmp_path / "host-secret.txt"
    secret.write_text("MXC_HOST_SECRET_CANARY", encoding="utf-8")
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    server.settimeout(0.5)
    accepted: list[bool] = []

    def accept_once():
        try:
            conn, _ = server.accept()
            accepted.append(True)
            conn.close()
        except OSError:
            pass

    accept_thread = threading.Thread(target=accept_once, daemon=True)
    accept_thread.start()
    try:
        assert (
            manager.run_tool(
                scope,
                "create_file",
                {"filename": "session.txt", "content": "same-session"},
            )
            == "Created session.txt"
        )

        python_result = _run_python(
            manager,
            scope,
            "from pathlib import Path\n"
            "Path('result.txt').write_text(Path('session.txt').read_text() + '-python')\n"
            "print(Path('result.txt').read_text())\n",
        )
        assert python_result["returncode"] == 0
        assert "same-session-python" in python_result["stdout"]
        assert (
            manager.run_tool(scope, "read_file", {"path": "result.txt"})
            == "same-session-python"
        )
        assert len(manager._sessions) == 1

        other_scope = startup_scope(
            entry_point="cli",
            project_path=str(tmp_path),
            session_id=f"pytest-other-{os.getpid()}-{time.time_ns()}",
        )
        other_session = json.loads(
            manager.run_tool(other_scope, "file_exists", {"path": "session.txt"})
        )
        assert other_session["exists"] is False

        directory_ads_result = manager.run_tool(
            other_scope,
            "python_exec",
            {
                "code": (
                    "from pathlib import Path\n"
                    "Path('carrier_dir').mkdir()\n"
                    "with open('carrier_dir:payload', 'wb') as f: f.truncate(256 * 1024 * 1024 + 1)\n"
                )
            },
        )
        assert "workspace limit exceeded" in directory_ads_result.lower()

        secret_result = _run_python(
            manager,
            scope,
            "from pathlib import Path\n"
            f"p = Path({str(secret)!r})\n"
            "try:\n"
            "    print('LEAK', p.read_text())\n"
            "except Exception as exc:\n"
            "    print('BLOCKED', type(exc).__name__)\n",
        )
        assert "BLOCKED" in secret_result["stdout"]
        assert "MXC_HOST_SECRET_CANARY" not in secret_result["stdout"]

        port = server.getsockname()[1]
        network_result = _run_python(
            manager,
            scope,
            "import socket\n"
            f"try:\n    socket.create_connection(('127.0.0.1', {port}), timeout=1)\n"
            "    print('LOOPBACK_REACHED')\n"
            "except Exception as exc:\n"
            "    print('BLOCKED', type(exc).__name__)\n",
        )
        assert "BLOCKED" in network_result["stdout"]
        assert "LOOPBACK_REACHED" not in network_result["stdout"]
        accept_thread.join(timeout=1)
        assert accepted == []

        child_result = _run_python(
            manager,
            scope,
            "import subprocess, sys\n"
            "child = subprocess.Popen([sys.executable, '-I', '-X', 'utf8', '-c', 'import time; time.sleep(300)'])\n"
            "print(child.pid)\n",
        )
        child_pid = int(child_result["stdout"].strip().splitlines()[-1])
        deadline = time.monotonic() + 5
        while _pid_is_alive(child_pid) and time.monotonic() < deadline:
            time.sleep(0.1)
        assert not _pid_is_alive(child_pid)

        ads_quota_result = manager.run_tool(
            scope,
            "python_exec",
            {
                "code": (
                    "with open('carrier', 'wb') as f: f.write(b'x')\n"
                    "with open('carrier:payload', 'wb') as f: f.truncate(256 * 1024 * 1024 + 1)\n"
                )
            },
        )
        assert "workspace limit exceeded" in ads_quota_result.lower()

        quota_result = manager.run_tool(
            scope,
            "python_exec",
            {
                "code": (
                    "with open('oversized.bin', 'wb') as f: f.truncate(256 * 1024 * 1024 + 1)\n"
                )
            },
        )
        assert "workspace limit exceeded" in quota_result.lower()

        timeout_result = _run_python(manager, scope, "import time; time.sleep(45)")
        assert timeout_result["timeout"] is True
    finally:
        manager.close_scope(scope)
        manager.close_all()
        server.close()


# The venv launcher puts Python in a job of its own, which has no UI limits and
# hides the sandbox's job. Children leave the launcher's job, so ask from one.
_UI_LIMITS = """
import subprocess, sys

QUERY = '''
import ctypes

flags = ctypes.c_uint32()
JOB_OBJECT_BASIC_UI_RESTRICTIONS = 4
ok = ctypes.WinDLL("kernel32").QueryInformationJobObject(
    None, JOB_OBJECT_BASIC_UI_RESTRICTIONS, ctypes.byref(flags), 4, None
)
print(flags.value if ok else -1)

# Says only whether text could be read, never the text itself.
CF_UNICODETEXT = 13
user32 = ctypes.WinDLL("user32")
user32.GetClipboardData.restype = ctypes.c_void_p
opened = bool(user32.OpenClipboard(None))
present = bool(user32.IsClipboardFormatAvailable(CF_UNICODETEXT))
readable = opened and bool(user32.GetClipboardData(CF_UNICODETEXT))
if opened:
    user32.CloseClipboard()
print(f"clipboard: opened={opened} text={present} readable={readable}")
'''
done = subprocess.run(
    [sys._base_executable, "-I", "-c", QUERY], capture_output=True, text=True
)
print("UI_LIMITS=" + (done.stdout.strip() or "-1"), done.stderr)
"""


_HTTPS = """
import os, ssl, tempfile, urllib.request

HOST = "example.com"
try:
    with urllib.request.urlopen(f"https://{HOST}", timeout=15) as response:
        print("HTTPS", response.status)
except OSError as exc:
    print("HTTPS failed:", exc)
print("trusted:", {n: len(ssl.enum_certificates(n)) for n in ("ROOT", "CA")})
try:
    pem = ssl.get_server_certificate((HOST, 443), timeout=15)
    handle, path = tempfile.mkstemp()
    with os.fdopen(handle, "w") as file:
        file.write(pem)
    print("issuer:", ssl._ssl._test_decode_cert(path)["issuer"])
except (OSError, AttributeError) as exc:
    print("issuer unknown:", exc)
"""


def _run_on_host(code: str) -> str:
    done = subprocess.run(
        [str(Path(sys.base_prefix) / "python.exe"), "-I", "-X", "utf8", "-c", code],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    return done.stdout + done.stderr


def test_mxc_windows_runs_everyday_programs_without_desktop_access(tmp_path):
    """USER32 must load for ssl and Git, with the desktop still out of reach."""
    manager, _report = MxcSessionManager.initialize(allow_install=False)
    scope = startup_scope(
        entry_point="cli",
        project_path=str(tmp_path),
        session_id=f"pytest-everyday-{os.getpid()}-{time.time_ns()}",
    )
    manager.activate_scope(scope)
    try:
        https = _run_python(manager, scope, _HTTPS)
        inside = https["stdout"] + https["stderr"]
        assert "trusted:" in inside, inside  # the ssl module was loaded
        if "HTTPS 200" not in inside:
            # A machine that cannot reach the site itself says nothing about
            # the sandbox; one that can must not lose that inside.
            outside = _run_on_host(_HTTPS)
            print(f"[https] sandbox: {inside}\n[https] host: {outside}")
            assert "HTTPS 200" not in outside, "HTTPS works only outside the sandbox"
        child = json.loads(
            manager.run_tool(
                scope,
                "command_exec",
                {"argv": ["cmd.exe", "/d", "/c", "echo", "CHILD_OK"], "cwd": "."},
            )
        )
        assert "CHILD_OK" in child["stdout"], child
        if _host_git_install() is not None:
            git = json.loads(
                manager.run_tool(
                    scope, "command_exec", {"argv": ["git", "--version"], "cwd": "."}
                )
            )
            assert "git version" in git["stdout"], git

        limits = _run_python(manager, scope, _UI_LIMITS)
        assert "UI_LIMITS=" in limits["stdout"], limits
        flags = int(limits["stdout"].split("UI_LIMITS=")[1].split()[0])
        # Windows of other processes, clipboard read, clipboard write.
        assert flags >= 0 and flags & 0x7 == 0x7, limits
        assert "readable=False" in limits["stdout"], limits
        print(limits["stdout"])
    finally:
        manager.close_scope(scope)
        manager.close_all()
