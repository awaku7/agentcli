"""Background registry for long-running exec-tool processes.

A foreground exec that outlives its slice — or one started with
``background: true`` — is registered here.  A monitor thread waits for
the process to finish, keeps its captured output for ``exec_poll``
deltas, and posts exactly one completion notice to the host event
queue (the ``exec_job_notice`` kind, mirroring how sub-agent jobs
post ``sub_agent_job_notice``).  The host hands that notice to the
LLM at the next round boundary — see
:func:`claim_notice_llm_delivery` — unless ``exec_poll`` already
delivered the terminal state.  Entries live for the process lifetime
only: anything still running at exit is killed, and nothing is
persisted.

The generation-cancel (Esc) path never touches this registry: the
foreground wait in :mod:`safe_exec_ops` is the only place the user
interrupt flag is consulted, and background monitors do not read it.
A background exec stops only via ``exec_kill`` or at process exit.
"""

from __future__ import annotations

import atexit
import codecs
import itertools
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from .i18n_helper import make_tool_translator
from .safe_exec_ops import (
    ExecSliced,
    StreamedProcess,
    run_interruptible,
    run_streamed_foreground,
    start_streamed,
    with_dropped_notice,
)

_ = make_tool_translator(__file__)

MAX_RUNNING_EXECS = 4
_MAX_FINISHED_KEPT = 32
# Output kept for all finished entries together. One entry can hold several
# MB, so the count alone does not bound memory.
_MAX_FINISHED_BYTES = 32 * 1024 * 1024

_REGISTRY_LOCK = threading.Lock()
_REGISTRY: dict[str, "BackgroundExec"] = {}
_COUNTER = itertools.count(1)
# Slots reserved by start_background() between the capacity check and
# the process spawn, so a request that will be rejected for capacity
# never launches its subprocess (not even briefly).
_RESERVED_SLOTS = 0
# Takes completion notices instead of the event queue, for hosts without an
# event loop of their own (a Web room worker).
_NOTICE_HANDLER: Optional[Callable[[dict[str, Any]], None]] = None


# Hosts that run several conversations bind a sink around each turn. Its
# commands report to it, also when they end after the turn. A sink has
# ``started(exec_id, tool, label)`` and ``finished(notice)``.
_NOTICE_SINK: ContextVar[Any] = ContextVar("uagent_exec_notice_sink", default=None)


@contextmanager
def bind_notice_sink(sink: Any) -> Iterator[None]:
    token = _NOTICE_SINK.set(sink)
    try:
        yield
    finally:
        _NOTICE_SINK.reset(token)


def current_notice_sink() -> Any:
    return _NOTICE_SINK.get()


def set_notice_handler(handler: Optional[Callable[[dict[str, Any]], None]]) -> None:
    global _NOTICE_HANDLER
    _NOTICE_HANDLER = handler


class ExecCapacityError(Exception):
    """Raised when MAX_RUNNING_EXECS background processes already run."""


def _capacity_error() -> ExecCapacityError:
    return ExecCapacityError(
        _(
            "err.capacity",
            default="too many background commands already running (max %(max)s)",
        )
        % {"max": MAX_RUNNING_EXECS}
    )


