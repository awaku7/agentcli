"""Security guard helpers for command execution.

Policy (B: medium):
- Block obviously destructive commands.
- Require explicit human confirmation for risky patterns (download-exec, encoded payloads,
  shell chaining/redirection, etc.).

Confirmation:
- Use the host's shared ToolPolicy -> human_ask approval path.
- If interaction is unavailable, reject without falling back to raw input().

Cancellation:
- User can cancel by replying 'c' or 'cancel'.
"""

from __future__ import annotations

import codecs
import locale
import os
import re
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

from .i18n_helper import make_tool_translator

_ = make_tool_translator(__file__)


class SubprocessInterrupted(Exception):
    """The user interrupt flag stopped a subprocess wait.

    Carries the output collected before the interrupt (``output`` /
    ``stderr``, in the type the caller's streams yield) so the caller
    can return the partial result instead of dropping it, mirroring
    how ``subprocess.TimeoutExpired`` carries its output.
    """

    def __init__(self, *args: Any, output: Any = None, stderr: Any = None) -> None:
        super().__init__(*args)
        self.output = output
        self.stderr = stderr


class ExecSliced(Exception):
    """A foreground wait hit its slice limit while the process runs on.

    Carries the live :class:`StreamedProcess` so the caller can hand
    it to the background registry and report the exec as still
    running, plus the foreground wait's absolute ``deadline`` (a
    ``time.monotonic()`` value, or None) so a caller that cannot
    register it can resume waiting for the time that remains.
    """

    def __init__(
        self, process: "StreamedProcess", *, deadline: Optional[float] = None
    ) -> None:
        super().__init__("exec slice elapsed; process still running")
        self.process = process
        self.deadline = deadline


def _interrupt_requested() -> bool:
    try:
        from .. import core

        return bool(getattr(core, "interrupt_requested", False))
    except Exception:
        return False


def _record_process_group(proc: subprocess.Popen) -> Optional[int]:
    """The process group to kill for ``proc``'s tree, recorded early.

    Recorded while the main process is alive: after it exits,
    ``getpgid(pid)`` no longer works, but a descendant that inherited
    its pipes stays in this group and must remain killable.  Children
    are started in their own session (see ``_prepare_popen_kwargs``),
    so the group is the child's pid; on Windows the pid itself is the
    ``taskkill /T`` tree root.  Returns None when the child shares
    this process's group (no separate group to kill safely).
    """
    if os.name == "nt":
        return proc.pid
    try:
        pgid = os.getpgid(proc.pid)
    except Exception:
        # Already exited: with start_new_session the group id is the
        # pid, even if no member remains to look it up through.
        return proc.pid
    if pgid == os.getpgrp() and pgid != proc.pid:
        return None
    return pgid


def _kill_recorded_group(pgid: Optional[int], proc: Optional[subprocess.Popen]) -> None:
    """Kill the recorded process group (and reap ``proc`` if given)."""
    try:
        if os.name == "nt":
            root = pgid if pgid is not None else (proc.pid if proc else None)
            if root is not None:
                try:
                    subprocess.run(
                        ["taskkill", "/PID", str(root), "/T", "/F"],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=10,
                    )
                except Exception:
                    pass
            if proc is not None and proc.poll() is None:
                try:
                    proc.kill()
                except Exception:
                    pass
        elif pgid is not None and pgid != os.getpgrp():
            # The recorded group is exactly the command's tree and
            # never includes this process.
            try:
                os.killpg(pgid, signal.SIGKILL)
            except Exception:
                if proc is not None:
                    try:
                        proc.kill()
                    except Exception:
                        pass
        elif proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass
    finally:
        if proc is not None:
            try:
                proc.wait(timeout=10)
            except Exception:
                pass


