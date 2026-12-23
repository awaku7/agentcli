from __future__ import annotations

import json
import os
import platform
import socket
import stat
import sys
import threading
import time

import pytest

from uagent.runtime.mxc_backend import (
    MxcSessionManager,
    _workspace_for_scope,
    startup_scope,
)
from uagent.runtime.runtime_init import capture_startup_uagent_env_snapshot

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux")
    or platform.machine().lower() not in {"x86_64", "amd64"}
    or os.environ.get("UAGENT_RUN_MXC_LINUX_INTEGRATION") != "1",
    reason="requires an explicitly enabled Ubuntu x86_64 MXC/Bubblewrap integration run",
)


def _python_result(manager: MxcSessionManager, scope, code: str) -> dict:
    result = manager.run_tool(scope, "python_exec", {"code": code})
    return json.loads(result)


def test_linux_mxc_bubblewrap_denies_host_file_and_loopback_and_reaps_children(
    tmp_path, monkeypatch
):
    # Direct backend integration bypasses application startup, so explicitly
    # snapshot the CI-provided trusted overrides before any dotenv loading.
    capture_startup_uagent_env_snapshot(force=True)
    from uagent.runtime import mxc_backend

    monkeypatch.setattr(
        mxc_backend,
        "_session_settings_environment",
        lambda _scope: {"SESSION_TEST_LABEL": "scoped-value"},
    )
    canary = tmp_path / "host-canary.txt"
    canary.write_text("host-secret", encoding="utf-8")
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    listener.settimeout(0.2)
    stop_listener = threading.Event()

    def accept_once():
        while not stop_listener.is_set():
            try:
                connection, _ = listener.accept()
            except (TimeoutError, OSError):
                continue
            else:
                connection.close()

    thread = threading.Thread(target=accept_once, daemon=True)
    thread.start()
    manager, report = MxcSessionManager.initialize(allow_install=False)
    scope = startup_scope(
        entry_point="cli",
        project_path=str(tmp_path),
        session_id=f"linux-mxc-{os.getpid()}-{time.time_ns()}",
    )
    manager.activate_scope(scope)
    try:
        port = listener.getsockname()[1]
        code = (
            "import socket\n"
            "from pathlib import Path\n"
            f"canary = Path({str(canary)!r})\n"
            "try:\n"
            "    leaked = canary.read_text(encoding='utf-8')\n"
            "except (OSError, PermissionError):\n"
            "    leaked = 'BLOCKED'\n"
            "sock = socket.socket()\n"
            f"connect_result = sock.connect_ex(('127.0.0.1', {port}))\n"
            "sock.close()\n"
            "print('FILE=' + leaked)\n"
            "print('LOOPBACK=' + str(connect_result))\n"
        )
        result = _python_result(manager, scope, code)
        workspace = _workspace_for_scope(scope)
        assert stat.S_IMODE(workspace.stat().st_mode) == 0o700
        assert stat.S_IMODE((workspace / ".home").stat().st_mode) == 0o700
        assert stat.S_IMODE((workspace / ".temp").stat().st_mode) == 0o700
        assert result["returncode"] == 0, result
        assert "FILE=BLOCKED" in result["stdout"], result
        assert "LOOPBACK=0" not in result["stdout"], result
        assert report.get("backend") == "bubblewrap", report
        session_env = _python_result(
            manager,
            scope,
            "import os; print(os.environ.get('SESSION_TEST_LABEL', 'MISSING'))",
        )
        assert session_env["returncode"] == 0, session_env
        assert session_env["stdout"].strip() == "scoped-value", session_env

        # Verify real DNS and TCP egress, not only that an MXC worker starts.
        egress_code = (
            "import socket\n"
            "from pathlib import Path\n"
            "resolv = Path('/etc/resolv.conf')\n"
            "print('RESOLVER_FILE=' + str(resolv.is_file()))\n"
            "print('SLIRP_DNS=' + str('10.0.2.3' in resolv.read_text() if resolv.is_file() else False))\n"
            "print('DNS_SERVERS=' + repr([line for line in "
            "resolv.read_text().splitlines() if line.startswith('nameserver')]))\n"
            "print('NSS_FILE=' + str(Path('/etc/nsswitch.conf').is_file()))\n"
            "try:\n"
            "    with socket.create_connection(('1.1.1.1', 443), timeout=5):\n"
            "        print('IP_EGRESS_OK')\n"
            "except OSError as exc:\n"
            "    print('IP_EGRESS_ERROR=' + type(exc).__name__)\n"
            "with socket.create_connection(('example.com', 443), timeout=8):\n"
            "    print('EGRESS_OK')\n"
        )
        egress_result = _python_result(manager, scope, egress_code)
        assert egress_result["returncode"] == 0, egress_result
        assert "EGRESS_OK" in egress_result["stdout"], egress_result

        # The general command runner uses the same one-shot MXC boundary.
        manager.run_tool(
            scope, "create_file", {"filename": "project/note.txt", "content": "inside"}
        )
        command = json.loads(
            manager.run_tool(
                scope,
                "command_exec",
                {
                    "argv": [
                        sys.executable,
                        "-c",
                        "from pathlib import Path; print(Path('note.txt').read_text())",
                    ],
                    "cwd": "project",
                },
            )
        )
        assert command["returncode"] == 0, command
        assert command["stdout"].strip() == "inside", command
        git = json.loads(
            manager.run_tool(scope, "command_exec", {"argv": ["git", "--version"]})
        )
        assert git["returncode"] == 0, git
        assert "git version" in git["stdout"], git
        invalid = manager.run_tool(
            scope, "command_exec", {"argv": ["git", "status"], "cwd": "../"}
        )
        assert "[sandbox error]" in invalid, invalid

        child_marker = "linux-mxc-child-marker.txt"
        child_script = (
            "import pathlib, time\n"
            f"path = pathlib.Path({child_marker!r})\n"
            "count = 0\n"
            "while True:\n"
            "    path.write_text(str(count))\n"
            "    count += 1\n"
            "    time.sleep(0.05)\n"
        )
        child_code = (
            "import subprocess, sys, time\n"
            f"child = subprocess.Popen([sys.executable, '-c', {child_script!r}])\n"
            "time.sleep(0.2)\n"
            "print('CHILD=' + str(child.pid))\n"
        )
        child_result = _python_result(manager, scope, child_code)
        assert child_result["returncode"] == 0, child_result
        first = manager.run_tool(scope, "read_file", {"path": child_marker})
        time.sleep(0.3)
        second = manager.run_tool(scope, "read_file", {"path": child_marker})
        assert (
            first == second
        ), f"sandbox child continued after its MXC container exited: {first} -> {second}"
    finally:
        manager.close_scope(scope)
        manager.close_all()
        stop_listener.set()
        listener.close()
        thread.join(timeout=1)