@dataclass
class BackgroundExec:
    exec_id: str
    tool: str
    label: str
    streamed: StreamedProcess
    started_monotonic: float
    # Session that started the command, captured at registration time
    # from the injected callbacks (room-bound turns swap the callback
    # session id, so this is the owning session, not whichever session
    # happens to be active when the command finishes).  The host uses
    # it to route the completion notice back to that session instead
    # of delivering it to a different conversation.  None when the
    # host never bound a session (tests, embedded use).
    session_id: Optional[str] = None
    # Process group recorded when the exec started, so descendants
    # can be stopped even after the main process exits and the entry
    # is finished (see StreamedProcess.process_group).
    process_group: Optional[int] = None
    # Where to report the end instead of the host's queue or handler.
    notice_sink: Any = field(default=None, repr=False, compare=False)
    status: str = "running"  # running | finished | killed
    finished_monotonic: Optional[float] = None
    returncode: Optional[int] = None
    stdout_cursor: int = 0
    stderr_cursor: int = 0
    notice_sent: bool = False
    # Set when an exec_poll snapshot delivers the terminal state
    # (status/returncode); combined with "no unread output" it makes
    # the completion notice a duplicate for the LLM.
    terminal_delivered: bool = False
    # Set when the host claims the completion notice for LLM delivery,
    # so the notice reaches the model exactly once.
    llm_notice_claimed: bool = False
    on_finish: Optional[Callable[[], None]] = None
    # Decoder for binary-mode streams (e.g. cmd_exec_json captures
    # bytes and decodes with the command's selected encoding, the way
    # its foreground path does).  Text-mode streams already yield str
    # and never need it.  exec_poll must go through this so polled
    # output matches what the foreground path would have returned,
    # instead of str(bytes) byte-repr text.
    output_decode: Optional[Callable[[Any], str]] = None
    # Selected encoding for binary-mode streams.  When set, poll
    # deltas are decoded with a per-stream incremental decoder (see
    # decode_stream), so a multibyte character split across two polls
    # survives instead of becoming two replacement characters.
    output_encoding: Optional[str] = None
    # For an auto-sliced entry only: the (stdout, stderr) snapshot
    # taken atomically with the poll cursors above at handoff time.
    # The initial running response is built from this snapshot, not
    # from a later live read -- output written between the handoff and
    # that response belongs to the cursors, so exec_poll delivers it
    # exactly once instead of the response and the poll both showing
    # it.  Explicitly background-started entries have no snapshot;
    # their initial response is a live peek and exec_poll remains
    # the delivery of those bytes.
    sliced_output: Optional[tuple[Any, Any]] = None
    _decoders: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)
    finished_event: threading.Event = field(default_factory=threading.Event)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def decode_output(self, value: Any) -> str:
        """Return one stream's captured content as text."""
        if isinstance(value, str):
            return value
        if isinstance(value, (bytes, bytearray)):
            if self.output_decode is not None:
                return self.output_decode(value)
            return bytes(value).decode("utf-8", errors="replace")
        return str(value or "")

    def decode_stream(
        self,
        stream: str,
        value: Any,
        *,
        final: bool = False,
        truncated: bool = False,
    ) -> str:
        """Decode one poll delta of ``stream``, preserving split chars.

        Binary deltas must not be decoded independently: a multibyte
        character can be split across two polls, and decoding each
        half on its own turns a valid character into replacement
        characters.  A per-stream incremental decoder retains the
        incomplete trailing bytes until the next delta and flushes
        them (as a replacement for genuinely incomplete output) when
        ``final`` is set once the stream reaches EOF.  Text-mode values are already
        str and pass through.  Callers must hold ``self.lock`` (or
        otherwise guarantee no concurrent poll of this entry).

        With no selected encoding, a caller-supplied stateless
        ``output_decode`` cannot preserve split sequences and is used
        as-is; without either, UTF-8 is assumed, matching
        :meth:`decode_output`'s fallback.
        """
        if isinstance(value, str):
            return value
        if not isinstance(value, (bytes, bytearray)):
            return str(value or "")
        if truncated:
            # Bytes were dropped, so the retained decoder state no
            # longer lines up with the stream; start that stream over.
            self._decoders.pop(stream, None)
        encoding = self.output_encoding
        if encoding is None and self.output_decode is None:
            encoding = "utf-8"
        if encoding is None:
            return self.decode_output(value)
        decoder = self._decoders.get(stream)
        if decoder is None:
            try:
                decoder = codecs.getincrementaldecoder(encoding)(errors="replace")
            except (LookupError, ValueError):
                return self.decode_output(value)
            self._decoders[stream] = decoder
        text = decoder.decode(bytes(value), final)
        if final:
            # The stream is finished; a later poll must not reuse a
            # decoder that has already been flushed.
            self._decoders.pop(stream, None)
        return text

    def running_output(self) -> tuple[Any, Any]:
        """Output for the initial running response of this entry.

        An auto-sliced entry returns its handoff snapshot (the bytes
        its poll cursors have already passed); any other entry returns
        the live captured output as a peek.
        """
        if self.sliced_output is not None:
            return self.sliced_output
        return self.streamed.output()

    def output_memory(self) -> int:
        """Bytes of memory held by this entry's captured output."""
        snapshot = self.sliced_output or ()
        return self.streamed.buffer.memory_bytes() + sum(
            sys.getsizeof(part) for part in snapshot
        )

    @property
    def running(self) -> bool:
        return self.status == "running"

    def elapsed_sec(self) -> float:
        return max(0.0, time.monotonic() - self.started_monotonic)

    def unread_output(self) -> bool:
        """Whether output exists that no exec_poll has delivered yet."""
        return self.stdout_cursor < self.streamed.buffer.total(
            "stdout"
        ) or self.stderr_cursor < self.streamed.buffer.total("stderr")