def _process_group_live_state(pgid: int, proc_root: str = "/proc") -> Optional[bool]:
    """Whether a process group has a member that is actually running.

    Reads ``/proc`` (Linux): True when a member of ``pgid`` is in a
    state other than zombie/dead, False when the group has no running
    member -- no members at all, or only zombies left behind by an
    init that does not reap orphans (``killpg(pgid, 0)`` reports such
    a group as alive forever, so it cannot make this distinction).
    None when ``/proc`` cannot be listed at all, leaving the caller
    to fall back to ``killpg``.
    """
    try:
        names = os.listdir(proc_root)
    except OSError:
        return None
    for name in names:
        if not name.isdigit():
            continue
        try:
            with open(os.path.join(proc_root, name, "stat"), "rb") as fh:
                raw = fh.read().decode("utf-8", "replace")
        except OSError:
            continue
        # comm is parenthesised and may itself contain spaces or
        # parentheses; the fields after the last ')' are state, ppid,
        # pgrp, in that order.
        rparen = raw.rfind(")")
        if rparen < 0:
            continue
        fields = raw[rparen + 2 :].split()
        if len(fields) < 3:
            continue
        try:
            member_pgid = int(fields[2])
        except ValueError:
            continue
        if member_pgid == pgid and fields[0] not in ("Z", "X"):
            return True
    return False


def _terminate_process_tree(proc: subprocess.Popen) -> None:
    """Kill ``proc`` together with its descendants, then reap it.

    Killing only the immediate child is not enough: the command runs
    under a shell (``shell=True`` on Windows, ``sh -lc`` / PowerShell
    elsewhere), and the programs the shell launched would keep
    running — and keep modifying files — after the caller has already
    reported the command as cancelled.
    """
    _kill_recorded_group(_record_process_group(proc), proc)


class ExecOutputBuffer:
    """Append-only, thread-safe capture of one process's two streams.

    Chunks keep the type the stream yields (bytes for binary pipes,
    str for text mode), so joining them reproduces exactly what
    ``subprocess.run()`` would have returned.  Retention is capped:
    once a stream grows past ``max_chars`` the oldest content is
    dropped, and the dropped length is accounted so readers can use
    absolute cursors (see :meth:`delta`) without losing their place.
    """

    def __init__(self, max_chars: int = 1_000_000, *, empty: Any = "") -> None:
        self._lock = threading.Lock()
        self._max = max(1, int(max_chars))
        self._empty = empty
        self._chunks: dict[str, list[Any]] = {"stdout": [], "stderr": []}
        self._sizes = {"stdout": 0, "stderr": 0}
        self._dropped = {"stdout": 0, "stderr": 0}
        self._memory = 0

    def append(self, stream: str, chunk: Any) -> None:
        if not chunk:
            return
        with self._lock:
            chunks = self._chunks[stream]
            chunks.append(chunk)
            self._memory += sys.getsizeof(chunk)
            self._sizes[stream] += len(chunk)
            excess = self._sizes[stream] - self._max
            while excess > 0 and chunks:
                head = chunks[0]
                self._memory -= sys.getsizeof(head)
                if len(head) <= excess:
                    chunks.pop(0)
                    self._sizes[stream] -= len(head)
                    self._dropped[stream] += len(head)
                    excess -= len(head)
                else:
                    chunks[0] = head[excess:]
                    self._memory += sys.getsizeof(chunks[0])
                    self._sizes[stream] -= excess
                    self._dropped[stream] += excess
                    excess = 0

    def memory_bytes(self) -> int:
        """Memory held by the retained output, not its length: text beyond
        Latin-1 takes two or four bytes per character."""
        with self._lock:
            return self._memory

    def _content_locked(self, stream: str) -> Any:
        chunks = self._chunks[stream]
        if not chunks:
            return self._empty
        return _join_chunks(chunks)

    def content(self, stream: str) -> Any:
        """The full retained content of one stream."""
        with self._lock:
            return self._content_locked(stream)

    def snapshot(self, stream: str) -> tuple[Any, int]:
        """One stream's content and its absolute end cursor, atomically.

        The two values belong together: reading the content and the
        total in separate calls lets output written in between appear
        in the content while its cursor stays behind, so a later
        delta read would deliver that output a second time.
        """
        with self._lock:
            full = self._content_locked(stream)
            return full, self._dropped[stream] + len(full)

    def total(self, stream: str) -> int:
        """Absolute length ever appended to one stream (incl. dropped)."""
        with self._lock:
            return self._dropped[stream] + self._sizes[stream]

    def dropped(self, stream: str) -> int:
        with self._lock:
            return self._dropped[stream]

    def delta(self, stream: str, cursor: int) -> tuple[Any, int, bool]:
        """Content past the absolute ``cursor``, the new cursor, and a
        flag telling whether the cursor pointed into dropped content."""
        with self._lock:
            full = self._content_locked(stream)
            total = self._dropped[stream] + len(full)
            start = int(cursor) - self._dropped[stream]
            truncated = start < 0
            if truncated:
                start = 0
            return full[start:], total, truncated


