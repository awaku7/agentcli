"""Exec progress: streaming reads, background registry, auto-slice."""

from __future__ import annotations

import json
import queue
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from uagent.tools import exec_background
from uagent.tools.context import ToolCallbacks, get_callbacks, init_callbacks
from uagent.tools.safe_exec_ops import (
    ExecOutputBuffer,
    SubprocessInterrupted,
    _process_group_live_state,
    run_interruptible,
)


@pytest.fixture(autouse=True)
def _isolate_registry():
    yield
    exec_background.kill_all_background()
    with exec_background._REGISTRY_LOCK:
        exec_background._REGISTRY.clear()


@pytest.fixture(autouse=True)
def _restore_callbacks():
    # init_callbacks() replaces a process-global: a test here that
    # installs a 250 ms slice (or progress opt-out) must not leak it
    # into later test files sharing the process -- in CI file order
    # the pwsh tool tests run after this file, and their commands
    # would auto-slice to the background at 250 ms and return empty
    # "running" results instead of their output.
    saved = get_callbacks()
    yield
    init_callbacks(saved)


def _py(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def _start(code: str, *, tool: str = "cmd_exec_json"):
    return exec_background.start_background(
        {
            "args": _py(code),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
        },
        tool=tool,
        label=code,
    )


def test_streaming_fragments_arrive_before_exit_and_final_bytes_match():
    fragments: list[tuple[float, str, str]] = []
    started = time.monotonic()

    def on_progress(stream: str, chunk: str) -> None:
        fragments.append((time.monotonic() - started, stream, chunk))

    result = run_interruptible(
        args=_py(
            "import time; print('first', flush=True);"
            " time.sleep(0.6); print('second', flush=True)"
        ),
        timeout=10,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        on_progress=on_progress,
    )

    assert result.returncode == 0
    assert result.stdout == "first\nsecond\n"
    early = [f for f in fragments if f[1] == "stdout" and "first" in f[2]]
    assert early, "no stdout fragment was delivered before exit"
    assert early[0][0] < 0.5, "first fragment arrived only at process exit"


def test_interrupt_returns_partial_output(monkeypatch):
    import uagent.core as core

    monkeypatch.setattr(core, "interrupt_requested", False, raising=False)
    timer = threading.Timer(0.35, lambda: setattr(core, "interrupt_requested", True))
    timer.start()
    try:
        with pytest.raises(SubprocessInterrupted) as excinfo:
            run_interruptible(
                args=_py(
                    "import time; print('partial', flush=True);" " time.sleep(30)"
                ),
                timeout=60,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
    finally:
        timer.cancel()
        monkeypatch.setattr(core, "interrupt_requested", False, raising=False)
    assert "partial" in (excinfo.value.output or "")


def test_output_buffer_delta_and_truncation_flag():
    buf = ExecOutputBuffer()
    buf.append("stdout", "hello")
    text, cursor, truncated = buf.delta("stdout", 0)
    assert (text, truncated) == ("hello", False)
    again, _, _ = buf.delta("stdout", cursor)
    assert again == ""

    big = ExecOutputBuffer()
    big.append("stdout", "x" * (1024 * 1024 + 100))
    text, _, truncated = big.delta("stdout", 0)
    assert truncated is True
    assert len(text) <= 1024 * 1024


def test_foreground_result_reports_dropped_output():
    # Output past the buffer cap drops its oldest content; the
    # foreground result must say so explicitly instead of presenting
    # the retained suffix as the complete output.
    result = run_interruptible(
        args=_py(
            "import sys; sys.stdout.write('START');"
            " sys.stdout.write('x' * 1000010);"
            " sys.stdout.write('END'); sys.stdout.flush()"
        ),
        timeout=20,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert result.returncode == 0
    assert result.stdout.startswith("[output truncated: ")
    assert "earlier characters omitted]" in result.stdout
    assert "START" not in result.stdout
    assert result.stdout.endswith("END")
    assert result.stderr == ""


def test_progress_sink_bounds_unterminated_line_buffer(monkeypatch):
    from uagent.tools import _trace
    from uagent.tools._trace import _PROGRESS_PARTIAL_MAX_CHARS, _ExecProgressSink

    monkeypatch.setattr(_trace, "emit_tool_progress_lines", lambda *a, **k: None)
    sink = _ExecProgressSink("cmd_exec_json")
    for _ in range(100):
        sink("stdout", "y" * 100000)
    assert len(sink._partial) <= _PROGRESS_PARTIAL_MAX_CHARS
    # Complete lines still flow after the long unterminated run.
    sink("stdout", "tail\n")
    assert sink._partial == ""


def test_sliced_snapshot_reports_dropped_output():
    # Same drop, but at the auto-slice handoff: the snapshot is the
    # one delivery of those bytes, so it carries the notice too.
    from uagent.tools.safe_exec_ops import ExecSliced, start_streamed

    def slicing_runner(**kwargs):
        kwargs.pop("on_progress", None)
        kwargs.pop("slice_ms", None)
        kwargs.pop("timeout", None)
        streamed = start_streamed(**kwargs)
        deadline = time.monotonic() + 10
        while streamed.buffer.total("stdout") <= 1024 * 1024:
            assert time.monotonic() < deadline, "output never exceeded the cap"
            time.sleep(0.02)
        raise ExecSliced(streamed)

    entry = exec_background.run_foreground(
        {
            "args": _py(
                "import sys, time; sys.stdout.write('x' * 1100000);"
                " sys.stdout.flush(); time.sleep(5)"
            ),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
        },
        tool="cmd_exec_json",
        label="sliced-dropped",
        runner=slicing_runner,
    )
    assert isinstance(entry, exec_background.BackgroundExec)
    snapshot_out, _ = entry.running_output()
    assert snapshot_out.startswith("[output truncated: ")
    exec_background.kill_exec(entry.exec_id)


def test_background_poll_returns_deltas_then_final_status():
    entry = _start(
        "import time; print('one', flush=True);"
        " time.sleep(0.4); print('two', flush=True)"
    )
    first = exec_background.poll_exec(entry.exec_id, wait_ms=0)
    assert first is not None and first["running"] is True

    done = exec_background.poll_exec(entry.exec_id, wait_ms=5000)
    assert done is not None
    assert done["status"] == "finished"
    assert done["returncode"] == 0
    # Deltas across polls concatenate to the full output, with no repeats.
    assert first["stdout"] + done["stdout"] == "one\ntwo\n"

    drained = exec_background.poll_exec(entry.exec_id, wait_ms=0)
    assert drained is not None and drained["stdout"] == ""


def test_background_poll_decodes_binary_output_with_entry_decoder():
    # cmd_exec_json captures bytes (no text mode) and registers its
    # selected-encoding decoder; exec_poll must return decoded text,
    # not str(bytes) byte-repr text.
    entry = exec_background.start_background(
        {
            "args": _py("print('héllo', flush=True)"),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
        },
        tool="cmd_exec_json",
        label="binary",
        output_decode=lambda v: bytes(v).decode("utf-8", errors="replace"),
    )
    done = exec_background.poll_exec(entry.exec_id, wait_ms=5000)
    assert done is not None
    assert done["stdout"] == "héllo\n"

    from uagent.tools import exec_poll_tool

    entry2 = exec_background.start_background(
        {
            "args": _py("print('wörld', flush=True)"),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
        },
        tool="cmd_exec_json",
        label="binary2",
        output_decode=lambda v: bytes(v).decode("utf-8", errors="replace"),
    )
    out = json.loads(
        exec_poll_tool.run_tool({"exec_id": entry2.exec_id, "wait_ms": 5000})
    )
    assert out["d"]["stdout"] == "wörld\n"


def test_background_poll_preserves_split_multibyte_characters(tmp_path):
    # A poll between the two bytes of a UTF-8 character must not turn
    # it into two replacement characters: the per-stream incremental
    # decoder holds the incomplete first byte until the rest arrives.
    marker = tmp_path / "continue.txt"
    code = (
        "import os, time\n"
        "os.write(1, b'\\xc3')\n"
        f"while not os.path.exists({str(marker)!r}):\n"
        "    time.sleep(0.02)\n"
        "os.write(1, b'\\xa9\\n')\n"
        "os.write(2, b'\\xc3\\xa9\\n')\n"
    )
    entry = exec_background.start_background(
        {
            "args": _py(code),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
        },
        tool="cmd_exec_json",
        label="split-multibyte",
        output_encoding="utf-8",
    )
    deadline = time.monotonic() + 5
    while entry.streamed.buffer.total("stdout") < 1:
        assert time.monotonic() < deadline, "first byte never arrived"
        time.sleep(0.02)
    first = exec_background.poll_exec(entry.exec_id, wait_ms=0)
    assert first is not None and first["running"] is True
    assert first["stdout"] == "", "incomplete byte was decoded early"

    marker.write_text("go")
    done = exec_background.poll_exec(entry.exec_id, wait_ms=5000)
    assert done is not None and done["status"] == "finished"
    assert first["stdout"] + done["stdout"] == "é\n"
    assert done["stderr"] == "é\n"


def test_background_poll_keeps_decoder_until_descendant_stream_eof():
    # The entry finishes when the main process exits, but a
    # descendant holding the pipe can still write afterwards.  A
    # multibyte character it splits across two polls after that
    # point must survive: the terminal status alone must not flush
    # the incremental decoder, only the stream's EOF may.
    grandchild = (
        "import os, time; time.sleep(3); os.write(1, b'\\xe2');"
        " time.sleep(2); os.write(1, b'\\x82\\xac\\n')"
    )
    code = (
        "import subprocess, sys;"
        f" subprocess.Popen([sys.executable, '-c', {grandchild!r}]);"
        " print('main', flush=True)"
    )
    entry = exec_background.start_background(
        {
            "args": _py(code),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
        },
        tool="cmd_exec_json",
        label="descendant-split-multibyte",
        output_encoding="utf-8",
    )
    try:
        done = exec_background.poll_exec(entry.exec_id, wait_ms=10000)
        assert done is not None and done["status"] == "finished"
        assert done["stdout"] == "main\n"

        deadline = time.monotonic() + 10
        while entry.streamed.buffer.total("stdout") <= len("main\n"):
            assert time.monotonic() < deadline, "first byte never arrived"
            time.sleep(0.02)
        first = exec_background.poll_exec(entry.exec_id, wait_ms=0)
        assert first is not None and first["status"] == "finished"
        assert first["stdout"] == "", "incomplete byte was flushed at completion"

        deadline = time.monotonic() + 10
        rest = ""
        while time.monotonic() < deadline:
            snap = exec_background.poll_exec(entry.exec_id, wait_ms=0)
            assert snap is not None
            rest += snap["stdout"]
            if "€" in rest:
                break
            time.sleep(0.1)
        assert first["stdout"] + rest == "€\n"
    finally:
        entry.streamed.terminate_tree()


def test_background_poll_checks_stream_eof_before_snapshot():
    # Controlled interleaving of the race Codex found: the reader
    # appends the rest of a split character and reaches EOF after
    # this poll's delta snapshot but before a later EOF check.
    # Sampling EOF after the delta would flush the decoder on the
    # partial snapshot and corrupt the character; sampling it
    # before the delta defers the flush to the next poll, whose
    # delta includes every byte through EOF.
    class RaceBuffer(ExecOutputBuffer):
        def __init__(self):
            super().__init__(empty=b"")
            self.raced = False
            self.eof_stdout = False

        def delta(self, stream, cursor):
            result = super().delta(stream, cursor)
            if stream == "stdout" and not self.raced:
                self.raced = True
                self.append("stdout", b"\x82\xac")
                self.eof_stdout = True
            return result

    buffer = RaceBuffer()
    buffer.append("stdout", b"\xe2")

    class FakeStreamed:
        def __init__(self, buf):
            self.buffer = buf

        def stream_at_eof(self, name):
            return self.buffer.eof_stdout if name == "stdout" else True

    entry = exec_background.BackgroundExec(
        exec_id="exec-race-test",
        tool="cmd_exec_json",
        label="race",
        streamed=FakeStreamed(buffer),  # type: ignore[arg-type]
        started_monotonic=time.monotonic(),
        status="finished",
        returncode=0,
        output_encoding="utf-8",
    )
    with exec_background._REGISTRY_LOCK:
        exec_background._REGISTRY[entry.exec_id] = entry

    first = exec_background.poll_exec(entry.exec_id, wait_ms=0)
    assert first is not None and first["stdout"] == ""
    second = exec_background.poll_exec(entry.exec_id, wait_ms=0)
    assert second is not None and second["stdout"] == "€"


def test_background_poll_flushes_incomplete_trailing_bytes():
    # Output that genuinely ends mid-character surfaces as one
    # replacement character in the terminal snapshot, not silence.
    entry = exec_background.start_background(
        {
            "args": _py("import os; os.write(1, b'\\xc3')"),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
        },
        tool="cmd_exec_json",
        label="incomplete-trailing",
        output_encoding="utf-8",
    )
    done = exec_background.poll_exec(entry.exec_id, wait_ms=5000)
    assert done is not None and done["status"] == "finished"
    assert done["stdout"] == "�"
    drained = exec_background.poll_exec(entry.exec_id, wait_ms=0)
    assert drained is not None and drained["stdout"] == ""


def test_capacity_rejection_never_starts_the_command(tmp_path):
    entries = [_start("import time; time.sleep(30)") for _ in range(4)]
    marker = tmp_path / "fifth-ran.txt"
    code = "open(%r, 'w').write('x')" % str(marker)
    with pytest.raises(exec_background.ExecCapacityError):
        exec_background.start_background(
            {
                "args": _py(code),
                "stdin": subprocess.DEVNULL,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.PIPE,
                "text": True,
                "encoding": "utf-8",
                "errors": "replace",
            },
            tool="cmd_exec_json",
            label=code,
        )
    time.sleep(0.5)
    assert not marker.exists(), "capacity-rejected command still executed"
    for entry in entries:
        exec_background.kill_exec(entry.exec_id)


def test_exec_kill_stops_the_whole_tree(tmp_path):
    marker = tmp_path / "grandchild-alive.txt"
    grandchild = "import time; time.sleep(2); open(%r, 'w').write('x')" % str(marker)
    code = (
        "import subprocess, sys, time;"
        " subprocess.Popen([sys.executable, '-c', %r]); time.sleep(30)" % grandchild
    )
    entry = _start(code)
    killed = exec_background.kill_exec(entry.exec_id)
    assert killed is not None

    status = exec_background.poll_exec(entry.exec_id, wait_ms=0)
    assert status is not None and status["status"] == "killed"
    time.sleep(2.5)
    assert not marker.exists(), "grandchild survived the tree kill"


def test_exec_kill_after_completion_stops_descendant(tmp_path):
    # The main process exits and the entry finishes, but a
    # descendant holding the pipes is still alive in the recorded
    # process group.  exec_kill on the finished entry must still
    # stop that descendant.
    marker = tmp_path / "descendant-alive.txt"
    grandchild = "import time; time.sleep(4); open(%r, 'w').write('x')" % str(marker)
    code = (
        "import subprocess, sys;"
        " subprocess.Popen([sys.executable, '-c', %r]);"
        " print('main-done', flush=True)" % grandchild
    )
    entry = _start(code)
    assert entry.process_group is not None
    done = exec_background.poll_exec(entry.exec_id, wait_ms=10000)
    assert done is not None and done["status"] == "finished"
    assert done["returncode"] == 0

    killed = exec_background.kill_exec(entry.exec_id)
    assert killed is not None
    # The main result is unchanged; only the descendant is stopped.
    assert killed.status == "finished"
    assert killed.returncode == 0
    time.sleep(3)
    assert not marker.exists(), "descendant survived kill after completion"


def test_kill_all_after_completion_stops_descendant(tmp_path):
    # Same held-pipe descendant, cleaned up by the host-exit path:
    # kill_all_background must stop it even though the entry is
    # already finished.
    marker = tmp_path / "descendant-alive-all.txt"
    grandchild = "import time; time.sleep(4); open(%r, 'w').write('x')" % str(marker)
    code = (
        "import subprocess, sys;"
        " subprocess.Popen([sys.executable, '-c', %r]);"
        " print('main-done', flush=True)" % grandchild
    )
    entry = _start(code)
    done = exec_background.poll_exec(entry.exec_id, wait_ms=10000)
    assert done is not None and done["status"] == "finished"

    exec_background.kill_all_background()
    time.sleep(3)
    assert not marker.exists(), "descendant survived kill_all after completion"


def test_kill_after_completion_skips_group_that_is_gone(monkeypatch):
    # Regression: a finished entry whose descendants have all
    # exited must not have its recorded process group signalled by
    # exec_kill or host-exit cleanup.  The numeric group id can be
    # reused by an unrelated process group in a long-lived host, so
    # cleanup ownership is retired once the original group is gone.
    import os

    if os.name == "nt":
        pytest.skip("process-group retirement is POSIX-only")
    attempts: list[tuple[int, int]] = []
    real_killpg = os.killpg

    def spy_killpg(pgid, sig):
        if sig != 0:
            attempts.append((pgid, sig))
        return real_killpg(pgid, sig)

    entry = _start("print('done', flush=True)")
    done = exec_background.poll_exec(entry.exec_id, wait_ms=10000)
    assert done is not None and done["status"] == "finished"
    pgid = entry.process_group
    assert pgid is not None
    assert entry.streamed.descendants_may_be_alive() is False

    monkeypatch.setattr(os, "killpg", spy_killpg)
    killed = exec_background.kill_exec(entry.exec_id)
    assert killed is not None and killed.status == "finished"
    assert attempts == [], "kill_exec signalled a group that is gone"
    # Ownership retired: the recorded group is forgotten, so a
    # later cleanup cannot signal a reused id either.
    assert entry.streamed.process_group is None

    entry2 = _start("print('done2', flush=True)")
    done2 = exec_background.poll_exec(entry2.exec_id, wait_ms=10000)
    assert done2 is not None and done2["status"] == "finished"
    attempts.clear()
    exec_background.kill_all_background()
    assert attempts == [], "kill_all signalled a group that is gone"
    assert entry2.streamed.process_group is None


def test_finished_entry_with_live_descendant_survives_pruning(tmp_path):
    # A finished entry whose descendant is still alive must not be
    # pruned when the finished-entry limit is exceeded: pruning
    # would drop the recorded process group, leaving the descendant
    # unstoppable by both exec_kill and host-exit cleanup.
    marker = tmp_path / "descendant-pruned.txt"
    grandchild = "import time; time.sleep(6); open(%r, 'w').write('x')" % str(marker)
    code = (
        "import subprocess, sys;"
        " subprocess.Popen([sys.executable, '-c', %r]);"
        " print('main-done', flush=True)" % grandchild
    )
    entry = _start(code)
    done = exec_background.poll_exec(entry.exec_id, wait_ms=10000)
    assert done is not None and done["status"] == "finished"

    # Push the registry past the finished-entry limit; each filler
    # registration prunes the oldest finished entries.
    for _ in range(exec_background._MAX_FINISHED_KEPT + 2):
        filler = _start("print('filler', flush=True)")
        filled = exec_background.poll_exec(filler.exec_id, wait_ms=10000)
        assert filled is not None and filled["status"] == "finished"

    assert exec_background.get_exec(entry.exec_id) is not None
    killed = exec_background.kill_exec(entry.exec_id)
    assert killed is not None
    time.sleep(4.5)
    assert not marker.exists(), "descendant survived kill after pruning pressure"


def _fake_stat(proc_root, pid: int, state: str, pgid: int) -> None:
    proc_dir = proc_root / str(pid)
    proc_dir.mkdir()
    (proc_dir / "stat").write_text(
        f"{pid} (fake comm) {state} 1 {pgid} {pgid} 0 -1 0 0 0 0\n"
    )


def test_process_group_live_state_distinguishes_zombies(tmp_path):
    # A group whose only members are zombies has no running member:
    # killpg(pgid, 0) would still report it as alive, so the /proc
    # scan is what lets a finished entry be pruned on hosts whose
    # init does not reap orphaned descendants.
    proc_root = tmp_path / "proc"
    proc_root.mkdir()
    _fake_stat(proc_root, 101, "Z", 4242)
    _fake_stat(proc_root, 102, "S", 7777)
    assert _process_group_live_state(4242, str(proc_root)) is False
    assert _process_group_live_state(7777, str(proc_root)) is True
    assert _process_group_live_state(9999, str(proc_root)) is False
    _fake_stat(proc_root, 103, "R", 4242)
    assert _process_group_live_state(4242, str(proc_root)) is True
    assert _process_group_live_state(4242, str(tmp_path / "missing")) is None


def test_finished_entry_with_zombie_only_descendant_is_pruned(tmp_path):
    # Regression (Linux): the descendant exits at once and, with the
    # test process as subreaper, stays an unreaped zombie in the
    # recorded process group after the main process finishes.  The
    # entry must not be treated as owning a live descendant forever:
    # it is pruned once the finished-entry limit is exceeded.
    import ctypes
    import os

    if os.name == "nt" or not os.path.isdir("/proc"):
        pytest.skip("zombie process groups need Linux /proc")
    libc = ctypes.CDLL("libc.so.6", use_errno=True)
    PR_SET_CHILD_SUBREAPER = 36
    if libc.prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) != 0:
        pytest.skip("cannot become a child subreaper")
    grandchild_pid_file = tmp_path / "grandchild.pid"
    grandchild_pid = None
    try:
        grandchild = "import os; open(%r, 'w').write(str(os.getpid()))" % str(
            grandchild_pid_file
        )
        code = (
            "import subprocess, sys;"
            " subprocess.Popen([sys.executable, '-c', %r]);"
            " print('main-done', flush=True)" % grandchild
        )
        entry = _start(code)
        done = exec_background.poll_exec(entry.exec_id, wait_ms=10000)
        assert done is not None and done["status"] == "finished"

        # Wait for the orphaned grandchild to show up as a zombie
        # under this process (it is never wait()ed for here).
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if grandchild_pid is None and grandchild_pid_file.exists():
                grandchild_pid = int(grandchild_pid_file.read_text())
            if grandchild_pid is not None:
                try:
                    raw = open(f"/proc/{grandchild_pid}/stat", "rb").read().decode()
                except OSError:
                    raw = ""
                fields = raw[raw.rfind(")") + 2 :].split() if raw else []
                if fields and fields[0] == "Z":
                    break
            time.sleep(0.05)
        else:
            pytest.fail("orphaned descendant did not become a zombie")
        assert entry.streamed.descendants_may_be_alive() is False

        for _ in range(exec_background._MAX_FINISHED_KEPT + 2):
            filler = _start("print('filler', flush=True)")
            filled = exec_background.poll_exec(filler.exec_id, wait_ms=10000)
            assert filled is not None and filled["status"] == "finished"
        assert exec_background.get_exec(entry.exec_id) is None
    finally:
        libc.prctl(PR_SET_CHILD_SUBREAPER, 0, 0, 0, 0)
        if grandchild_pid is not None:
            try:
                os.waitpid(grandchild_pid, 0)
            except (ChildProcessError, OSError):
                pass


def test_concurrency_cap_refuses_the_fifth_start():
    entries = [_start("import time; time.sleep(30)") for _ in range(4)]
    assert len(entries) == 4
    with pytest.raises(exec_background.ExecCapacityError):
        _start("import time; time.sleep(30)")
    for entry in entries:
        exec_background.kill_exec(entry.exec_id)


def test_completion_notice_enqueued_exactly_once():
    notices: queue.Queue = queue.Queue()
    init_callbacks(ToolCallbacks(event_queue=notices))
    entry = _start("print('notice-me', flush=True)")

    deadline = time.monotonic() + 5
    while entry.status == "running" and time.monotonic() < deadline:
        time.sleep(0.05)
    assert entry.status == "finished"

    first = notices.get(timeout=5)
    assert first["kind"] == "exec_job_notice"
    notice = first["notice"]
    assert notice["exec_id"] == entry.exec_id
    assert notice["returncode"] == 0
    # Nothing was ever polled, so the output is still unread.
    assert notice["unread_output"] is True
    time.sleep(0.3)
    assert notices.empty(), "completion notice was enqueued more than once"


def test_notice_llm_delivery_claimed_once_when_output_unread():
    notices: queue.Queue = queue.Queue()
    init_callbacks(ToolCallbacks(event_queue=notices))
    entry = _start("print('llm-notice', flush=True)")
    notice = notices.get(timeout=5)["notice"]
    assert notice["exec_id"] == entry.exec_id

    claimed = exec_background.claim_notice_llm_delivery(notice)
    assert claimed is not None
    assert claimed["exec_id"] == entry.exec_id
    # Nothing was polled, so the output is still unread at claim time.
    assert claimed["unread_output"] is True
    # Exactly once: a second claim for the same exec is refused.
    assert exec_background.claim_notice_llm_delivery(notice) is None


def test_notice_llm_delivery_suppressed_after_poll_delivered_final():
    notices: queue.Queue = queue.Queue()
    init_callbacks(ToolCallbacks(event_queue=notices))
    entry = _start("print('already-read', flush=True)")
    notice = notices.get(timeout=5)["notice"]
    assert notice["exec_id"] == entry.exec_id

    done = exec_background.poll_exec(entry.exec_id, wait_ms=5000)
    assert done is not None and done["status"] == "finished"
    assert "already-read" in done["stdout"]

    # exec_poll delivered the terminal state with all output read, so
    # the completion notice must not be handed to the LLM a second time.
    assert exec_background.claim_notice_llm_delivery(notice) is None


def test_exec_notice_prompt_text_is_bounded_and_actionable():
    from uagent.cli_impl.exec_notices import format_exec_notice_prompt

    notice = {
        "exec_id": "exec-7",
        "tool": "cmd_exec_json",
        "label": "pytest -q",
        "state": "failed",
        "returncode": 1,
        "elapsed_sec": 3.25,
        "unread_output": True,
    }
    text = format_exec_notice_prompt(notice)
    assert "exec-7" in text
    assert "returncode=1" in text
    assert "exec_poll" in text

    read = format_exec_notice_prompt({**notice, "unread_output": False})
    assert "already been read" in read


def test_exec_poll_and_kill_tools():
    from uagent.tools import exec_kill_tool, exec_poll_tool

    entry = _start("import time; time.sleep(30)")
    out = json.loads(exec_poll_tool.run_tool({"exec_id": entry.exec_id, "wait_ms": 0}))
    assert out["ok"] is True
    assert out["d"]["status"] == "running"

    out = json.loads(exec_kill_tool.run_tool({"exec_id": entry.exec_id}))
    assert out["ok"] is True
    assert out["d"]["status"] == "killed"

    missing = json.loads(exec_poll_tool.run_tool({"exec_id": "exec-999999"}))
    assert missing["ok"] is False


def _allow_exec(monkeypatch, mod) -> None:
    monkeypatch.setattr(
        mod,
        "decide_cmd_exec",
        lambda *a, **k: SimpleNamespace(allowed=True, require_confirm=False),
    )
    monkeypatch.setattr(mod, "confirm_if_needed", lambda d: None)


def test_cmd_exec_auto_slice_moves_long_call_to_background(monkeypatch):
    from uagent.tools import cmd_exec_json_tool as mod
    from uagent.tools import exec_kill_tool

    init_callbacks(
        ToolCallbacks(
            cmd_encoding="utf-8",
            cmd_exec_timeout_ms=30_000,
            exec_progress_enabled=True,
            exec_slice_ms=250,
            truncate_output=None,
        )
    )
    _allow_exec(monkeypatch, mod)
    command = (
        f'{sys.executable} -c "import time;'
        " print('tick', flush=True); time.sleep(5)\""
    )
    result = json.loads(mod.run_tool({"command": command, "timeout_ms": 30_000}))
    assert result["d"]["running"] is True
    assert result["d"]["exec_id"]
    assert "tick" in result["d"]["stdout"]
    killed = json.loads(exec_kill_tool.run_tool({"exec_id": result["d"]["exec_id"]}))
    assert killed["ok"] is True


def test_cmd_exec_auto_slice_opt_out_keeps_synchronous_result(monkeypatch):
    from uagent.tools import cmd_exec_json_tool as mod

    init_callbacks(
        ToolCallbacks(
            cmd_encoding="utf-8",
            cmd_exec_timeout_ms=30_000,
            exec_progress_enabled=False,
            exec_slice_ms=250,
            truncate_output=None,
        )
    )
    _allow_exec(monkeypatch, mod)
    command = (
        f'{sys.executable} -c "import time;'
        " time.sleep(0.8); print('done', flush=True)\""
    )
    result = json.loads(mod.run_tool({"command": command, "timeout_ms": 30_000}))
    assert result["d"]["returncode"] == 0
    assert "running" not in result["d"]
    assert "done" in result["d"]["stdout"]


def test_cmd_exec_background_poll_returns_decoded_text(monkeypatch):
    from uagent.tools import cmd_exec_json_tool as mod
    from uagent.tools import exec_poll_tool

    init_callbacks(
        ToolCallbacks(
            cmd_encoding="utf-8",
            cmd_exec_timeout_ms=30_000,
            exec_progress_enabled=True,
            exec_slice_ms=250,
            truncate_output=None,
        )
    )
    _allow_exec(monkeypatch, mod)
    command = f"{sys.executable} -c \"print('héllo-bg', flush=True)\""
    result = json.loads(mod.run_tool({"command": command, "background": True}))
    assert result["d"]["running"] is True
    done = json.loads(
        exec_poll_tool.run_tool({"exec_id": result["d"]["exec_id"], "wait_ms": 5000})
    )
    assert done["d"]["status"] == "finished"
    assert "héllo-bg" in done["d"]["stdout"]
    assert "b'" not in done["d"]["stdout"]


def test_bash_exec_background_roundtrip(monkeypatch):
    from uagent.tools import bash_exec_tool as mod
    from uagent.tools import exec_poll_tool

    monkeypatch.setenv("UAGENT_ALLOW_BASH_EXEC", "1")
    monkeypatch.setenv("UAGENT_BASH_EXEC_ALLOWLIST", "echo")
    monkeypatch.delenv("UAGENT_BASH_EXEC_POLICY", raising=False)
    _allow_exec(monkeypatch, mod)

    out = json.loads(mod.run_tool({"command": "echo bg-bash", "background": True}))
    assert out["d"]["running"] is True
    done = json.loads(
        exec_poll_tool.run_tool({"exec_id": out["d"]["exec_id"], "wait_ms": 5000})
    )
    assert done["d"]["status"] == "finished"
    assert "bg-bash" in done["d"]["stdout"]


def test_python_exec_background_roundtrip():
    from uagent.tools import exec_poll_tool, python_exec_tool

    init_callbacks(
        ToolCallbacks(
            cmd_encoding="utf-8",
            python_exec_timeout_ms=30_000,
            truncate_output=None,
        )
    )
    out = json.loads(
        python_exec_tool.run_tool({"code": "print('bg-py')", "background": True})
    )
    assert out["d"]["running"] is True
    done = json.loads(
        exec_poll_tool.run_tool({"exec_id": out["d"]["exec_id"], "wait_ms": 5000})
    )
    assert done["d"]["status"] == "finished"
    assert "bg-py" in done["d"]["stdout"]


def test_sliced_snapshot_is_not_redelivered_by_poll():
    # The running response must be built from the snapshot taken
    # atomically with the poll cursors at handoff: output written
    # after the handoff belongs to exec_poll alone, even though a
    # later live read of the buffer already contains it.
    from uagent.tools.safe_exec_ops import ExecSliced, start_streamed

    def slicing_runner(**kwargs):
        kwargs.pop("on_progress", None)
        kwargs.pop("slice_ms", None)
        kwargs.pop("timeout", None)
        streamed = start_streamed(**kwargs)
        deadline = time.monotonic() + 5
        while streamed.buffer.total("stdout") < 2:
            assert time.monotonic() < deadline, "first line never arrived"
            time.sleep(0.02)
        raise ExecSliced(streamed)

    entry = exec_background.run_foreground(
        {
            "args": _py(
                "import time; print('A', flush=True);"
                " time.sleep(0.6); print('B', flush=True)"
            ),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
        },
        tool="cmd_exec_json",
        label="sliced-snapshot",
        runner=slicing_runner,
    )
    assert isinstance(entry, exec_background.BackgroundExec)
    done = exec_background.poll_exec(entry.exec_id, wait_ms=5000)
    assert done is not None and done["status"] == "finished"
    # The snapshot still shows only what the cursors had passed when
    # the entry was registered, and the poll delivers the rest once.
    assert entry.running_output()[0] == "A\n"
    assert done["stdout"] == "B\n"


def test_foreground_timeout_applies_while_descendant_holds_pipe():
    # The child exits at once, but its descendant keeps the stdout
    # pipe open for 3s.  Draining that pipe must not bypass the
    # foreground timeout: the wait times out at 1s (killing the tree)
    # instead of reporting success when the descendant finishes.
    grandchild = "import time; time.sleep(3); print('descendant', flush=True)"
    code = (
        "import subprocess, sys;"
        f" subprocess.Popen([sys.executable, '-c', {grandchild!r}])"
    )
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        run_interruptible(
            args=_py(code),
            timeout=1,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    assert time.monotonic() - started < 2.5


def test_background_completion_on_process_exit_still_collects_descendant_output():
    # Same held-pipe setup, in the background: completion is decided
    # by the main process exiting, not by pipe EOF, so the entry
    # reports finished promptly even though the descendant holds the
    # pipe for seconds more.  The descendant's later output still
    # lands in the buffer, and a later exec_poll delivers it.
    grandchild = "import time; time.sleep(4); print('descendant', flush=True)"
    code = (
        "import subprocess, sys;"
        f" subprocess.Popen([sys.executable, '-c', {grandchild!r}])"
    )
    entry = _start(code)
    started = time.monotonic()
    done = exec_background.poll_exec(entry.exec_id, wait_ms=15000)
    assert done is not None and done["status"] == "finished"
    assert done["returncode"] == 0
    assert time.monotonic() - started < 4, "completion waited for the descendant"
    assert "descendant" not in done["stdout"]

    deadline = time.monotonic() + 10
    later = ""
    while time.monotonic() < deadline:
        snap = exec_background.poll_exec(entry.exec_id, wait_ms=0)
        assert snap is not None
        later += snap["stdout"]
        if "descendant" in later:
            break
        time.sleep(0.1)
    assert "descendant" in later


def test_background_exec_completes_when_descendant_holds_pipes():
    # Regression: the main process exits at once, but a descendant
    # inherits stdout and holds the pipe open for 30s.  The entry
    # must still complete on the main process's exit -- status
    # finished, slot freed, completion notice queued -- instead of
    # staying "running" until exec_kill.
    notices: queue.Queue = queue.Queue()
    init_callbacks(ToolCallbacks(event_queue=notices))
    grandchild = "import time; time.sleep(30)"
    code = (
        "import subprocess, sys;"
        f" subprocess.Popen([sys.executable, '-c', {grandchild!r}]);"
        " print('main-done', flush=True)"
    )
    entry = _start(code)
    try:
        assert exec_background.running_count() == 1
        deadline = time.monotonic() + 10
        done = None
        seen = ""
        while time.monotonic() < deadline:
            done = exec_background.poll_exec(entry.exec_id, wait_ms=500)
            assert done is not None
            seen += done["stdout"]
            if done["status"] != "running":
                break
        assert done is not None and done["status"] == "finished"
        assert done["returncode"] == 0
        assert "main-done" in seen
        assert exec_background.running_count() == 0
        notice = notices.get(timeout=5)["notice"]
        assert notice["exec_id"] == entry.exec_id
        assert notice["state"] == "completed"
    finally:
        entry.streamed.terminate_tree()


def test_progress_settings_disables_auto_slice_without_notice_consumer():
    # Web and A2A have no loop consuming exec_job_notice, so a
    # command auto-sliced there would finish unnoticed.  They keep
    # streaming display (enabled) but get no slice; CLI keeps its
    # slice because its loop delivers the notice.
    init_callbacks(
        ToolCallbacks(frontend="web", exec_progress_enabled=True, exec_slice_ms=250)
    )
    assert exec_background.progress_settings() == (True, None)
    init_callbacks(
        ToolCallbacks(frontend="a2a", exec_progress_enabled=True, exec_slice_ms=250)
    )
    assert exec_background.progress_settings() == (True, None)
    init_callbacks(
        ToolCallbacks(frontend="cli", exec_progress_enabled=True, exec_slice_ms=250)
    )
    assert exec_background.progress_settings() == (True, 250)


def test_notice_carries_originating_session_and_waits_for_it():
    notices: queue.Queue = queue.Queue()
    init_callbacks(ToolCallbacks(event_queue=notices, session_id="session-a"))
    entry = _start("print('routed', flush=True)")
    notice = notices.get(timeout=5)["notice"]
    assert entry.session_id == "session-a"
    assert notice["session_id"] == "session-a"

    # A proven mismatch holds the notice; no/unknown session ids keep
    # the deliver-to-active-session behaviour.
    assert exec_background.notice_targets_other_session(notice, "session-b")
    assert not exec_background.notice_targets_other_session(notice, "session-a")
    assert not exec_background.notice_targets_other_session(notice, None)
    assert not exec_background.notice_targets_other_session({}, "session-b")

    host = SimpleNamespace()
    assert exec_background.stash_pending_notice(host, notice)
    # The wrong session cannot drain it, and the owning session gets
    # it exactly once (claimed for LLM delivery on the way out).
    assert exec_background.drain_pending_notices(host, "session-b") == []
    drained = exec_background.drain_pending_notices(host, "session-a")
    assert len(drained) == 1
    assert drained[0]["exec_id"] == entry.exec_id
    assert exec_background.drain_pending_notices(host, "session-a") == []


def test_internal_cmd_exec_callers_stay_synchronous(monkeypatch):
    # run_tests / lint_format read the returncode out of their
    # cmd_exec_json helper: with a 250 ms slice installed, a command
    # slower than the slice must still finish inside the helper call
    # (the helpers pass _sync) instead of returning a "running" result
    # whose missing returncode reads as success.
    from uagent.tools import cmd_exec_json_tool as cmd_mod
    from uagent.tools import lint_format_tool, run_tests_tool

    init_callbacks(
        ToolCallbacks(
            cmd_encoding="utf-8",
            cmd_exec_timeout_ms=30_000,
            exec_progress_enabled=True,
            exec_slice_ms=250,
            truncate_output=None,
        )
    )
    _allow_exec(monkeypatch, cmd_mod)
    command = (
        f'{sys.executable} -c "import time;'
        " time.sleep(0.8); print('sync-done', flush=True)\""
    )
    stdout, _stderr, code, err_tag = run_tests_tool._cmd_exec_json(
        command, cwd=None, timeout_sec=30
    )
    assert err_tag is None
    assert code == 0
    assert "sync-done" in stdout

    stdout, _stderr, code, err_tag = lint_format_tool._cmd_exec_json(command, cwd=None)
    assert err_tag is None
    assert code == 0
    assert "sync-done" in stdout


def test_output_buffer_reports_the_memory_it_holds():
    buffer = ExecOutputBuffer(max_chars=1000)
    for _ in range(50):
        buffer.append("stdout", "あ" * 100)
        buffer.append("stderr", "b" * 33)
    held = [part for parts in buffer._chunks.values() for part in parts]
    assert buffer.memory_bytes() == sum(sys.getsizeof(part) for part in held)
    # Not the character count: this text takes two bytes per character.
    assert buffer.memory_bytes() > 3000


def test_large_finished_outputs_are_dropped_oldest_first(monkeypatch):
    monkeypatch.setattr(exec_background, "_MAX_FINISHED_BYTES", 250_000)
    # Registered first, finished last: its result must not be lost.
    slow = _start("import time; time.sleep(3); print('slow')")
    ids = []
    for _ in range(4):
        entry = _start("print('x' * 100_000)")
        exec_background.poll_exec(entry.exec_id, wait_ms=10000)
        ids.append(entry.exec_id)
    kept = [i for i in ids if exec_background.get_exec(i) is not None]
    assert kept == ids[-2:]
    assert slow.finished_event.wait(30)
    assert exec_background.get_exec(slow.exec_id) is not None


def test_latest_finished_output_is_kept_even_over_the_limit(monkeypatch):
    monkeypatch.setattr(exec_background, "_MAX_FINISHED_BYTES", 1)
    entry = _start("print('x' * 100_000)")
    done = exec_background.poll_exec(entry.exec_id, wait_ms=10000)
    assert done is not None and done["status"] == "finished"
    assert exec_background.get_exec(entry.exec_id) is not None
