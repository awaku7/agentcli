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
import itertools
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from .safe_exec_ops import (
    ExecSliced,
    StreamedProcess,
    run_interruptible,
    run_streamed_foreground,
    start_streamed,
)

MAX_RUNNING_EXECS = 4
_MAX_FINISHED_KEPT = 32

_REGISTRY_LOCK = threading.Lock()
_REGISTRY: dict[str, "BackgroundExec"] = {}
_COUNTER = itertools.count(1)


class ExecCapacityError(Exception):
    """Raised when MAX_RUNNING_EXECS background processes already run."""


@dataclass
class BackgroundExec:
    exec_id: str
    tool: str
    label: str
    streamed: StreamedProcess
    started_monotonic: float
    status: str = "running"  # running | finished | killed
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
    finished_event: threading.Event = field(default_factory=threading.Event)
    lock: threading.Lock = field(default_factory=threading.Lock)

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


def get_exec(exec_id: str) -> Optional[BackgroundExec]:
    with _REGISTRY_LOCK:
        return _REGISTRY.get(str(exec_id or ""))


def register(
    streamed: StreamedProcess,
    *,
    tool: str,
    label: str,
    on_finish: Optional[Callable[[], None]] = None,
    stdout_cursor: int = 0,
    stderr_cursor: int = 0,
) -> BackgroundExec:
    """Take ownership of a running process and monitor it to the end.

    Raises :class:`ExecCapacityError` when the running cap is reached;
    the caller still owns the process in that case.
    """
    with _REGISTRY_LOCK:
        running = sum(1 for entry in _REGISTRY.values() if entry.status == "running")
        if running >= MAX_RUNNING_EXECS:
            raise ExecCapacityError(
                f"too many background commands already running (max {MAX_RUNNING_EXECS})"
            )
        exec_id = f"exec-{next(_COUNTER)}"
        entry = BackgroundExec(
            exec_id=exec_id,
            tool=tool,
            label=label,
            streamed=streamed,
            started_monotonic=time.monotonic(),
            on_finish=on_finish,
            stdout_cursor=int(stdout_cursor),
            stderr_cursor=int(stderr_cursor),
        )
        _REGISTRY[exec_id] = entry
        _prune_finished_locked()
    monitor = threading.Thread(
        target=_monitor,
        args=(entry,),
        name=f"uagent-exec-monitor-{exec_id}",
        daemon=True,
    )
    monitor.start()
    return entry


def _prune_finished_locked() -> None:
    finished = [eid for eid, entry in _REGISTRY.items() if entry.status != "running"]
    excess = len(finished) - _MAX_FINISHED_KEPT
    for exec_id in finished[: max(0, excess)]:
        _REGISTRY.pop(exec_id, None)


def start_background(
    run_kwargs: dict[str, Any],
    *,
    tool: str,
    label: str,
    on_finish: Optional[Callable[[], None]] = None,
) -> BackgroundExec:
    """Start a process straight into the background registry.

    ``run_kwargs`` are Popen arguments (no ``timeout``: a background
    exec runs until it finishes, is killed, or the host exits).
    """
    streamed = start_streamed(**run_kwargs)
    try:
        return register(streamed, tool=tool, label=label, on_finish=on_finish)
    except ExecCapacityError:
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
            return register(
                streamed,
                tool=tool,
                label=label,
                on_finish=on_finish,
                stdout_cursor=streamed.buffer.total("stdout"),
                stderr_cursor=streamed.buffer.total("stderr"),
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
        out, out_cursor, out_truncated = entry.streamed.buffer.delta(
            "stdout", entry.stdout_cursor
        )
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
            "stdout": out,
            "stderr": err,
            "stdout_truncated": out_truncated,
            "stderr_truncated": err_truncated,
            "elapsed_sec": round(entry.elapsed_sec(), 3),
        }


def kill_exec(exec_id: str) -> Optional[BackgroundExec]:
    """Stop one background exec's whole process tree (no-op if done)."""
    entry = get_exec(exec_id)
    if entry is None:
        return None
    with entry.lock:
        if entry.status != "running":
            return entry
        # Mark first: the monitor thread flips "running" to
        # "finished" when the process dies, and a kill must win
        # that race so the entry keeps its "killed" status.
        entry.status = "killed"
    entry.streamed.terminate_tree()
    with entry.lock:
        entry.returncode = entry.streamed.proc.returncode
    entry.finished_event.set()
    return entry


def kill_all_background() -> None:
    """Kill every still-running background exec (process-exit path)."""
    with _REGISTRY_LOCK:
        entries = [entry for entry in _REGISTRY.values() if entry.status == "running"]
    for entry in entries:
        try:
            entry.streamed.terminate_tree()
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
        }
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