def _join_chunks(chunks: list[Any]) -> Any:
    first = chunks[0]
    if isinstance(first, (bytes, bytearray)):
        return b"".join(bytes(chunk) for chunk in chunks)
    return "".join(str(chunk) for chunk in chunks)


def with_dropped_notice(content: Any, dropped: int) -> Any:
    """Prepend an omission notice when capture dropped earlier output.

    The buffer cap drops the oldest content of an over-long stream;
    presenting the retained suffix as if it were the complete output
    would silently mislead the caller, so any result built from the
    buffer (a foreground ``CompletedProcess``, a timeout/interrupt
    partial, an auto-slice snapshot) carries this explicit notice
    instead.  The notice is plain ASCII so it survives decoding with
    whatever encoding the stream itself uses.  Background polls do
    not need it: they report their own ``*_truncated`` flags.
    """
    if not dropped or int(dropped) <= 0:
        return content
    notice = f"[output truncated: {int(dropped)} earlier characters omitted]\n"
    if isinstance(content, (bytes, bytearray)):
        return notice.encode("ascii") + bytes(content)
    if isinstance(content, str):
        return notice + content
    return notice + str(content or "")


def _translate_newlines(text: str, held_cr: bool, *, final: bool) -> tuple[str, bool]:
    """Universal-newline translation, safe across chunk boundaries.

    Mirrors what ``io.TextIOWrapper`` with ``newline=None`` does: CRLF
    and lone CR both become LF.  A CR at the very end of a chunk is
    held back until the next chunk shows whether an LF follows.
    """
    if held_cr:
        text = "\r" + text
        held_cr = False
    if not final and text.endswith("\r"):
        held_cr = True
        text = text[:-1]
    return text.replace("\r\n", "\n").replace("\r", "\n"), held_cr


def _pump_stream(
    stream: Any,
    buffer: ExecOutputBuffer,
    stream_name: str,
    text_spec: Optional[tuple[str, str]],
    errors_sink: list[BaseException],
) -> None:
    """Drain one child stream into ``buffer`` until EOF (reader thread).

    The pipe is always read in binary with ``read1``, so each OS-level
    read is delivered as soon as it lands (a text wrapper's ``read(n)``
    would block until ``n`` characters arrive or EOF, which hides
    progress until exit).  In text mode the bytes are decoded here
    with an incremental decoder plus universal-newline translation,
    reproducing exactly what ``subprocess.run(text=True)`` returns.
    A decode failure is recorded in ``errors_sink`` for the waiter to
    re-raise, mirroring how ``communicate()`` surfaces it.
    """
    try:
        decoder: Optional[Any] = None
        held_cr = False
        if text_spec is not None:
            encoding, errors = text_spec
            decoder = codecs.getincrementaldecoder(encoding)(errors)
        read = getattr(stream, "read1", None) or stream.read
        while True:
            chunk = read(8192)
            if not chunk:
                break
            if decoder is None:
                buffer.append(stream_name, chunk)
                continue
            text, held_cr = _translate_newlines(
                decoder.decode(chunk), held_cr, final=False
            )
            if text:
                buffer.append(stream_name, text)
        if decoder is not None:
            tail, held_cr = _translate_newlines(
                decoder.decode(b"", True), held_cr, final=True
            )
            if tail:
                buffer.append(stream_name, tail)
    except (OSError, ValueError):
        pass
    except Exception as exc:  # decode errors surface via the waiter
        errors_sink.append(exc)