def progress_settings() -> tuple[bool, Optional[int]]:
    """The (enabled, slice_ms) pair from the injected host callbacks.

    When exec progress is disabled, slice_ms is None and callers must
    behave exactly as the pre-progress exec tools did.
    """
    try:
        from .context import get_callbacks

        cb = get_callbacks()
        enabled = bool(getattr(cb, "exec_progress_enabled", True))
        slice_ms = int(getattr(cb, "exec_slice_ms", 15_000)) if enabled else None
        if (
            slice_ms is not None
            and _NOTICE_HANDLER is None
            and str(getattr(cb, "frontend", "") or "") in ("web", "a2a")
        ):
            # Without a notice handler (pooled Web workers have one), these
            # hosts have no loop consuming exec_job_notice from the event
            # queue, so nobody would hear about the end of an auto-sliced
            # command.  A2A turns do hear about it through their notice
            # sink, but a run answers once and then ends, so it is better
            # to wait for the result there.  Keep streaming display, but
            # wait in the foreground until the command finishes or its own
            # timeout applies.  An explicit background start is unaffected.
            slice_ms = None
        return enabled, slice_ms
    except Exception:
        return True, 15_000


def make_progress_sink(tool: str) -> Optional[Callable[[str, Any], None]]:
    """Display sink for a foreground exec's streaming output.

    Returns None when the display layer is unavailable; progress
    display is best-effort and must never affect execution.
    """
    try:
        from ._trace import make_exec_progress_sink

        return make_exec_progress_sink(tool)
    except Exception:
        return None


def running_count() -> int:
    with _REGISTRY_LOCK:
        return sum(1 for entry in _REGISTRY.values() if entry.status == "running")


def has_capacity() -> bool:
    return running_count() < MAX_RUNNING_EXECS


def _reserve_slot() -> None:
    """Reserve one background slot before a process is spawned.

    Raises :class:`ExecCapacityError` when the running entries plus
    the already-reserved slots reach the cap.
    """
    global _RESERVED_SLOTS
    with _REGISTRY_LOCK:
        running = sum(1 for entry in _REGISTRY.values() if entry.status == "running")
        if running + _RESERVED_SLOTS >= MAX_RUNNING_EXECS:
            raise _capacity_error()
        _RESERVED_SLOTS += 1


def _release_slot() -> None:
    global _RESERVED_SLOTS
    with _REGISTRY_LOCK:
        _RESERVED_SLOTS = max(0, _RESERVED_SLOTS - 1)


def list_exec_ids() -> list[str]:
    with _REGISTRY_LOCK:
        return list(_REGISTRY)


def get_exec(exec_id: str) -> Optional[BackgroundExec]:
    with _REGISTRY_LOCK:
        return _REGISTRY.get(str(exec_id or ""))


def _current_session_id() -> Optional[str]:
    """Session id bound to the calling turn, if the host injected one.

    Room-bound turns swap the callback session id for the room's, so
    this names the session that actually started a command.
    """
    try:
        from .context import get_callbacks

        session_id = getattr(get_callbacks(), "session_id", None)
    except Exception:
        return None
    if isinstance(session_id, str) and session_id:
        return session_id
    return None