_PYTHON_FEATURES = """
import asyncio, concurrent.futures, multiprocessing, socket, sqlite3
import subprocess, sys, threading


def square(value):
    return value * value


def threads():
    done = []
    workers = [threading.Thread(target=done.append, args=(n,)) for n in range(20)]
    [worker.start() for worker in workers]
    [worker.join() for worker in workers]
    assert len(done) == 20


def child():
    out = subprocess.run([sys.executable, "-c", "print(6 * 7)"], capture_output=True)
    assert out.stdout.strip() == b"42", out


def async_child():
    async def run():
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-c", "print('hi')", stdout=asyncio.subprocess.PIPE
        )
        assert (await process.communicate())[0].strip() == b"hi"

    asyncio.run(run())


def process(method):
    context = multiprocessing.get_context(method)
    receiver, sender = context.Pipe(duplex=False)
    worker = context.Process(target=sender.send, args=("ok",))
    worker.start()
    assert receiver.recv() == "ok"
    worker.join(10)
    assert worker.exitcode == 0


def process_pool():
    with concurrent.futures.ProcessPoolExecutor(2) as pool:
        assert list(pool.map(square, range(4))) == [0, 1, 4, 9]


def sockets():
    left, right = socket.socketpair()
    left.sendall(b"x")
    assert right.recv(1) == b"x"
    path = "check.sock"  # relative: socket paths are limited to 107 bytes
    server = socket.socket(socket.AF_UNIX)
    server.bind(path)
    server.listen(1)
    client = socket.socket(socket.AF_UNIX)
    client.connect(path)
    server.accept()


def database():
    db = sqlite3.connect("check.db")
    db.execute("create table t(a)")
    db.execute("insert into t values (1)")
    db.commit()
    assert db.execute("select a from t").fetchall() == [(1,)]


if __name__ == "__main__":
    checks = {
        "threads": threads,
        "subprocess": child,
        "asyncio subprocess": async_child,
        "multiprocessing fork": lambda: process("fork"),
        "multiprocessing spawn": lambda: process("spawn"),
        "process pool": process_pool,
        "sockets": sockets,
        "sqlite": database,
    }
    failed = 0
    for name, check in checks.items():
        try:
            check()
            print("OK", name)
        except BaseException as exc:
            failed += 1
            print("NG", name, type(exc).__name__, exc)
    raise SystemExit(failed)
"""


def test_linux_mxc_runs_everyday_commands(tmp_path):
    """The hardened sandbox (MXC 1.1+) must still run ordinary tools."""
    capture_startup_uagent_env_snapshot(force=True)
    manager, _report = MxcSessionManager.initialize(allow_install=False)
    scope = startup_scope(
        entry_point="cli",
        project_path=str(tmp_path),
        session_id=f"linux-mxc-tools-{os.getpid()}-{time.time_ns()}",
    )
    manager.activate_scope(scope)

    def command(*argv, cwd="."):
        return json.loads(
            manager.run_tool(scope, "command_exec", {"argv": list(argv), "cwd": cwd})
        )

    problems = {}
    try:
        manager.run_tool(
            scope,
            "create_file",
            {"filename": "features.py", "content": _PYTHON_FEATURES},
        )
        repository = "https://github.com/octocat/Hello-World.git"
        for argv, cwd in (
            ((sys.executable, "features.py"), "."),
            (("git", "clone", "-q", "--depth", "1", repository, "hello"), "."),
            (("git", "log", "-1", "--format=%H"), "hello"),
            ((sys.executable, "-m", "venv", "env"), "."),
            (("env/bin/python", "-m", "pip", "install", "-q", "idna"), "."),
            (("env/bin/python", "-c", "import idna; print(idna.__version__)"), "."),
            (("curl", "-sSfI", "https://pypi.org/simple/pip/"), "."),
            (("tar", "-czf", "hello.tgz", "hello"), "."),
            (("tar", "-tzf", "hello.tgz"), "."),
        ):
            result = command(*argv, cwd=cwd)
            if result["returncode"] != 0:
                problems[" ".join(argv)] = result
        assert not problems, json.dumps(problems, indent=1)

        # New user namespaces would hand the workload full capabilities.
        assert command("unshare", "-Ur", "true")["returncode"] != 0
    finally:
        manager.close_scope(scope)
        manager.close_all()