class StreamedProcess:
    """A Popen child whose output is captured incrementally.

    Reader threads drain stdout/stderr into an :class:`ExecOutputBuffer`
    as the child produces it, so a waiter can observe progress, and a
    still-running process can be handed to the background registry
    without losing anything it has printed so far.
    """

    def __init__(
        self,
        proc: subprocess.Popen,
        buffer: ExecOutputBuffer,
        text_spec: Optional[tuple[str, str]] = None,
    ) -> None:
        self.proc = proc
        self.buffer = buffer
        # Recorded now, while the main process is alive, so its
        # descendants can still be stopped after it exits (see
        # _record_process_group).
        self.process_group: Optional[int] = _record_process_group(proc)
        self._errors: list[BaseException] = []
        self._readers: list[threading.Thread] = []
        self._readers_by_stream: dict[str, threading.Thread] = {}
        for stream_name in ("stdout", "stderr"):
            stream = getattr(proc, stream_name, None)
            if stream is None:
                continue
            thread = threading.Thread(
                target=_pump_stream,
                args=(stream, buffer, stream_name, text_spec, self._errors),
                name=f"uagent-exec-{stream_name}-{proc.pid}",
                daemon=True,
            )
            thread.start()
            self._readers.append(thread)
            self._readers_by_stream[stream_name] = thread

    @property
    def error(self) -> Optional[BaseException]:
        """The first reader failure (e.g. a decode error), if any."""
        return self._errors[0] if self._errors else None

    @property
    def args(self) -> Any:
        return self.proc.args

    @property
    def pid(self) -> int:
        return self.proc.pid

    def stream_at_eof(self, stream_name: str) -> bool:
        """Whether one stream's reader has drained its pipe to EOF.

        The main process exiting is not EOF: a descendant that
        inherited the pipe can still write to it, and the reader
        thread stays alive until that pipe closes.  A stream with
        no reader (no pipe was captured) is at EOF from the start.
        """
        thread = self._readers_by_stream.get(stream_name)
        return thread is None or not thread.is_alive()

    def descendants_may_be_alive(self) -> bool:
        """Whether a descendant may still run after the main exit.

        True while a reader thread is still draining (a descendant
        holds an output pipe open) or, on POSIX, while the recorded
        process group still has a running member.  A group whose
        only remaining members are zombies does not count: the
        descendants have exited, and keeping the entry for them
        would retain it (and its capture buffers) indefinitely on
        hosts whose init does not reap orphans.  The background
        registry uses this to keep cleanup ownership of the group:
        an entry pruned while a descendant lives would leave that
        descendant with no way to be stopped.
        """
        if not self.stream_at_eof("stdout") or not self.stream_at_eof("stderr"):
            return True
        if os.name == "nt" or self.process_group is None:
            return False
        if self.process_group == os.getpgrp():
            return False
        live = _process_group_live_state(self.process_group)
        if live is not None:
            return live
        try:
            os.killpg(self.process_group, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False
        return True

    @property
    def returncode(self) -> Optional[int]:
        return self.proc.poll()

    def poll(self) -> Optional[int]:
        return self.proc.poll()

    def output(self) -> tuple[Any, Any]:
        """The (stdout, stderr) captured so far, in stream-native type.

        A stream whose captured content exceeded the buffer cap
        carries the dropped-output notice (see
        :func:`with_dropped_notice`), so a caller receiving this as
        a final result never mistakes the retained suffix for the
        complete output.
        """
        return (
            with_dropped_notice(
                self.buffer.content("stdout"), self.buffer.dropped("stdout")
            ),
            with_dropped_notice(
                self.buffer.content("stderr"), self.buffer.dropped("stderr")
            ),
        )

    def snapshot(self) -> tuple[tuple[Any, int], tuple[Any, int]]:
        """Both streams' (content, end cursor) pairs.

        Each pair is taken atomically per stream (see
        :meth:`ExecOutputBuffer.snapshot`), so content and cursor
        always describe the same bytes.
        """
        return self.buffer.snapshot("stdout"), self.buffer.snapshot("stderr")

    def wait_slice(self, seconds: float) -> bool:
        """Wait up to ``seconds`` for exit; True once the child has
        exited and its remaining output has been drained.

        Process exit alone is not completion: a descendant can keep
        the child's stdout/stderr pipes open after the child exits,
        and the reader threads are still draining that output.  Only
        the time left in this slice is spent waiting for the readers,
        so the foreground loop keeps checking its deadline, interrupt
        flag and slice limit while the drain continues instead of
        reporting a premature, incomplete result.
        """
        deadline = time.monotonic() + max(0.0, float(seconds))
        try:
            self.proc.wait(timeout=max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            return False
        return self._join_readers_until(deadline)

    def wait_until_finished(self) -> Optional[int]:
        self.proc.wait()
        # Completion is decided by the main process exiting, not by
        # pipe EOF: a descendant can inherit the pipes and hold them
        # open indefinitely after the child exits, and joining the
        # readers until EOF would keep a background entry "running"
        # forever -- no completion, no notice, and its slot never
        # freed.  Give the readers a short grace period to drain
        # what the child already wrote, then finish regardless.
        # The reader threads keep running afterwards, so output a
        # descendant writes later still lands in the buffer, where
        # exec_poll can pick it up.
        self._join_readers_until(time.monotonic() + 2.0)
        return self.proc.returncode

    def _join_readers(self, timeout: float = 5.0) -> bool:
        for thread in self._readers:
            thread.join(timeout=timeout)
        return not any(thread.is_alive() for thread in self._readers)

    def _join_readers_until(self, deadline: float) -> bool:
        for thread in self._readers:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            thread.join(timeout=remaining)
        return not any(thread.is_alive() for thread in self._readers)

    def terminate_tree(self) -> None:
        """Kill the whole process tree and drain whatever it printed."""
        _kill_recorded_group(self.process_group, self.proc)
        self._join_readers()

    def terminate_descendants(self) -> None:
        """Kill the recorded process group after the main exit.

        The main process has already finished, so there is nothing
        to reap beyond what ``_kill_recorded_group`` does, but a
        descendant in the recorded group (e.g. one holding the
        output pipes) can still be stopped.  Reader threads are
        joined so output written up to the kill is drained.

        On POSIX the kill is sent only while a descendant may still
        be alive: once the recorded group is gone, cleanup ownership
        is retired (the recorded group is forgotten) instead of
        signalling a numeric group id that may since have been
        reused by an unrelated process group.
        """
        if os.name != "nt" and not self.descendants_may_be_alive():
            self.process_group = None
            return
        _kill_recorded_group(self.process_group, self.proc)
        self._join_readers()


def _prepare_popen_kwargs(
    run_kwargs: dict[str, Any],
) -> tuple[dict[str, Any], Optional[tuple[str, str]]]:
    """Split ``subprocess.run()``-style kwargs for a streamed start.

    Returns the Popen kwargs plus the text spec: the child is always
    spawned with binary pipes so the reader threads can deliver
    output incrementally, and the spec's (encoding, errors) tells
    them how to decode — or None in binary mode.
    """
    kwargs = dict(run_kwargs)
    text_mode = bool(
        kwargs.pop("text", False) or kwargs.pop("universal_newlines", False)
    )
    text_spec: Optional[tuple[str, str]] = None
    if text_mode:
        encoding = kwargs.pop("encoding", None) or locale.getpreferredencoding(False)
        errors = kwargs.pop("errors", None) or "strict"
        text_spec = (str(encoding), str(errors))
    if kwargs.pop("capture_output", False):
        # capture_output is a subprocess.run() convenience; Popen wants
        # the explicit pipes (same translation run() performs).
        if "stdout" in kwargs or "stderr" in kwargs:
            raise ValueError
        kwargs["stdout"] = subprocess.PIPE
        kwargs["stderr"] = subprocess.PIPE
    if os.name != "nt":
        # Own session => own process group, so _terminate_process_tree
        # can kill the whole command tree with killpg without ever
        # endangering this process.  (Windows callers already pass
        # CREATE_NEW_PROCESS_GROUP.)
        kwargs.setdefault("start_new_session", True)
    return kwargs, text_spec


def start_streamed(**run_kwargs: Any) -> StreamedProcess:
    """Start a child with incrementally captured output; do not wait.

    Accepts the same keyword arguments as ``subprocess.run()`` minus
    ``timeout``/``check`` (waiting is the caller's job here).
    """
    kwargs, text_spec = _prepare_popen_kwargs(run_kwargs)
    buffer = ExecOutputBuffer(empty="" if text_spec is not None else b"")
    proc = subprocess.Popen(**kwargs)
    return StreamedProcess(proc, buffer, text_spec=text_spec)


def run_streamed_foreground(
    streamed: StreamedProcess,
    *,
    timeout: Optional[float] = None,
    on_progress: Optional[Callable[[str, Any], None]] = None,
) -> subprocess.CompletedProcess:
    """Foreground-wait a started process (see :func:`run_interruptible`).

    Used directly by callers resuming a wait after an auto-slice they
    could not hand to the background registry.
    """
    return _wait_foreground(
        streamed, timeout=timeout, check=False, on_progress=on_progress
    )


def _wait_foreground(
    streamed: StreamedProcess,
    *,
    timeout: Optional[float],
    check: bool,
    on_progress: Optional[Callable[[str, Any], None]],
    slice_ms: Optional[float] = None,
) -> subprocess.CompletedProcess:
    deadline = None if timeout is None else time.monotonic() + float(timeout)
    slice_deadline = None
    if slice_ms is not None and float(slice_ms) > 0:
        slice_deadline = time.monotonic() + float(slice_ms) / 1000.0
    cursors = {"stdout": 0, "stderr": 0}

    def _deliver_progress() -> None:
        if on_progress is None:
            return
        for stream_name in ("stdout", "stderr"):
            chunk, cursor, _dropped = streamed.buffer.delta(
                stream_name, cursors[stream_name]
            )
            cursors[stream_name] = cursor
            if chunk:
                try:
                    on_progress(stream_name, chunk)
                except Exception:
                    # Display must never disturb execution.
                    pass

    while True:
        slice_timeout = 0.2
        if deadline is not None:
            slice_timeout = min(slice_timeout, max(0.0, deadline - time.monotonic()))
        if streamed.wait_slice(slice_timeout):
            break
        if streamed.error is not None:
            streamed.terminate_tree()
            raise streamed.error
        _deliver_progress()
        if _interrupt_requested():
            streamed.terminate_tree()
            out, err = streamed.output()
            raise SubprocessInterrupted(output=out, stderr=err)
        now = time.monotonic()
        if deadline is not None and now >= deadline:
            streamed.terminate_tree()
            out, err = streamed.output()
            raise subprocess.TimeoutExpired(
                streamed.args, float(timeout or 0.0), output=out, stderr=err
            ) from None
        if slice_deadline is not None and now >= slice_deadline:
            _deliver_progress()
            raise ExecSliced(streamed, deadline=deadline)
    if streamed.error is not None:
        raise streamed.error
    _deliver_progress()
    out, err = streamed.output()
    result = subprocess.CompletedProcess(
        streamed.args, streamed.proc.returncode, out, err
    )
    if check:
        result.check_returncode()
    return result


def run_interruptible(**run_kwargs: Any) -> subprocess.CompletedProcess:
    """``subprocess.run()`` that also honours the user interrupt flag.

    Command execution used to be released by KeyboardInterrupt reaching
    the wait on the main thread; rounds now run on worker threads that
    never see it, and the Windows exec tools deliberately start their
    children in a separate process group, so the console signal does
    not reach them either.  Poll the child in short slices instead:
    when an interrupt is requested, terminate the child's whole
    process tree and raise SubprocessInterrupted so the caller can
    return its interrupted result.  Timeout handling matches
    subprocess.run(): the tree is terminated and TimeoutExpired is
    raised with the output collected.

    Output is captured incrementally by reader threads (see
    :class:`StreamedProcess`).  Two extra keyword arguments steer
    that, and are consumed here rather than passed to Popen:

    - ``on_progress(stream, chunk)``: called with each new piece of
      output while waiting.  Exceptions from the callback are ignored.
    - ``slice_ms``: when the process is still running after this many
      milliseconds, raise :class:`ExecSliced` instead of waiting on,
      leaving the process alive for the background registry.
    """
    timeout = run_kwargs.pop("timeout", None)
    check = bool(run_kwargs.pop("check", False))
    on_progress = run_kwargs.pop("on_progress", None)
    slice_ms = run_kwargs.pop("slice_ms", None)
    streamed = start_streamed(**run_kwargs)
    return _wait_foreground(
        streamed,
        timeout=timeout,
        check=check,
        on_progress=on_progress,
        slice_ms=slice_ms,
    )


@dataclass(frozen=True)
class ExecDecision:
    allowed: bool
    reason: str
    require_confirm: bool = False
    confirm_message: str = ""


def _is_windows() -> bool:
    return os.name == "nt"


def _normalize_cmd(cmd: str) -> str:
    return re.sub(r"\s+", " ", (cmd or "").strip()).lower()


_WIN_BLOCK = [
    r"\bformat\b",
    r"\bshutdown\b",
    r"\breboot\b",
    r"\breg\s+(add|delete)\b",
    r"\bbcdedit\b",
    r"\bvssadmin\b",
    r"\bwmic\b",
    r"\bsc\s+(create|delete|config|start|stop)\b",
    r"\bnet\s+user\b",
    r"\bnet\s+localgroup\b",
    r"\bnet\s+share\b",
    r"\bicacls\b",
    r"\btakeown\b",
    r"\bdel\b.*\s/\s*s\b",
    r"\bdel\b.*\s/\s*q\b",
    r"\brmdir\b.*\s/\s*s\b",
    r"\brd\b.*\s/\s*s\b",
]

_POSIX_BLOCK = [
    r"\brm\b\s+.*-rf\b",
    r"\bmkfs\b",
    r"\bshutdown\b",
    r"\breboot\b",
    r"\bsystemctl\b\s+(stop|disable|mask)\b",
]

_CONFIRM_PATTERNS = [
    r"\bcurl\b",
    r"\bwget\b",
    r"\binvoke-webrequest\b",
    r"\biwr\b",
    r"\birm\b",
    r"\bpowershell\b.*-enc\b",
    r"\bpwsh\b.*-enc\b",
    r"\bcertutil\b.*-urlcache\b",
    r"\bbitsadmin\b",
]

_META_CONFIRM = [
    r"\|\|",
    r"\|",
    r">>",
    r">",
]


def decide_cmd_exec(
    command: str, *, require_confirm_for_shell_metachar: bool = True
) -> ExecDecision:
    cmd_norm = _normalize_cmd(command)
    if not cmd_norm:
        return ExecDecision(False, _("err.empty_command", default="empty command"))

    block_list = _WIN_BLOCK if _is_windows() else _POSIX_BLOCK
    for pat in block_list:
        if re.search(pat, cmd_norm):
            return ExecDecision(
                False,
                _("err.blocked_by_rule", default="blocked by rule: {pattern}").format(
                    pattern=pat
                ),
            )

    for pat in _CONFIRM_PATTERNS:
        if re.search(pat, cmd_norm):
            msg = _(
                "confirm.risky_command",
                default=(
                    "A potentially high-risk command pattern was detected.\n"
                    "command: {command}\n"
                    "Reply with y to proceed, or c to cancel."
                ),
            ).format(command=command)
            return ExecDecision(
                True,
                f"risky pattern (confirm): {pat}",
                require_confirm=True,
                confirm_message=msg,
            )

    if require_confirm_for_shell_metachar:
        for token_pat in _META_CONFIRM:
            if re.search(token_pat, command):
                msg = _(
                    "confirm.shell_metachar",
                    default=(
                        "Shell chaining/redirection operators were detected.\n"
                        "command: {command}\n"
                        "Reply with y to proceed, or c to cancel."
                    ),
                ).format(command=command)
                return ExecDecision(
                    True,
                    f"shell metachar (confirm): {token_pat}",
                    require_confirm=True,
                    confirm_message=msg,
                )

    return ExecDecision(True, _("msg.allowed", default="allowed"))


def _human_ask_confirm(message: str) -> Optional[str]:
    """Return None only when the common host confirmation approves."""
    from .tool_confirmation import active_tool_name, confirm_operation

    tool_name = active_tool_name() or "cmd_exec"
    if confirm_operation(message, tool_name=tool_name):
        return None
    return _("err.blocked_rejected", default="user rejected")


def confirm_if_needed(decision: ExecDecision) -> Optional[str]:
    """Return error string when not confirmed; None when ok."""
    if not decision.require_confirm:
        return None

    return _human_ask_confirm(decision.confirm_message)