def register(
    streamed: StreamedProcess,
    *,
    tool: str,
    label: str,
    on_finish: Optional[Callable[[], None]] = None,
    stdout_cursor: int = 0,
    stderr_cursor: int = 0,
    output_decode: Optional[Callable[[Any], str]] = None,
    output_encoding: Optional[str] = None,
    sliced_output: Optional[tuple[Any, Any]] = None,
    _reserved: bool = False,
) -> BackgroundExec:
    """Take ownership of a running process and monitor it to the end.

    Raises :class:`ExecCapacityError` when the running cap is reached;
    the caller still owns the process in that case.  With
    ``_reserved=True`` the caller already holds a slot reservation
    (see :func:`start_background`), which this registration consumes
    instead of checking the cap again.
    """
    global _RESERVED_SLOTS
    with _REGISTRY_LOCK:
        if not _reserved:
            running = sum(
                1 for entry in _REGISTRY.values() if entry.status == "running"
            )
            if running + _RESERVED_SLOTS >= MAX_RUNNING_EXECS:
                raise _capacity_error()
        exec_id = f"exec-{next(_COUNTER)}"
        entry = BackgroundExec(
            exec_id=exec_id,
            tool=tool,
            label=label,
            streamed=streamed,
            started_monotonic=time.monotonic(),
            session_id=_current_session_id(),
            process_group=getattr(streamed, "process_group", None),
            notice_sink=current_notice_sink(),
            on_finish=on_finish,
            stdout_cursor=int(stdout_cursor),
            stderr_cursor=int(stderr_cursor),
            output_decode=output_decode,
            output_encoding=output_encoding,
            sliced_output=sliced_output,
        )
        if _reserved:
            # Consume the reservation at the moment the entry takes
            # over the slot, so a failure above leaves it held.
            _RESERVED_SLOTS = max(0, _RESERVED_SLOTS - 1)
        _REGISTRY[exec_id] = entry
        _prune_finished_locked()
    if entry.notice_sink is not None:
        entry.notice_sink.started(exec_id, tool, label)
    monitor = threading.Thread(
        target=_monitor,
        args=(entry,),
        name=f"uagent-exec-monitor-{exec_id}",
        daemon=True,
    )
    monitor.start()
    return entry


def _prune_finished_locked() -> None:
    # Only entries whose monitor is done; the longest finished go first, so a
    # long command is not dropped the moment it ends.
    finished = sorted(
        (e for e in _REGISTRY.values() if e.finished_monotonic is not None),
        key=lambda e: e.finished_monotonic or 0.0,
    )
    excess = len(finished) - _MAX_FINISHED_KEPT
    memory = sum(entry.output_memory() for entry in finished)
    # The latest result is always kept.
    for entry in finished[:-1]:
        if excess <= 0 and memory <= _MAX_FINISHED_BYTES:
            break
        check = getattr(entry.streamed, "descendants_may_be_alive", None)
        if callable(check):
            try:
                if check():
                    # A descendant may still run in the recorded
                    # process group; pruning now would drop the only
                    # handle exec_kill and host-exit cleanup have for
                    # stopping it.  Keep the entry until its
                    # descendants are gone, even past the kept limit.
                    continue
            except Exception:
                pass
        _REGISTRY.pop(entry.exec_id, None)
        excess -= 1
        memory -= entry.output_memory()


def start_background(
    run_kwargs: dict[str, Any],
    *,
    tool: str,
    label: str,
    on_finish: Optional[Callable[[], None]] = None,
    output_decode: Optional[Callable[[Any], str]] = None,
    output_encoding: Optional[str] = None,
) -> BackgroundExec:
    """Start a process straight into the background registry.

    ``run_kwargs`` are Popen arguments (no ``timeout``: a background
    exec runs until it finishes, is killed, or the host exits).

    Capacity is reserved *before* the process is spawned: when the
    registry is full, :class:`ExecCapacityError` is raised without the
    command ever executing, so a rejected request has no side effects.
    """
    _reserve_slot()
    try:
        streamed = start_streamed(**run_kwargs)
    except BaseException:
        _release_slot()
        raise
    try:
        return register(
            streamed,
            tool=tool,
            label=label,
            on_finish=on_finish,
            output_decode=output_decode,
            output_encoding=output_encoding,
            _reserved=True,
        )
    except BaseException:
        _release_slot()
        streamed.terminate_tree()
        raise


def run_foreground(
    run_kwargs: dict[str, Any],
    *,
    tool: str,
    label: str,
    on_progress: Optional[Callable[[str, Any], None]] = None,
    slice_ms: Optional[float] = None,
    on_finish: Optional[Callable[[], None]] = None,
    runner: Optional[Callable[..., Any]] = None,
    output_decode: Optional[Callable[[Any], str]] = None,
    output_encoding: Optional[str] = None,
) -> Any:
    """Run a command in the foreground, with auto-slice to background.

    Returns a ``subprocess.CompletedProcess`` for a call that finished
    (or a :class:`BackgroundExec` when the slice elapsed first and the
    process moved to the background).  Timeout and interrupt keep the
    semantics of :func:`safe_exec_ops.run_interruptible` and propagate
    as its exceptions.  When the registry is full at slice time, the
    wait simply continues in the foreground for the time remaining.

    ``runner`` overrides the wait entry point (the exec tools pass
    their module-level ``run_interruptible`` so existing test doubles
    keep working); it must accept ``on_progress``/``slice_ms`` keyword
    arguments like the real one.
    """
    wait = runner if runner is not None else run_interruptible
    try:
        return wait(**run_kwargs, on_progress=on_progress, slice_ms=slice_ms)
    except ExecSliced as sliced:
        streamed = sliced.process
        try:
            # Snapshot each stream's content together with its
            # cursor, atomically: output written after this point is
            # beyond the cursors and belongs to the next exec_poll,
            # while the snapshot is what the running response shows.
            (out_snapshot, out_cursor), (err_snapshot, err_cursor) = streamed.snapshot()
            # The snapshot is the one delivery of the bytes before
            # the cursors (later polls start past them, so their
            # truncated flags cannot report a drop that already
            # happened here): mark any buffer drop explicitly, the
            # way foreground results do.  The cursors are buffer
            # totals and stay as they are.
            out_snapshot = with_dropped_notice(
                out_snapshot, streamed.buffer.dropped("stdout")
            )
            err_snapshot = with_dropped_notice(
                err_snapshot, streamed.buffer.dropped("stderr")
            )
            return register(
                streamed,
                tool=tool,
                label=label,
                on_finish=on_finish,
                stdout_cursor=out_cursor,
                stderr_cursor=err_cursor,
                output_decode=output_decode,
                output_encoding=output_encoding,
                sliced_output=(out_snapshot, err_snapshot),
            )
        except ExecCapacityError:
            remaining = None
            if sliced.deadline is not None:
                remaining = max(0.0, sliced.deadline - time.monotonic())
            return run_streamed_foreground(
                streamed, timeout=remaining, on_progress=on_progress
            )


def poll_exec(exec_id: str, wait_ms: int = 0) -> Optional[dict[str, Any]]:
    """Snapshot one entry, advancing its poll cursors to what was read.

    With ``wait_ms`` > 0, wait up to that long for the process to
    finish before snapshotting.  Returns None for an unknown id.
    """
    entry = get_exec(exec_id)
    if entry is None:
        return None
    if entry.status == "running" and wait_ms and int(wait_ms) > 0:
        entry.finished_event.wait(timeout=min(int(wait_ms), 300_000) / 1000.0)
    with entry.lock:
        # Each stream's EOF must be sampled before its delta: a
        # reader that appends the rest of a split character and
        # reaches EOF between the delta and a later EOF check would
        # make this poll flush the decoder on a snapshot that does
        # not yet include those bytes, corrupting the character.
        # Sampling first is safe the other way: an EOF that arrives
        # after the sample only defers the flush to the next poll,
        # whose delta then includes every byte through EOF.
        out_eof = entry.streamed.stream_at_eof("stdout")
        out, out_cursor, out_truncated = entry.streamed.buffer.delta(
            "stdout", entry.stdout_cursor
        )
        err_eof = entry.streamed.stream_at_eof("stderr")
        err, err_cursor, err_truncated = entry.streamed.buffer.delta(
            "stderr", entry.stderr_cursor
        )
        entry.stdout_cursor = out_cursor
        entry.stderr_cursor = err_cursor
        if entry.status != "running":
            entry.terminal_delivered = True
        return {
            "exec_id": entry.exec_id,
            "tool": entry.tool,
            "label": entry.label,
            "running": entry.status == "running",
            "status": entry.status,
            "returncode": entry.returncode,
            # Binary-mode captures are decoded with the entry's
            # selected encoding here, so callers always get text.
            # Per-stream incremental decoding keeps a multibyte
            # character split across two polls intact; a snapshot
            # flushes any incomplete trailing sequence only once
            # that stream reaches EOF.  The entry finishing is not
            # EOF: a descendant that inherited the pipe can still
            # write after the main process exits, so flushing on
            # the terminal status alone would corrupt a character
            # the descendant splits across two later polls.
            "stdout": entry.decode_stream(
                "stdout",
                out,
                final=entry.status != "running" and out_eof,
                truncated=out_truncated,
            ),
            "stderr": entry.decode_stream(
                "stderr",
                err,
                final=entry.status != "running" and err_eof,
                truncated=err_truncated,
            ),
            "stdout_truncated": out_truncated,
            "stderr_truncated": err_truncated,
            "elapsed_sec": round(entry.elapsed_sec(), 3),
        }


def _terminate_descendants(entry: BackgroundExec) -> None:
    """Stop descendants of a finished entry via its recorded group.

    Test doubles and older streamed objects may not provide
    ``terminate_descendants``; fall back to ``terminate_tree`` and
    stay silent when neither is available (e.g. a fake streamed
    object used only for polling).
    """
    streamed = entry.streamed
    # Keep the entry's recorded group in step with the streamed
    # process if it was constructed without one.
    if entry.process_group is None:
        entry.process_group = getattr(streamed, "process_group", None)
    fn = getattr(streamed, "terminate_descendants", None)
    if callable(fn):
        fn()
        return
    fn = getattr(streamed, "terminate_tree", None)
    if callable(fn):
        fn()


def kill_exec(exec_id: str) -> Optional[BackgroundExec]:
    """Stop one background exec's whole process tree.

    For an entry that already finished, the main process is gone
    but a descendant in the recorded process group (e.g. one
    holding the output pipes) is still stopped; the entry's
    status and returncode keep the main process's result.
    """
    entry = get_exec(exec_id)
    if entry is None:
        return None
    with entry.lock:
        if entry.status != "running":
            was_running = False
        else:
            # Mark first: the monitor thread flips "running" to
            # "finished" when the process dies, and a kill must win
            # that race so the entry keeps its "killed" status.
            entry.status = "killed"
            was_running = True
    if not was_running:
        try:
            _terminate_descendants(entry)
        except Exception:
            pass
        return entry
    entry.streamed.terminate_tree()
    with entry.lock:
        entry.returncode = entry.streamed.proc.returncode
    entry.finished_event.set()
    return entry


def kill_all_background() -> None:
    """Kill every background exec, including finished entries'
    descendants (process-exit path)."""
    with _REGISTRY_LOCK:
        entries = list(_REGISTRY.values())
    for entry in entries:
        try:
            if entry.status == "running":
                entry.streamed.terminate_tree()
            else:
                _terminate_descendants(entry)
        except Exception:
            pass


atexit.register(kill_all_background)


def _monitor(entry: BackgroundExec) -> None:
    try:
        entry.streamed.wait_until_finished()
    except Exception:
        pass
    with entry.lock:
        if entry.status == "running":
            entry.status = "finished"
        entry.returncode = entry.streamed.proc.returncode
    with _REGISTRY_LOCK:
        entry.finished_monotonic = time.monotonic()
        _prune_finished_locked()
    entry.finished_event.set()
    if entry.on_finish is not None:
        try:
            entry.on_finish()
        except Exception:
            pass
    _send_completion_notice(entry)


def _send_completion_notice(entry: BackgroundExec) -> None:
    """Post exactly one completion notice to the host event queue.

    Mirrors the sub-agent job notice shape (``{"kind": ..., "notice":
    {...}}``).  Failures are swallowed: a notice must never break the
    exec path.
    """
    with entry.lock:
        if entry.notice_sent:
            return
        entry.notice_sent = True
    try:
        if entry.status == "killed":
            state = "killed"
        elif entry.returncode == 0:
            state = "completed"
        else:
            state = "failed"
        notice = {
            "exec_id": entry.exec_id,
            "tool": entry.tool,
            "label": entry.label,
            "state": state,
            "returncode": entry.returncode,
            "elapsed_sec": round(entry.elapsed_sec(), 3),
            "unread_output": entry.unread_output(),
            "session_id": entry.session_id,
        }
        if entry.notice_sink is not None:
            entry.notice_sink.finished(notice)
            return
        if _NOTICE_HANDLER is not None:
            _NOTICE_HANDLER(notice)
            return
        queue = None
        try:
            from .context import get_callbacks

            queue = get_callbacks().event_queue
        except Exception:
            queue = None
        if queue is None or not callable(getattr(queue, "put", None)):
            try:
                from .. import core

                queue = core.event_queue
            except Exception:
                queue = None
        if queue is not None:
            queue.put({"kind": "exec_job_notice", "notice": notice})
    except Exception:
        pass


def claim_notice_llm_delivery(notice: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Decide whether a completion notice also goes to the LLM.

    The host calls this when it consumes an ``exec_job_notice`` event.
    Returns a refreshed copy of the notice when the model has not yet
    seen this exec's terminal state, or None when the notice would
    only duplicate what ``exec_poll`` already delivered (the terminal
    state with all output read) — or when the delivery was already
    claimed, so the LLM delivery happens exactly once.

    An unknown exec_id (the finished entry was already pruned) cannot
    be proven a duplicate, so the notice is delivered as-is.
    """
    exec_id = str(notice.get("exec_id") or "")
    entry = get_exec(exec_id) if exec_id else None
    if entry is None:
        return dict(notice)
    with entry.lock:
        if entry.llm_notice_claimed:
            return None
        if entry.terminal_delivered and not entry.unread_output():
            return None
        entry.llm_notice_claimed = True
        refreshed = dict(notice)
        refreshed["unread_output"] = entry.unread_output()
        return refreshed


def notice_targets_other_session(
    notice: dict[str, Any], current_session_id: Any
) -> bool:
    """Whether a notice belongs to a session other than the active one.

    Only a proven mismatch counts: when either side has no session id
    (older notices, hosts that never bound one), the caller keeps the
    historical deliver-to-the-active-session behaviour.
    """
    notice_session = notice.get("session_id")
    return (
        isinstance(notice_session, str)
        and bool(notice_session)
        and isinstance(current_session_id, str)
        and bool(current_session_id)
        and notice_session != current_session_id
    )


def stash_pending_notice(host: Any, notice: dict[str, Any]) -> bool:
    """Hold a completion notice on the host for its owning session.

    Used when the notice arrives while a different session is active
    (a room turn ended, or another saved session was loaded, while the
    command ran): handing it to the active session's model would put
    the result in the wrong conversation, so it waits here until a
    turn runs in the session that started the command.  Returns False
    when the notice names no session and cannot be held.
    """
    session_id = notice.get("session_id")
    if not isinstance(session_id, str) or not session_id:
        return False
    pending = getattr(host, "_exec_notice_pending", None)
    if not isinstance(pending, dict):
        pending = {}
        host._exec_notice_pending = pending
    pending.setdefault(session_id, []).append(dict(notice))
    return True


def drain_pending_notices(host: Any, session_id: Any) -> list[dict[str, Any]]:
    """Take held notices for ``session_id``, claimed for LLM delivery.

    The host calls this when a turn starts in that session, so each
    held notice reaches its own session's model exactly once (the
    claim inside :func:`claim_notice_llm_delivery` still applies, so
    a notice whose terminal state ``exec_poll`` already delivered in
    full is dropped instead of duplicated).
    """
    if not isinstance(session_id, str) or not session_id:
        return []
    pending = getattr(host, "_exec_notice_pending", None)
    if not isinstance(pending, dict):
        return []
    held = pending.pop(session_id, [])
    delivered: list[dict[str, Any]] = []
    for notice in held:
        claimed = claim_notice_llm_delivery(notice)
        if claimed is not None:
            delivered.append(claimed)
    return delivered
